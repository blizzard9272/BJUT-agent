"""Canonical P3.3 portal column labels for metadata and material filtering."""

PORTAL_CATEGORIES = (
    '校发通知',
    '会议通知',
    '院部处通知',
    '教学通告',
    '公示公告',
    '学术海报',
    '学校工作信息',
    '院部处工作信息',
)

PORTAL_CATEGORY_ALIASES = {
    '院部处通知': (
        '院部处通知', '院部处通告', '院部处通知通告',
        '院部处通知/通告', '院部处通知／通告',
    ),
}

_LEGACY_ALIASES = {alias: category for category, aliases in PORTAL_CATEGORY_ALIASES.items()
                   for alias in aliases if alias != category}


def canonical_portal_category(value: object) -> str | None:
    """Return the display category without changing a stored legacy label."""
    if not isinstance(value, str):
        return None
    compact = ''.join(value.split())
    if compact in _LEGACY_ALIASES:
        return _LEGACY_ALIASES[compact]
    return compact if compact in PORTAL_CATEGORIES else None
