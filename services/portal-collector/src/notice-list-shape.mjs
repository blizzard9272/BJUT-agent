import { extractScriptNoticeEntries } from './script-notice-entry.mjs';
import { scanElementPaginationDom } from './element-pagination.mjs';

export function scanNoticeListDom(options = {}) {
  const includeRecords = options.includeRecords === true;
  const maxRecords = Number.isInteger(options.maxRecords) && options.maxRecords >= 0
    ? Math.min(options.maxRecords, 100000) : 0;
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const datePattern = /20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}/;
  const rowSelector = 'article,li,tr,[role="listitem"]';
  const roots = [document];
  const rootSet = new Set(roots);
  const elements = [];
  const elementSet = new Set();
  const maxRoots = 32;
  const maxNodes = 16000;
  let scannedNodeCount = 0;
  let scanLimited = false;

  for (let rootIndex = 0; rootIndex < roots.length; rootIndex++) {
    const root = roots[rootIndex];
    let all;
    try { all = root.querySelectorAll('*'); }
    catch { scanLimited = true; continue; }
    for (let index = 0; index < all.length; index++) {
      if (scannedNodeCount >= maxNodes) {
        scanLimited = true;
        break;
      }
      const element = all[index];
      if (!elementSet.has(element)) {
        elementSet.add(element);
        elements.push(element);
        scannedNodeCount++;
      }
      if (element.shadowRoot && !rootSet.has(element.shadowRoot)) {
        if (roots.length < maxRoots) {
          roots.push(element.shadowRoot);
          rootSet.add(element.shadowRoot);
        } else {
          scanLimited = true;
        }
      }
    }
    if (scannedNodeCount >= maxNodes) break;
  }

  const textOf = element => {
    try { return clean(element.innerText || element.textContent || ''); }
    catch { return ''; }
  };
  const visible = element => {
    try {
      if (!element.isConnected || element.hidden) return false;
      const style = getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
        && rect.width > 0 && rect.height > 0;
    } catch { return false; }
  };
  const isRow = element => {
    try { return element.nodeType === 1 && element.matches(rowSelector); }
    catch { return false; }
  };
  const parentAcrossRoots = element => {
    if (element?.parentElement) return element.parentElement;
    try { return element?.getRootNode?.().host || null; }
    catch { return null; }
  };
  const rowFor = element => {
    try {
      const closest = element.closest(rowSelector);
      if (closest) return closest;
    } catch { /* fall through to a bounded parent walk */ }
    let node = element;
    for (let depth = 0; depth < 6 && node; depth++) {
      if (node === document.body) break;
      if (isRow(node)) return node;
      const text = textOf(node).slice(0, 1200);
      const dateCount = (text.match(/20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}/g) || []).length;
      if (text.length >= 4 && text.length <= 1200 && dateCount === 1) return node;
      node = parentAcrossRoots(node);
    }
    return null;
  };
  const isWithin = (element, ancestor) => {
    for (let node = element, depth = 0; node && depth < 32; node = parentAcrossRoots(node), depth++) {
      if (node === ancestor) return true;
      if (node === document.body) break;
    }
    return false;
  };
  const isDate = element => datePattern.test(textOf(element).slice(0, 1200));

  const semanticRows = elements.filter(element => isRow(element) && visible(element)).slice(0, 4000);
  const datedSemanticRows = semanticRows.filter(isDate);
  const targetElements = elements.filter(element => visible(element) && (() => {
    try { return element.matches('a[href],[role="link"]'); }
    catch { return false; }
  })());
  const datedTargets = targetElements.filter(element => {
    const row = rowFor(element);
    return Boolean(row && isDate(row));
  });
  const anchorTargets = datedTargets.filter(element => {
    try { return element.matches('a[href]'); }
    catch { return false; }
  });
  const datedRowsWithTargets = new Set();
  for (const target of datedTargets) {
    const row = rowFor(target);
    if (row) datedRowsWithTargets.add(row);
  }
  const anchorlessDatedRows = datedSemanticRows.filter(row =>
    !anchorTargets.some(anchor => isWithin(anchor, row)));

  const dateLikeNodes = elements.filter(element => visible(element)
    && /^(?:TIME|SPAN|P|LI|TD|DIV|ARTICLE|TR)$/.test(element.tagName || '')
    && datePattern.test(textOf(element).slice(0, 300)));
  const dateLikeLeafCount = dateLikeNodes.filter(element =>
    ![...element.children].some(child => datePattern.test(textOf(child).slice(0, 300)))).length;

  const pagerControlPattern = /(?:next|prev|first|last|首页|上一页|下一页|下页|末页|尾页|›|»|‹|«)/i;
  const controls = elements.filter(element => visible(element) && (() => {
    try { return element.matches('a[href],button,[role="button"],[aria-label],[title]'); }
    catch { return false; }
  })());
  const pagerControls = controls.filter(element => {
    const text = textOf(element);
    let label = '';
    try { label = element.getAttribute('aria-label') || element.title || ''; }
    catch { /* optional label */ }
    return pagerControlPattern.test(clean(text + ' ' + label));
  });
  const pagerContainers = elements.filter(element => visible(element) && (() => {
    try {
      const cls = String(element.className || '');
      return /(?:page|pager|pagination)/i.test(cls) || element.matches('nav,[role="navigation"]');
    } catch { return false; }
  })());
  const pagerText = clean(pagerContainers.map(textOf).join(' '));
  const exactLeaf = (element, pattern) => visible(element) && pattern.test(textOf(element))
    && ![...element.children].some(child => visible(child) && textOf(child) === textOf(element));
  const pagerDom = {
    container_count: pagerContainers.length,
    exact_next_leaf_count: elements.filter(element => exactLeaf(element, /^(?:下一页|下页|next|›|»|>)$/i)).length,
    exact_more_leaf_count: elements.filter(element => exactLeaf(element, /^(?:加载更多|点击加载更多|查看更多)$/)).length,
    numeric_leaf_count: elements.filter(element => pagerContainers.some(container => container.contains(element))
      && exactLeaf(element, /^\d{1,5}$/)).length,
    current_marker_count: elements.filter(element => visible(element)
      && element.getAttribute('aria-current') === 'page').length,
    element: elements.filter(element => visible(element) && element.classList?.contains('el-pagination')).length,
    naive: elements.filter(element => visible(element) && element.classList?.contains('n-pagination')).length,
    ant: elements.filter(element => visible(element) && element.classList?.contains('ant-pagination')).length,
    layui: elements.filter(element => visible(element) && element.classList?.contains('layui-laypage')).length,
    vxe: elements.filter(element => visible(element) && element.classList?.contains('vxe-pager')).length,
    uni: elements.filter(element => visible(element) && element.classList?.contains('uni-pagination')).length,
  };
  const exactCountPattern = /^(?:共|总计)\s*(\d+)\s*条(?:记录)?$/i;
  const pagerCountMatches = [...pagerText.matchAll(/(?:共|总计)\s*(\d+)\s*条(?:记录)?/ig)]
    .map(match => Number(match[1]));
  const exactCountMatches = elements.filter(element => visible(element)
    && /^(?:SPAN|P|LI|TD|DIV|SMALL|LABEL)$/.test(element.tagName || '')
    && exactCountPattern.test(clean(textOf(element)))).map(element => Number(textOf(element).match(exactCountPattern)?.[1]));
  const countValues = [...new Set([...pagerCountMatches, ...exactCountMatches].filter(Number.isInteger))];
  const totalItemsMatch = countValues.length === 1;
  const totalItems = totalItemsMatch ? countValues[0] : null;
  const pagerPresent = /首页|上一页|下一页|下页|末页|尾页|共\s*\d+\s*(?:页|条)|第\s*\d+\s*页/.test(pagerText)
    || pagerControls.length > 0 || totalItemsMatch;
  const visibleText = clean([
    textOf(document.body),
    ...roots.slice(1).map(root => {
      try { return root.textContent || ''; }
      catch { return ''; }
    })
  ].join(' ')).slice(0, 30000);
  const totalMatch = visibleText.match(/(?:共|总计)\s*(\d+)\s*页|(?:共|总计)\s*\d+\s*条\s*\/\s*(\d+)\s*页/i);
  const currentMatch = visibleText.match(/第\s*(\d+)\s*页/i);
  const looksLogin = elements.some(element => {
    try { return element.matches('input[type="password"]') && visible(element); }
    catch { return false; }
  });

  const navNoise = /^(?:首页|上一页|下一页|尾页|末页|登录|注册|返回|关闭|更多|\d{1,4}|[<>›»‹«]+)$/;
  const rows = [];
  const seenHrefs = new Set();
  if (includeRecords && maxRecords > 0) {
    for (const anchor of anchorTargets) {
      if (rows.length >= maxRecords) break;
      let title = '';
      let href = '';
      try {
        title = textOf(anchor);
        href = String(anchor.href || '');
      } catch { continue; }
      if (title.length < 4 || title.length > 200 || navNoise.test(title) || !href || seenHrefs.has(href)) continue;
      const row = rowFor(anchor);
      const rowText = textOf(row || anchor).slice(0, 1200);
      if (!datePattern.test(rowText)) continue;
      seenHrefs.add(href);
      rows.push({ title, href, rowText });
    }
  }

  const undated = new Set();
  for (const anchor of targetElements) {
    let title = '';
    let href = '';
    try {
      title = textOf(anchor);
      href = anchor.matches('a[href]') ? String(anchor.href || '') : '';
    } catch { continue; }
    if (!href || title.length < 8 || title.length > 200 || navNoise.test(title)) continue;
    const row = rowFor(anchor);
    const text = textOf(row || anchor);
    if (text.length >= 40 && !datePattern.test(text)) undated.add(href);
  }

  const links = controls.map(element => {
    const text = textOf(element);
    let href = null;
    let rel = '';
    let cls = '';
    let disabled = false;
    try {
      href = element.matches('a[href]') ? String(element.href || '') : null;
      rel = element.rel || '';
      cls = String(element.className || '');
      disabled = Boolean(element.disabled) || element.getAttribute('aria-disabled') === 'true';
    } catch { /* retain a non-actionable structural record */ }
    return { text, href, rel, cls, disabled };
  });
  const nextControl = links.find(item => /(?:next|下一页|下页|后页|›|»)/i.test(item.text + ' ' + item.rel + ' ' + item.cls));
  const next = links.find(item => item.href && !item.disabled && !/disabled/i.test(item.cls)
    && /(?:next|下一页|下页|后页|›|»)/i.test(item.text + ' ' + item.rel + ' ' + item.cls));
  let currentFromUrl = null;
  try {
    const url = new URL(location.href);
    currentFromUrl = url.searchParams.get('page') || url.searchParams.get('pageNo') || url.searchParams.get('pageIndex');
  } catch { /* location may be unavailable in an isolated fixture */ }

  return {
    ready_state: document.readyState,
    body_present: Boolean(document.body),
    login_like: looksLogin,
    root_count: roots.length,
    open_shadow_root_count: roots.length - 1,
    scanned_node_count: scannedNodeCount,
    scan_limited: scanLimited,
    anchor_count: elements.filter(element => {
      try { return element.matches('a[href]'); }
      catch { return false; }
    }).length,
    button_count: elements.filter(element => {
      try { return element.matches('button'); }
      catch { return false; }
    }).length,
    list_row_count: datedRowsWithTargets.size,
    dated_row_count: datedRowsWithTargets.size,
    semantic_row_count: semanticRows.length,
    dated_semantic_row_count: datedSemanticRows.length,
    anchorless_dated_semantic_row_count: anchorlessDatedRows.length,
    date_like_leaf_count: dateLikeLeafCount,
    list_item_count: elements.filter(element => element.tagName === 'LI').length,
    table_row_count: elements.filter(element => element.tagName === 'TR').length,
    article_count: elements.filter(element => element.tagName === 'ARTICLE').length,
    role_listitem_count: elements.filter(element => {
      try { return element.getAttribute('role') === 'listitem'; }
      catch { return false; }
    }).length,
    entry_target_count: datedTargets.length,
    locatable_entry_count: includeRecords ? rows.length : anchorTargets.length,
    first_entry_locatable: includeRecords ? rows.length > 0 : anchorTargets.length > 0,
    pager_control_count: pagerControls.length,
    pagination_dom: pagerDom,
    pager_present: pagerPresent,
    total_item_count_present: Boolean(totalItemsMatch),
    total_item_count: totalItems,
    total_pages: totalMatch ? Number(totalMatch[1] || totalMatch[2]) : null,
    current_page: currentMatch ? Number(currentMatch[1]) : Number(currentFromUrl || 1),
    rows: includeRecords ? rows : undefined,
    undated_candidate_count: undated.size,
    next_href: next?.href || null,
    next_disabled: Boolean(nextControl && (nextControl.disabled || /disabled/i.test(nextControl.cls))),
    has_pager: pagerPresent
  };
}

