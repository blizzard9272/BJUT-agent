import crypto from 'node:crypto';
import { parseDate } from './date-policy.mjs';
const digest = value => crypto.createHash('sha256').update(value).digest('hex');

// Search only the already verified category list. A complete bounded scan is
// required before rebinding a moved title; partial or duplicate matches stop.
export async function locateMovedNotice({ titleHash, dateFrom, dateTo, first, next,
  stopped = () => false, maxPages = 20 }) {
  let result = await first(), match = null;
  const visited = new Set();
  for (let count = 0; count < maxPages; count++) {
    if (stopped()) return { error: 'request_limit' };
    if (result.error) return result;
    const data = result.data;
    if (data.looksLogin) return { error: 'login_required' };
    if (!data.structure?.element_pager?.recognized || data.structure.scan_limited
        || !data.rows.length || visited.has(data.currentPage)) return { error: 'retry_entry_moved' };
    visited.add(data.currentPage);
    const matches = data.rows.map((row, offset) => ({ row, offset }))
      .filter(({ row }) => digest(row.title) === titleHash);
    if (matches.length > 1 || (matches.length && match)) return { error: 'gap_identity_ambiguous' };
    if (matches.length) {
      const selected = matches[0];
      const date = parseDate(selected.row.descriptor?.listPublishedAtRaw || '');
      if (!date || date < dateFrom || date > dateTo) return { error: 'processing_notice_outside_requested_dates' };
      match = { page: data.currentPage, offset: selected.offset, rowSha256: digest(selected.row.rowText) };
    }
    const dates = data.rows.map(row => parseDate(row.descriptor?.listPublishedAtRaw || ''));
    const boundary = dates.every(Boolean) && dates.every(date => date < dateFrom);
    if (boundary || data.nextDisabled) return match ? { match } : { error: 'retry_entry_moved' };
    if (!data.nextDom || count + 1 === maxPages) return { error: 'retry_entry_moved' };
    result = await next(data.currentPage);
  }
  return { error: 'retry_entry_moved' };
}

export function matchRelocatedNotice(data, match, titleHash) {
  const matches = data.rows.map((row, offset) => ({ row, offset })).filter(({ row }) => digest(row.title) === titleHash);
  return data.currentPage === match.page && matches.length === 1
    && digest(matches[0].row.rowText) === match.rowSha256 ? matches[0].offset : null;
}
