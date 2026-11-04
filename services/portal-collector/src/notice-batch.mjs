// One current list page; never infer category-wide coverage from a bounded batch.
export function locateCategoryMoreDom({ category, categories = [],
  aliasesByCategory = {}, returnTarget = false }) {
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const aliases = name => aliasesByCategory[name] || [name];
  const canonical = value => categories.find(name => aliases(name).includes(clean(value))) || null;
  const roots = [document], elements = [];
  for (let i=0;i<roots.length;i++) for (const element of roots[i].querySelectorAll('*')) {
    if (elements.length>=16000 || roots.length>32) return returnTarget ? null : false;
    elements.push(element);
    if (element.shadowRoot && !roots.includes(element.shadowRoot)) roots.push(element.shadowRoot);
  }
  const visible = element => {const box=element.getBoundingClientRect(),style=getComputedStyle(element);
    return !element.hidden && style.display!=='none' && style.visibility!=='hidden' && box.width>0 && box.height>0;};
  const text = element => clean(element.innerText || element.textContent);
  const labels = elements.filter(element=>visible(element) && canonical(text(element))===category
    && ![...element.children].some(child=>canonical(text(child))===category));
  if (labels.length!==1) return returnTarget ? null : false;
  let section=labels[0].parentElement;
  for(let depth=0;section && depth<7;depth++,section=section.parentElement || section.getRootNode()?.host) {
    const children=[...section.querySelectorAll('*')];
    if(children.length>4096) break;
    const scopedCategories=new Set(children.filter(visible).map(text).map(canonical).filter(Boolean));
    if(scopedCategories.size>1) break;
    const candidates=children.filter(element=>visible(element) && /^(?:更多|查看更多)\s*[>›»]?$/u.test(text(element))
      && ![...element.children].some(child=>text(child)===text(element)));
    if(candidates.length===1) return returnTarget ? candidates[0] : true;
    if(candidates.length>1) break;
  }
  return returnTarget ? null : false;
}

export function homogeneousCategoryList(rows, category, soleCategoryLabel = false) {
  const normalized = rows.map(row => canonicalPortalCategory(row.category_from_dom));
  return rows.length > 0 && rows.every((row, index) => normalized[index] === category
    || (soleCategoryLabel && !row.category_from_dom))
    && (soleCategoryLabel || normalized.every(value => value === category) || rows.length >= 2);
}

export function rowsMatchBoundMoreTransition(rows, category, transitionConfirmed = false) {
  return transitionConfirmed && rows.length > 0 && rows.every(row =>
    !row.category_from_dom || canonicalPortalCategory(row.category_from_dom) === category);
}

export function resumeCursorForUnreadItem(itemCursor, listCursor = null) {
  const valid = cursor => Boolean(cursor && typeof cursor.url === 'string' && cursor.url
    && Number.isInteger(cursor.offset) && cursor.offset >= 0
    && (cursor.page_number === undefined || (Number.isInteger(cursor.page_number) && cursor.page_number > 0)));
  const copy = cursor => ({ url: cursor.url, offset: cursor.offset,
    ...(typeof cursor.entry_title_sha256 === 'string' && /^[a-f0-9]{64}$/.test(cursor.entry_title_sha256)
      ? {entry_title_sha256:cursor.entry_title_sha256} : {}),
    ...(cursor.page_number ? { page_number: cursor.page_number } : {}) });
  if (valid(itemCursor)) return copy(itemCursor);
  if (valid(listCursor)) return copy(listCursor);
  return null;
}

export async function readNoticeBatch({ entries, category, limit, read, stopped = () => false }) {
  if (!Number.isInteger(limit) || limit < 2 || limit > 20 || !Array.isArray(entries) || !entries.length)
    throw Object.assign(new Error('invalid scope'), { code: 'notice_structure_unrecognized' });
  const selected = entries.slice(0, limit), notices = [], failures = [], seen = new Set();
  let attempted = 0;
  for (let index = 0; index < selected.length; index++) {
    if (stopped()) break;
    attempted++;
    try {
      const notice = await read(selected[index], index);
      if (notice.category !== category || !notice.url || !notice.body)
        throw Object.assign(new Error('invalid notice'), { code: 'notice_structure_unrecognized' });
      if (seen.has(notice.url)) throw Object.assign(new Error('duplicate'), { code: 'duplicate_notice_url' });
      seen.add(notice.url); notices.push(notice);
    } catch (error) {
      const known = ['entry_locator_stale_or_ambiguous', 'notice_detail_identity_unconfirmed',
        'notice_detail_unrecognized', 'notice_detail_ambiguous', 'unverified_destination_blocked',
        'destination_scope_denied', 'destination_unverified', 'destination_dns_changed',
        'login_required', 'navigation_failed', 'notice_structure_unrecognized', 'duplicate_notice_url'];
      failures.push({ index, reason: known.includes(error.code) ? error.code : 'notice_read_failed' });
      if (['login_required', 'destination_scope_denied', 'destination_unverified',
        'destination_dns_changed'].includes(error.code)) break;
    }
  }
  return { notices, failures, listed_count: entries.length, selected_count: selected.length,
    attempted_count: attempted, unattempted_count: selected.length - attempted,
    complete: !stopped() && notices.length === selected.length && failures.length === 0,
    category, scope: 'current_list_page', category_coverage_complete: false,
    list_page_coverage_complete: notices.length === entries.length && failures.length === 0 };
}
import { canonicalPortalCategory } from './portal-categories.mjs';