async function withScriptEntries(frame, data, allowScriptEntries, maxRows = 1000) {
  if (!allowScriptEntries) return data;
  const scripts = await extractScriptNoticeEntries(frame, maxRows);
  const rows = [...(data.rows || []), ...scripts.entries].slice(0, maxRows);
  const count = Array.isArray(data.rows) ? rows.length : data.locatable_entry_count + scripts.entries.length;
  return { ...data, scan_limited: data.scan_limited || scripts.scan_limited,
    script_entry_count: scripts.entries.length, ambiguous_script_count: scripts.ambiguous_count,
    unparsed_script_count: scripts.unparsed_count, script_rows_seen: scripts.rows_seen,
    script_title_unparsed_count: scripts.title_unparsed_count,
    script_title_diagnostics: scripts.title_diagnostics,
    script_skipped: scripts.skipped,
    undated_candidate_count: (data.undated_candidate_count || 0) + scripts.unparsed_count,
    entry_target_count: data.entry_target_count + scripts.entries.length,
    locatable_entry_count: count, first_entry_locatable: count > 0, rows };
}

export async function inspectNoticeListStructure(frame, { allowScriptEntries = false } = {}) {
  const data = await withElementPagination(frame, await frame.evaluate(scanNoticeListDom, { includeRecords: false }));
  return withScriptEntries(frame, data, allowScriptEntries);
}

