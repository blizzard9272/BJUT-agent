"""Fail-closed URL, date and query minimization for the campus portal."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from zoneinfo import ZoneInfo
import ipaddress
import json
import re
from ingestion.portal_categories import PORTAL_CATEGORIES
from core.paths import runtime_root

PORTAL_HOST = 'my.bjut.edu.cn'
TZ = ZoneInfo('Asia/Shanghai')


def allowed_hosts(private_dir: Path) -> set[str]:
    hosts: set[str] = set()
    try:
        value = json.loads((Path(private_dir) / 'approved-origins.json').read_text('utf-8'))
        if value.get('version') == 2:
            for destination in value.get('destinations', []):
                host = destination.get('host') if isinstance(destination, dict) else None
                if (isinstance(host, str) and host == host.lower() and host.endswith('.bjut.edu.cn')
                        and destination.get('protocol') == 'https' and destination.get('port') == 443
                        and isinstance(destination.get('addresses'), list) and destination.get('destination_id')):
                    hosts.add(host)
    except (OSError, ValueError, TypeError):
        pass
    return hosts


def validate_portal_url(value: str, private_dir: Path | None = None) -> str:
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
        raise ValueError('portal_url_invalid')
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower().rstrip('.')
        if (parsed.scheme.lower() != 'https' or parsed.username or parsed.password
                or parsed.port not in (None, 443) or not host or parsed.fragment
                or '%' in host or '\\' in value):
            raise ValueError('portal_url_invalid')
        try:
            ipaddress.ip_address(host)
            raise ValueError('portal_url_invalid')
        except ValueError as error:
            if str(error) == 'portal_url_invalid':
                raise
        hosts = allowed_hosts(private_dir or runtime_root() / 'private')
        if not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+bjut\.edu\.cn', host):
            raise ValueError('portal_url_invalid')
        if host not in hosts:
            raise ValueError('portal_url_unverified_host')
        if parsed.port not in (None, 443):
            raise ValueError('portal_url_invalid')
        return urlunsplit(('https', host, parsed.path or '/', urlencode([
            (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not k.lower().startswith('utm_') and k.lower() not in {'from', 'share', 'source'}
        ], doseq=True), ''))
    except ValueError as error:
        if str(error) in {'portal_url_invalid', 'portal_url_unverified_host'}:
            raise
        raise ValueError('portal_url_invalid') from None
    except TypeError:
        raise ValueError('portal_url_invalid') from None


def query_scope(query: str, *, today: date | None = None) -> dict:
    """Extract local query scope; only dates and limits are sent to the collector."""
    text = query[:1000]
    today = today or datetime.now(TZ).date()
    dates = re.findall(r'(20\d{2})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})\s*日?', text)
    parsed: list[date] = []
    for year, month, day in dates[:2]:
        try:
            parsed.append(date(int(year), int(month), int(day)))
        except ValueError:
            continue
    if len(parsed) >= 2:
        date_from, date_to = min(parsed), max(parsed)
    elif parsed:
        date_from = date_to = parsed[0]
    else:
        date_from, date_to = today - timedelta(days=1), today
    colleges = list(dict.fromkeys(re.findall(r'(?:材料科学与工程学院|材料学院|计算机学院|信息学部|软件学院|建筑学院|土木工程学院|环境学院|经济与管理学院|文法学部|理学部)', text)))
    return {
        'date_from': date_from.isoformat(), 'date_to': date_to.isoformat(),
        'date_field': 'portal_publication_date',
        'keyword': ' '.join(dict.fromkeys(colleges))[:80],
        'keywords': colleges,
        'categories': list(PORTAL_CATEGORIES),
    }


def needs_portal(query: str) -> bool:
    if local_sources_only(query):
        return False
    return bool(re.search(r'通知|通告|公告|公示|会议|学院|资讯|门户|校内|校园|最新|当前|最近|今天|昨日|昨天|本周|两天|招聘|讲座|停课', query, re.I))


def local_sources_only(query: str) -> bool:
    # Explicit user scope, rather than a blanket ban on negative words.
    return bool(re.search(
        r'(?<!不要)(?<!不是)(?<!并非)(?<!不想)(?<!别)'
        r'(?:只根据|仅根据|只依据|仅依据|只使用|仅使用|只用|仅用)'
        r'(?:本地|已)?(?:入库|收录|保存)?资料', query))


def explicit_portal_freshness(query: str) -> bool:
    """True only when the user explicitly asks for current or latest portal information."""
    return bool(re.search(r'最新|最新发布|当前|目前|现在|今天|今日|昨天|昨日|近两天|最近两天|过去两天|本周|最新通知|近期通知|截至现在', query, re.I))


def matches_local_scope(notice: dict, keywords: list[str]) -> bool:
    """Apply department matching after the full notice body has been read locally."""
    if not keywords:
        return True
    aliases = {
        '材料学院': ('材料学院', '材料科学与工程学院'),
        '材料科学与工程学院': ('材料学院', '材料科学与工程学院'),
    }
    candidates = []
    for keyword in keywords:
        candidates.extend(aliases.get(keyword, (keyword,)))
    text = ' '.join(str(notice.get(field) or '') for field in ('title', 'department', 'body'))
    compact_text = re.sub(r'\s+', '', text).casefold()
    return any(re.sub(r'\s+', '', item).casefold() in compact_text for item in candidates if item)
