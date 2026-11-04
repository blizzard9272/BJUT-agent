import { PORTAL_CATEGORIES, portalCategoryAliasMap } from './portal-categories.mjs';
import { classifyNavigationFailure } from './failure-policy.mjs';
import crypto from 'node:crypto';

// Real notice data and locators stay inside the local collector process.
export function scanScriptNoticeDom({ mode = 'records', descriptor = null, limit = 1000,
  categories = PORTAL_CATEGORIES, aliasesByCategory = portalCategoryAliasMap() } = {}) {
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const date = /20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}\s*日?/g;
  const roots = [document], elements = [], seenRoots = new Set(roots);
  let limited = false;
  for (let index = 0; index < roots.length; index++) {
    for (const element of roots[index].querySelectorAll('*')) {
      if (elements.length >= 16000) { limited = true; break; }
      elements.push(element);
      if (element.shadowRoot && !seenRoots.has(element.shadowRoot)) {
        if (roots.length >= 32) limited = true;
        else { seenRoots.add(element.shadowRoot); roots.push(element.shadowRoot); }
      }
    }
    if (limited) break;
  }
  const visible = element => {
    const style = getComputedStyle(element), box = element.getBoundingClientRect();
    return element.isConnected && !element.hidden && style.display !== 'none'
      && style.visibility !== 'hidden' && style.opacity !== '0' && box.width > 0 && box.height > 0;
  };
  const text = element => clean(element.innerText || element.textContent);
  const rows = elements.filter(element => element.matches('li,tr,article,[role="listitem"]') && visible(element));
  const categoryNames = new Set(categories.flatMap(category => aliasesByCategory[category] || [category]));
  const canonicalCategory = value => categories.find(category =>
    (aliasesByCategory[category] || [category]).includes(value)) || null;
  const categoryForRow = row => {
    let section = row.parentElement || row.getRootNode()?.host;
    for (let depth = 0; section && depth < 10; depth++) {
      const descendants = section.querySelectorAll('*');
      if (descendants.length > 4096) return null;
      const labels = [...descendants].filter(visible).map(text).filter(value => categoryNames.has(value))
        .map(canonicalCategory).filter(Boolean);
      const distinct = [...new Set(labels)];
      if (distinct.length === 1) return distinct[0];
      if (distinct.length > 1) return null;
      section = section.parentElement || section.getRootNode()?.host || null;
    }
    return null;
  };
  const records = [];
  let unparsed = 0;
  const titleDiagnostics = { rows_without_heading: 0, rows_without_title_candidates: 0,
    rows_with_multiple_headings: 0, rows_with_multiple_title_candidates: 0 };
  const skipped = { row_overlong: 0, date_count_mismatch: 0, date_missing: 0,
    date_multiple: 0, first_date_label: 0, latest_date_label: 0,
    paired_date_labels: 0, paired_dates_match: 0, linked_rows: 0, nested_dated_rows: 0 };
  for (const row of rows) {
    const rowText = text(row);
    const dates = rowText.match(date) || [];
    // The demonstrated portal list renders its publication field as one
    // date-only s-text-desc span. Dates in a title/excerpt are not metadata.
    const publicationFields = [...row.querySelectorAll('span.s-text-desc')].filter(element =>
      visible(element) && /^20\d{2}[-/.年]\s*\d{1,2}[-/.月]\s*\d{1,2}(?:日)?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$/.test(text(element)));
    const listPublicationRaw = publicationFields.length === 1 ? text(publicationFields[0]) : null;
    if (rowText.length > 1200) { skipped.row_overlong++; continue; }
    const firstLabel = rowText.match(/(?<!最新)(?<!最近)(?<!最后)(?<!更新)(?:首次(?:发布时间|发布)|最初发布时间|发布时间|发布日期)\s*[：:]?\s*(20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}\s*日?)/i)?.[1]?.trim() || null;
    const latestLabel = rowText.match(/(?:最新(?:更新时间|修改时间|发布时间)|最近更新时间|最后(?:更新时间|修改时间)|更新时间|修改时间)\s*[：:]?\s*(20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}\s*日?)/i)?.[1]?.trim() || null;
    const normalizeDate = value => clean(value).replace(/\s+/g, '');
    if (firstLabel) skipped.first_date_label++;
    if (latestLabel) skipped.latest_date_label++;
    const dateTokenSet = new Set(dates.map(normalizeDate));
    const pairedLabels = Boolean(firstLabel && latestLabel && normalizeDate(firstLabel) !== normalizeDate(latestLabel));
    if (pairedLabels) skipped.paired_date_labels++;
    if (pairedLabels && dateTokenSet.has(normalizeDate(firstLabel))
        && dateTokenSet.has(normalizeDate(latestLabel))) skipped.paired_dates_match++;
    const firstDateRaw = firstLabel || (dates.length === 1 && !latestLabel && !listPublicationRaw ? dates[0] : null);
    const latestDateRaw = latestLabel || null;
    const datePairIsExplicit = dates.length === 2 && pairedLabels
      && dateTokenSet.has(normalizeDate(firstLabel)) && dateTokenSet.has(normalizeDate(latestLabel));
    const dateHistoryIsUnlabeled = dates.length >= 2 && dates.length <= 4 && !firstLabel && !latestLabel;
    const dateShapeValid = Boolean(listPublicationRaw) || dates.length === 1 || datePairIsExplicit || dateHistoryIsUnlabeled;
    if (!dateShapeValid) {
      skipped.date_count_mismatch++;
      if (!dates.length) skipped.date_missing++; else skipped.date_multiple++;
      continue;
    }
    if (row.querySelector('a[href]')) { skipped.linked_rows++; continue; }
    if ([...row.querySelectorAll('li,tr,article,[role="listitem"]')]
      .some(child => visible(child) && (text(child).match(date) || []).length)) {
      skipped.nested_dated_rows++;
      continue;
    }
    const pseudoText = (element, pseudo) => {
      try {
        const value = getComputedStyle(element, pseudo).content || '';
        if (!value || value === 'none' || value === 'normal') return '';
        return value.replace(/^(?:"([\s\S]*)"|'([\s\S]*)')$/, (_, doubleQuoted, singleQuoted) => doubleQuoted ?? singleQuoted ?? '');
      } catch { return ''; }
    };
    const candidates = [], shortCandidates = [];
    for (const element of [row, ...row.querySelectorAll('*')].filter(visible)) {
      const directText = clean([...element.childNodes].filter(node => node.nodeType === Node.TEXT_NODE)
        .map(node => node.textContent || '').join(' '));
      let ariaLabel = '', titleAttr = '', alt = '', dataTitle = '', dataName = '', dataLabel = '';
      try {
        ariaLabel = clean(element.getAttribute('aria-label') || '');
        titleAttr = clean(element.getAttribute('title') || '');
        alt = clean(element.getAttribute('alt') || '');
        dataTitle = clean(element.getAttribute('data-title') || '');
        dataName = clean(element.getAttribute('data-name') || '');
        dataLabel = clean(element.getAttribute('data-label') || '');
      } catch { /* structural candidate remains optional */ }
      for (const [kind, value] of [['text', directText], ['aria', ariaLabel], ['title', titleAttr],
        ['data-title', dataTitle], ['data-name', dataName], ['data-label', dataLabel],
        ['alt', alt], ['before', clean(pseudoText(element, '::before'))],
        ['after', clean(pseudoText(element, '::after'))]]) {
        if (value.length < 4 || value.length > 200) continue;
        // A meeting title can itself contain a date. Exclude date-only fields,
        // while preserving the full title for detail-title validation.
        const withoutDates = clean(value.replace(date, '').replace(/[\s\d:：/().（）\-–—]/g, ''));
        if (withoutDates.length < 2) continue;
        if (/^(?:发布部门|发布时间|首次发布|最新发布|阅读人数|更多|返回|下一页|上一页)\s*[:：]?/.test(value)) continue;
        (value.length < 6 ? shortCandidates : candidates).push({ element, value, kind });
      }
    }
    if (!candidates.length) candidates.push(...shortCandidates);
    const heading = candidates.filter(item => {
      try { return item.element.matches('h1,h2,h3,h4,h5,h6,[role="link"],button,[aria-label],[title],[data-title],[data-name],[data-label]'); }
      catch { return false; }
    });
    const choices = heading.length ? heading : candidates;
    const distinct = [...new Set(choices.map(item => item.value))];
    if (!heading.length) titleDiagnostics.rows_without_heading++;
    if (!choices.length) titleDiagnostics.rows_without_title_candidates++;
    if (new Set(heading.map(item => item.value)).size > 1) titleDiagnostics.rows_with_multiple_headings++;
    if (distinct.length > 1) titleDiagnostics.rows_with_multiple_title_candidates++;
    if (distinct.length !== 1) { unparsed++; continue; }
    const matchingTargets = choices.filter(item => item.value === distinct[0]);
    if (new Set(matchingTargets.map(item => item.element)).size !== 1) { unparsed++; continue; }
    const target = matchingTargets[0].element;
    const saved = { version: 1, kind: 'script', title: distinct[0], rowText,
      dateText: latestDateRaw || listPublicationRaw || firstDateRaw || (dates.length === 1 ? dates[0] : null),
      listPublishedAtRaw: listPublicationRaw, firstPublishedAtRaw: firstDateRaw,
      latestPublishedAtRaw: latestDateRaw };
    records.push({ target, saved, category: mode === 'target' ? null : categoryForRow(row) });
  }
  if (mode === 'target') {
    if (limited || descriptor?.version !== 1 || descriptor?.kind !== 'script') return null;
    const matches = records.filter(row => row.saved.title === descriptor.title
      && row.saved.rowText === descriptor.rowText && row.saved.dateText === descriptor.dateText);
    return matches.length === 1 ? matches[0].target : null;
  }
  const counts = new Map();
  for (const row of records) counts.set(row.saved.rowText, (counts.get(row.saved.rowText) || 0) + 1);
  const unique = records.filter(row => counts.get(row.saved.rowText) === 1);
  return { scan_limited: limited, ambiguous_count: records.length - unique.length,
    unparsed_count: unparsed + records.length - unique.length, rows_seen: rows.length,
    skipped, title_unparsed_count: unparsed, title_diagnostics: titleDiagnostics,
    entries: limited ? [] : unique.slice(0, Math.max(0, Math.min(1000, limit))).map(row => ({
      title: row.saved.title, href: null, rowText: row.saved.rowText,
      entry_kind: 'script', descriptor: row.saved, category_from_dom: row.category
    })) };
}

