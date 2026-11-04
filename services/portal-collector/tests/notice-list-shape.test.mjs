import test from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import {
  extractNoticeListData,
  inspectNoticeListStructure,
  listShapeChanged,
  recognizedListShape,
  readableNoticeListShape,
  safeListDiagnostics,
  waitForNoticeListStructure
} from '../src/notice-list-shape.mjs';

test('does not accept an intermediate hydrated feed before the required list pager is ready',async()=>{
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();await page.setContent('<div id="result"></div>');
    const frame=page.mainFrame(),before=await inspectNoticeListStructure(frame);
    await page.evaluate(rows=>{
      document.querySelector('#result').innerHTML=`<ul>${rows}</ul>`;
      setTimeout(()=>document.querySelector('#result').insertAdjacentHTML('beforeend',
        '<nav><button aria-label="下一页">›</button><span>共 3 页</span></nav>'),200);
    },syntheticRows());
    const result=await waitForNoticeListStructure(frame,before,{timeoutMs:1500,intervalMs:30,
      acceptStructure:async structure=>structure.pager_present});
    assert.equal(result.error,undefined);assert.equal(result.structure.pager_present,true);
  } finally {await browser.close();}
});

test('portal dated widgets do not skip the entry action without parsable targets', () => {
  const observedHome = { scan_limited: false, list_row_count: 0,
    dated_semantic_row_count: 56, pager_present: false,
    locatable_entry_count: 0, first_entry_locatable: false };
  assert.equal(recognizedListShape(observedHome), true);
  assert.equal(readableNoticeListShape(observedHome), false);
  assert.equal(readableNoticeListShape({ ...observedHome,
    locatable_entry_count: 2, first_entry_locatable: true }), true);
  assert.equal(readableNoticeListShape({ ...observedHome,
    locatable_entry_count: 2, first_entry_locatable: true, scan_limited: true }), false);
});

const syntheticRows = (count = 3) => Array.from({ length: count }, (_, index) => `
  <li><a href="https://portal.test/notice/${index + 1}">Synthetic notice ${index + 1}</a>
    <time>2026-10-${String(index + 20).padStart(2, '0')}</time></li>`).join('');

