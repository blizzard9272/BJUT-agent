import test from 'node:test';
import assert from 'node:assert/strict';
import { boundedAssetDownload, scanContentAssets } from '../src/content-assets.mjs';
import { scanNoticeDetailDom } from '../src/script-notice-entry.mjs';
import { chromium } from 'playwright';
const response=(status,headers,raw=Buffer.from('PDF'))=>({status:()=>status,headers:()=>headers,ok:()=>status===200,body:async()=>raw,dispose:async()=>{}});
test('blocked destination is never fetched',async()=>{
  let called=0;await assert.rejects(boundedAssetDownload({context:{request:{get:async()=>{called++}}},url:'https://blocked.bjut.edu.cn/a.pdf',authorize:async()=>({approved:false}),charge:async()=>{}}),e=>e.code==='unverified_destination_blocked');assert.equal(called,0);
});
test('redirect authorizes new destination before request',async()=>{
  const seen=[],fetched=[];await assert.rejects(boundedAssetDownload({context:{request:{head:async u=>{fetched.push(u);return response(302,{location:'https://blocked.bjut.edu.cn/b.pdf'})},get:async()=>assert.fail('GET must not precede destination validation')}},url:'https://allowed.bjut.edu.cn/a.pdf',authorize:async u=>{seen.push(u);return {approved:seen.length===1}},charge:async()=>{}}),e=>e.code==='unverified_destination_blocked');assert.equal(fetched.length,1);assert.equal(seen.length,2);
});
test('missing length, oversized length and login HTML fail closed',async()=>{
  for(const [headers,raw,code] of [[{},Buffer.from('x'),'asset_length_unknown'],[{'content-length':'99999999'},Buffer.from('x'),'asset_size_limit'],[{'content-length':'6','content-type':'text/html'},Buffer.from('<html>'),'asset_download_is_html']]){
    let charged=0;await assert.rejects(boundedAssetDownload({context:{request:{head:async()=>response(200,headers),get:async()=>response(200,headers,raw)}},url:'https://a.bjut.edu.cn/a.pdf',authorize:async()=>({approved:true}),charge:async()=>{charged++}}),e=>e.code===code);assert.equal(charged,code==='asset_download_is_html'?2:1);
  }
});
test('download keeps exact original bytes and disposes response',async()=>{
  const raw=Buffer.from([0,255,17]);let disposed=false;
  const res=response(200,{'content-length':'3'},raw);res.dispose=async()=>{disposed=true};
  const out=await boundedAssetDownload({context:{request:{head:async()=>response(200,{'content-length':'3'}),get:async(url,options)=>{assert.equal(options.headers['Accept-Encoding'],'identity');return res}}},url:'https://a.bjut.edu.cn/a.pdf',authorize:async()=>({approved:true}),charge:async()=>{}});
  assert.deepEqual(Buffer.from(out.bytes,'base64'),raw);assert.ok(disposed);
});

test('known oversized resource is rejected before starting GET',async()=>{
 let gets=0,charges=0;
 await assert.rejects(boundedAssetDownload({context:{request:{head:async()=>response(200,{'content-length':'33554433'}),get:async()=>{gets++;throw new Error('must not download')}}},url:'https://a.bjut.edu.cn/a.xls',authorize:async()=>({approved:true}),charge:async()=>{charges++}}),e=>e.code==='asset_size_limit');
 assert.equal(gets,0);assert.equal(charges,1);
});
test('short image-only notice and every resource survive DOM inventory',async()=>{
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();await page.route('**/*',route=>route.abort());
    await page.setContent('<nav>这是合成导航</nav><article><h2>合成图片通知</h2><p>发布部门：测试</p>'+Array.from({length:5},(_,i)=>`<img src="https://example.bjut.edu.cn/${i}.png">`).join('')+'<a href="https://example.bjut.edu.cn/a.docx">附件.docx</a><table><tr><td rowspan="2">合并</td><td>甲</td></tr><tr><td>乙</td></tr></table></article>');
    const detail=await page.evaluate(scanNoticeDetailDom,{expectedTitle:'合成图片通知'});assert.ok(detail.valid);
    const inventory=await page.evaluate(scanContentAssets,{expectedTitle:'合成图片通知',referenceBody:detail.body});
    assert.equal(inventory.complete,true);assert.equal(inventory.items.filter(i=>i.kind==='image').length,5);
    assert.equal(inventory.items.filter(i=>i.kind==='html_table').length,1);assert.equal(inventory.items.filter(i=>i.kind==='file').length,1);
  } finally {await browser.close()}
});
