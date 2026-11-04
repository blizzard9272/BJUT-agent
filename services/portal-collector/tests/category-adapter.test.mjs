import test from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { inspectCategoryFrame, locateCategoryElement } from '../src/category-adapter.mjs';
import { PORTAL_CATEGORIES } from '../src/portal-categories.mjs';

const names = ['校发通知', '会议通知', '院部处通告', '教学通告', '公示公告'];
const approvedHosts = ['portal.test'];

test('finds visible bounded category controls across nested DOM and open shadow roots', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><head><style>
      body { font: 16px sans-serif; }
      .pointer { cursor: pointer; padding: 2px; }
      [hidden] { display: none !important; }
      #shadow-host { display: block; min-height: 24px; }
    </style></head><body>
      <nav id="navigation">
        <div class="pointer" role="tab" tabindex="0"><span>校发通知</span></div>
        <div class="pointer" role="tab" tabindex="0"><span>校发通知</span></div>
        <a href="https://portal.test/meetings"><span>会议通知</span></a>
        <p>会议通知</p>
        <div hidden><button>院部处通告</button></div>
        <p>教学通告</p>
        <a href="https://blocked.test/notice">公示公告</a>
        <div id="shadow-host"></div>
      </nav>
      <script>
        const root = document.querySelector('#shadow-host').attachShadow({ mode: 'open' });
        root.innerHTML = '<div role="button" tabindex="0" style="cursor:pointer"><span>公示公告</span></div>';
      </script>
    </body></html>`);

    const result = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts);
    const labels = new Map(result.category_labels.map(row => [row.name, row]));
    assert.equal(labels.get('校发通知').actionable_count, 2, 'duplicate nested controls are distinct candidates');
    assert.equal(labels.get('会议通知').actionable_count, 1, 'approved anchor is actionable despite same-name body text');
    assert.equal(labels.get('会议通知').visible_match_count, 2, 'same-name static text remains a separate non-action');
    assert.equal(labels.get('院部处通告').visible_match_count, 0, 'hidden controls are ignored');
    assert.equal(labels.get('教学通告').actionable_count, 0, 'plain body text does not establish readiness');
    assert.equal(labels.get('公示公告').actionable_count, 1, 'open shadow-root control is found');
    assert.ok(labels.get('校发通知').locations.every(row => row.parent_chain.length <= 4));
    assert.ok(labels.get('公示公告').locations.every(row => !('href' in row) && !('url' in row)));
  } finally {
    await browser.close();
  }
});

test('maps the legacy college-office label to the canonical column', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent('<!doctype html><html><body><nav><a href=\"https://portal.test/office\">院部处通告</a></nav></body></html>');
    const canonical = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息'];
    const result = await inspectCategoryFrame(page.mainFrame(), canonical, approvedHosts);
    const row = result.category_labels.find(item => item.name === '院部处通知');
    assert.equal(row.visible_match_count, 1);
    assert.equal(row.actionable_count, 1);
    const target = await locateCategoryElement(page.mainFrame(), '院部处通知', approvedHosts, row.locations[0].candidate_index);
    assert.ok(target);
    assert.equal(await target.getAttribute('href'), 'https://portal.test/office');
    await target.dispose();
  } finally {
    await browser.close();
  }
});

test('uses the discovered nested script control for a normal click', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><body>
      <div id="menu"><div role="button" tabindex="0" style="cursor:pointer"
        onclick="this.setAttribute('aria-current','page');document.querySelector('#result').textContent='selected'">
        <span>校发通知</span></div></div>
      <section id="result">not-selected</section>
    </body></html>`);

    const inspected = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts);
    const label = inspected.category_labels.find(row => row.name === '校发通知');
    assert.equal(label.actionable_count, 1);
    const target = await locateCategoryElement(page.mainFrame(), '校发通知', approvedHosts, label.locations[0].candidate_index);
    assert.ok(target);
    await target.click();
    assert.equal(await target.getAttribute('aria-current'), 'page');
    assert.equal(await page.locator('#result').textContent(), 'selected');
    await target.dispose();
  } finally {
    await browser.close();
  }
});