test('waits for a delayed same-document list and records its structural transition', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><body>
      <div id="result"><article>Single teaser 2026年10月20日</article></div>
    </body></html>`);
    const frame = page.mainFrame();
    const initialUrl = frame.url();
    const before = await inspectNoticeListStructure(frame);
    assert.equal(before.dated_semantic_row_count, 1);
    assert.equal(recognizedListShape(before), false,
      'one dated card without pagination is ambiguous with a teaser or detail');

    await page.evaluate(rows => {
      setTimeout(() => {
        document.querySelector('#result').innerHTML = `
          <ul>${rows}</ul><nav><button aria-label="下一页">›</button>
          <span>共 3 页</span><span>第 1 页</span></nav>`;
      }, 80);
    }, syntheticRows());

    const result = await waitForNoticeListStructure(frame, before, {
      timeoutMs: 1500,
      intervalMs: 30,
      initialFrameUrl: initialUrl,
      isBound: () => !page.isClosed() && page.mainFrame() === frame,
      isAllowed: async () => ({ approved: true })
    });

    assert.equal(result.error, undefined);
    assert.strictEqual(frame, page.mainFrame());
    assert.equal(frame.url(), initialUrl, 'the fixture stayed in the same document');
    assert.equal(result.structure.dated_semantic_row_count, 3);
    assert.equal(result.structure.entry_target_count, 3);
    assert.equal(result.diagnostics.transition.same_page_bound, true);
    assert.equal(result.diagnostics.transition.same_frame_bound, true);
    assert.equal(result.diagnostics.transition.frame_url_changed, false);
    assert.equal(result.diagnostics.transition.semantic_list_shape_changed, true);

    const safe = safeListDiagnostics(result.structure, result.diagnostics.transition);
    assert.equal(JSON.stringify(safe).includes('Synthetic'), false);
    assert.equal(JSON.stringify(safe).includes('portal.test'), false);
  } finally {
    await browser.close();
  }
});

test('finds dated rows and entry targets inside an open shadow root, while diagnostics omit content', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent('<!doctype html><html><body><notice-board></notice-board></body></html>');
    await page.evaluate(rows => {
      const root = document.querySelector('notice-board').attachShadow({ mode: 'open' });
      root.innerHTML = `<section><ul>${rows}</ul><nav><button>下一页</button><span>共 3 页</span></nav></section>`;
    }, syntheticRows());

    const frame = page.mainFrame();
    const structure = await inspectNoticeListStructure(frame);
    const localData = await extractNoticeListData(frame, { maxRows: 1 });
    const diagnostics = safeListDiagnostics(localData, {
      same_page_bound: true, same_frame_bound: true, semantic_list_shape_changed: true
    });

    assert.equal(structure.open_shadow_root_count, 1);
    assert.equal(structure.dated_semantic_row_count, 3);
    assert.equal(structure.entry_target_count, 3);
    assert.equal(recognizedListShape(structure), true);
    assert.equal(localData.rows.length, 1);
    assert.equal(localData.rows[0].title, 'Synthetic notice 1');
    assert.match(localData.rows[0].href, /^https:\/\/portal\.test\//);
    assert.equal(JSON.stringify(diagnostics).includes('Synthetic'), false);
    assert.equal(JSON.stringify(diagnostics).includes('portal.test'), false);
    assert.equal(listShapeChanged({
      ...structure, open_shadow_root_count: 0, entry_target_count: 0,
      dated_semantic_row_count: 0, list_row_count: 0, dated_row_count: 0,
      locatable_entry_count: 0, pager_present: false, pager_control_count: 0, total_pages: null
    }, structure), true);
  } finally {
    await browser.close();
  }
});

test('uses a pager total as terminal evidence only when all visible rows match it', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><body><ul>${syntheticRows(29)}</ul>
      <nav class="pagination"><span>共 29 条</span></nav></body></html>`);
    const data = await extractNoticeListData(page.mainFrame());
    assert.equal(data.rows.length, 29);
    assert.equal(data.total_item_count_present, true);
    assert.equal(data.total_item_count, 29);
    assert.equal(data.pager_present, true);
    assert.equal(readableNoticeListShape(data), true);
    const safe = safeListDiagnostics(data, {});
    assert.equal(JSON.stringify(safe).includes('Synthetic'), false);

    await page.setContent(`<!doctype html><html><body><p>共 29 条</p><ul>${syntheticRows(29)}</ul></body></html>`);
    const detachedCount = await inspectNoticeListStructure(page.mainFrame());
    assert.equal(detachedCount.total_item_count_present, true);
    assert.equal(detachedCount.total_item_count, 29);
    assert.equal(recognizedListShape(detachedCount), true);

    await page.setContent('<!doctype html><html><body><nav class="pagination"><span>共 0 条</span></nav></body></html>');
    const empty = await inspectNoticeListStructure(page.mainFrame());
    assert.equal(empty.total_item_count_present, true);
    assert.equal(empty.total_item_count, 0);
    assert.equal(recognizedListShape(empty), true);
  } finally {
    await browser.close();
  }
});

test('does not accept a list on a different page as a transition in the bound page', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const boundPage = await browser.newPage();
    const otherPage = await browser.newPage();
    await boundPage.setContent('<!doctype html><html><body><div id="empty"></div></body></html>');
    await otherPage.setContent(`<!doctype html><html><body><ul>${syntheticRows()}</ul>
      <nav><button>下一页</button><span>共 3 页</span></nav></body></html>`);
    const frame = boundPage.mainFrame();
    const before = await inspectNoticeListStructure(frame);
    const result = await waitForNoticeListStructure(frame, before, {
      timeoutMs: 180,
      intervalMs: 30,
      initialFrameUrl: frame.url(),
      isBound: () => !boundPage.isClosed() && boundPage.mainFrame() === frame,
      isAllowed: async () => ({ approved: true })
    });

    assert.equal(recognizedListShape(await inspectNoticeListStructure(otherPage.mainFrame())), true);
    assert.equal(result.error, 'list_structure_unrecognized');
    assert.equal(result.diagnostics.transition.same_page_bound, true);
    assert.equal(result.diagnostics.transition.same_frame_bound, true);
    assert.equal(result.diagnostics.entry_target_count, 0);
  } finally {
    await browser.close();
  }
});
