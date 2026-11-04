import test from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { extractScriptNoticeEntries, clickAndReadScriptNotice, noticeDetailSource, scanNoticeDetailDom } from '../src/script-notice-entry.mjs';
import { extractNoticeListData, inspectNoticeListStructure, readableNoticeListShape } from '../src/notice-list-shape.mjs';

const title = 'Synthetic notification for script adapter';
const body = 'Synthetic body for a local-only test. '.repeat(8);
const detail = `<article class="notice-detail"><h2>${title}</h2><p>发布部门：测试部门</p>
<p>首次发布时间：2026-10-19 10:00:00</p><p>最新发布时间：2026-10-20 11:00:00</p><div class="content">${body}</div></article>`;
const rows = `<ul><li><span>${title}</span><time>2026-10-20</time></li>
<li><span>Second synthetic notice for adapter</span><time>2026-10-19</time></li></ul>`;

test('keeps a uniquely located four-character historical notice title',async()=>fixture(async page=>{
  await page.setContent('<ul><li><span>放假通知</span><span>教务处</span><span class="s-text-desc">2020-01-03</span></li></ul>');
  const result=await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(result.entries.length,1);assert.equal(result.entries[0].title,'放假通知');
}));

test('keeps the unique demonstrated publication field separate from title and excerpt dates', async () => fixture(async page => {
  await page.setContent('<ul><li><span title="2026-10-23 Synthetic meeting dated title">2026-10-23 Synthetic meeting dated title</span><span class="s-text-desc">2026-10-20 12:30:00</span><p>Synthetic excerpt 2026-10-24</p></li></ul>');
  const data = await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(data.entries.length, 1);
  assert.equal(data.entries[0].descriptor.listPublishedAtRaw, '2026-10-20 12:30:00');
  assert.equal(data.entries[0].descriptor.dateText, '2026-10-20 12:30:00');
  assert.equal(data.entries[0].descriptor.firstPublishedAtRaw, null);
  assert.equal(data.entries[0].descriptor.latestPublishedAtRaw, null);
}));

test('retains dates embedded in a meeting title without assigning them as publication dates', async () => fixture(async page => {
  await page.setContent('<ul><li><span>2026-10-22 Synthetic meeting notification</span><time>2026-10-20</time></li></ul>');
  const result = await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(result.entries.length, 1);
  assert.equal(result.entries[0].title, '2026-10-22 Synthetic meeting notification');
  assert.equal(result.entries[0].descriptor.dateText, null);
}));

test('notice identity uses actual permitted detail URL and never fabricates shared-page identities', async () => {
  const authorize = async url => ({ approved: new URL(url).hostname === 'portal.test' });
  const initialUrl = 'https://portal.test/list';
  assert.equal(await noticeDetailSource({ initialUrl, finalUrl: initialUrl, authorize }), null);
  assert.equal(await noticeDetailSource({ initialUrl, finalUrl: initialUrl + '#notice-1', authorize }), null);
  assert.equal(await noticeDetailSource({ initialUrl, finalUrl: 'https://portal.test/detail?id=1&ticket=private', authorize }),
    'https://portal.test/detail?id=1');
  assert.equal(await noticeDetailSource({ initialUrl, finalUrl: 'https://denied.invalid/detail/1', authorize }), null);
  assert.equal(await noticeDetailSource({ initialUrl, finalUrl: 'http://portal.test/detail/1', authorize }), null);
});

async function fixture(run) {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try { await run(await browser.newPage()); }
  finally { await browser.close(); }
}

test('extracts and normally clicks an event-delegated anchorless notice in shadow DOM', async () => fixture(async page => {
  await page.setContent('<notice-board></notice-board>');
  await page.evaluate(({ rows, detail }) => {
    const root = document.querySelector('notice-board').attachShadow({ mode: 'open' });
    root.innerHTML = rows;
    root.querySelector('ul').addEventListener('click', event => {
      if (event.target.closest('li')) root.innerHTML = detail;
    });
  }, { rows, detail });
  const frame = page.mainFrame();
  const entries = await extractScriptNoticeEntries(frame);
  assert.equal(entries.entries.length, 2);
  assert.equal(entries.entries[0].href, null);
  assert.equal((await inspectNoticeListStructure(frame)).first_entry_locatable, false);
  assert.equal(readableNoticeListShape(await inspectNoticeListStructure(frame, { allowScriptEntries: true })), true);
  const data = await extractNoticeListData(frame, { maxRows: 1, allowScriptEntries: true });
  assert.equal(data.rows.length, 1);
  const result = await clickAndReadScriptNotice({ page, frame, descriptor: data.rows[0].descriptor,
    authorize: async () => ({ approved: true }), timeoutMs: 1000 });
  assert.equal(result.normal_click, true);
  assert.equal(result.data.title, title);
  assert.ok(result.data.body.includes(body.trim()));
  assert.equal(result.data.department, '测试部门');
  assert.match(result.data.date_rows, /2026-10-19/);
}));