export async function extractNoticeListData(frame, { maxRows = 100000, allowScriptEntries = false } = {}) {
  const data = await withElementPagination(frame, await frame.evaluate(scanNoticeListDom, { includeRecords: true, maxRecords: maxRows }));
  return withScriptEntries(frame, data, allowScriptEntries, maxRows);
}

async function withElementPagination(frame, data) {
  const pager = await frame.evaluate(scanElementPaginationDom);
  if (!pager.recognized) return data;
  return { ...data, element_pager: pager, current_page: pager.current_page,
    next_dom: pager.next_dom, next_disabled: pager.next_disabled,
    pager_present: true, has_pager: true,
    total_item_count_present: Number.isInteger(pager.total_items) || data.total_item_count_present,
    total_item_count: Number.isInteger(pager.total_items) ? pager.total_items : data.total_item_count };
}

export function recognizedListShape(shape) {
  const datedRows = Math.max(shape.list_row_count || 0, shape.dated_semantic_row_count || 0);
  // A single dated card can be a home-page teaser or the first notice detail.
  // Require multiple dated rows or pagination evidence before treating it as a list.
  const explicitEmptyList = shape.total_item_count_present === true
    && shape.total_item_count === 0 && shape.pager_present === true;
  return !shape.scan_limited && (explicitEmptyList || datedRows >= 2 || (datedRows >= 1 && shape.pager_present));
}

