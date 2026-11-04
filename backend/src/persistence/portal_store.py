"""Personal portal notice storage. Bodies and prior versions stay in the local PostgreSQL target."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from persistence.storage import connect, get_document
from ingestion.portal_categories import PORTAL_CATEGORIES

PERSONAL_SCHEMA_VERSION = 'p33_personal_0002'
SENSITIVE_QUERY_KEYS = {'ticket','code','state','token','access_token','refresh_token','auth','authorization',
                        'session','sessionid','sid','jsessionid','samlrequest','samlresponse','assertion'}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalized_url(value: str) -> str:
    from security.portal_security import validate_portal_url
    validate_portal_url(value)
    parsed = urlsplit(value)
    pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
             if not k.lower().startswith('utm_') and k.lower() not in {'from', 'share', 'source'}
             and k.lower() not in SENSITIVE_QUERY_KEYS and not any(key in k.lower() for key in ('token','ticket','session'))]
    return urlunsplit(('https', parsed.netloc.lower(), parsed.path or '/', urlencode(pairs, doseq=True), ''))


def content_fingerprint(title: str, body: str, url: str, department: str | None,
                        category: str, first_published_at: str | None,
                        latest_published_at: str | None, *, list_published_at: str | None = None,
                        first_published_at_raw: str | None = None,
                        latest_published_at_raw: str | None = None) -> str:
    from ingestion.portal_categories import canonical_portal_category
    dynamic = re.compile(r'(?:阅读人数|阅读次数|阅读量|浏览人数|浏览次数|浏览量|点击量|点击次数|访问量|访问次数)\s*[:：]?\s*[\d,，]+\s*(?:人|次)?', re.I)
    stable_body = '\n'.join(line.strip() for line in dynamic.sub('', str(body)).splitlines() if line.strip())
    stable = json.dumps({'title': title, 'body': stable_body, 'url': url,
                         'department': department, 'category': canonical_portal_category(category) or category},
                        ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(stable.encode('utf-8')).hexdigest()


def previous_content_fingerprint(title, body, url, department, category, *_args, **_kwargs):
    """Validate locally stored snapshots from the former per-line count filter."""
    from ingestion.portal_categories import canonical_portal_category
    dynamic = re.compile(r'(?:阅读人数|阅读次数|阅读量|浏览人数|浏览次数|浏览量|点击量|点击次数|访问量|访问次数)\s*[:：]?\s*[\d,，]+\s*(?:人|次)?', re.I)
    stable_body = '\n'.join(dynamic.sub('', line).strip() for line in str(body).splitlines())
    stable = json.dumps({'title': title, 'body': stable_body, 'url': url,
                         'department': department, 'category': canonical_portal_category(category) or category},
                        ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(stable.encode('utf-8')).hexdigest()


def legacy_content_fingerprint(title: str, body: str, url: str, department: str | None,
                               category: str, first_published_at: str | None,
                               latest_published_at: str | None, *, list_published_at: str | None = None,
                               first_published_at_raw: str | None = None,
                               latest_published_at_raw: str | None = None) -> str:
    """Validate pre-0003 citation snapshots without rewriting their stored metadata."""
    stable = json.dumps({'title': title, 'body': body, 'url': url, 'department': department,
                         'category': category, 'first_published_at': first_published_at,
                         'latest_published_at': latest_published_at, 'list_published_at': list_published_at,
                         'first_published_at_raw': first_published_at_raw,
                         'latest_published_at_raw': latest_published_at_raw},
                        ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(stable.encode('utf-8')).hexdigest()


def init_schema(db_path) -> None:
    from persistence.postgres_store import engine_for, is_postgres
    if not is_postgres(db_path):
        raise RuntimeError('P3.3 requires its dedicated PostgreSQL target')
    statements = [
        f"CREATE TABLE IF NOT EXISTS p33_schema (singleton INTEGER PRIMARY KEY CHECK(singleton=1), version TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS p33_sync_settings (singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled BOOLEAN NOT NULL DEFAULT false, interval_minutes INTEGER NOT NULL DEFAULT 60 CHECK(interval_minutes BETWEEN 1 AND 10080), categories_json TEXT NOT NULL, page_limit INTEGER NOT NULL DEFAULT 20 CHECK(page_limit BETWEEN 1 AND 200), item_limit INTEGER NOT NULL DEFAULT 200 CHECK(item_limit BETWEEN 1 AND 1000), request_limit INTEGER NOT NULL DEFAULT 400 CHECK(request_limit BETWEEN 1 AND 10000), delay_ms INTEGER NOT NULL DEFAULT 1000 CHECK(delay_ms BETWEEN 250 AND 10000), updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS p33_sync_runs (id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('queued','running','complete','incomplete','failed','cancelled')), started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, ended_at TIMESTAMPTZ, date_from DATE, date_to DATE, categories_json TEXT NOT NULL, pages_seen INTEGER NOT NULL DEFAULT 0, notices_seen INTEGER NOT NULL DEFAULT 0, notices_read INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0, unchanged INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0, request_count INTEGER NOT NULL DEFAULT 0, request_limit INTEGER NOT NULL DEFAULT 0, coverage_json TEXT NOT NULL DEFAULT '{}', error_code TEXT)",
        "CREATE TABLE IF NOT EXISTS p33_notices (source_key TEXT PRIMARY KEY CHECK(source_key ~ '^[a-f0-9]{32}$'), document_id INTEGER NOT NULL UNIQUE REFERENCES documents(id), normalized_url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, category TEXT NOT NULL, department TEXT, first_published_at DATE, latest_published_at DATE, list_published_at DATE, first_published_at_raw TEXT, latest_published_at_raw TEXT, first_collected_at TIMESTAMPTZ NOT NULL, last_collected_at TIMESTAMPTZ NOT NULL, content_fingerprint TEXT NOT NULL CHECK(content_fingerprint ~ '^[a-f0-9]{64}$'), revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0), last_seen_run TEXT, last_seen_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, active BOOLEAN NOT NULL DEFAULT true)",
        "CREATE TABLE IF NOT EXISTS p33_notice_versions (source_key TEXT NOT NULL REFERENCES p33_notices(source_key), revision INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, department TEXT, category TEXT NOT NULL, normalized_url TEXT NOT NULL, first_published_at DATE, latest_published_at DATE, list_published_at DATE, first_published_at_raw TEXT, latest_published_at_raw TEXT, content_fingerprint TEXT NOT NULL, captured_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(source_key, revision))",
        "CREATE TABLE IF NOT EXISTS p33_notice_attachments (source_key TEXT NOT NULL REFERENCES p33_notices(source_key), attachment_index INTEGER NOT NULL, document_id INTEGER NOT NULL UNIQUE REFERENCES documents(id), attachment_url TEXT NOT NULL, file_name TEXT NOT NULL, file_sha256 TEXT NOT NULL, page_count INTEGER NOT NULL CHECK(page_count BETWEEN 1 AND 50), last_collected_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(source_key, attachment_index), UNIQUE(source_key, attachment_url))",
        "CREATE TABLE IF NOT EXISTS p33_category_status (category TEXT PRIMARY KEY, status TEXT NOT NULL, observed_at TIMESTAMPTZ NOT NULL, page_count INTEGER NOT NULL DEFAULT 0, item_count INTEGER NOT NULL DEFAULT 0, error_code TEXT)",
        "CREATE TABLE IF NOT EXISTS p33_summary_runs (id TEXT PRIMARY KEY, sync_run_id TEXT REFERENCES p33_sync_runs(id), status TEXT NOT NULL CHECK(status IN ('complete','incomplete','failed')), date_from DATE NOT NULL, date_to DATE NOT NULL, notices_seen INTEGER NOT NULL, notices_summarized INTEGER NOT NULL, model_calls INTEGER NOT NULL, failure_count INTEGER NOT NULL, coverage_json TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS p33_summary_model_calls (id TEXT PRIMARY KEY, summary_run_id TEXT NOT NULL REFERENCES p33_summary_runs(id), batch_index INTEGER NOT NULL, model TEXT NOT NULL, digest TEXT NOT NULL, endpoint TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('started','settled','uncertain','error')), payload_sha256 TEXT NOT NULL, payload_bytes INTEGER NOT NULL, started_at DOUBLE PRECISION NOT NULL, ended_at DOUBLE PRECISION, input_tokens INTEGER, output_tokens INTEGER, elapsed_ms INTEGER, error_code TEXT, UNIQUE(summary_run_id,batch_index))",
        "CREATE INDEX IF NOT EXISTS p33_runs_started ON p33_sync_runs(started_at DESC)",
        "CREATE INDEX IF NOT EXISTS p33_notices_published ON p33_notices(latest_published_at DESC) WHERE active=true",
    ]
    with engine_for(str(db_path)).begin() as c:
        for statement in statements:
            c.exec_driver_sql(statement)
        for table in ('p33_notices', 'p33_notice_versions'):
            c.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS list_published_at DATE')
            c.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS first_published_at_raw TEXT')
            c.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS latest_published_at_raw TEXT')
        c.exec_driver_sql('''INSERT INTO p33_schema(singleton,version) VALUES(1,%s)
            ON CONFLICT(singleton) DO UPDATE SET version=EXCLUDED.version''', (PERSONAL_SCHEMA_VERSION,))
        c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS p33_sync_campaign (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), initial_sync_from DATE,
            initial_sync_to DATE, initial_sync_complete BOOLEAN NOT NULL DEFAULT false,
            last_incremental_on DATE, updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        c.exec_driver_sql('''INSERT INTO p33_sync_campaign(singleton) VALUES(1)
            ON CONFLICT(singleton) DO NOTHING''')
        c.exec_driver_sql('''INSERT INTO p33_sync_settings(singleton,categories_json) VALUES(1,%s)
            ON CONFLICT(singleton) DO NOTHING''', (json.dumps(list(PORTAL_CATEGORIES), ensure_ascii=False),))


def get_settings(db_path) -> dict:
    from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category
    with closing(connect(db_path)) as c:
        row = c.execute('SELECT * FROM p33_sync_settings WHERE singleton=1').fetchone()
    value = dict(row)
    raw_categories = json.loads(value.pop('categories_json'))
    normalized = list(dict.fromkeys(canonical_portal_category(item) for item in raw_categories))
    normalized = [item for item in normalized if item]
    if set(normalized) == {'校发通知', '会议通知', '院部处通知', '教学通告', '公示公告'}:
        normalized = list(PORTAL_CATEGORIES)
    value['categories'] = normalized or list(PORTAL_CATEGORIES)
    if value['categories'] != raw_categories:
        with closing(connect(db_path)) as c, c:
            c.execute('UPDATE p33_sync_settings SET categories_json=?,updated_at=? WHERE singleton=1',
                      (json.dumps(value['categories'], ensure_ascii=False), now_utc()))
    return value


def save_settings(db_path, values: dict) -> dict:
    from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category
    categories = list(dict.fromkeys(canonical_portal_category(item) for item in values['categories']))
    if not categories or any(item not in PORTAL_CATEGORIES for item in categories):
        raise ValueError('sync_categories_invalid')
    now = now_utc()
    with closing(connect(db_path)) as c, c:
        c.execute('''UPDATE p33_sync_settings SET enabled=?, interval_minutes=?, categories_json=?, page_limit=?,
            item_limit=?, request_limit=?, delay_ms=?, updated_at=? WHERE singleton=1''',
            (values['enabled'], values['interval_minutes'], json.dumps(categories, ensure_ascii=False),
             values['page_limit'], values['item_limit'], values['request_limit'], values['delay_ms'], now))
    return get_settings(db_path)


def start_run(db_path, run_id: str, mode: str, categories: list[str], date_from=None, date_to=None) -> None:
    with closing(connect(db_path)) as c, c:
        c.execute('''INSERT INTO p33_sync_runs(id,mode,status,date_from,date_to,categories_json)
            VALUES(?,?,'running',?,?,?)''', (run_id, mode, date_from, date_to, json.dumps(categories, ensure_ascii=False)))


def finish_run(db_path, run_id: str, status: str, summary: dict) -> None:
    allowed = {'complete','incomplete','failed','cancelled'}
    if status not in allowed:
        raise ValueError('invalid_run_status')
    allowed = {'date_field','date_from','date_to','complete','categories','listed_count','notices_read',
               'read_failures','attachment_failures','attachments_not_read','pages_seen','added','updated','unchanged',
               'request_count','request_limit','item_limit','page_limit','error_code','model_calls',
               'matched_count','portal_sync_trigger','native_model_tool_call_count','policy_forced_call_count',
               'campaign_kind','resumable','active_category','last_checkpoint_at',
               'verification_date_from','sweep_complete','baseline','range_enumerated','incremental_ready',
               'body_coverage_complete','successful_watermark','gap_count','gaps',
               'sweep_id','run_chain','sweep_totals'}
    coverage = {k: v for k, v in summary.items() if k in allowed}
    with closing(connect(db_path)) as c, c:
        old = c.execute('SELECT pages_seen,notices_seen,notices_read,added,updated,unchanged,failures,request_count,request_limit,coverage_json FROM p33_sync_runs WHERE id=?', (run_id,)).fetchone()
        previous = dict(old) if old else {}
        previous_coverage = json.loads(previous.get('coverage_json') or '{}')
        coverage = {**previous_coverage, **coverage}
        c.execute('''UPDATE p33_sync_runs SET status=?,ended_at=?,pages_seen=?,notices_seen=?,notices_read=?,added=?,updated=?,
            unchanged=?,failures=?,request_count=?,request_limit=?,coverage_json=?,error_code=? WHERE id=?''',
            (status, now_utc(), int(summary.get('pages_seen', previous.get('pages_seen', 0))), int(summary.get('notices_seen', previous.get('notices_seen', 0))),
             int(summary.get('notices_read', previous.get('notices_read', 0))), int(summary.get('added', previous.get('added', 0))), int(summary.get('updated', previous.get('updated', 0))),
             int(summary.get('unchanged', previous.get('unchanged', 0))), int(summary.get('failures', previous.get('failures', 0))), int(summary.get('request_count', previous.get('request_count', 0))),
             int(summary.get('request_limit', previous.get('request_limit', 0))), json.dumps(coverage, ensure_ascii=False, sort_keys=True),
             summary.get('error_code'), run_id))


def update_run_progress(db_path, run_id: str, summary: dict) -> None:
    allowed = {'date_field','date_from','date_to','complete','categories','listed_count','notices_read',
               'read_failures','attachment_failures','attachments_not_read','pages_seen','added','updated','unchanged',
               'request_count','request_limit','item_limit','page_limit','error_code','campaign_kind',
               'resumable','active_category','last_checkpoint_at',
               'verification_date_from','sweep_complete','baseline','range_enumerated','incremental_ready',
               'body_coverage_complete','successful_watermark','gap_count','gaps',
               'sweep_id','run_chain','sweep_totals'}
    coverage = {key: value for key, value in summary.items() if key in allowed}
    with closing(connect(db_path)) as c, c:
        row = c.execute('SELECT coverage_json FROM p33_sync_runs WHERE id=?', (run_id,)).fetchone()
        previous = json.loads(row['coverage_json']) if row else {}
        merged = {**previous, **coverage}
        c.execute('''UPDATE p33_sync_runs SET pages_seen=?,notices_seen=?,notices_read=?,added=?,updated=?,unchanged=?,
            failures=?,request_count=?,request_limit=?,coverage_json=?,error_code=? WHERE id=? AND status='running' ''',
            (int(summary.get('pages_seen', 0)), int(summary.get('listed_count', 0)),
             int(summary.get('notices_read', 0)), int(summary.get('added', 0)), int(summary.get('updated', 0)),
             int(summary.get('unchanged', 0)), int(summary.get('failures', 0)), int(summary.get('request_count', 0)),
             int(summary.get('request_limit', 0)), json.dumps(merged, ensure_ascii=False, sort_keys=True),
             summary.get('error_code'), run_id))


def sync_campaign(db_path) -> dict:
    with closing(connect(db_path)) as c:
        row = c.execute('SELECT initial_sync_from,initial_sync_to,initial_sync_complete,last_incremental_on FROM p33_sync_campaign WHERE singleton=1').fetchone()
    return dict(row) if row else {'initial_sync_from': None, 'initial_sync_to': None,
                                  'initial_sync_complete': False, 'last_incremental_on': None}


def set_sync_campaign(db_path, *, initial_from=None, initial_to=None, initial_complete=None,
                      incremental_on=None) -> None:
    with closing(connect(db_path)) as c, c:
        c.execute('''UPDATE p33_sync_campaign SET
            initial_sync_from=COALESCE(?,initial_sync_from), initial_sync_to=COALESCE(?,initial_sync_to),
            initial_sync_complete=COALESCE(?,initial_sync_complete), last_incremental_on=COALESCE(?,last_incremental_on),
            updated_at=? WHERE singleton=1''', (initial_from, initial_to, initial_complete, incremental_on, now_utc()))


def run_summary(row) -> dict:
    value = dict(row)
    value['categories'] = json.loads(value.pop('categories_json'))
    value['coverage'] = json.loads(value.pop('coverage_json'))
    return value


def latest_run(db_path) -> dict | None:
    with closing(connect(db_path)) as c:
        row = c.execute('SELECT * FROM p33_sync_runs ORDER BY started_at DESC LIMIT 1').fetchone()
    return run_summary(row) if row else None


def list_runs(db_path, limit=20) -> list[dict]:
    with closing(connect(db_path)) as c:
        rows = c.execute('SELECT * FROM p33_sync_runs ORDER BY started_at DESC LIMIT ?',
                         (max(1, min(100, int(limit))),)).fetchall()
    return [run_summary(row) for row in rows]


def get_run(db_path, run_id: str) -> dict | None:
    with closing(connect(db_path)) as c:
        row = c.execute('SELECT * FROM p33_sync_runs WHERE id=?', (run_id,)).fetchone()
    return run_summary(row) if row else None


def update_category_status(db_path, rows: list[dict]) -> None:
    with closing(connect(db_path)) as c, c:
        for row in rows:
            c.execute('''INSERT INTO p33_category_status(category,status,observed_at,page_count,item_count,error_code)
                VALUES(?,?,?,?,?,?) ON CONFLICT(category) DO UPDATE SET status=EXCLUDED.status,
                observed_at=EXCLUDED.observed_at,page_count=EXCLUDED.page_count,item_count=EXCLUDED.item_count,error_code=EXCLUDED.error_code''',
                (row['name'], row['status'], now_utc(), int(row.get('page_count', 0)), int(row.get('item_count', 0)), row.get('error_code')))


def category_status(db_path) -> list[dict]:
    from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category
    with closing(connect(db_path)) as c:
        rows = c.execute('SELECT category,status,observed_at,page_count,item_count,error_code FROM p33_category_status ORDER BY category').fetchall()
    result = {category: {'category': category, 'status': 'not_started', 'observed_at': None,
                         'page_count': 0, 'item_count': 0, 'error_code': None} for category in PORTAL_CATEGORIES}
    for raw in rows:
        row = dict(raw)
        category = canonical_portal_category(row['category'])
        if category:
            result[category] = {**row, 'category': category}
    return [result[category] for category in PORTAL_CATEGORIES]


def notice_rows(db_path, *, date_from=None, date_to=None, category=None, limit=100) -> list[dict]:
    from ingestion.portal_categories import canonical_portal_category, PORTAL_CATEGORY_ALIASES
    where = ['n.active=true']
    params = []
    if date_from:
        where.append('COALESCE(n.latest_published_at,n.first_published_at,n.list_published_at) >= ?'); params.append(date_from)
    if date_to:
        where.append('COALESCE(n.latest_published_at,n.first_published_at,n.list_published_at) <= ?'); params.append(date_to)
    if category:
        category = canonical_portal_category(category) or category
        labels = list(PORTAL_CATEGORY_ALIASES.get(category, (category,)))
        where.append('n.category IN (' + ','.join('?' for _ in labels) + ')'); params.extend(labels)
    params.append(max(1, min(1000, int(limit))))
    with closing(connect(db_path)) as c:
        rows = c.execute('''SELECT n.source_key,n.document_id,n.normalized_url,n.title,n.category,n.department,
            n.first_published_at,n.latest_published_at,n.list_published_at,n.first_published_at_raw,
            n.latest_published_at_raw,n.first_collected_at,n.last_collected_at,
            n.content_fingerprint,n.revision FROM p33_notices n WHERE ''' + ' AND '.join(where) +
            ' ORDER BY COALESCE(n.latest_published_at,n.first_published_at,n.list_published_at) DESC NULLS LAST,n.title,n.source_key LIMIT ?', params).fetchall()
    return [dict(row) for row in rows]


def get_notice(db_path, document_id: int) -> dict | None:
    with closing(connect(db_path)) as c:
        row = c.execute('''SELECT n.*,d.body FROM p33_notices n JOIN documents d ON d.id=n.document_id
            WHERE n.document_id=?''', (document_id,)).fetchone()
    return dict(row) if row else None


def upsert_notice(db_path, notice: dict, run_id: str, *, expected_fingerprint=None, expected_absent=False) -> str:
    """Save one fully-read page atomically; failed reads never call this function."""
    url = normalized_url(notice['url'])
    title = ' '.join(str(notice.get('title') or '').split())[:300]
    body = str(notice.get('body') or '').strip()
    from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category
    category = canonical_portal_category(notice.get('category')) or ''
    department = ' '.join(str(notice.get('department') or '').split())[:180] or None
    has_assets=any(isinstance(item,dict) and (item.get('url') or item.get('html') or item.get('bytes'))
                   for item in (notice.get('content_assets') or [])[:100])
    if not title or not body or (len(body) < 80 and not has_assets) or category not in PORTAL_CATEGORIES:
        raise ValueError('notice_structure_unrecognized')
    first = notice.get('first_published_at')
    latest = notice.get('latest_published_at')
    list_published = notice.get('list_published_at')
    first_raw = notice.get('first_published_at_raw')
    latest_raw = notice.get('latest_published_at_raw')
    fingerprint = content_fingerprint(title, body, url, department, category, first, latest,
                                      list_published_at=list_published, first_published_at_raw=first_raw,
                                      latest_published_at_raw=latest_raw)
    from ingestion.ingestion import DocumentInput
    document_published = latest or first
    document_fingerprint = DocumentInput.model_validate({'title': title, 'body': body, 'url': url,
                                                          'published_at': document_published}).fingerprint()
    key = sha256(('my.bjut.edu.cn\n' + url).encode('utf-8')).hexdigest()[:32]
    current_time = now_utc()
    with closing(connect(db_path)) as c, c:
        old = c.execute('SELECT * FROM p33_notices WHERE source_key=? OR normalized_url=? FOR UPDATE', (key, url)).fetchone()
        if expected_absent and old:
            raise ValueError('processing_source_changed')
        if expected_fingerprint is not None and not old:
            raise ValueError('processing_source_changed')
        if old:
            old = dict(old)
            first = first or old['first_published_at']
            latest = latest or old['latest_published_at']
            list_published = list_published or old['list_published_at']
            first_raw = first_raw or old['first_published_at_raw']
            latest_raw = latest_raw or old['latest_published_at_raw']
            if old['normalized_url'] != url:
                # The list's stable identifier changed URL. Preserve document identity only when no collision exists.
                clash = c.execute("SELECT id FROM documents WHERE source_kind='web' AND url=? AND id<>?", (url, old['document_id'])).fetchone()
                if clash:
                    raise ValueError('notice_url_conflict')
            locked = c.execute('SELECT * FROM documents WHERE id=? FOR UPDATE', (old['document_id'],)).fetchone()
            doc = dict(locked) if locked else None
            if doc is None or doc.get('source_kind') != 'web':
                raise ValueError('notice_source_invalid')
            if expected_fingerprint is not None and (not doc.get('enabled') or doc['content_fingerprint'] != expected_fingerprint):
                raise ValueError('processing_source_changed')
            department = department or old['department']
            fingerprint = content_fingerprint(title, body, url, department, category, first, latest,
                                              list_published_at=list_published, first_published_at_raw=first_raw,
                                              latest_published_at_raw=latest_raw)
            current_fingerprint = content_fingerprint(
                doc['title'], doc['body'], old['normalized_url'], old['department'], old['category'],
                old['first_published_at'].isoformat() if old['first_published_at'] else None,
                old['latest_published_at'].isoformat() if old['latest_published_at'] else None,
                list_published_at=old['list_published_at'].isoformat() if old['list_published_at'] else None,
                first_published_at_raw=old['first_published_at_raw'],
                latest_published_at_raw=old['latest_published_at_raw'])
            if current_fingerprint == fingerprint:
                metadata_published = latest or first
                existing_published = doc.get('published_at')
                existing_published = (existing_published.isoformat()
                                      if hasattr(existing_published, 'isoformat') else existing_published)
                if metadata_published != existing_published:
                    from ingestion.ingestion import DocumentInput
                    metadata_doc_fingerprint = DocumentInput.model_validate({
                        'title': doc['title'], 'body': doc['body'], 'url': url,
                        'published_at': metadata_published}).fingerprint()
                    c.execute('UPDATE documents SET published_at=?,content_fingerprint=? WHERE id=?',
                              (metadata_published, metadata_doc_fingerprint, old['document_id']))
                c.execute('''UPDATE p33_notices SET last_collected_at=?,last_seen_run=?,last_seen_at=?,
                    department=COALESCE(?,department),first_published_at=?,latest_published_at=?,
                    list_published_at=?,first_published_at_raw=?,latest_published_at_raw=?,
                    category=?,content_fingerprint=? WHERE source_key=?''',
                    (current_time, run_id, current_time, department, first, latest, list_published,
                     first_raw, latest_raw, category, fingerprint, old['source_key']))
                return 'unchanged'
            c.execute('''INSERT INTO p33_notice_versions(source_key,revision,title,body,department,category,normalized_url,
                first_published_at,latest_published_at,list_published_at,first_published_at_raw,
                latest_published_at_raw,content_fingerprint,captured_at)
                SELECT n.source_key,n.revision,n.title,d.body,n.department,n.category,n.normalized_url,n.first_published_at,
                n.latest_published_at,n.list_published_at,n.first_published_at_raw,n.latest_published_at_raw,
                n.content_fingerprint,n.last_collected_at FROM p33_notices n
                JOIN documents d ON d.id=n.document_id WHERE n.source_key=?''', (old['source_key'],))
            document_published = latest or first
            document_fingerprint = DocumentInput.model_validate({'title': title, 'body': body, 'url': url,
                                                                  'published_at': document_published}).fingerprint()
            c.execute('''UPDATE documents SET title=?,body=?,url=?,published_at=?,content_fingerprint=? WHERE id=?''',
                (title, body, url, document_published, document_fingerprint, old['document_id']))
            c.execute('''UPDATE p33_notices SET normalized_url=?,title=?,category=?,department=?,
                first_published_at=?,latest_published_at=?,list_published_at=?,
                first_published_at_raw=?,latest_published_at_raw=?,
                last_collected_at=?,content_fingerprint=?,revision=revision+1,last_seen_run=?,last_seen_at=? WHERE source_key=?''',
                (url, title, category, department, first, latest, list_published, first_raw, latest_raw,
                 current_time, fingerprint, run_id, current_time, old['source_key']))
            return 'updated'
        clash = c.execute("SELECT id FROM documents WHERE source_kind='web' AND url=?", (url,)).fetchone()
        if clash:
            raise ValueError('notice_url_conflict')
        collected = current_time
        row = c.execute('''INSERT INTO documents(title,body,source_kind,url,file_path,published_at,collected_at,content_fingerprint,enabled)
            VALUES(?,?,'web',?,NULL,?,?,?,1) RETURNING id''',
            (title, body, url, document_published, collected, document_fingerprint)).fetchone()
        document_id = row['id']
        c.execute('''INSERT INTO p33_notices(source_key,document_id,normalized_url,title,category,department,
            first_published_at,latest_published_at,list_published_at,first_published_at_raw,latest_published_at_raw,
            first_collected_at,last_collected_at,content_fingerprint,revision,last_seen_run,last_seen_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)''',
            (key, document_id, url, title, category, department, first, latest, list_published, first_raw,
             latest_raw, collected, collected,
             fingerprint, run_id, collected))
        return 'added'


def add_attachment(db_path, source_key: str, attachment_index: int, document_id: int,
                   url: str, filename: str, digest: str, page_count: int) -> None:
    from security.portal_security import validate_portal_url
    validate_portal_url(url)
    with closing(connect(db_path)) as c, c:
        c.execute('''INSERT INTO p33_notice_attachments(source_key,attachment_index,document_id,attachment_url,file_name,file_sha256,page_count,last_collected_at)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source_key,attachment_index) DO UPDATE SET document_id=EXCLUDED.document_id,
            attachment_url=EXCLUDED.attachment_url,file_name=EXCLUDED.file_name,file_sha256=EXCLUDED.file_sha256,
            page_count=EXCLUDED.page_count,last_collected_at=EXCLUDED.last_collected_at''',
            (source_key, attachment_index, document_id, url, filename, digest, page_count, now_utc()))


def find_attachment(db_path, source_key: str, url: str) -> dict | None:
    safe = normalized_url(url)
    with closing(connect(db_path)) as c:
        row = c.execute('''SELECT a.*,d.file_sha256 FROM p33_notice_attachments a
            JOIN documents d ON d.id=a.document_id WHERE a.source_key=? AND a.attachment_url=?''',
            (source_key, safe)).fetchone()
    return dict(row) if row else None


def notice_for_url(db_path, url: str) -> dict | None:
    safe = normalized_url(url)
    with closing(connect(db_path)) as c:
        row = c.execute('SELECT source_key,document_id FROM p33_notices WHERE normalized_url=?', (safe,)).fetchone()
    return dict(row) if row else None


def document_open_notice_id(db_path, document_id: int) -> str | None:
    with closing(connect(db_path)) as c:
        row = c.execute('''SELECT n.source_key FROM p33_notices n WHERE n.document_id=?
            UNION SELECT a.source_key FROM p33_notice_attachments a WHERE a.document_id=? LIMIT 1''',
            (document_id, document_id)).fetchone()
    return row['source_key'] if row else None

