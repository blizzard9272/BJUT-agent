"""联网能力的本机配置：公开官网检索与正文读取。

联网与「模型外发」授权相互独立：云模型批次不自动允许把问题或资料发给
搜索服务。这里只读取本机配置文件（路径由 BJUT_WEB_POLICY_FILE 指定），
支持两种形态：

* 日常配置（version 2）：由管理员一次性开启，`enabled` 控制是否开放；
  每日额度按 Asia/Shanghai 自然日统计，重启不清零，没有到期时间。
* 旧试用批次（version 1）：保留 `approved`/`batch_id`/`expires_at` 语义，
  到期即失效；账本原样保留，不因新增日常模式而改写或扩大。
"""
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from integrations.llm_client import ModelError

SESSION = ContextVar('bjut_web_session', default=False)
DEFAULT_DOMAINS = ('bjut.edu.cn',)
MAX_QUERY = 300
LIMITS = {'max_searches': 50, 'max_reads': 100, 'max_credits': 200}
DAILY = {'max_searches': 200, 'max_reads': 500, 'max_credits': 1000}
REQUEST = {'searches_per_request': (1, 5), 'reads_per_request': (1, 10),
           'tool_rounds': (1, 10), 'timeout_seconds': (5, 60)}
REQUEST_DEFAULTS = {'searches_per_request': 2, 'reads_per_request': 3,
                    'tool_rounds': 5, 'timeout_seconds': 25}
DAY = ZoneInfo('Asia/Shanghai')
# Firecrawl v2 public API. Both the HTTP guard and the client use this constant,
# so an open session can reach exactly these two endpoints and nothing else.
ENDPOINT = 'https://api.firecrawl.dev'
HOST = 'api.firecrawl.dev'
PATHS = ('/v2/search', '/v2/scrape')

_DOMAIN = re.compile(r'(?:[a-z0-9-]+\.)*bjut\.edu\.cn')
_CREDENTIALS = re.compile(
 r'(?i)(api[_-]?key|secret|token|password|passwd|authorization)\s*[:=]'
 r'|sk-[a-z0-9]{16,}'
 r'|-----BEGIN [A-Z ]*PRIVATE KEY-----'
 r'|Bearer\s+[A-Za-z0-9._-]{20,}'
 r'|\b\d{17}[\dXx]\b')


def _now():
 return datetime.now(timezone.utc)


def local_day(moment=None):
 """Asia/Shanghai 自然日，作为每日额度的分组键（重启后仍按同一天累计）。"""
 value = moment or _now()
 return value.astimezone(DAY).date().isoformat()


def _moment(value):
 if not isinstance(value, str):
  return None
 try:
  parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
 except ValueError:
  return None
 return parsed if parsed.tzinfo else None


def _same(left, right):
 try:
  return os.path.realpath(str(left)) == os.path.realpath(str(right))
 except (OSError, ValueError):
  return False


def _domains(value):
 if not isinstance(value.get('domains'), list) or not value['domains']:
  raise ModelError('web_scope_denied')
 domains = []
 for domain in value['domains']:
  if not isinstance(domain, str):
   raise ModelError('web_scope_denied')
  normalized = domain.strip().lower().rstrip('.')
  if not _DOMAIN.fullmatch(normalized):
   raise ModelError('web_scope_denied')
  domains.append(normalized)
 return domains


def _daily(value, target):
 """持久日常配置：一次性开启，没有到期时间；每日额度按自然日重置。"""
 if value.get('enabled') is not True:
  raise ModelError('web_disabled')
 domains = _domains(value)
 limits = value.get('limits') if isinstance(value.get('limits'), dict) else {}
 request = {}
 for key, (low, high) in REQUEST.items():
  limit = limits.get(key, REQUEST_DEFAULTS[key])
  if type(limit) is not int or not low <= limit <= high:
   raise ModelError('web_scope_denied')
  request[key] = limit
 daily = value.get('daily') if isinstance(value.get('daily'), dict) else {}
 for key, ceiling in DAILY.items():
  limit = daily.get(key)
  if type(limit) is not int or not 0 < limit <= ceiling:
   raise ModelError('web_scope_denied')
 if target is not None:
  from security.data_domains import policy
  space = policy(target)
  if space and space.get('external_allowed'):
   # Public spaces keep their existing behaviour; the private space must never
   # treat model egress as permission to send material to a search service.
   raise ModelError('web_scope_denied')
 return {'mode': 'daily', 'version': 2, 'enabled': True, 'domains': domains,
         'request': request, 'daily': {key: daily[key] for key in DAILY},
         'day': local_day(), 'batch_id': None}


def _trial(value, target):
 if (value.get('approved') is not True
     or value.get('data_class') != 'public_web_only'
     or not isinstance(value.get('batch_id'), str) or not value['batch_id'].strip()):
  raise ModelError('web_scope_denied')
 domains = _domains(value)
 for key, ceiling in LIMITS.items():
  limit = value.get(key)
  if type(limit) is not int or not 0 < limit <= ceiling:
   raise ModelError('web_scope_denied')
 started = _moment(value.get('started_at'))
 expires = _moment(value.get('expires_at'))
 if not started or not expires or not started <= _now() < expires:
  raise ModelError('web_scope_denied')
 if target is not None:
  if not _same(value.get('target'), target):
   raise ModelError('web_scope_denied')
  from security.data_domains import policy
  space = policy(target)
  if (not space
      or space.get('space_id') != value.get('space_id')
      or space.get('revision') != value.get('policy_revision')
      or space.get('external_allowed')):
   raise ModelError('web_scope_denied')
 return dict(value, mode='trial', domains=domains)


