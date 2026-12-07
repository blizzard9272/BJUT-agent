"""Network/preview/confirmation protection uses only mocks and isolated SQLite."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
import httpx

from ingestion.ingestion import import_documents
from api.application import create_app
from retrieval.search import build_index, search, IndexUnavailable
from persistence.storage import connect, get_document, init_db, list_documents
from ingestion.web_import import ArticleFetcher, ImportProblem, ImportService, MAX_BYTES, extract_article, article_url, public_addresses

URL = 'https://graduate.bjut.edu.cn/info/1110/2772.htm'
TEXT = '提前修读研究生课程报名，申请学生应根据通知要求提交报名材料，核对课程、时间与对象条件。报名事项由学院核对，具体安排请查看学校原文。'
HTML = f'<html><head><meta name="ArticleTitle" content="提前修读研究生课程报名通知"><meta name="PubDate" content="2026-05-27"></head><body><div class="v_news_content"><p>{TEXT}</p><p>{TEXT}</p></div></body></html>'.encode()


class WebImportTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/'web.sqlite3'
        init_db(self.db)
        self.requests = []

    def fetcher(self, handler=None, resolver=lambda _: ['8.8.8.8']):
        def send(request):
            self.requests.append(request)
            if handler: return handler(request)
            return httpx.Response(200, headers={'content-type':'text/html; charset=utf-8'}, stream=httpx.ByteStream(HTML))
        return ArticleFetcher(transport=httpx.MockTransport(send),resolver=resolver,min_interval=0)

    def test_invalid_urls_rejected_before_network(self):
        for url in ['http://127.0.0.1/x.htm','http://localhost/x.htm','http://10.0.0.1/x.htm',
                    'https://evilbjut.edu.cn/a.htm','https://bjut.edu.cn.evil.org/a.htm',
                    'https://u:p@bjut.edu.cn/a.htm','https://@bjut.edu.cn/a.htm',
                    'https://bjut.edu.cn:8001/a.htm','ftp://bjut.edu.cn/a.htm',
                    'https://bjut.edu.cn/a.pdf','https://bjut.edu.cn/a%2epdf',
                    'https://bjut.edu.cn/a.htm?access_token=secret','https://bjut.edu.cn/login.htm',
                    'https://bjut.edu.cn/a\\b.htm','https://bjut.edu.cn/a\n.htm']:
            with self.subTest(url=url), self.assertRaises(ImportProblem): self.fetcher().read(url)
        self.assertEqual(self.requests, [])

    def test_private_and_special_dns_addresses_never_connect(self):
        for address in ['127.0.0.1','10.0.0.1','172.21.96.232','192.168.0.1','169.254.169.254','::1','fc00::1','::ffff:127.0.0.1','224.0.0.1']:
            with self.subTest(address=address), self.assertRaises(ImportProblem): self.fetcher(resolver=lambda _: [address]).read(URL)
        self.assertEqual(self.requests, [])

    def test_public_ip_is_pinned_with_original_host_and_tls_name(self):
        self.fetcher(resolver=lambda _:['172.21.96.232','8.8.8.8']).read(URL)
        request = self.requests[0]
        self.assertEqual(request.url.host,'8.8.8.8')
        self.assertEqual(request.headers['host'],'graduate.bjut.edu.cn')
        self.assertEqual(request.extensions['sni_hostname'],'graduate.bjut.edu.cn')
        self.assertNotIn('cookie',request.headers)
        self.assertNotIn('authorization',request.headers)

    def test_redirect_each_hop_rechecked_before_request(self):
        for target in ['http://127.0.0.1/a.htm','https://evil.org/a.htm','https://u:p@bjut.edu.cn/a.htm','https://graduate.bjut.edu.cn/a.pdf']:
            self.requests.clear()
            with self.subTest(target=target), self.assertRaises(ImportProblem):
                self.fetcher(lambda _:httpx.Response(302,headers={'location':target})).read(URL)
            self.assertEqual(len(self.requests),1)
        self.requests.clear()
        def handler(request):
            if request.url.path.endswith('2772.htm'): return httpx.Response(302,headers={'location':'https://private.bjut.edu.cn/a.htm'})
            raise AssertionError('private redirect was requested')
        with self.assertRaises(ImportProblem): self.fetcher(handler,resolver=lambda h:['8.8.8.8'] if h.startswith('graduate') else ['10.0.0.1']).read(URL)
        self.assertEqual(len(self.requests),1)

    def test_relative_redirect_and_cookie_not_carried(self):
        def handler(request):
            if request.url.path.endswith('2772.htm'): return httpx.Response(302,headers={'location':'/info/1110/other.htm','set-cookie':'session=do-not-carry'})
            return httpx.Response(200,headers={'content-type':'text/html'},stream=httpx.ByteStream(HTML))
        final, _ = self.fetcher(handler).read(URL)
        self.assertTrue(final.endswith('/other.htm'))
        self.assertNotIn('cookie',self.requests[-1].headers)

    def test_redirect_loop_and_hop_limit(self):
        for loop in [True,False]:
            self.requests.clear()
            def handler(request):
                return httpx.Response(302,headers={'location':URL if loop else '/next'+str(len(self.requests))+'.htm'})
            with self.assertRaises(ImportProblem): self.fetcher(handler).read(URL)
            self.assertLessEqual(len(self.requests),4)

    def test_types_sizes_and_upstream_failure(self):
        for status, headers, body in [(200,{'content-type':'application/pdf'},b'pdf'),
                                      (200,{'content-type':'text/html','content-disposition':'attachment'},HTML),
                                      (200,{'content-type':'text/html','content-length':str(MAX_BYTES+1)},b''),
                                      (200,{'content-type':'text/html'},b'x'*(MAX_BYTES+1)),
                                      (200,{'content-type':'text/html','content-encoding':'gzip'},b''),
                                      (401,{},b''),(403,{},b''),(500,{},b'')]:
            with self.subTest(headers=headers,status=status), self.assertRaises(ImportProblem):
                self.fetcher(lambda _:httpx.Response(status,headers=headers,stream=httpx.ByteStream(body))).read(URL)
        for kind in [httpx.ReadTimeout,httpx.ConnectError]:
            def failure(request): raise kind('injected only')
            with self.assertRaises(ImportProblem): self.fetcher(failure).read(URL)

    def test_rate_limit_has_no_second_read(self):
        fetcher=self.fetcher();fetcher.min_interval=2
        fetcher.read(URL)
        with self.assertRaises(ImportProblem) as error: fetcher.read(URL)
        self.assertEqual(error.exception.status,429)
        self.assertEqual(len(self.requests),1)

    def test_extraction_preserves_paragraphs_tables_and_missing_date(self):
        document,warnings=extract_article(HTML,URL)
        self.assertEqual(document.title,'提前修读研究生课程报名通知')
        self.assertEqual(str(document.published_at),'2026-05-27')
        self.assertIn(TEXT+'\n\n'+TEXT,document.body)
        extra=HTML.replace(b'<p>',b'<p><span>').replace(b'</p>',b'</span></p>').replace(b'</div>',b'<table><tr><th>A</th><td>B</td></tr></table></div>')
        document,_=extract_article(extra.replace(b'name="PubDate"',b'name="unknown"'),URL)
        self.assertIsNone(document.published_at)
        self.assertIn('A | B',document.body)
        self.assertNotIn('<span>',document.body)

    def test_unreliable_empty_auth_and_image_only_rejected(self):
        for raw in [b'<html><h1>title</h1></html>',b'<h1>title</h1><article><p></p></article>',
                    b'<h1>title</h1><article><img src="x"></article>',HTML+b'<input type="password">']:
            with self.subTest(raw=raw[:30]),self.assertRaises(ImportProblem):extract_article(raw,URL)

    def test_real_library_template_title_and_date(self):
        raw=HTML.replace(b'<head>',b'<head><!--').replace(b'</head>',b'--></head>')
        raw=raw.replace(b'<body>',('<body><form name="_newscontent_fromname"><div class="title"><h5>校内测试文章</h5><div class="date">发布时间：2023-02-07</div></div>').encode()).replace(b'</body>',b'</form></body>')
        document,_=extract_article(raw,URL)
        self.assertEqual(document.title,'校内测试文章');self.assertEqual(str(document.published_at),'2023-02-07')

    def test_body_deadline_and_unlabelled_header_date_are_not_publication(self):
        raw=HTML.replace(b'name="PubDate"',b'name="unknown"').replace(b'<body>',b'<body><div class="date">2027-12-31</div>')
        document,_=extract_article(raw,URL)
        self.assertIsNone(document.published_at)

    def test_invisible_comments_not_imported(self):
        raw=HTML.replace(b'<p>',b'<!-- hidden test text --><p>')
        document,_=extract_article(raw,URL)
        self.assertNotIn('hidden test text',document.body)

    def test_portal_chrome_lines_are_dropped_but_content_and_date_stay(self):
        raw = (f'<html><head><meta name="ArticleTitle" content="合成通知">'
               f'<meta name="PubDate" content="2026-05-27"></head><body>'
               f'<div class="v_news_content"><p>【大 中 小】</p><p>打印本页</p><p>{TEXT}</p>'
               f'<p>浏览次数：128</p><p>上一条：合成旧通知</p>'
               f'<p>版权所有 © 北京工业大学</p></div></body></html>').encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.body, TEXT)
        self.assertEqual(str(document.published_at), '2026-05-27')

    def test_profile_template_collects_distributed_body_and_scoped_title(self):
        address = '学校本部位于平乐园100号。' + TEXT
        research = '学校下设34个教学科研机构。' + TEXT
        ending = '数据统计截至2026年9月30日。' + TEXT
        raw = f'''<h1>学校概况</h1><aside>历史沿革 校园地图</aside>
          <div class="rightBox"><div class="n_tit"><h2>学校简介</h2></div>
          <div class="box-d8"><div class="its1"><div id="vsb_content"><p>{TEXT}{TEXT}</p></div></div>
          <p>{address}</p><div class="its2"><p>{research}</p></div><p>{ending}</p>
          <footer>网站页脚</footer></div></div>'''.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.title, '学校简介')
        self.assertIsNone(document.published_at)
        self.assertEqual(document.body, '\n\n'.join([TEXT+TEXT,address,research,ending]))
        self.assertNotIn('校园地图', document.body)

    def test_multiple_body_regions_in_same_main_keep_dom_order(self):
        raw = f'''<main><h1>学校简介</h1><div id="vsb_content_2"><p>第一部分{TEXT}</p></div>
          <div class="v_news_content"><p>第二部分{TEXT}</p></div></main>'''.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.body, f'第一部分{TEXT}\n\n第二部分{TEXT}')

    def test_nested_regions_are_not_repeated_and_navigation_is_excluded(self):
        raw = f'''<nav><article><h1>导航标题</h1><p>{TEXT}</p></article></nav>
          <article><h1>真正文章标题</h1><div class="v_news_content"><p>{TEXT}</p>
          <div id="vsb_content"><p>尾段{TEXT}</p></div></div></article>'''.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.title, '真正文章标题')
        self.assertEqual(document.body.count('尾段'), 1)
        self.assertNotIn('导航标题', document.body)

    def test_unrelated_body_regions_are_rejected_instead_of_first_only(self):
        raw = f'<h1>栏目</h1><div class="v_news_content">{TEXT}{TEXT}</div><div class="v_news_content">{TEXT}{TEXT}</div>'.encode()
        with self.assertRaises(ImportProblem) as error:
            extract_article(raw, URL)
        self.assertEqual(error.exception.code, 'unreliable_extraction')

    def test_multiple_articles_in_main_are_not_merged_as_one_document(self):
        raw = f'<main><article><h1>第一篇</h1><p>{TEXT}{TEXT}</p></article><article><h1>第二篇</h1><p>{TEXT}{TEXT}</p></article></main>'.encode()
        with self.assertRaises(ImportProblem) as error:
            extract_article(raw, URL)
        self.assertEqual(error.exception.code, 'unreliable_extraction')

    def test_uncovered_prose_in_main_is_rejected_instead_of_partial_preview(self):
        raw = f'<main><h1>新模板文章</h1><div id="vsb_content">{TEXT}{TEXT}</div><section><p>遗漏的正文{TEXT}{TEXT}</p></section></main>'.encode()
        with self.assertRaises(ImportProblem) as error:
            extract_article(raw, URL)
        self.assertEqual(error.exception.code, 'unreliable_extraction')

    def test_scoped_heading_precedes_global_section_heading(self):
        raw = f'<h1>学校概况</h1><main><h1>学校简介</h1><div class="v_news_content">{TEXT}{TEXT}</div></main>'.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.title, '学校简介')

    def test_article_header_keeps_headline_and_date_but_site_header_is_removed(self):
        raw = f'''<header><h1>网站导航</h1></header><article><header><h1>文章标题</h1>
          <time datetime="2026-05-27">2026年5月27日</time></header><p>{TEXT}{TEXT}</p></article>'''.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.title, '文章标题')
        self.assertEqual(str(document.published_at), '2026-05-27')
        self.assertNotIn('网站导航', document.body)
        self.assertNotIn('文章标题', document.body)

    def test_merging_regions_preserves_headline_and_time_inside_first_region(self):
        raw = f'''<main><div class="v_news_content"><h1>完整文章</h1>
          <time datetime="2026-05-27">2026年5月27日</time><p>{TEXT}</p></div>
          <div id="vsb_content_2"><p>后半部分{TEXT}</p></div></main>'''.encode()
        document, _ = extract_article(raw, URL)
        self.assertEqual(document.title, '完整文章')
        self.assertEqual(str(document.published_at), '2026-05-27')
        self.assertIn('后半部分', document.body)

    def test_public_dns_fallback_is_fixed_and_does_not_return_private_as_public(self):
        def resolve(host,family,**kwargs):return ['172.21.96.232'] if family=='A' else []
        resolver=MagicMock();resolver.resolve.side_effect=resolve
        response=httpx.Response(200,json={'Answer':[{'type':1,'data':'8.8.8.8'}]},request=httpx.Request('GET','https://dns.alidns.com/resolve'))
        client=MagicMock();client.stream.return_value.__enter__.return_value=response
        with patch('ingestion.web_import.dns.resolver.Resolver',return_value=resolver),patch('ingestion.web_import.httpx.Client') as factory:
            factory.return_value.__enter__.return_value=client
            self.assertEqual(public_addresses('graduate.bjut.edu.cn')[0],'8.8.8.8')
        args,kwargs=client.stream.call_args
        self.assertEqual(args,('GET','https://dns.alidns.com/resolve'))
        self.assertEqual(kwargs['params'],{'name':'graduate.bjut.edu.cn','type':'A'})

    def test_preview_cancel_confirm_never_refetches_or_writes_early(self):
        service=ImportService(self.db,fetcher=self.fetcher())
        preview=service.preview(URL)
        self.assertEqual(service.preview(URL),preview)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(list_documents(self.db),[])
        service.cancel(preview['preview_id'])
        with self.assertRaises(ImportProblem):service.confirm(preview['preview_id'])
        self.assertEqual(list_documents(self.db),[])
        preview=service.preview(URL)
        result=service.confirm(preview['preview_id'])
        self.assertEqual(result['status'],'saved')
        row=get_document(self.db,result['document_id'])
        for key in ['title','body','url','published_at','content_fingerprint']:
            self.assertEqual(row[key],preview[key])
        self.assertEqual(len(self.requests),2)
        self.assertEqual(service.confirm(preview['preview_id']),result)
        self.assertEqual(len(list_documents(self.db)),1)
        self.assertEqual(search('提前修读研究生课程报名',self.db)['hits'][0]['document_id'],row['id'])

    def test_concurrent_confirmation_inserts_once(self):
        service=ImportService(self.db,fetcher=self.fetcher());preview=service.preview(URL)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:service.confirm(preview['preview_id']),range(2)))
        self.assertEqual(results[0],results[1]);self.assertEqual(len(list_documents(self.db)),1)

    def test_duplicate_and_conflict_do_not_overwrite(self):
        service=ImportService(self.db,fetcher=self.fetcher());preview=service.preview(URL)
        document,_=extract_article(HTML,URL);import_documents([document.model_copy(update={'body':'保留旧正文'})],self.db)
        before=get_document(self.db,1)
        with self.assertRaises(ImportProblem) as failure:service.confirm(preview['preview_id'])
        self.assertEqual(failure.exception.code,'url_conflict');self.assertEqual(get_document(self.db,1),before)
        with self.assertRaises(ImportProblem):service.preview(URL)
        self.assertEqual(len(self.requests),1)

    def test_same_content_race_skips_and_expired_preview_refuses(self):
        service=ImportService(self.db,fetcher=self.fetcher());preview=service.preview(URL)
        document,_=extract_article(HTML,URL);import_documents([document],self.db)
        self.assertEqual(service.confirm(preview['preview_id'])['status'],'already_exists')
        service.previews[preview['preview_id']].created-=1000
        with self.assertRaises(ImportProblem):service.confirm(preview['preview_id'])

    def test_index_failure_is_saved_and_can_recover_without_refetch(self):
        def failed(_):raise IndexUnavailable('injected')
        service=ImportService(self.db,fetcher=self.fetcher(),index_builder=failed);preview=service.preview(URL)
        result=service.confirm(preview['preview_id'])
        self.assertEqual(result['status'],'saved_index_failed');self.assertEqual(len(list_documents(self.db)),1)
        with self.assertRaises(IndexUnavailable):search('提前修读',self.db)
        service.index_builder=build_index
        self.assertEqual(service.reindex(result['document_id'])['index_status'],'ready')
        self.assertEqual(len(self.requests),1)

    def test_http_contract_and_confirmation_payload_cannot_change_preview(self):
        service=ImportService(self.db,fetcher=self.fetcher())
        with TestClient(create_app(self.db,import_service=service)) as client:
            preview=client.post('/api/document-imports/preview',json={'url':URL}).json()
            response=client.post('/api/document-imports/previews/'+preview['preview_id']+'/confirm',json={'body':'tampered'})
            self.assertEqual(response.status_code,200)
            self.assertEqual(get_document(self.db,1)['body'],preview['body'])
            self.assertEqual(client.post('/api/document-imports/preview',json={'url':URL}).status_code,409)
            self.assertEqual(client.post('/api/document-imports/previews/missing/confirm').status_code,410)


if __name__=='__main__':unittest.main()
