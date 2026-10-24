export function confirmedDescendingBoundary({order,dateFrom,publicationDate}) {
  return order === 'desc' && /^20\d{2}-\d{2}-\d{2}$/.test(dateFrom || '')
    && /^20\d{2}-\d{2}-\d{2}$/.test(publicationDate || '') && publicationDate < dateFrom;
}

export function paginationDecision({ currentPage, totalPages, nextHref, nextDom, nextDisabled, nextAllowed, nextSeen,
  pageLimit, pagesSeen = currentPage, listedOnPage, totalItems, scanLimited }) {
  if (nextDom) return pagesSeen >= pageLimit
    ? { complete: false, next: null, nextDom, reason: 'page_limit' }
    : { complete: true, next: null, nextDom, reason: null };
  if (Number.isInteger(totalItems) && totalItems >= 0 && Number.isInteger(listedOnPage)
      && listedOnPage === totalItems && !scanLimited && !nextHref
      && (!Number.isInteger(totalPages) || currentPage >= totalPages)) {
    return { complete: true, next: null, reason: null, evidence: 'explicit_total_matches_listed' };
  }
  if (nextHref) {
    if (!nextAllowed) return { complete: false, next: null, reason: 'pagination_unverified' };
    if (nextSeen) return { complete: false, next: null, reason: 'pagination_unverified_or_cycle' };
    if (pagesSeen >= pageLimit) return { complete: false, next: null, reason: 'page_limit' };
    return { complete: true, next: nextHref, reason: null };
  }
  if (Number.isInteger(totalPages) && totalPages > 0) {
    if (currentPage < totalPages) return { complete: false, next: null, reason: 'pagination_control_missing' };
    return { complete: currentPage === totalPages, next: null, reason: null };
  }
  if (nextDisabled) return { complete: true, next: null, reason: null };
  return { complete: false, next: null,
    reason: 'pagination_control_unverified' };
}

export function captureComplete({ selectedCategories, categoryResults, listedCount, readCount, failures,
  requestLimitHit, cancelled }) {
  const names = new Set(categoryResults.map(row => row.category));
  return !cancelled && !requestLimitHit && failures === 0
    && categoryResults.length === selectedCategories.length
    && selectedCategories.every(name => names.has(name))
    && categoryResults.every(row => row.complete === true)
    && listedCount === readCount;
}