test('binds the observed school-notices entry to its adjacent More control', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><body>
      <section id="school-notices">
        <header><span role="tab" tabindex="0" style="cursor:pointer">校发通知</span></header>
        <ul><li role="link" tabindex="0" style="cursor:pointer"
          onclick="this.setAttribute('aria-current','page');document.querySelector('#result').textContent='list-open'">
          <span>更多</span></li></ul>
      </section>
      <section><span>会议通知</span><li role="link" tabindex="0"><span>更多</span></li></section>
      <div id="result">closed</div>
    </body></html>`);

    const inspected = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts, { moreNames: ['校发通知'] });
    const row = inspected.category_labels.find(item => item.name === '校发通知');
    assert.equal(row.visible_match_count, 1);
    assert.equal(row.actionable_count, 1);
    assert.equal(row.locations[0].source_kind, 'more_control');
    assert.equal(row.locations[0].action_kind, 'control');
    const target = await locateCategoryElement(page.mainFrame(), '校发通知', approvedHosts,
      row.locations[0].candidate_index, { moreNames: ['校发通知'] });
    assert.ok(target);
    await target.click();
    assert.equal(await target.getAttribute('aria-current'), 'page');
    assert.equal(await page.locator('#result').textContent(), 'list-open');
    await target.dispose();

    await page.evaluate(() => {
      const link = document.createElement('a');
      link.href = 'https://blocked.test/list';
      link.textContent = '更多';
      document.querySelector('#school-notices ul').replaceChildren(link);
    });
    const deniedScan = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts, { moreNames: ['校发通知'] });
    const deniedRow = deniedScan.category_labels.find(item => item.name === '校发通知');
    assert.equal(deniedRow.actionable_count, 0, 'a rejected More destination stays non-actionable');
  } finally {
    await browser.close();
  }
});

test('replays the demonstrated More item when the portal uses delegated clicks', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent(`<!doctype html><html><body>
      <section id="school-notices">
        <p>校发通知</p>
        <ul><li><span>更多</span></li></ul>
      </section>
      <div id="result">closed</div>
      <script>
        document.addEventListener('click', event => {
          if (event.target.closest('#school-notices li')) document.querySelector('#result').textContent = 'list-open';
        });
      </script>
    </body></html>`);

    const inspected = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts, { moreNames: ['校发通知'] });
    const row = inspected.category_labels.find(item => item.name === '校发通知');
    assert.equal(row.visible_match_count, 1);
    assert.equal(row.actionable_count, 1);
    assert.equal(row.locations[0].source_kind, 'more_control');
    assert.equal(row.locations[0].action_kind, 'control');
    assert.equal(row.locations[0].href_present, false);
    assert.equal(row.locations[0].target_hint_present, false);

    const target = await locateCategoryElement(page.mainFrame(), '校发通知', approvedHosts,
      row.locations[0].candidate_index, { moreNames: ['校发通知'] });
    assert.ok(target);
    await target.click();
    assert.equal(await page.locator('#result').textContent(), 'list-open');
    await target.dispose();
  } finally {
    await browser.close();
  }
});

test('does not mark a rejected destination as a clickable category', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.setContent('<!doctype html><html><body><a href="https://blocked.test/path">校发通知</a></body></html>');
    const result = await inspectCategoryFrame(page.mainFrame(), names, approvedHosts);
    const row = result.category_labels.find(item => item.name === '校发通知');
    assert.equal(row.visible_match_count, 1);
    assert.equal(row.actionable_count, 0);
    assert.equal(row.locations[0].href_present, true);
    assert.equal(row.locations[0].href_approved, false);
  } finally {
    await browser.close();
  }
});

test('resolves paired More controls for all eight categories while preserving legacy aliases', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    const labels = ['校发通知','会议通知','院部处通知通告','教学通告','公示公告','学术海报','学校工作信息','院部处工作信息'];
    await page.setContent(`<main>${labels.map(label => `<section><h2>${label}</h2><button>更多</button></section>`).join('')}</main>`);
    const inspected = await inspectCategoryFrame(page.mainFrame(), PORTAL_CATEGORIES, approvedHosts,
      { moreNames: PORTAL_CATEGORIES });
    for (const category of PORTAL_CATEGORIES) {
      const row = inspected.category_labels.find(item => item.name === category);
      assert.equal(row.visible_match_count, 1, category);
      assert.equal(row.actionable_count, 1, category);
      assert.equal(row.locations[0].source_kind, 'more_control', category);
      const target = await locateCategoryElement(page.mainFrame(), category, approvedHosts,
        row.locations[0].candidate_index, { moreNames: PORTAL_CATEGORIES });
      assert.ok(target, category);
      assert.equal(await target.textContent(), '更多', category);
      await target.dispose();
    }
  } finally { await browser.close(); }
});
