import { portalCategoryAliasMap } from './portal-categories.mjs';

// This function is serialized by Playwright into an already approved frame.
// It reads only the configured category labels and returns structural metadata.
export function scanCategoryDom({ names, hosts, moreNames = [], aliasesByCategory = {},
  mode = 'summary', targetName = '', targetIndex = 0 }) {
  const aliases = name => aliasesByCategory[name] || [name];
  const canonicalLabel = value => {
    const normalized = clean(value);
    return names.find(name => aliases(name).includes(normalized)) || normalized;
  };
  const displayTags = new Set(['a', 'button', 'div', 'span', 'li', 'nav', 'header', 'aside', 'main', 'section', 'article', 'h1', 'h2', 'h3', 'h4', 'p']);
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const roots = [document];
  const elements = [];
  const candidateSelector = 'a,button,[role],[tabindex],div,span,li,p,nav,header,aside,main,section,article,h1,h2,h3,h4';
  let openShadowRootCount = 0;
  let scanLimited = false;
  for (let rootIndex = 0; rootIndex < roots.length; rootIndex++) {
    const root = roots[rootIndex];
    const all = root.querySelectorAll('*');
    if (all.length > 12000 || elements.length > 12000) scanLimited = true;
    for (let index = 0; index < Math.min(all.length, 12000); index++) {
      const element = all[index];
      if (element.shadowRoot && roots.length < 32) { roots.push(element.shadowRoot); openShadowRootCount++; }
      else if (element.shadowRoot) scanLimited = true;
    }
    for (const element of root.querySelectorAll(candidateSelector)) {
      elements.push(element);
      if (elements.length >= 12000) { scanLimited = true; break; }
    }
    if (elements.length >= 12000) break;
  }

  const parentOf = element => element.parentElement || element.getRootNode?.().host || null;
  const visible = element => {
    if (!element.isConnected || element.closest('body')?.hidden) return false;
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
      && rect.width > 0 && rect.height > 0;
  };
  const textOf = element => clean(element.innerText || element.textContent);
  const destination = raw => {
    if (!raw) return { present: false, approved: false };
    try {
      const url = new URL(raw, location.href);
      return { present: true, approved: url.protocol === 'https:'
        && Number(url.port || 443) === 443
        && hosts.includes(url.hostname.toLowerCase().replace(/\.$/, '')) };
    } catch { return { present: true, approved: false }; }
  };
  const interaction = element => {
    const tag = element.tagName.toLowerCase();
    const role = (element.getAttribute('role') || '').toLowerCase();
    if (tag === 'a' && element.hasAttribute('href')) return 'href';
    if (tag === 'button' || ['link', 'button', 'menuitem', 'tab', 'treeitem'].includes(role)) return 'control';
    const tabIndex = element.getAttribute('tabindex');
    if (tabIndex !== null && Number(tabIndex) >= 0) return 'control';
    if (typeof element.onclick === 'function' || element.hasAttribute('aria-controls')) return 'control';
    if (['data-href', 'data-url', 'formaction'].some(attribute => element.hasAttribute(attribute))) return 'control';
    return 'text';
  };
  const hintFor = element => {
    const raw = element.getAttribute('href') || element.getAttribute('formaction')
      || element.getAttribute('data-href') || element.getAttribute('data-url');
    return destination(raw);
  };
  const regionFor = element => {
    for (let node = element, depth = 0; node && depth <= 6; node = parentOf(node), depth++) {
      const tag = node.tagName?.toLowerCase();
      const role = (node.getAttribute?.('role') || '').toLowerCase();
      if (tag === 'nav' || role === 'navigation') return 'nav';
      if (tag === 'header') return 'header';
      if (tag === 'aside') return 'aside';
      if (tag === 'main' || role === 'main') return 'main';
      if (tag === 'section') return 'section';
      if (tag === 'article') return 'article';
    }
    return 'body';
  };
  const chainFor = element => {
    const chain = [];
    for (let node = element, depth = 0; node && depth < 4; node = parentOf(node), depth++) {
      chain.push(displayTags.has(node.tagName?.toLowerCase()) ? node.tagName.toLowerCase() : 'other');
    }
    return chain;
  };
  const candidateFor = (source, name, exact, sourceKind = 'category_label') => {
    let target = source;
    let targetKind = interaction(target);
    for (let node = source, depth = 0; node && depth <= 5; node = parentOf(node), depth++) {
      const kind = interaction(node);
      if (kind !== 'text') { target = node; targetKind = kind; break; }
    }
    if (targetKind === 'text') {
      let pointer = null;
      for (let node = source, depth = 0; node && depth <= 5; node = parentOf(node), depth++) {
        try {
          if (getComputedStyle(node).cursor === 'pointer') pointer = node;
          else if (pointer) break;
        } catch { /* detached style is unavailable */ }
      }
      if (pointer) { target = pointer; targetKind = 'control'; }
    }
    const href = target.getAttribute('href');
    const hrefCheck = href === null ? { present: false, approved: false } : destination(href);
    const hint = hintFor(target);
    const actionable = targetKind === 'href' ? hrefCheck.approved
      : targetKind === 'control' && (!hint.present || hint.approved);
    return {
      target, exact, textLength: textOf(source).length,
      info: {
        element: displayTags.has(target.tagName.toLowerCase()) ? target.tagName.toLowerCase() : 'other',
        region: regionFor(target), parent_chain: chainFor(target),
        source_kind: sourceKind,
        action_kind: targetKind, actionable,
        role_present: Boolean(target.getAttribute('role')),
        tabindex_present: target.hasAttribute('tabindex'),
        onclick_present: typeof target.onclick === 'function',
        pointer_cursor: (() => { try { return getComputedStyle(target).cursor === 'pointer'; } catch { return false; } })(),
        href_present: hrefCheck.present, href_approved: hrefCheck.approved,
        target_hint_present: hint.present, target_hint_approved: hint.approved
      }
    };
  };

  const records = names.map(name => {
    const labelNames = aliases(name);
    const matching = elements.filter(element => {
      const tag = element.tagName.toLowerCase();
      if (tag === 'html' || tag === 'body' || !visible(element)) return false;
      const text = textOf(element);
      return text.length > 0 && text.length <= 160 && labelNames.some(label => text.includes(label));
    });
    const exact = matching.filter(element => labelNames.includes(textOf(element)));
    const chosen = exact.length ? exact : matching;
    const minimal = chosen.filter(element => ![...element.querySelectorAll('*')].some(child =>
      chosen.includes(child) && textOf(child) === textOf(element)));
    const unique = new Map();
    let pairedMoreSeen = false;
    for (const source of (minimal.length ? minimal : chosen)) {
      const row = candidateFor(source, name, exact.length > 0);
      const existing = unique.get(row.target);
      if (!existing || (row.exact && !existing.exact) || row.textLength < existing.textLength) unique.set(row.target, row);
    }
    if (moreNames.includes(name) && exact.length > 0) {
      const categorySources = minimal.length ? minimal : chosen;
      const exactCategorySources = categorySources.filter(element => labelNames.includes(textOf(element)));
      const exactMoreSources = elements.filter(element => visible(element) && textOf(element) === '更多')
        .filter(element => ![...element.querySelectorAll('*')].some(child => textOf(child) === '更多'));
      for (const categorySource of exactCategorySources) {
        for (let container = parentOf(categorySource), depth = 0; container && depth < 6; container = parentOf(container), depth++) {
          const tag = container.tagName?.toLowerCase();
          if (!['li', 'section', 'article', 'div', 'header', 'nav', 'main'].includes(tag)) continue;
          const categoriesInContainer = new Set(elements.filter(element => visible(element)
            && (element === container || container.contains(element)))
            .map(element => canonicalLabel(textOf(element)))
            .filter(value => names.includes(value)));
          if (categoriesInContainer.size !== 1 || !categoriesInContainer.has(name)) continue;
          const moreInContainer = exactMoreSources.filter(element => element === container || container.contains(element));
          if (moreInContainer.length !== 1) continue;
          pairedMoreSeen = true;
          const row = candidateFor(moreInContainer[0], name, true, 'more_control');
          // A unique paired “更多” control is actionable even when the portal
          // delegates the click, provided it has no unvalidated destination.
          const demonstratedControl = !row.info.href_present && !row.info.target_hint_present;
          if (demonstratedControl && !row.info.actionable) {
            row.info.action_kind = 'control';
            row.info.actionable = true;
          }
          unique.set(row.target, row);
          break;
        }
      }
    }
    const values = [...unique.values()].filter(item => !(moreNames.includes(name) && pairedMoreSeen)
      || item.info.source_kind === 'more_control' || item.info.action_kind === 'href');
    const candidates = values.sort((a, b) => {
      const score = item => item.info.actionable ? (item.info.action_kind === 'href' ? 0 : item.info.source_kind === 'more_control' ? 1 : 2)
        : item.info.action_kind === 'href' ? 2 : item.info.action_kind === 'control' ? 3 : 4;
      return score(a) - score(b) || Number(b.exact) - Number(a.exact) || a.textLength - b.textLength;
    });
    return { name, candidates, visibleMatchCount: (minimal.length ? minimal : chosen).length };
  });

  if (mode === 'target') {
    const record = records.find(item => item.name === targetName);
    const candidate = record?.candidates[targetIndex];
    return candidate?.info.actionable ? candidate.target : null;
  }
  const summary = { ready_state: document.readyState, body_present: Boolean(document.body),
    open_shadow_root_count: openShadowRootCount, scan_limited: scanLimited,
    frame_elements: document.querySelectorAll('iframe,frame').length,
    nav_elements: document.querySelectorAll('nav,[role="navigation"]').length,
    main_elements: document.querySelectorAll('main,[role="main"]').length,
    aside_elements: document.querySelectorAll('aside').length, header_elements: document.querySelectorAll('header').length,
    anchor_count: document.querySelectorAll('a[href]').length, button_count: document.querySelectorAll('button').length,
    form_count: document.querySelectorAll('form').length,
    category_labels: records.map(record => ({ name: record.name,
      visible_match_count: record.visibleMatchCount,
      actionable_count: record.candidates.filter(item => item.info.actionable).length,
      locations: record.candidates.slice(0, 6).map((item, index) => ({ candidate_index: index, ...item.info })) })) };
  if (mode === 'bundle') return { summary, targets: records.map(record =>
    record.candidates.map(item => item.target)) };
  return summary;
}

export async function inspectCategoryFrame(frame, names, hosts, { moreNames = [], aliasesByCategory = portalCategoryAliasMap() } = {}) {
  return frame.evaluate(scanCategoryDom, { names, hosts, moreNames, aliasesByCategory, mode: 'summary' });
}

export async function locateCategoryElement(frame, name, hosts, candidateIndex = 0,
  { names = [name], moreNames = [], aliasesByCategory = portalCategoryAliasMap() } = {}) {
  const handle = await frame.evaluateHandle(scanCategoryDom, {
    names, hosts, moreNames, aliasesByCategory,
    mode: 'target', targetName: name, targetIndex: candidateIndex
  });
  const element = handle.asElement();
  if (!element) await handle.dispose();
  return element;
}
