import test from 'node:test';
import assert from 'node:assert/strict';
import { homogeneousCategoryList, readNoticeBatch, locateCategoryMoreDom,
  rowsMatchBoundMoreTransition, resumeCursorForUnreadItem } from '../src/notice-batch.mjs';
import { chromium } from 'playwright';
import { extractScriptNoticeEntries, clickAndReadScriptNotice } from '../src/script-notice-entry.mjs';
import { PORTAL_CATEGORIES, portalCategoryAliasMap } from '../src/portal-categories.mjs';

test('preserves the verified page number on an unread-item resume cursor', () => {
  assert.equal(resumeCursorForUnreadItem({url:'https://portal.test/list',offset:2,
    page_number:1,entry_title_sha256:'a'.repeat(64)}).entry_title_sha256,'a'.repeat(64));
  assert.deepEqual(resumeCursorForUnreadItem({ url: 'https://portal.test/list', offset: 4, page_number: 3 }),
    { url: 'https://portal.test/list', offset: 4, page_number: 3 });
  assert.equal(resumeCursorForUnreadItem({ url: 'https://portal.test/list', offset: 4, page_number: -1 }), null);
});

test('a mixed home feed is not treated as a homogeneous category list', () => {
  assert.equal(homogeneousCategoryList([{category_from_dom:'校发通知'},{category_from_dom:'会议通知'}], '校发通知'), false);
  assert.equal(homogeneousCategoryList([{},{}], '校发通知'), false);
  assert.equal(homogeneousCategoryList([{},{}], '校发通知', true), true);
  assert.equal(homogeneousCategoryList([{category_from_dom:'院部处通知／通告'}], '院部处通知'), true);
});

test('unlabelled rows inherit category only from a confirmed bound More transition', () => {
  const unlabelled = [{ category_from_dom: null }, { category_from_dom: '' }];
  assert.equal(rowsMatchBoundMoreTransition(unlabelled, '校发通知', false), false);
  assert.equal(rowsMatchBoundMoreTransition(unlabelled, '校发通知', true), true);
  assert.equal(rowsMatchBoundMoreTransition([
    { category_from_dom: null }, { category_from_dom: '会议通知' }
  ], '校发通知', true), false);
  assert.equal(rowsMatchBoundMoreTransition([{ category_from_dom: '院部处通告' }], '院部处通知', true), true);
});

test('resumes the first unread row before advancing to the next list page', () => {
  const currentPage = { url: 'https://portal.test/category?page=1', offset: 6 };
  const nextPage = { url: 'https://portal.test/category?page=2', offset: 0 };
  assert.deepEqual(resumeCursorForUnreadItem(currentPage, nextPage), currentPage);
  assert.deepEqual(resumeCursorForUnreadItem({ ...currentPage, offset: -1 }, nextPage), nextPage);
  assert.equal(resumeCursorForUnreadItem(null, null), null);
});

test('More target is uniquely paired with its own category and normally clickable', async () => {
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();
    await page.setContent('<section><h2>校发通知</h2><button>更多</button></section><section><h2>会议通知</h2><button>更多</button></section>');
    await page.locator('button').first().evaluate(element=>element.addEventListener('click',()=>document.body.dataset.clicked='school'));
    const moreOptions={categories:PORTAL_CATEGORIES,aliasesByCategory:portalCategoryAliasMap()};
    assert.equal(await page.evaluate(locateCategoryMoreDom,{...moreOptions,category:'校发通知'}),true);
    const target=await page.evaluateHandle(locateCategoryMoreDom,{...moreOptions,category:'校发通知',returnTarget:true});
    await target.asElement().click();await target.dispose();
    assert.equal(await page.evaluate(()=>document.body.dataset.clicked),'school');
    await page.setContent('<section><h2>校发通知</h2><button>更多</button><button>更多</button></section>');
    assert.equal(await page.evaluate(locateCategoryMoreDom,{...moreOptions,category:'校发通知'}),false);
  } finally {await browser.close();}
});

test('More locator handles every canonical category and the legacy office label', async () => {
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();
    const labels=['校发通知','会议通知','院部处通知／通告','教学通告','公示公告','学术海报','学校工作信息','院部处工作信息'];
    await page.setContent(`<main>${labels.map((label,index)=>`<section data-index="${index}"><h2>${label}</h2><button>更多</button></section>`).join('')}</main>`);
    const options={categories:PORTAL_CATEGORIES,aliasesByCategory:portalCategoryAliasMap()};
    for (const category of PORTAL_CATEGORIES) {
      const locatorOptions={...options,category};
      assert.equal(await page.evaluate(locateCategoryMoreDom,locatorOptions),true,category);
      const target=await page.evaluateHandle(locateCategoryMoreDom,{...locatorOptions,returnTarget:true});
      assert.ok(target.asElement(),category);
      await target.dispose();
    }
  } finally {await browser.close();}
});