test('preserves an explicitly labeled first and latest date on a multi-date anchorless card', async () => fixture(async page => {
  await page.setContent(`<ul><li><h3>Meeting card with publication history</h3>
    <p>首次发布时间：2026-10-17</p><p>最新发布时间：2026-10-21</p></li></ul>`);
  const result = await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(result.entries.length, 1);
  assert.equal(result.entries[0].descriptor.firstPublishedAtRaw, '2026-10-17');
  assert.equal(result.entries[0].descriptor.latestPublishedAtRaw, '2026-10-21');
  assert.equal(result.entries[0].descriptor.dateText, '2026-10-21');
  assert.equal(result.unparsed_count, 0);
}));

test('keeps a unique click target but defers unlabeled multi-date meaning to detail metadata', async () => fixture(async page => {
  await page.setContent(`<ul><li>Ambiguous date card<p>2026-10-17</p><p>2026-10-19</p><p>2026-10-21</p></li></ul>`);
  const result = await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(result.entries.length, 1);
  assert.equal(result.entries[0].descriptor.firstPublishedAtRaw, null);
  assert.equal(result.entries[0].descriptor.latestPublishedAtRaw, null);
  assert.equal(result.entries[0].descriptor.dateText, null);
  assert.equal(result.unparsed_count, 0);
}));

test('uses one visible card data-title as a local locator when rendered text is not in text nodes', async () => fixture(async page => {
  await page.setContent(`<ul><li data-title="Hidden text title"><time>2026-10-21</time></li></ul>`);
  const result = await extractScriptNoticeEntries(page.mainFrame());
  assert.equal(result.entries.length, 1);
  assert.equal(result.entries[0].title, 'Hidden text title');
}));

test('stale and duplicate descriptors fail before clicking', async () => fixture(async page => {
  await page.setContent(rows);
  const frame = page.mainFrame();
  const descriptor = (await extractScriptNoticeEntries(frame)).entries[0].descriptor;
  await page.evaluate(() => { window.clicks = 0; document.addEventListener('click', () => window.clicks++); });
  await page.locator('li').first().locator('span').evaluate(element => { element.textContent = 'Changed synthetic title'; });
  await assert.rejects(clickAndReadScriptNotice({ page, frame, descriptor,
    authorize: async () => ({ approved: true }), timeoutMs: 300 }), { code: 'entry_locator_stale_or_ambiguous' });
  assert.equal(await page.evaluate(() => window.clicks), 0);
  await page.setContent(rows + rows);
  const duplicate = await extractScriptNoticeEntries(frame);
  assert.equal(duplicate.entries.length, 0);
  assert.equal(duplicate.ambiguous_count, 4);
}));

test('an unapproved target hint is blocked before normal click', async () => fixture(async page => {
  await page.setContent(rows);
  await page.locator('li').first().locator('span').evaluate(element => { element.dataset.url = 'https://denied.invalid/detail'; });
  await page.evaluate(() => { window.clicks = 0; document.addEventListener('click', () => window.clicks++); });
  const frame = page.mainFrame();
  const descriptor = (await extractScriptNoticeEntries(frame)).entries[0].descriptor;
  await assert.rejects(clickAndReadScriptNotice({ page, frame, descriptor,
    authorize: async url => ({ approved: url === 'about:blank' }), timeoutMs: 300 }), { code: 'destination_scope_denied' });
  assert.equal(await page.evaluate(() => window.clicks), 0);
}));

