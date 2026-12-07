import test from 'node:test';
import assert from 'node:assert/strict';
import { captureComplete, paginationDecision, confirmedDescendingBoundary } from '../src/coverage_policy.mjs';

test('stops only below the inclusive start date under the user-confirmed descending order',()=>{
  const value={order:'desc',dateFrom:'2026-10-16',publicationDate:'2026-10-15'};
  assert.equal(confirmedDescendingBoundary(value),true);
  for(const patch of [{order:null},{publicationDate:null},{publicationDate:'2026-10-16'},
    {publicationDate:'2026-10-22'}]) assert.equal(confirmedDescendingBoundary({...value,...patch}),false);
});

test('carries a verified DOM next action across the per-capture page cap', () => {
  const nextDom = { kind: 'element_next', page: 2 };
  const result = paginationDecision({ currentPage: 2, nextDom, pagesSeen: 1, pageLimit: 1 });
  assert.equal(result.complete, false);
  assert.equal(result.reason, 'page_limit');
  assert.deepEqual(result.nextDom, nextDom);
  assert.equal(paginationDecision({ currentPage: 2, nextDisabled: true, pageLimit: 1 }).complete, true);
});

test('follows a verified next page and recognizes the explicit final page', () => {
  const first = paginationDecision({ currentPage: 1, totalPages: 2, nextHref: '/notices?page=2',
    nextDisabled: false, nextAllowed: true, nextSeen: false, pageLimit: 20 });
  assert.deepEqual(first, { complete: true, next: '/notices?page=2', reason: null });
  const last = paginationDecision({ currentPage: 2, totalPages: 2, nextHref: null,
    nextDisabled: false, nextAllowed: false, nextSeen: false, pageLimit: 20 });
  assert.deepEqual(last, { complete: true, next: null, reason: null });
});

test('fails closed when pagination or terminal-page evidence is missing', () => {
  for (const input of [
    { currentPage: 1, totalPages: null, nextHref: null, nextDisabled: false },
    { currentPage: 1, totalPages: 3, nextHref: null, nextDisabled: true },
  ]) {
    const result = paginationDecision({ ...input, nextAllowed: false, nextSeen: false, pageLimit: 20 });
    assert.equal(result.complete, false);
  }
});

test('accepts an explicit list total only when every listed record is present and no next page exists', () => {
  const base = { currentPage: 1, totalPages: null, nextHref: null, nextDisabled: false,
    nextAllowed: false, nextSeen: false, pageLimit: 20, scanLimited: false };
  assert.equal(paginationDecision({ ...base, listedOnPage: 29, totalItems: 29 }).complete, true);
  assert.equal(paginationDecision({ ...base, listedOnPage: 0, totalItems: 0 }).complete, true);
  assert.equal(paginationDecision({ ...base, listedOnPage: 5, totalItems: 29 }).reason,
    'pagination_control_unverified');
  assert.equal(paginationDecision({ ...base, listedOnPage: 29, totalItems: 29, scanLimited: true }).complete, false);
  assert.equal(paginationDecision({ ...base, listedOnPage: 29, totalItems: 29, nextHref: '/next',
    nextAllowed: true }).next, '/next');
  assert.equal(paginationDecision({ ...base, currentPage: 1, totalPages: 2, listedOnPage: 29,
    totalItems: 29 }).reason, 'pagination_control_missing');
});

test('rejects an unverified next destination, a cycle, and a page cap', () => {
  const base = { currentPage: 1, totalPages: null, nextHref: '/notices?page=2',
    nextDisabled: false, pageLimit: 1 };
  assert.equal(paginationDecision({ ...base, nextAllowed: false, nextSeen: false }).complete, false);
  assert.equal(paginationDecision({ ...base, nextAllowed: true, nextSeen: true }).reason, 'pagination_unverified_or_cycle');
  assert.equal(paginationDecision({ ...base, nextAllowed: true, nextSeen: false }).reason, 'page_limit');
});

test('calls capture complete only for every page, every body, and exact selected categories', () => {
  const categories = ['校发通知', '会议通知'];
  const good = [{ category: categories[0], complete: true }, { category: categories[1], complete: true }];
  assert.equal(captureComplete({ selectedCategories: categories, categoryResults: good,
    listedCount: 4, readCount: 4, failures: 0, requestLimitHit: false, cancelled: false }), true);
  assert.equal(captureComplete({ selectedCategories: categories, categoryResults: good,
    listedCount: 4, readCount: 3, failures: 0, requestLimitHit: false, cancelled: false }), false);
  assert.equal(captureComplete({ selectedCategories: categories, categoryResults: good.slice(0, 1),
    listedCount: 1, readCount: 1, failures: 0, requestLimitHit: false, cancelled: false }), false);
  assert.equal(captureComplete({ selectedCategories: categories, categoryResults: good,
    listedCount: 4, readCount: 4, failures: 1, requestLimitHit: false, cancelled: false }), false);
  assert.equal(captureComplete({ selectedCategories: categories, categoryResults: good,
    listedCount: 4, readCount: 4, failures: 0, requestLimitHit: true, cancelled: false }), false);
});

test('a read notice with an unresolved date cannot be reported as complete coverage', () => {
  assert.equal(captureComplete({ selectedCategories: ['校发通知'],
    categoryResults: [{ category: '校发通知', complete: true }],
    listedCount: 1, readCount: 1, failures: 1, requestLimitHit: false, cancelled: false }), false);
});