test('bounded batch reads several distinct notices without declaring category coverage', async () => {
  const called=[];
  const result=await readNoticeBatch({ entries:[0,1,2,3], category:'校发通知', limit:3,
    read:async entry => {called.push(entry);return {category:'校发通知',url:`https://portal.test/${entry}`,body:'Synthetic body'};} });
  assert.deepEqual(called,[0,1,2]);
  assert.equal(result.complete,true); assert.equal(result.notices.length,3);
  assert.equal(result.category_coverage_complete,false); assert.equal(result.list_page_coverage_complete,false);
});

test('an individual unreadable entry is recorded while later successes survive', async () => {
  const result=await readNoticeBatch({entries:[0,1,2],category:'校发通知',limit:3,
    read:async entry => {if(entry===1)throw {code:'notice_detail_unrecognized'};return {category:'校发通知',url:`https://portal.test/${entry}`,body:'Synthetic'};} });
  assert.equal(result.complete,false);assert.equal(result.notices.length,2);
  assert.deepEqual(result.failures,[{index:1,reason:'notice_detail_unrecognized'}]);
});

test('destination denial stops later entries and preserves completed work', async () => {
  const result=await readNoticeBatch({entries:[0,1,2],category:'校发通知',limit:3,
    read:async entry => {if(entry===1)throw {code:'destination_scope_denied'};return {category:'校发通知',url:'https://portal.test/0',body:'Synthetic'};} });
  assert.equal(result.notices.length,1);assert.equal(result.unattempted_count,1);assert.equal(result.complete,false);
});

test('duplicate source URLs never count as two successful notices', async () => {
  const result=await readNoticeBatch({entries:[0,1],category:'校发通知',limit:2,
    read:async () => ({category:'校发通知',url:'https://portal.test/shared',body:'Synthetic'})});
  assert.equal(result.notices.length,1);assert.equal(result.failures[0].reason,'duplicate_notice_url');
});

test('cancellation or exhausted budget prevents unattempted clicks', async () => {
  let stopped=false,calls=0;
  const result=await readNoticeBatch({entries:[0,1,2],category:'校发通知',limit:3,stopped:()=>stopped,
    read:async entry => {calls++;stopped=true;return {category:'校发通知',url:`https://portal.test/${entry}`,body:'Synthetic'};}});
  assert.equal(calls,1);assert.equal(result.unattempted_count,2);assert.equal(result.complete,false);
});

test('multiple normal popup clicks read the matching title and retain the original list', async () => {
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();
    await page.context().route('https://portal.test/detail/**', async route => {
      const id=new URL(route.request().url()).pathname.split('/').at(-1);
      await route.fulfill({contentType:'text/html; charset=utf-8',body:`<article><h2>Synthetic notice number ${id}</h2><p>发布部门：合成测试部门</p><p>首次发布时间：2026-10-20</p><div>${'Synthetic bounded body. '.repeat(12)}</div></article>`});
    });
    await page.setContent(`<h2>校发通知</h2><ul>${[0,1,2].map(i=>`<li data-id="${i}"><span>Synthetic notice number ${i}</span><time>2026-10-20</time></li>`).join('')}</ul>`);
    await page.evaluate(()=>document.querySelector('ul').addEventListener('click',e=>{
      const row=e.target.closest('li');if(row)window.open('https://portal.test/detail/'+row.dataset.id);
    }));
    const entries=(await extractScriptNoticeEntries(page.mainFrame())).entries;
    const result=await readNoticeBatch({entries,category:'校发通知',limit:3,read:async entry=>{
      const detail=await clickAndReadScriptNotice({page,frame:page.mainFrame(),descriptor:entry.descriptor,
        authorize:async url=>({approved:url==='about:blank'||url.startsWith('https://portal.test/')}),timeoutMs:1500});
      assert.equal(detail.data.title,entry.title);await detail.page.close();
      return {...detail.data,category:'校发通知',url:detail.finalUrl};
    }});
    assert.equal(result.complete,true);assert.equal(result.notices.length,3);
    assert.equal((await extractScriptNoticeEntries(page.mainFrame())).entries.length,3);
    assert.equal(page.context().pages().length,1);
  } finally {await browser.close();}
});