export function readableNoticeListShape(shape) {
  // Dated portal home widgets are not an already-open, parsable notice list.
  // Only skip the demonstrated entry action when extraction has a real target.
  return recognizedListShape(shape) && shape.first_entry_locatable === true
    && Number.isInteger(shape.locatable_entry_count) && shape.locatable_entry_count > 0;
}

export function listShapeChanged(before, after, flags = {}) {
  return Boolean(flags.new_page || flags.frame_url_changed || flags.category_control_count_changed)
    || after.list_row_count > before.list_row_count
    || after.dated_row_count > before.dated_row_count
    || after.dated_semantic_row_count > before.dated_semantic_row_count
    || after.entry_target_count > before.entry_target_count
    || after.locatable_entry_count > before.locatable_entry_count
    || after.pager_control_count > before.pager_control_count
    || after.open_shadow_root_count > before.open_shadow_root_count
    || (Number.isInteger(after.total_item_count) && after.total_item_count !== before.total_item_count)
    || (!before.pager_present && after.pager_present)
    || Boolean(after.total_pages && after.total_pages !== before.total_pages);
}

export function safeListDiagnostics(shape, transition) {
  return {
    ready_state: shape.ready_state,
    login_like: Boolean(shape.login_like),
    root_count: shape.root_count,
    open_shadow_root_count: shape.open_shadow_root_count,
    scanned_node_count: shape.scanned_node_count,
    scan_limited: Boolean(shape.scan_limited),
    anchor_count: shape.anchor_count,
    button_count: shape.button_count,
    list_row_count: shape.list_row_count,
    dated_row_count: shape.dated_row_count,
    semantic_row_count: shape.semantic_row_count,
    dated_semantic_row_count: shape.dated_semantic_row_count,
    anchorless_dated_semantic_row_count: shape.anchorless_dated_semantic_row_count,
    date_like_leaf_count: shape.date_like_leaf_count,
    list_item_count: shape.list_item_count,
    table_row_count: shape.table_row_count,
    article_count: shape.article_count,
    role_listitem_count: shape.role_listitem_count,
    entry_target_count: shape.entry_target_count,
    script_entry_count: shape.script_entry_count || 0,
    ambiguous_script_count: shape.ambiguous_script_count || 0,
    unparsed_script_count: shape.unparsed_script_count || 0,
    script_rows_seen: shape.script_rows_seen || 0,
    script_title_unparsed_count: shape.script_title_unparsed_count || 0,
    script_title_diagnostics: shape.script_title_diagnostics || { rows_without_heading: 0,
      rows_without_title_candidates: 0, rows_with_multiple_headings: 0,
      rows_with_multiple_title_candidates: 0 },
    script_skipped: shape.script_skipped || { row_overlong: 0, date_count_mismatch: 0,
      date_missing: 0, date_multiple: 0, first_date_label: 0, latest_date_label: 0,
      paired_date_labels: 0, paired_dates_match: 0, linked_rows: 0, nested_dated_rows: 0 },
    locatable_entry_count: shape.locatable_entry_count,
    first_entry_locatable: Boolean(shape.first_entry_locatable),
    pager_control_count: shape.pager_control_count,
    pagination_dom: shape.pagination_dom,
    element_pager: shape.element_pager,
    pager_present: Boolean(shape.pager_present),
    total_item_count_present: Boolean(shape.total_item_count_present),
    total_item_count: Number.isInteger(shape.total_item_count) ? shape.total_item_count : null,
    total_pages: shape.total_pages,
    current_page: shape.current_page,
    transition
  };
}

