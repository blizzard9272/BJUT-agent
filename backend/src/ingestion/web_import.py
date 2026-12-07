"""One public school article -> immutable in-memory preview -> confirmed insert.

Network requests pin a checked public IP while retaining the original Host and TLS
verification hostname. Previewing and cancelling never write the document database.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import ipaddress
import json
from pathlib import Path
import re
from threading import Lock, RLock
import time
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit
from uuid import uuid4

from bs4 import BeautifulSoup, Comment, NavigableString
import dns.exception
import dns.resolver
import httpx

from ingestion.ingestion import DocumentInput, import_documents
from retrieval.search import IndexUnavailable, build_index
from persistence.storage import DocumentConflict, connect, get_document

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
PREVIEW_SECONDS = 15 * 60
# Portal chrome that survives region selection but carries no article fact.
NOISE_LINE = re.compile(
    r'^(?:【?[大中小](?:\s+[大中小])*\s*】?$|字号[:：].*$|打印(?:本页|页面)?$|关闭(?:窗口|本页)?$'
    r'|返回(?:列表|顶部|首页|上页)$|分享到.*$|扫一扫.*$|微信扫一扫.*$'
    r'|(?:浏览|阅读|点击|访问)次数[:：]?\s*\d*$|访问量[:：]?\s*\d*$'
    r'|上一条[:：].*$|下一条[:：].*$|上一篇[:：].*$|下一篇[:：].*$'
    r'|版权所有.*$|技术支持.*$|网站地图$|联系我们$)$')


class ImportProblem(ValueError):
    def __init__(self, code, message, status=400, document_id=None):
        self.code, self.status, self.document_id = code, status, document_id
        super().__init__(message)


def article_url(value: str) -> str:
    from security.data_domains import public_url
    if not public_url(value):
        raise ImportProblem('private_portal_denied','认证门户和内网链接不能作为公开网页读取。')
    try:
        if not value or len(value) > 2048 or re.search(r'[\s\\\x00-\x1f\x7f]', value):
            raise ValueError()
        parts = urlsplit(value)
        host = (parts.hostname or '').lower()
        if (parts.scheme not in {'http', 'https'} or parts.username is not None or parts.password is not None
                or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*bjut\.edu\.cn', host)
                or parts.port not in {None, 443 if parts.scheme == 'https' else 80}):
            raise ValueError()
        path = unquote(parts.path).lower()
        suffix = Path(path).suffix
        if suffix and suffix not in {'.htm', '.html', '.shtml', '.jsp', '.php', '.aspx'}:
            raise ValueError()
        if re.search(r'(?:^|/)(?:login|auth|oauth|sso|cas|vpn)(?:[/.]|$)', path):
            raise ValueError()
        if any(re.search(r'(?:password|passwd|token|secret|session|authorization|credential|api[_-]?key|cookie)', key, re.I)
               for key, _ in parse_qsl(parts.query)):
            raise ValueError()
        return urlunsplit((parts.scheme, host, parts.path or '/', parts.query, ''))
    except (ValueError, UnicodeError):
        raise ImportProblem('invalid_url', '仅支持 bjut.edu.cn 及其子域的公开 HTTP(S) 文章链接；不接受认证、文件或非标准端口链接。') from None


def public_addresses(host: str) -> list[str]:
    from security.data_domains import require_egress
    require_egress('web_http',url='https://'+host+'/')
    resolver = dns.resolver.Resolver()
    resolver.retry_servfail = False
    addresses = []
    try:
        for family in ['A', 'AAAA']:
            try:
                addresses.extend(str(answer) for answer in resolver.resolve(host, family, lifetime=3, search=False))
            except dns.resolver.NoAnswer:
                pass
    except dns.exception.DNSException:
        pass
    # Some campus DNS views return RFC1918 A records plus an unreachable IPv6.
    # Ask a fixed public DNS endpoint for A records; never connect to the private A.
    if not any(ipaddress.ip_address(a).version == 4 and ipaddress.ip_address(a).is_global for a in addresses):
        try:
            dns_deadline = time.monotonic() + 5
            with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as client:
                with client.stream('GET', 'https://dns.alidns.com/resolve', params={'name':host,'type':'A'}) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if time.monotonic() > dns_deadline:
                            raise ValueError('DNS response deadline')
                        raw.extend(chunk)
                        if len(raw) > 65536:
                            raise ValueError('DNS response too large')
                    result = json.loads(raw)
            public_v4 = [item['data'] for item in result.get('Answer', []) if item.get('type') == 1
                         and ipaddress.ip_address(item['data']).version == 4 and ipaddress.ip_address(item['data']).is_global]
            addresses = public_v4 + addresses
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return addresses


class ArticleFetcher:
    def __init__(self, *, resolver=public_addresses, transport=None, min_interval=2):
        self.resolver, self.transport, self.min_interval = resolver, transport, min_interval
        self.lock = Lock()
        self.last_read = float('-inf')

    def read(self, value: str) -> tuple[str, bytes]:
        from security.data_domains import require_egress
        current = article_url(value)
        require_egress('web_http',url=current)
        if not self.lock.acquire(blocking=False):
            raise ImportProblem('busy', '正在读取另一篇资料，请稍后再试。', 429)
        try:
            if time.monotonic() - self.last_read < self.min_interval:
                raise ImportProblem('rate_limited', '读取过于频繁，请至少间隔两秒再试。', 429)
            self.last_read = time.monotonic()
            deadline = time.monotonic() + 30
            visited = set()
            for hop in range(MAX_REDIRECTS + 1):
                require_egress('web_http',url=current)
                current = article_url(current)
                if current in visited:
                    raise ImportProblem('redirect_limit', '官网重定向形成循环，未继续读取。', 502)
                visited.add(current)
                host = urlsplit(current).hostname
                addresses = self.resolver(host)
                try:
                    addresses = [address for address in addresses if ipaddress.ip_address(address).is_global
                                 and not ipaddress.ip_address(address).is_multicast]
                    if not addresses:
                        raise ValueError()
                except ValueError:
                    raise ImportProblem('private_address', '该官网域名解析到非公网地址，已拒绝读取。') from None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise httpx.ReadTimeout('deadline')
                # HTTPX SNI extension preserves certificate verification against the school hostname.
                target = httpx.URL(current).copy_with(host=addresses[0])
                with httpx.Client(trust_env=False, follow_redirects=False, transport=self.transport,
                                  timeout=httpx.Timeout(min(5, remaining)), limits=httpx.Limits(max_connections=1)) as client:
                    require_egress('web_http',url=current)
                    with client.stream('GET', target, headers={'Host': host, 'Accept': 'text/html,application/xhtml+xml',
                                       'Accept-Encoding': 'identity', 'User-Agent': 'BJUT-Public-Material-Reader/0.1'},
                                       extensions={'sni_hostname': host}) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            if hop == MAX_REDIRECTS or not response.headers.get('location'):
                                raise ImportProblem('redirect_limit', '官网跳转次数过多或目标缺失，未继续读取。', 502)
                            current = article_url(urljoin(current, response.headers['location']))
                            continue
                        if response.status_code != 200:
                            raise ImportProblem('read_failed', f'官网返回 HTTP {response.status_code}，没有生成可保存的预览。', 502)
                        content_type = response.headers.get('content-type', '').split(';')[0].strip().lower()
                        if content_type not in {'text/html', 'application/xhtml+xml'} or 'attachment' in response.headers.get('content-disposition', '').lower():
                            raise ImportProblem('not_html', '目标不是可读取的 HTML 网页，不支持直接导入文件。')
                        if response.headers.get('content-encoding', 'identity').lower() not in {'identity', ''}:
                            raise ImportProblem('encoded_body', '官网未提供未压缩网页，本次未读取；请核对原文后稍后重试。', 502)
                        length = response.headers.get('content-length')
                        if length and (not length.isdigit() or int(length) > MAX_BYTES):
                            raise ImportProblem('too_large', '网页超过 2 MiB 读取上限，未生成预览。', 413)
                        data = bytearray()
                        for chunk in response.iter_raw():
                            if time.monotonic() > deadline:
                                raise httpx.ReadTimeout('deadline')
                            data.extend(chunk)
                            if len(data) > MAX_BYTES:
                                raise ImportProblem('too_large', '网页超过 2 MiB 读取上限，未生成预览。', 413)
                        return current, bytes(data)
            raise ImportProblem('redirect_limit', '官网跳转过多，已停止读取。', 502)
        except httpx.TimeoutException:
            raise ImportProblem('read_timeout', '读取官网超时，未生成预览，请稍后重试。', 504) from None
        except httpx.HTTPError:
            raise ImportProblem('read_failed', '官网连接失败，未生成预览，请稍后重试。', 502) from None
        finally:
            self.lock.release()


def article_region(soup):
    """Use complete known containers; merge disjoint blocks only within one main scope.

    A minimum character count cannot establish coverage. Refuse ambiguous blocks
    and substantial prose outside the selected region instead of silently saving
    the first paragraph. Never promote an arbitrary container to the whole body.
    """
    candidates = soup.select('.v_news_content, #vsb_content, #vsb_content_2, '
                             '.article-content, .news-content, article, .rightBox > .box-d8')
    candidate_ids = {id(tag) for tag in candidates}
    roots = [tag for tag in candidates if not any(id(p) in candidate_ids for p in tag.parents)]
    if not roots:
        raise ImportProblem('unreliable_extraction', '未可靠识别正文区域；可能是栏目页或暂不支持的页面结构，请查看官方原文。')

    def is_scope(tag):
        return (tag.name in {'article', 'main'} or tag.get('role') == 'main'
                or 'rightBox' in tag.get('class', [])
                or (tag.name == 'form' and tag.get('name') == '_newscontent_fromname'))

    scope = next((p for p in [roots[0], *roots[0].parents]
                  if is_scope(p) and all(p is r or any(a is p for a in r.parents) for r in roots)), None)
    if len(roots) > 1 and scope is None:
        raise ImportProblem('unreliable_extraction', '发现多个无法确认属于同一篇文章的正文区域，未生成预览；请查看官方原文。')
    if len(roots) > 1 and sum(r.name == 'article' or r.select_one('h1, .article-title, .news-title, .news_title') is not None for r in roots) > 1:
        raise ImportProblem('unreliable_extraction', '发现多篇文章或多个独立标题，不能合并为一篇资料；请使用单篇文章链接。')
    coverage_scope = scope or roots[0].parent
    root_ids = {id(tag) for tag in roots}
    for paragraph in coverage_scope.select('p'):
        if id(paragraph) in root_ids or any(id(p) in root_ids for p in paragraph.parents):
            continue
        text = paragraph.get_text(' ', strip=True)
        linked = sum(len(a.get_text(strip=True)) for a in paragraph.find_all('a'))
        if len(text) >= 80 and len(re.findall(r'[\u4e00-\u9fff]', text)) >= 40 and linked <= len(text) * .65:
            raise ImportProblem('unreliable_extraction', '识别到正文区域外仍有较长段落，可能提取不完整；暂不能确认保存，请查看官方原文。')
    return roots, scope


def extract_article(raw: bytes, url: str) -> tuple[DocumentInput, list[str]]:
    soup = BeautifulSoup(raw, 'html.parser')
    if soup.select_one('input[type="password"]'):
        raise ImportProblem('authentication_page', '目标需要认证，不能作为公开资料导入。')
    for tag in soup.select('script, style, nav, footer, aside, button, iframe, object, noscript, [hidden], [aria-hidden="true"]'):
        tag.decompose()
    # Article headers can hold the real headline/date; retain them until those
    # fields have been read. Site-wide headers are navigation, not article text.
    for tag in soup.select('header'):
        if not any(p.name in {'article', 'main'} or p.get('role') == 'main'
                   or 'rightBox' in p.get('class', []) for p in tag.parents):
            tag.decompose()
    metas = {(tag.get('name') or tag.get('property') or '').lower(): tag.get('content', '') for tag in soup.find_all('meta')}
    roots, scope = article_region(soup)
    title = metas.get('articletitle') or metas.get('og:title')
    heading_selector = '.news_title, .news-title, .article-title, .n_tit h2, form[name="_newscontent_fromname"] .title h5, h1'
    title_tag = scope.select_one(heading_selector) if scope is not None else None
    if title_tag is None:
        title_tag = soup.select_one(heading_selector)
    if not title and title_tag:
        title = title_tag.get_text(' ', strip=True)
    if not title or len(title) > 500:
        raise ImportProblem('unreliable_extraction', '未可靠识别文章标题或正文区域；可能是栏目页或暂不支持的页面结构，请查看官方原文。')
    if soup.contains_replacement_characters:
        raise ImportProblem('unreliable_extraction', '网页文字编码不可靠，未生成可保存预览。')
    published = None
    date_values = [metas.get(key, '') for key in ['pubdate', 'publishdate', 'article:published_time', 'dc.date.issued']]
    date_values += [tag.get('datetime') or tag.get_text(' ', strip=True) for tag in soup.select('time, .news-info, .news_info, .article-info, .publish-time')]
    date_values += [tag.get_text(' ', strip=True) for tag in soup.select('.date')
                    if re.search(r'发布(?:时间|日期)|发表(?:时间|日期)', tag.get_text())]
    for value in date_values:
        match = re.search(r'(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})(?:日)?', value)
        if match:
            try:
                published = date(*map(int, match.groups()))
                break
            except ValueError:
                pass
    # Read headline/date before detaching any regions from their original scope.
    content = soup.new_tag('div')
    for root in roots:
        content.append(root.extract())
    for tag in content.select('script, style, nav, header, footer, form, button, iframe, object, noscript'):
        tag.decompose()
    plain = content.get_text(' ', strip=True)
    linked = sum(len(a.get_text(strip=True)) for a in content.find_all('a'))
    if len(re.findall(r'[\u4e00-\u9fff]', plain)) < 40 or len(plain) < 80 or linked > len(plain) * .65:
        raise ImportProblem('empty_body', '正文为空、文字不足或主要是链接／图片，无法可靠提取；未生成可保存预览。')
    warnings = []
    if published is None:
        warnings.append('原文未可靠标注发布日期，日期留空。')
    if content.find('img') or content.find('a', href=re.compile(r'\.(?:pdf|docx?|xlsx?)(?:[?#]|$)', re.I)):
        warnings.append('正文中的图片和附件未解析，请到官方原文核对相关内容。')
    for image in content.find_all('img'):
        image.replace_with('\n\n[原文图片：未解析，请查看官方原文]\n\n')
    for link in content.find_all('a', href=re.compile(r'\.(?:pdf|docx?|xlsx?)(?:[?#]|$)', re.I)):
        link.replace_with('\n\n附件：' + link.get_text(' ', strip=True) + ' (' + urljoin(url, link['href']) + ')\n\n')
    def render(node):
        if isinstance(node, Comment):
            return ''
        if isinstance(node, NavigableString):
            return str(node)
        if node.name == 'br':
            return '\n'
        if node.name == 'tr':
            return '\n\n' + ' | '.join(cell.get_text(' ', strip=True) for cell in node.find_all(['th', 'td'], recursive=False)) + '\n\n'
        value = ''.join(render(child) for child in node.children)
        return '\n\n' + value + '\n\n' if node.name in {'p','div','section','li','h1','h2','h3','h4','h5','blockquote','table'} else value
    def tidy(block):
        lines = [re.sub(r'[ \t\r\xa0]+', ' ', item).strip() for item in block.strip().splitlines()]
        return '\n'.join(line for line in lines if line and not NOISE_LINE.match(line))

    body = '\n\n'.join(block for block in (
        tidy(item) for item in re.split(r'\n\s*\n', render(content)) if item.strip()) if block)
    if len(body) > 100000:
        raise ImportProblem('too_large', '提取正文超过十万字符，请核对文章范围。', 413)
    return DocumentInput(title=title, body=body, url=url, published_at=published), warnings


@dataclass
class Preview:
    document: DocumentInput
    warnings: list[str]
    created: float
    expires_at: str
    result: dict | None = None


class ImportService:
    def __init__(self, db_path: Path, *, fetcher=None, index_builder=build_index):
        self.db_path = db_path
        self.fetcher = fetcher or ArticleFetcher()
        self.index_builder = index_builder
        self.previews: dict[str, Preview] = {}
        self.lock = RLock()

    def existing_id(self, url):
        with closing(connect(self.db_path)) as connection:
            row = connection.execute("SELECT id FROM documents WHERE source_kind='web' AND url=?", (url,)).fetchone()
        return row['id'] if row else None

    def preview(self, url):
        from security.data_domains import require_egress
        require_egress('web_http',self.db_path,url=url)
        url = article_url(url)
        if not self.lock.acquire(blocking=False):
            raise ImportProblem('busy', '正在处理另一条导入，请稍后再试。', 429)
        try:
            self.previews = {key: value for key, value in self.previews.items() if time.monotonic()-value.created < PREVIEW_SECONDS}
            existing = self.existing_id(url)
            if existing:
                raise ImportProblem('duplicate_url', '这条链接已收录；保留已有资料，请查看详情。', 409, existing)
            # Reopening the same preview does not crawl the article again.
            for key, value in self.previews.items():
                if value.document.url == url and value.result is None:
                    return self.preview_data(key, value)
            if len(self.previews) >= 20:
                raise ImportProblem('preview_limit', '待处理预览过多，请取消旧预览或等待十五分钟后再试。', 429)
            final_url, raw = self.fetcher.read(url)
            existing = self.existing_id(final_url)
            if existing:
                raise ImportProblem('duplicate_url', '最终来源链接已收录；保留已有资料，请查看详情。', 409, existing)
            try:
                document, warnings = extract_article(raw, final_url)
            except RecursionError:
                raise ImportProblem('unreliable_extraction', '页面结构过于复杂，未生成可保存预览，请查看官方原文。') from None
            key = uuid4().hex
            value = Preview(document, warnings, time.monotonic(), (datetime.now(timezone.utc)+timedelta(seconds=PREVIEW_SECONDS)).isoformat())
            self.previews[key] = value
            return self.preview_data(key, value)
        finally:
            self.lock.release()

    @staticmethod
    def preview_data(key, value):
        return {'preview_id': key, **value.document.model_dump(mode='json'), 'warnings': value.warnings,
                'expires_at': value.expires_at, 'content_fingerprint': value.document.fingerprint()}

    def confirm(self, key):
        with self.lock:
            value = self.previews.get(key)
            if value is None or time.monotonic()-value.created >= PREVIEW_SECONDS:
                raise ImportProblem('preview_expired', '预览已取消、过期或服务已重启，请重新提取并核对后确认。', 410)
            if value.result is not None:
                return value.result
            try:
                outcome = import_documents([value.document], self.db_path)[0]
            except DocumentConflict:
                raise ImportProblem('url_conflict', '该链接已有不同内容，未覆盖已有资料；请查看详情。', 409, self.existing_id(value.document.url)) from None
            if outcome['status'] == 'skipped':
                value.result = {'status': 'already_exists', 'document_id': outcome['id'], 'index_status': 'unchanged',
                                'message': '相同资料已存在，本次未新增或覆盖。'}
            else:
                value.result = self.reindex(outcome['id'])
            return value.result

    def cancel(self, key):
        with self.lock:
            self.previews.pop(key, None)
        return {'status': 'cancelled'}

    def reindex(self, document_id):
        with self.lock:
            if get_document(self.db_path, document_id) is None:
                raise ImportProblem('not_found', '资料不存在。', 404)
            try:
                result = self.index_builder(self.db_path)
            except Exception:
                return {'status': 'saved_index_failed', 'document_id': document_id, 'index_status': 'failed',
                        'message': '资料已保存，但检索索引未就绪；请重试建立索引。已有标准问答可继续使用。'}
            degraded = isinstance(result,dict) and result.get('embedding',{}).get('status')=='degraded' and result['embedding'].get('reason')!='embedding_disabled'
            return {'status': 'saved', 'document_id': document_id, 'index_status': 'ready', 'message': '资料已收录，关键词索引已建立；语义索引暂不可用，可重试建立索引。' if degraded else '资料已收录，检索索引已建立。'}