test('new detail page is inspected only when its actual destination is approved', async () => fixture(async page => {
  await page.context().route('https://portal.test/**', route => route.fulfill({ contentType: 'text/html; charset=utf-8', body: detail }));
  await page.setContent(rows);
  await page.evaluate(() => document.querySelector('ul').addEventListener('click', () => window.open('https://portal.test/detail/1')));
  const frame = page.mainFrame();
  const descriptor = (await extractScriptNoticeEntries(frame)).entries[0].descriptor;
  const result = await clickAndReadScriptNotice({ page, frame, descriptor,
    authorize: async url => ({ approved: url === 'about:blank' || url.startsWith('https://portal.test/') }), timeoutMs: 1500 }).catch(error => {
      console.log(JSON.stringify({ synthetic_popup_failure: error.diagnostics, page_count: page.context().pages().length }));
      throw error;
    });
  assert.equal(result.popup, true);
  assert.equal(result.finalUrl, 'https://portal.test/detail/1');
  assert.ok(result.data.body.includes('Synthetic body'));
}));

test('a blocked ancillary request does not reject a matching approved detail', async () => fixture(async page => {
  let blockedCount = 0;
  await page.context().route('https://denied.invalid/**', route => { blockedCount++; return route.abort('blockedbyclient'); });
  await page.setContent(rows);
  await page.evaluate(detail => document.querySelector('ul').addEventListener('click', async () => {
    await fetch('https://denied.invalid/ancillary').catch(() => {});
    document.body.innerHTML = detail;
  }), detail);
  const frame = page.mainFrame();
  const descriptor = (await extractScriptNoticeEntries(frame)).entries[0].descriptor;
  const result = await clickAndReadScriptNotice({ page, frame, descriptor,
    authorize: async url => ({ approved: url === 'about:blank' }), blocked: () => blockedCount, timeoutMs: 1500 });
  assert.equal(result.normal_click, true);
  assert.equal(result.blocked_request_delta, 1);
  assert.equal(blockedCount, 1);
  assert.ok(result.data.body.includes('Synthetic body'));
}));

test('a failed detail navigation still rejects and reports normal click without exposing content', async () => fixture(async page => {
  let blockedCount = 0;
  await page.context().route('https://denied.invalid/**', route => { blockedCount++; return route.abort('blockedbyclient'); });
  await page.setContent(rows);
  await page.evaluate(() => document.querySelector('ul').addEventListener('click', () => {
    location.href = 'https://denied.invalid/detail';
  }));
  const frame = page.mainFrame();
  const descriptor = (await extractScriptNoticeEntries(frame)).entries[0].descriptor;
  await assert.rejects(clickAndReadScriptNotice({ page, frame, descriptor,
    authorize: async url => ({ approved: url === 'about:blank' }), blocked: () => blockedCount, timeoutMs: 1500 }), error => {
    assert.equal(error.code, 'unverified_destination_blocked');
    assert.equal(error.diagnostics.normal_click_performed, true);
    assert.equal(error.diagnostics.navigation_failed, true);
    assert.equal(error.diagnostics.blocked_request_delta, 1);
    assert.equal(error.diagnostics.navigation_evidence.length, 1);
    assert.equal(error.diagnostics.navigation_evidence[0].owner_matched, true);
    assert.equal(error.diagnostics.navigation_evidence[0].approved, false);
    assert.match(error.diagnostics.navigation_evidence[0].url_sha256, /^[a-f0-9]{64}$/);
    assert.equal(JSON.stringify(error.diagnostics).includes('denied.invalid'), false);
    assert.equal(JSON.stringify(error.diagnostics).includes(title), false);
    return true;
  });
}));

test('script entries bind to their nearest unique visible category, not another panel', async () => fixture(async page => {
  await page.setContent(`<main><section><h2>校发通知</h2>${rows}</section>
    <section><h2>会议通知</h2><ul><li><span>Separate synthetic meeting title</span><time>2026-10-20</time></li></ul></section></main>`);
  const data = await extractScriptNoticeEntries(page.mainFrame());
  assert.deepEqual(data.entries.map(row => row.category_from_dom), ['校发通知', '校发通知', '会议通知']);
  const merged = await extractNoticeListData(page.mainFrame(), { allowScriptEntries: true });
  assert.equal(merged.rows[0].category_from_dom, '校发通知');
}));

