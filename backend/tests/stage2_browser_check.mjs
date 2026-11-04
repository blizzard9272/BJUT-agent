import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const contextPath=process.argv[2], cfg=JSON.parse(await fs.readFile(contextPath,'utf8'));
const {chromium}=await import(pathToFileURL(path.join(cfg.project,'services/portal-collector/node_modules/playwright/index.mjs')).href);
const out=path.dirname(contextPath), results=[];
const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-background-networking']});
try {
 for(const viewport of [{width:1440,height:1000},{width:390,height:844}]) {
  const ctx=await browser.newContext({viewport});
  const errors=[],bad=[];let requests=0;
  await ctx.route('**/*',route=>{const url=new URL(route.request().url());return ['127.0.0.1','localhost'].includes(url.hostname)?route.continue():route.abort();});
  const page=await ctx.newPage();page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(cfg.stage3)assert.ok(!/\/api\/(faqs|faq-management|document-states)(?:[/?]|$)/.test(new URL(r.url()).pathname));requests++;if(r.status()>=400)bad.push({url:r.url(),status:r.status()});});
  if(cfg.stage3) {
    for(const hash of ['#materials/faqs','#materials/faqs/9001','#materials/2/status','#materials?status=false']) {
      await page.goto(cfg.base+'/'+hash);await page.waitForURL('**/#materials');
      await page.getByRole('status').filter({hasText:/功能已移除|状态筛选已移除/}).first().waitFor();
      assert.equal(await page.locator('#status-filter').count(),0);
      assert.equal(await page.getByRole('button',{name:/^(停用|恢复|标准问答)$/}).count(),0);
    }
  }
  await page.goto(cfg.base+'/#chat/'+cfg.thread);await page.locator('.conversation-turn').first().waitFor();
  await page.locator('.conversation-turn').first().getByText('42',{exact:false}).first().waitFor();
  assert.equal(await page.locator('meta[name="bjut-product-version"]').getAttribute('content'),'0.1.0');
  await page.locator('.conversation-turn .citation').first().click();await page.locator('.source-drawer').waitFor();
  await page.screenshot({path:path.join(out,`source-${viewport.width}.png`),fullPage:true});
  await page.getByRole('button',{name:'关闭来源详情'}).click();
  await page.goto(cfg.base+'/#materials/'+cfg.parent);await page.locator('.asset-card').first().waitFor();
  for(const name of ['synthetic.xlsx','synthetic.png']) {
    const card=page.locator('.asset-card').filter({hasText:name});await card.getByRole('button',{name:'查看解析与位置'}).click();
    await page.locator('.asset-reader').waitFor();
    if(name.endsWith('xlsx')){await page.locator('.asset-reader table').waitFor();assert.match(await page.locator('.asset-reader').innerText(),/42/);}
    else await page.locator('.asset-reader img').first().waitFor();
    await page.screenshot({path:path.join(out,`${name}-${viewport.width}.png`),fullPage:true});
  }
  const raw=page.locator('.asset-card').filter({hasText:'original-only.txt'});assert.match(await raw.innerText(),/尚未读取|仅.*原件/);
  const original=await ctx.request.get(cfg.base+`/api/p33/assets/${cfg.assets.find(a=>a.filename==='synthetic.xlsx').asset_id}/original`);assert.equal(original.status(),200);
  await page.goto(cfg.base+'/#chat');await page.locator('#question').waitFor();await page.locator('#question').fill('合成迁移活动的材料费是多少？');await page.getByRole('button',{name:'发送问题',exact:true}).click();
  await page.locator('.conversation-turn .citation').first().waitFor({timeout:90000});
  const chatUrl=page.url();await page.reload();await page.locator('.conversation-turn .citation').first().waitFor();assert.equal(page.url(),chatUrl);
  await page.screenshot({path:path.join(out,`qa-${viewport.width}.png`),fullPage:true});
  // Fail one historical GET, then recover through the existing retry affordance.
  let once=true;await page.route('**/api/p33/conversations/*/turns*',async route=>{if(once){once=false;return route.fulfill({status:503,contentType:'application/json',body:'{"detail":"synthetic test failure"}'});}return route.continue();});
  await page.reload();await page.getByRole('button',{name:'重新读取',exact:true}).waitFor();await page.getByRole('button',{name:'重新读取',exact:true}).click();await page.locator('.conversation-turn .citation').first().waitFor();
  await page.unroute('**/api/p33/conversations/*/turns*');
  // A delayed old conversation may not overwrite a newly opened empty one.
  await page.route('**/api/p33/conversations/*/turns*',async route=>{await new Promise(r=>setTimeout(r,1400));await route.continue();});
  await page.goto(cfg.base+'/#chat/'+cfg.thread,{waitUntil:'domcontentloaded'});await page.evaluate(()=>{location.hash='#chat';});await page.locator('.chat-welcome').waitFor();await page.waitForTimeout(1800);assert.equal(await page.locator('.conversation-turn:visible').count(),0);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1),false);
  assert.deepEqual(errors,[]);
  results.push({viewport,passed:true,requests,expected_http_failure:bad.filter(x=>x.status===503).length,other_http_failures:bad.filter(x=>x.status!==503),checks:['history','source','xlsx-location','image-preview','raw-only-boundary','original','new-qa-mocked','refresh-replay','error-recovery','late-response','no-horizontal-overflow']});
  await ctx.close();
 }
} finally {await browser.close();}
await fs.writeFile(path.join(out,'browser-result.json'),JSON.stringify({passed:true,model_transport:'synthetic mock',results},null,2));
console.log(JSON.stringify({passed:true,viewports:results.length}));
