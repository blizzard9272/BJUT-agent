import crypto from 'node:crypto';

export function deferredEntryDecision(rows,row,titleHashes=[]) {
  const digest=crypto.createHash('sha256').update(row.title).digest('hex');
  if(!titleHashes.includes(digest)) return 'read';
  return rows.filter(candidate=>candidate.title===row.title).length===1?'defer':'ambiguous';
}