test('missing, hidden and multiple unbound category labels cannot assign a notice category', async () => fixture(async page => {
  await page.setContent(`<main><h2 hidden>校发通知</h2>${rows}</main>`);
  assert.ok((await extractScriptNoticeEntries(page.mainFrame())).entries.every(row => row.category_from_dom === null));
  await page.setContent(`<main><h2>校发通知</h2><h2>会议通知</h2>${rows}</main>`);
  assert.ok((await extractScriptNoticeEntries(page.mainFrame())).entries.every(row => row.category_from_dom === null));
}));

test('a metadata-only title header is not mistaken for the substantive body', async () => fixture(async page => {
  await page.setContent(`<article><header><h2>${title}</h2><p>首次发布时间：2026-10-20</p><p>最新发布时间：2026-10-21</p><p>发布部门：合成测试部门</p><p>阅读人数：123456</p></header><section><p>${body}</p></section></article>`);
  const result=await page.evaluate(scanNoticeDetailDom,{expectedTitle:title});
  assert.equal(result.valid,true);assert.ok(result.body.includes(body.trim()));
}));

test('reads a genuine short notice but rejects an image-only metadata header', async () => fixture(async page => {
  const header=`<h2>${title}</h2><p>首次发布时间：2026-10-20</p><p>最新发布时间：2026-10-21</p><p>发布部门：合成测试部门</p>`;
  await page.setContent(`<article>${header}<section><p>${'Synthetic short notice text. '.repeat(2)}</p></section></article>`);
  assert.equal((await page.evaluate(scanNoticeDetailDom,{expectedTitle:title})).valid,true);
  await page.setContent(`<article>${header}<section><img alt="" src="data:image/png;base64," /></section></article>`);
  assert.equal((await page.evaluate(scanNoticeDetailDom,{expectedTitle:title})).valid,false);
}));

test('counts several short prose paragraphs while excluding navigation and metadata',async()=>fixture(async page=>{
  const header=`<header><h2>${title}</h2><p>首次发布时间：2026-10-20</p><p>发布部门：合成测试部门</p></header>`;
  await page.setContent(`<article>${header}<section><p>合成短段落内容请按通知要求及时完成。</p><p>合成短段落内容请按通知要求及时完成。</p></section></article>`);
  assert.equal((await page.evaluate(scanNoticeDetailDom,{expectedTitle:title})).valid,true);
  await page.setContent(`<article>${header}<nav>合成导航文字不代表通知正文请勿误识别为正文。</nav><footer>合成页脚文字不代表通知正文请勿误识别为正文。</footer></article>`);
  assert.equal((await page.evaluate(scanNoticeDetailDom,{expectedTitle:title})).valid,false);
}));

test('closes only a failed detail popup created by this click and preserves the original list', async () => fixture(async page => {
  await page.setContent(rows);
  await page.evaluate(() => document.querySelector('li span').onclick = () => window.open('about:blank'));
  const descriptor=(await extractScriptNoticeEntries(page.mainFrame())).entries[0].descriptor;
  await assert.rejects(clickAndReadScriptNotice({page,frame:page.mainFrame(),descriptor,
    authorize:async()=>({approved:true}),timeoutMs:500}),error=>error.code==='notice_detail_unrecognized');
  assert.equal(page.isClosed(),false);
  assert.equal(page.context().pages().length,1);
}));

test('a popup navigation failure stays a navigation error and preserves the list',async()=>fixture(async page=>{
  await page.context().route('https://synthetic.invalid/**',route=>route.abort('connectionrefused'));
  await page.setContent(rows);
  await page.evaluate(()=>document.querySelector('li span').onclick=()=>window.open('https://synthetic.invalid/detail'));
  const descriptor=(await extractScriptNoticeEntries(page.mainFrame())).entries[0].descriptor;
  await assert.rejects(clickAndReadScriptNotice({page,frame:page.mainFrame(),descriptor,
    authorize:async()=>({approved:true}),timeoutMs:2000}),error=>{
    assert.ok(['navigation_failed','destination_connect_failed'].includes(error.code));
    assert.equal(error.diagnostics.normal_click_performed,true);
    assert.equal(JSON.stringify(error.diagnostics).includes(title),false);
    return true;
  });
  assert.equal(page.isClosed(),false);
  assert.equal(page.context().pages().length,1);
}));