def configuration(target=None):
 """返回当前有效的联网配置；未配置返回 None；配置不合法一律拒绝。"""
 filename = os.environ.get('BJUT_WEB_POLICY_FILE')
 if not filename:
  return None
 try:
  value = json.loads(Path(filename).read_text('utf-8'))
 except (OSError, ValueError):
  raise ModelError('web_scope_denied') from None
 if not isinstance(value, dict):
  raise ModelError('web_scope_denied')
 if value.get('version') == 2:
  return _daily(value, target)
 if value.get('version') == 1:
  return _trial(value, target)
 raise ModelError('web_scope_denied')


def allowed_domains():
 try:
  value = configuration()
 except ModelError:
  return DEFAULT_DOMAINS
 return tuple(value['domains']) if value else DEFAULT_DOMAINS


def allowed_url(value):
 from security.data_domains import public_url
 if not public_url(value):
  return False
 try:
  parts = urlsplit(value)
  host = (parts.hostname or '').lower().rstrip('.')
 except ValueError:
  return False
 if parts.scheme != 'https':
  return False
 return any(host == domain or host.endswith('.' + domain) for domain in allowed_domains())


def request_limits():
 """单次问答的联网上限；旧试用批次沿用产品默认值。"""
 try:
  value = configuration()
 except ModelError:
  return dict(REQUEST_DEFAULTS)
 if value and value.get('mode') == 'daily':
  return dict(value['request'])
 return dict(REQUEST_DEFAULTS)


def permits(target=None):
 if not SESSION.get():
  return False
 try:
  return bool(configuration(target))
 except ModelError:
  return False


@contextmanager
def session(target):
 value = configuration(target)
 if not value:
  raise ModelError('web_disabled')
 token = SESSION.set(True)
 try:
  yield
 finally:
  SESSION.reset(token)


def host_open():
 """为网络门禁使用：本轮会话是否有效（不触发网络请求）。"""
 if not SESSION.get():
  return False
 try:
  return bool(configuration())
 except ModelError:
  return False


def endpoint_allowed(url, method='POST'):
 """只放行 Firecrawl v2 Search/Scrape 的 HTTPS POST，其他一律拒绝。"""
 if not host_open() or str(method).upper() != 'POST':
  return False
 return str(url) in {ENDPOINT + path for path in PATHS}


def _has_column(connection, name):
 try:
  rows = connection.execute(
   "SELECT column_name FROM information_schema.columns WHERE table_name='rag_requests'").fetchall()
  names = [row[0] if isinstance(row, tuple) else row['column_name'] for row in rows]
  if names:
   return name in names
 except Exception:
  pass
 try:
  rows = connection.execute("PRAGMA table_info(rag_requests)").fetchall()
  return any((row[1] if isinstance(row, tuple) else row['name']) == name for row in rows)
 except Exception:
  return False


def _add_column(connection, statement):
 try:
  connection.execute(statement, ())
 except Exception as error:
  text = str(error).lower()
  if 'duplicate' not in text and 'exists' not in text and 'already' not in text:
   raise


def ensure_web_batch(connection):
 """历史库没有批次列时就地补齐；每个请求仍落在同一账本。"""
 if _has_column(connection, 'web_batch'):
  return
 _add_column(connection, "ALTER TABLE rag_requests ADD COLUMN web_batch TEXT")


def ensure_usage_day(connection):
 """每日额度依赖 usage_day 列（自然日）；老库就地补齐。"""
 if _has_column(connection, 'usage_day'):
  return
 _add_column(connection, "ALTER TABLE rag_requests ADD COLUMN usage_day TEXT")


def enforce_limits(connection, target, provider, credits=0):
 """按日常自然日或旧试用批次累计搜索、读取与 credits。"""
 value = configuration(target)
 if not value:
  raise ModelError('web_scope_denied')
 if value.get('mode') == 'daily':
  ensure_usage_day(connection)
  rows = connection.execute(
   "SELECT provider,COALESCE(actual_credits,reserved_credits) AS used "
   "FROM rag_requests WHERE provider LIKE 'firecrawl_%' AND usage_day=?",
   (value['day'],)).fetchall()
  caps = value['daily']
  limit = caps['max_searches'] if provider == 'firecrawl_search' else caps['max_reads']
  ceiling = caps['max_credits']
 else:
  ensure_web_batch(connection)
  rows = connection.execute(
   "SELECT provider,COALESCE(actual_credits,reserved_credits) AS used "
   "FROM rag_requests WHERE provider LIKE 'firecrawl_%' AND web_batch=?",
   (value['batch_id'],)).fetchall()
  limit = value['max_searches'] if provider == 'firecrawl_search' else value['max_reads']
  ceiling = value['max_credits']
 used = 0
 counts = {'firecrawl_search': 0, 'firecrawl_read': 0}
 for row in rows:
  counts[row['provider']] = counts.get(row['provider'], 0) + 1
  used += int(row['used'] or 0)
 if counts.get(provider, 0) >= limit or used + credits > ceiling:
  raise ModelError('web_budget_exhausted')


def _squeeze(value):
 return re.sub(r'\s+', '', str(value or '')).lower()


def screen(query, private_texts=()):
 """判断问题是否可以原样发往公网搜索；拿不准时返回 False。"""
 text = str(query or '').strip()
 if not text or len(text) > MAX_QUERY or any(char in text for char in '\r\n\x00'):
  return False
 if _CREDENTIALS.search(text):
  return False
 normalized = _squeeze(text)
 for value in private_texts:
  private = _squeeze(value)
  if len(private) < 12:
   continue
  if any(private[index:index + 12] in normalized for index in range(len(private) - 11)):
   return False
 for url in re.findall(r'https?://[^\s<>"\'）)】]+', text):
  if not allowed_url(url):
   return False
 return True
