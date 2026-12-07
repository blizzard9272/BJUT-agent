import test from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { scanElementPaginationDom, clickElementNext, canReuseBoundList } from '../src/element-pagination.mjs';
import { extractNoticeListData } from '../src/notice-list-shape.mjs';

const html = `<ul id="notices"><li><a href="https://portal.test/detail/1">Synthetic first page notice</a><time>2026-10-22</time></li></ul>
<div class="el-pagination"><button class="btn-prev" disabled><i></i></button>
<ul class="el-pager"><li class="number active">1</li><li class="number">2</li></ul>
<button class="btn-next"><i></i></button></div>`;

test('only reuses an unchanged list with the same approved binding, category and page', () => {
  const value = { bindingValid: true, destinationAllowed: true, identityReady: true, sameUrl: true,
    category: '会议通知', cachedCategory: '会议通知', currentPage: 2, cachedPage: 2,
    signature: 'synthetic-list-digest', cachedSignature: 'synthetic-list-digest',
    recognized: true, scanLimited: false, looksLogin: false };
  assert.equal(canReuseBoundList(value), true);
  for (const key of ['bindingValid','destinationAllowed','identityReady','sameUrl','recognized'])
    assert.equal(canReuseBoundList({...value,[key]:false}), false);
  for (const patch of [{category:'教学通告'},{currentPage:3},{signature:'changed'},
    {scanLimited:true},{looksLogin:true}]) assert.equal(canReuseBoundList({...value,...patch}), false);
});

async function fixture(run) {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try { const page = await browser.newPage(); await page.setContent(html); await run(page); }
  finally { await browser.close(); }
}

async function read(frame) {
  const value = await extractNoticeListData(frame);
  return { rows: value.rows, currentPage: value.current_page, nextDom: value.next_dom, structure: value };
}

test('normally clicks the observed icon-only Element next button and verifies rows plus page number', async () => fixture(async page => {
  const frame = page.mainFrame();
  const first = await frame.evaluate(scanElementPaginationDom);
  assert.equal(first.recognized, true);
  assert.deepEqual(first.next_dom, { kind: 'element_next', page: 1 });
  await page.evaluate(() => document.querySelector('.btn-next').addEventListener('click', () => {
    document.querySelectorAll('.number').forEach(element => element.classList.toggle('active', element.textContent === '2'));
    document.querySelector('.btn-next').disabled = true;
    document.querySelector('.btn-prev').disabled = false;
    document.querySelector('#notices a').textContent = 'Synthetic second page notice';
  }));
  const result = await clickElementNext({ frame, expectedPage: 1, isBound: () => true,
    isAllowed: async () => true, readPage: () => read(frame), signature: data => JSON.stringify(data.rows), timeoutMs: 1000 });
  assert.equal(result.data.currentPage, 2);
  const last = await frame.evaluate(scanElementPaginationDom);
  assert.equal(last.next_disabled, true);
  assert.equal(last.next_dom, null);
}));

test('rejects unchanged rows, stale page expectations, lost bindings and ambiguous pagers', async () => fixture(async page => {
  const frame = page.mainFrame();
  const options = { frame, expectedPage: 1, isBound: () => true, isAllowed: async () => true,
    readPage: () => read(frame), signature: data => JSON.stringify(data.rows), timeoutMs: 300 };
  assert.equal((await clickElementNext(options)).error, 'pagination_transition_unverified');
  assert.equal((await clickElementNext({ ...options, expectedPage: 2 })).error, 'pagination_control_missing');
  assert.equal((await clickElementNext({ ...options, isBound: () => false })).error, 'page_frame_binding_lost');
  await page.setContent(html + html);
  assert.equal((await frame.evaluate(scanElementPaginationDom)).recognized, false);
}));