export async function waitForNoticeListStructure(frame, beforeShape, {
  timeoutMs = 12000,
  intervalMs = 250,
  initialFrameUrl = null,
  isBound = () => true,
  isAllowed = async () => ({ approved: true }),
  allowScriptEntries = false,
  acceptStructure = async () => true
} = {}) {
  const deadline = Date.now() + Math.max(0, Math.min(timeoutMs, 12000));
  let lastDiagnostics = null;
  while (Date.now() <= deadline) {
    if (!isBound()) return { error: 'page_frame_binding_lost', diagnostics: lastDiagnostics };
    const allowed = await isAllowed();
    if (!allowed || typeof allowed !== 'object' || allowed.approved !== true) {
      return { error: allowed?.reason || 'destination_scope_denied', diagnostics: lastDiagnostics };
    }
    let structure;
    try { structure = await inspectNoticeListStructure(frame, { allowScriptEntries }); }
    catch { return { error: 'page_frame_binding_lost', diagnostics: lastDiagnostics }; }
    if (structure.login_like) {
      return { error: 'login_required', diagnostics: safeListDiagnostics(structure, {
        same_page_bound: true, same_frame_bound: true
      }) };
    }
    const transition = {
      new_page: false,
      frame_url_changed: typeof initialFrameUrl === 'string' && frame.url() !== initialFrameUrl,
      category_control_count_changed: false,
      semantic_list_shape_changed: listShapeChanged(beforeShape, structure, {
        frame_url_changed: typeof initialFrameUrl === 'string' && frame.url() !== initialFrameUrl
      }),
      same_page_bound: true,
      same_frame_bound: true
    };
    lastDiagnostics = safeListDiagnostics(structure, transition);
    if (structure.scan_limited) return { error: 'list_scan_limited', diagnostics: lastDiagnostics };
    const empty = structure.total_item_count_present && structure.total_item_count === 0;
    if (listShapeChanged(beforeShape, structure, transition) && recognizedListShape(structure)
        && (structure.first_entry_locatable || empty) && await acceptStructure(structure)) {
      return { structure, diagnostics: lastDiagnostics };
    }
    if (Date.now() >= deadline) break;
    await frame.page().waitForTimeout(Math.max(25, Math.min(1000, intervalMs)));
  }
  return { error: 'list_structure_unrecognized', diagnostics: lastDiagnostics };
}
