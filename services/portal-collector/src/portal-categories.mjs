export const PORTAL_CATEGORIES = Object.freeze([
  '校发通知', '会议通知', '院部处通知', '教学通告',
  '公示公告', '学术海报', '学校工作信息', '院部处工作信息'
]);

export const PORTAL_CATEGORY_ALIASES = Object.freeze({
  '院部处通知': Object.freeze([
    '院部处通知', '院部处通告', '院部处通知通告', '院部处通知/通告', '院部处通知／通告'
  ])
});

export function canonicalPortalCategory(value) {
  const label = String(value || '').replace(/\s+/g, ' ').trim();
  for (const name of PORTAL_CATEGORIES) {
    if ((PORTAL_CATEGORY_ALIASES[name] || [name]).includes(label)) return name;
  }
  return null;
}

export function portalCategoryAliasMap() {
  return Object.fromEntries(PORTAL_CATEGORIES.map(name => [name, [...(PORTAL_CATEGORY_ALIASES[name] || [name])]]));
}