export async function extractScriptNoticeEntries(frame, limit = 1000) {
  return frame.evaluate(scanScriptNoticeDom, { limit, categories: PORTAL_CATEGORIES,
    aliasesByCategory: portalCategoryAliasMap() });
}

export function scanNoticeDetailDom({ expectedTitle, limit = 100000 }) {
  const clean = value => String(value || '').replace(/\u00a0/g, ' ').replace(/[\t\f\v ]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
  const flat = value => clean(value).replace(/\s+/g, ' ');
  const roots = [document], elements = [];
  for (let index = 0; index < roots.length; index++) {
    for (const element of roots[index].querySelectorAll('*')) {
      if (elements.length >= 16000) return { valid: false, reason: 'detail_scan_limited' };
      elements.push(element);
      if (element.shadowRoot && !roots.includes(element.shadowRoot)) {
        if (roots.length >= 32) return { valid: false, reason: 'detail_scan_limited' };
        roots.push(element.shadowRoot);
      }
    }
  }
  const visible = element => {
    const style = getComputedStyle(element), box = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && box.width > 0 && box.height > 0;
  };
  if (elements.some(element => element.matches('input[type="password"]') && visible(element)))
    return { valid: false, reason: 'login_required' };
  const labels = elements.filter(element => visible(element) && flat(element.innerText || element.textContent) === flat(expectedTitle));
  if (!labels.length) return { valid: false, reason: 'detail_title_mismatch' };
  const candidates = [];
  let maxSubstantive = 0, maxImages = 0, maxPdfLinks = 0;
  const substantiveCharacters = node => [node,...node.querySelectorAll('*')].filter(visible)
    .filter(element=>!element.closest('header,footer,nav,button,[role="button"]'))
    .map(element => clean([...element.childNodes].filter(child => child.nodeType === 3).map(child => child.textContent).join(' ')))
    .filter(value => value.length >= 6 && flat(value) !== flat(expectedTitle)
      && !/^(?:首次发布时间|最新发布时间|发布时间|发布日期|发布部门|发布单位|阅读人数|阅读次数|浏览次数|访问次数)\s*[:：]?/.test(value)
      && !/^20\d{2}[-/年].{0,24}$/.test(value)).join('').length;
  for (const label of labels) {
    let node = label;
    for (let depth = 0; node && depth < 7; depth++) {
      const body = clean(node.innerText || node.textContent);
      if (/(?:首次发布时间|最新发布时间|发布部门|发布单位|发布时间|发布日期)\s*[:：]/.test(body)
          && body.length <= limit) {
        maxSubstantive = Math.max(maxSubstantive, substantiveCharacters(node));
        maxImages = Math.max(maxImages, node.querySelectorAll('img').length);
        maxPdfLinks = Math.max(maxPdfLinks, [...node.querySelectorAll('a[href]')]
          .filter(link => /\.pdf(?:$|[?#])/i.test(link.href)).length);
      }
      const realAssets = [...node.querySelectorAll('img[src],img[data-src],img[data-original],a[href],object[data],embed[src]')].some(element => {
        if (element.closest('header,footer,nav,button,[role="button"]')) return false;
        const raw=element.getAttribute('data-src') || element.getAttribute('data-original') || element.getAttribute('src') || element.getAttribute('data') || element.getAttribute('href') || '';
        if (element.tagName==='A' && !/\.(pdf|docx?|xlsx?)(?:$|[?#])/i.test(raw)) return false;
        return /^data:/i.test(raw) ? /^data:image\/(png|jpeg);base64,[A-Za-z0-9+/=]{40,}$/i.test(raw) : raw.trim().length>1;
      });
      if (body.length > 0 && body.length <= limit
          && /(?:首次发布时间|最新发布时间|发布部门|发布单位|发布时间|发布日期)\s*[:：]/.test(body)
           && ((body.length >= 100 && substantiveCharacters(node) >= 30) || realAssets)) {
        candidates.push({ node, body });
        break;
      }
      node = node.parentElement || node.getRootNode()?.host || null;
    }
  }
  candidates.sort((a,b) => a.body.length - b.body.length);
  if (!candidates.length) return { valid: false, reason: 'notice_structure_unrecognized',
    diagnostics: { matching_titles: labels.length, substantive_characters: maxSubstantive,
      image_count: maxImages, pdf_link_count: maxPdfLinks,
      visible_element_count: elements.filter(visible).length,
      metadata_label_count: elements.filter(element=>visible(element)
        && /(?:首次发布时间|最新发布时间|发布部门|发布单位|发布时间|发布日期)/.test(
          [...element.childNodes].filter(child=>child.nodeType===3).map(child=>child.textContent).join(' '))).length,
      ancestor_count: (()=>{let count=0,node=labels[0];while(node&&count<24){count++;node=node.parentElement||node.getRootNode()?.host||null;}return count;})(),
      frame_count: elements.filter(element=>element.matches('iframe,frame')).length,
      document_image_count: elements.filter(element=>visible(element)&&element.matches('img')).length,
      prose_leaf_count: elements.filter(element=>visible(element)&&!element.children.length&&clean(element.textContent).length>=30).length,
      date_leaf_count: elements.filter(element=>visible(element)&&!element.children.length&&/^20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}/.test(clean(element.textContent))).length,
      semantic_article_count: elements.filter(element=>visible(element)&&element.matches('article,main,[role="main"]')).length,
      title_ancestors: (()=>{const rows=[];let node=labels[0];while(node&&rows.length<18){rows.push({
        tag:node.tagName.toLowerCase(),classes:[...node.classList].filter(value=>/^[a-zA-Z][a-zA-Z0-9_-]{0,60}$/.test(value)).slice(0,6),
        text_length:clean(node.innerText||node.textContent).length,children:node.children.length});node=node.parentElement||node.getRootNode()?.host||null;}return rows;})() } };
  const chosen = candidates[0];
  const department = chosen.body.match(/(?:发布部门|发布单位)\s*[:：]\s*([^\n]{2,80})/)?.[1]?.trim() || null;
  const links = [...chosen.node.querySelectorAll('a[href]')];
  const unreadImages = [...chosen.node.querySelectorAll('img')].filter(image =>
    visible(image) && (image.naturalWidth >= 200 || image.naturalHeight >= 200)).length;
  return { valid: true, title: expectedTitle, body: chosen.body, date_rows: chosen.body,
    inline_images_not_read: unreadImages,
    department, attachments: links.map(link => link.href).filter(url => /\.pdf(?:$|[?#])/i.test(url)),
    canonical: document.querySelector('link[rel="canonical"]')?.href || null };
}

export async function noticeDetailSource({ initialUrl, finalUrl, canonical = null, authorize }) {
  try {
    const source = new URL(canonical || finalUrl);
    if (source.protocol !== 'https:' || source.username || source.password
        || ![ '', '443' ].includes(source.port) || !(await authorize(source.href)).approved) return null;
    for (const key of [...source.searchParams.keys()]) {
      if (/^(?:ticket|token|access_token|refresh_token|session|sessionid|jsessionid|authorization|authcode)$/i.test(key)) source.searchParams.delete(key);
    }
    source.hash = '';
    const list = new URL(initialUrl); list.hash = '';
    return source.href !== list.href ? source.href : null;
  } catch { return null; }
}

export async function clickAndReadScriptNotice({ page, frame, descriptor, authorize,
  blocked = () => 0, decisionForRequest = () => null, timeoutMs = 12000 }) {
  const initialUrl = frame.url();
  if (!(await authorize(initialUrl)).approved) throw Object.assign(new Error('denied'), { code: 'destination_scope_denied' });
  const handle = await frame.evaluateHandle(scanScriptNoticeDom, { mode: 'target', descriptor,
    categories: PORTAL_CATEGORIES, aliasesByCategory: portalCategoryAliasMap() });
  const target = handle.asElement();
  if (!target) { await handle.dispose(); throw Object.assign(new Error('stale'), { code: 'entry_locator_stale_or_ambiguous' }); }
  const hint = await target.evaluate(element => {
    const raw = element.getAttribute('href') || element.getAttribute('data-href') || element.getAttribute('data-url') || element.getAttribute('formaction');
    try { return raw ? new URL(raw, location.href).href : null; } catch { return raw; }
  });
  if (hint && !(await authorize(hint)).approved) { await target.dispose(); throw Object.assign(new Error('denied'), { code: 'destination_scope_denied' }); }
  const popups = [];
  const onPopup = popup => popups.push(popup);
  page.on('popup', onPopup);
  const blockedBefore = blocked();
  let inspectedFrames = 0;
  let lastReason = null;
  let lastDetailEvidence = null;
  const frameReasons = {};
  let normalClickPerformed = false;
  let navigationFailed = false;
  const navigations = [];
  const onRequest = request => {
    if (request.isNavigationRequest() && navigations.length < 32) navigations.push(request);
  };
  // The counter belongs to the whole persistent browser. An unrelated blocked
  // image/API request must not replace validation of the selected detail.
  const onRequestFailed = request => {
    if (!request.isNavigationRequest()) return;
    try {
      const owner = request.frame().page();
      if (owner === page || popups.includes(owner)) navigationFailed = true;
    } catch { /* closed or worker requests cannot establish a detail */ }
  };
  page.context().on('requestfailed', onRequestFailed);
  page.context().on('request', onRequest);
  try {
    await target.click({ timeout: Math.min(timeoutMs, 8000) });
    normalClickPerformed = true;
    const deadline = Date.now() + timeoutMs;
    while (Date.now() <= deadline) {
      if (navigationFailed) throw Object.assign(new Error('navigation failed'), {
        code: blocked() > blockedBefore ? 'unverified_destination_blocked' : 'navigation_failed' });
      const pages = [page, ...popups.filter(popup => !popup.isClosed())];
      const found = [];
      for (const candidatePage of pages) {
        if (candidatePage.isClosed()) continue;
        if(candidatePage!==page&&candidatePage.url().startsWith('chrome-error:')) {
          const browserCode=await candidatePage.evaluate(()=>{
            const value=document.querySelector('.error-code,#error-code')?.textContent||'';
            return value.match(/\bERR_[A-Z_]{3,80}\b/)?.[0]||null;
          }).catch(()=>null);
          navigationFailed=true;
          throw Object.assign(new Error('detail browser error'),{code:classifyNavigationFailure(browserCode||''),
            diagnostics:{browser_error_page:true,browser_error_code:browserCode}});
        }
        for (const candidateFrame of candidatePage.frames()) {
          if (!(await authorize(candidateFrame.url())).approved) continue;
          let data;
          try { data = await candidateFrame.evaluate(scanNoticeDetailDom, { expectedTitle: descriptor.title }); inspectedFrames++; lastReason = data.reason || null; lastDetailEvidence = data.diagnostics || null; }
          catch { continue; }
          const frameReason = data.reason || (data.valid ? 'valid' : 'unrecognized');
          frameReasons[frameReason] = (frameReasons[frameReason] || 0) + 1;
          if (data.reason === 'login_required') throw Object.assign(new Error('login'), { code: 'login_required' });
          if (data.valid) found.push({ page: candidatePage, frame: candidateFrame, data, initialUrl,
            finalUrl: candidateFrame.url(), popup: candidatePage !== page, normal_click: true });
        }
      }
      if (found.length === 1) return { ...found[0], blocked_request_delta: Math.max(0, blocked() - blockedBefore) };
      if (found.length > 1) throw Object.assign(new Error('ambiguous'), { code: 'notice_detail_ambiguous' });
      await page.waitForTimeout(200);
    }
    throw Object.assign(new Error('timeout'), { code: 'notice_detail_unrecognized',
      diagnostics: { popup_count: popups.length, inspected_frames: inspectedFrames, last_reason: lastReason } });
  } catch (error) {
    const navigationEvidence = [];
    for (const request of navigations) {
      let ownerMatched = false;
      try { const owner = request.frame().page(); ownerMatched = owner === page || popups.includes(owner); }
      catch { /* First popup requests may not have a bound frame. Keep unconfirmed. */ }
      const raw = request.url();
      const decision = await authorize(raw).catch(() => ({ approved: false }));
      let parsed;
      try { parsed = new URL(raw); } catch { continue; }
      const routeDecision = decisionForRequest(request);
      navigationEvidence.push({ owner_matched: ownerMatched,
        url_sha256: crypto.createHash('sha256').update(raw).digest('hex'),
        host_sha256: crypto.createHash('sha256').update(parsed.hostname).digest('hex'),
        protocol: ['https:', 'http:'].includes(parsed.protocol) ? parsed.protocol : 'other',
        port: Number(parsed.port || (parsed.protocol === 'https:' ? 443 : parsed.protocol === 'http:' ? 80 : 0)),
        approved: decision.approved === true,
        policy_reason: /^[a-z_]{3,80}$/.test(decision.reason || '') ? decision.reason : null,
        failure_code: request.failure() ? classifyNavigationFailure(request.failure().errorText || '') : null,
        route_decision: routeDecision });
    }
    const popupStates = [];
    for (const popup of popups.filter(value=>!value.isClosed())) {
      const raw=popup.url();
      const allowed=await authorize(raw).catch(()=>({approved:false}));
      let listEntryCount=0;
      if(allowed.approved) {
        for(const popupFrame of popup.frames()) {
          if(!(await authorize(popupFrame.url())).approved) continue;
          const shape=await popupFrame.evaluate(scanScriptNoticeDom,{limit:1000,
            categories:PORTAL_CATEGORIES,aliasesByCategory:portalCategoryAliasMap()}).catch(()=>null);
          listEntryCount+=shape?.entries?.length||0;
        }
      }
      popupStates.push({approved:allowed.approved===true,about_blank:raw==='about:blank',
        same_as_list:raw===initialUrl,frame_count:popup.frames().length,list_entry_count:listEntryCount,
        scheme:['https:','http:','about:','chrome-error:'].includes(raw.split(':')[0]+':')?raw.split(':')[0]+':':'other'});
    }
    // Only tabs created by this normal click belong to this attempt. Failed
    // detail tabs must not become the next portal page binding.
    for (const popup of popups) if (!popup.isClosed()) await popup.close().catch(() => {});
    error.diagnostics = { ...error.diagnostics, normal_click_performed: normalClickPerformed,
      navigation_failed: navigationFailed, blocked_request_delta: Math.max(0, blocked() - blockedBefore),
      popup_count: popups.length, inspected_frames: inspectedFrames, last_reason: lastReason,
      frame_reasons: frameReasons,
      navigation_evidence: navigationEvidence,
      popup_states:popupStates,
      detail_evidence: lastDetailEvidence };
    throw error;
  } finally {
    await target.dispose();
    page.off('popup', onPopup);
    page.context().off('requestfailed', onRequestFailed);
    page.context().off('request', onRequest);
  }
}
