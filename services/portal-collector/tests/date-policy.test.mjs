import test from 'node:test';
import assert from 'node:assert/strict';
import { extractPublicationDates, parseDate } from '../src/date-policy.mjs';

test('first publication, latest update, and list date are kept distinct', () => {
  const values = extractPublicationDates('首次发布时间：2026年10月18日 09:30\n最新更新时间：2026-10-20 16:45:03');
  assert.deepEqual(values, {
    first_published_at: '2026-10-18', latest_published_at: '2026-10-20',
    first_published_at_raw: '2026年10月18日 09:30', latest_published_at_raw: '2026-10-20 16:45:03',
  });
  assert.equal(parseDate('栏目日期 2026/10/19'), '2026-10-19');
});

test('unknown and invalid dates remain blank rather than inheriting a list date', () => {
  assert.deepEqual(extractPublicationDates('首次发布时间：2026年02月30日\n栏目日期：2026年10月20日'), {
    first_published_at: null, latest_published_at: null,
    first_published_at_raw: '2026年02月30日', latest_published_at_raw: null,
  });
  assert.equal(parseDate(''), null);
});
