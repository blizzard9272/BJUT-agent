import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { locateMovedNotice, matchRelocatedNotice } from '../src/recovery-locator.mjs';
const title = 'Synthetic moved notification';
const hash = crypto.createHash('sha256').update(title).digest('hex');
const row = (name, date = '2026-10-12') => ({title: name, rowText: name + date, descriptor: {listPublishedAtRaw: date}});
const page = (n, rows, last = false) => ({currentPage: n, rows, nextDisabled: last,
  nextDom: last ? null : {page:n}, structure:{element_pager:{recognized:true}}});
const scan = (pages, extra = {}) => locateMovedNotice({titleHash:hash, dateFrom:'2026-10-10', dateTo:'2026-10-15',
  first:async()=>({data:pages[0]}), next:async n=>({data:pages[n]}), ...extra});
test('relocates a moved title only after checking the whole dated range', async()=>{
  const pages=[page(1,[row('new')]),page(2,[row(title)]),page(3,[row('old','2026-10-09')])];
  const result=await scan(pages);
  assert.equal(result.match.page,2);
  assert.equal(matchRelocatedNotice(pages[1],result.match,hash),0);
  assert.equal(matchRelocatedNotice(page(2,[row(title,'2026-10-13')]),result.match,hash),null);
});
test('does not choose between duplicate titles on different or identical pages',async()=>{
  assert.equal((await scan([page(1,[row(title)]),page(2,[row(title)],true)])).error,'gap_identity_ambiguous');
  assert.equal((await scan([page(1,[row(title),row(title)],true)])).error,'gap_identity_ambiguous');
});
test('partial scans, expired budget, wrong dates and missing titles never authorize a click',async()=>{
  assert.equal((await scan([page(1,[row(title)])],{maxPages:1})).error,'retry_entry_moved');
  assert.equal((await scan([page(1,[row(title)],true)],{stopped:()=>true})).error,'request_limit');
  assert.equal((await scan([page(1,[row(title,'2026-10-20')],true)])).error,'processing_notice_outside_requested_dates');
  assert.equal((await scan([page(1,[row('other')],true)])).error,'retry_entry_moved');
});
