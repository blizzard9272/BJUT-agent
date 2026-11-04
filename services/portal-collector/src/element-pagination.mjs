// Only the observed Element pagination shape is supported. All values returned
// here are structural; notice text stays in the collector's existing row data.
export function canReuseBoundList(value) {
  return value.bindingValid && value.destinationAllowed && value.identityReady && value.sameUrl
    && value.category === value.cachedCategory && value.currentPage === value.cachedPage
    && Boolean(value.signature) && value.signature === value.cachedSignature
    && value.recognized && !value.scanLimited && !value.looksLogin;
}

export function scanElementPaginationDom({ target = false, expectedPage = null } = {}) {
  const visible = element => {
    const style = getComputedStyle(element), box = element.getBoundingClientRect();
    return element.isConnected && !element.hidden && style.display !== 'none'
      && style.visibility !== 'hidden' && box.width > 0 && box.height > 0;
  };
  const roots = [document], all = [];
  for (let index = 0; index < roots.length; index++) {
    for (const element of roots[index].querySelectorAll('*')) {
      if (all.length >= 16000 || roots.length > 32) return target ? null : { recognized: false };
      all.push(element);
      if (element.shadowRoot && !roots.includes(element.shadowRoot)) roots.push(element.shadowRoot);
    }
  }
  const containers = all.filter(element => element.classList?.contains('el-pagination') && visible(element));
  if (containers.length !== 1) return target ? null : { recognized: false };
  const root = containers[0];
  const pagers = [...root.querySelectorAll('.el-pager')].filter(visible);
  const next = [...root.querySelectorAll('button.btn-next')].filter(visible);
  const previous = [...root.querySelectorAll('button.btn-prev')].filter(visible);
  if (pagers.length !== 1 || next.length !== 1 || previous.length !== 1)
    return target ? null : { recognized: false };
  const numbers = [...pagers[0].querySelectorAll('li.number')].filter(visible);
  const numeric = element => /^\d+$/.test((element.innerText || '').trim())
    ? Number(element.innerText.trim()) : null;
  const active = numbers.filter(element => element.classList.contains('active')
    || element.classList.contains('is-active') || element.getAttribute('aria-current') === 'page');
  if (!numbers.length || active.length !== 1 || numbers.some(element => !numeric(element)))
    return target ? null : { recognized: false };
  const current = numeric(active[0]);
  const disabled = element => element.disabled === true || element.hasAttribute('disabled')
    || element.getAttribute('aria-disabled') === 'true' || element.classList.contains('disabled')
    || element.classList.contains('is-disabled');
  const nextDisabled = disabled(next[0]);
  const first = Math.min(...numbers.map(numeric)), last = Math.max(...numbers.map(numeric));
  if (first !== 1 || current < first || current > last || (nextDisabled && current !== last))
    return target ? null : { recognized: false };
  if (target) return current === expectedPage && !nextDisabled ? next[0] : null;
  const totalNodes = [...root.querySelectorAll('.el-pagination__total')].filter(visible);
  const totalMatch = totalNodes.length === 1
    ? (totalNodes[0].innerText || '').trim().match(/^(?:共\s*(\d+)\s*条|total\s+(\d+))$/i) : null;
  return { recognized: true, current_page: current, next_disabled: nextDisabled,
    previous_disabled: disabled(previous[0]), last_numeric: last,
    total_items: totalMatch ? Number(totalMatch[1] || totalMatch[2]) : null,
    next_dom: nextDisabled ? null : { kind: 'element_next', page: current } };
}

export async function clickElementNext({ frame, expectedPage, isBound, isAllowed,
  readPage, signature, timeoutMs = 12000 }) {
  if (!isBound() || !(await isAllowed())) return { error: 'page_frame_binding_lost' };
  const before = await readPage();
  if (before.currentPage !== expectedPage || !before.nextDom) return { error: 'pagination_control_missing' };
  const beforeSignature = signature(before);
  const handle = await frame.evaluateHandle(scanElementPaginationDom, { target: true, expectedPage });
  try {
    const target = handle.asElement();
    if (!target) return { error: 'pagination_control_missing' };
    await target.click({ timeout: 8000 });
    const deadline = Date.now() + timeoutMs;
    while (Date.now() <= deadline) {
      if (!isBound() || !(await isAllowed())) return { error: 'page_frame_binding_lost' };
      const after = await readPage();
      if (after.currentPage === expectedPage + 1 && after.rows.length
          && signature(after) !== beforeSignature && !after.structure.scan_limited)
        return { data: after };
      await frame.page().waitForTimeout(250);
    }
    return { error: 'pagination_transition_unverified' };
  } catch { return { error: 'pagination_transition_unverified' }; }
  finally { await handle.dispose(); }
}
