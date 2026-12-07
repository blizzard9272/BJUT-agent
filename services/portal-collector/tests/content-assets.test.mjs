import test from 'node:test';
import assert from 'node:assert/strict';
import { boundedAssetDownload, scanContentAssets } from '../src/content-assets.mjs';
import { evaluateCampusImageDestination } from '../src/destination-policy.mjs';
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

test('requireImage rejects non-image content types and accepts jpeg/octet-stream', async () => {
  for (const [headers, raw, code] of [
    [{ 'content-length': '4', 'content-type': 'image/svg+xml' }, Buffer.from('<svg/>'), 'asset_download_not_image'],
    [{ 'content-length': '4', 'content-type': 'application/pdf' }, Buffer.from('%PDF'), 'asset_download_not_image'],
  ]) {
    await assert.rejects(boundedAssetDownload({
      context: { request: { head: async () => response(200, headers), get: async () => response(200, headers, raw) } },
      url: 'https://a.bjut.edu.cn/download?id=1',
      authorize: async () => ({ approved: true }),
      charge: async () => {},
      requireImage: true,
    }), e => e.code === code);
  }
  const okRes = await boundedAssetDownload({
    context: {
      request: {
        head: async () => response(200, { 'content-length': '3', 'content-type': 'image/jpeg' }),
        get: async () => response(200, { 'content-length': '3', 'content-type': 'image/jpeg' }, Buffer.from([1, 2, 3])),
      },
    },
    url: 'https://a.bjut.edu.cn/download?id=2',
    authorize: async () => ({ approved: true }),
    charge: async () => {},
    requireImage: true,
  });
  assert.equal(okRes.content_type, 'image/jpeg');
  assert.equal(okRes.size, 3);
});

test('boundedAssetDownload preserves scope/unsafe-ip reasons and downloads campus subdomain image when approved', async () => {
  await assert.rejects(boundedAssetDownload({
    context: { request: { head: async () => assert.fail('must not request external host') } },
    url: 'https://cdn.example.com/poster.png',
    authorize: async () => evaluateCampusImageDestination({ host: 'cdn.example.com', protocol: 'https', port: 443, addresses: ['1.2.3.4'] }),
    charge: async () => {},
    requireImage: true,
  }), e => e.code === 'destination_scope_denied');

  await assert.rejects(boundedAssetDownload({
    context: { request: { head: async () => assert.fail('must not request loopback address') } },
    url: 'https://caup.bjut.edu.cn/poster.png',
    authorize: async () => evaluateCampusImageDestination({ host: 'caup.bjut.edu.cn', protocol: 'https', port: 443, addresses: ['127.0.0.1'] }),
    charge: async () => {},
    requireImage: true,
  }), e => e.code === 'destination_address_unsafe');

  const raw = Buffer.from([137, 80, 78, 71]);
  const resOk = await boundedAssetDownload({
    context: {
      request: {
        head: async () => response(200, { 'content-length': String(raw.length), 'content-type': 'image/png' }),
        get: async () => response(200, { 'content-length': String(raw.length), 'content-type': 'image/png' }, raw),
      },
    },
    url: 'https://caup.bjut.edu.cn/uploads/poster.png',
    authorize: async () => evaluateCampusImageDestination({ host: 'caup.bjut.edu.cn', protocol: 'https', port: 443, addresses: ['172.21.96.18'] }),
    charge: async () => {},
    requireImage: true,
  });
  assert.deepEqual(Buffer.from(resOk.bytes, 'base64'), raw);
});

test('scanContentAssets captures DOM anchors, skips small icons/chrome, and handles extensionless URLs', async () => {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' });
  try {
    const page = await browser.newPage();
    await page.route('**/*', route => route.abort());
    await page.setContent(`
      <header><img src="https://example.bjut.edu.cn/header-logo.png"></header>
      <article>
        <h2>合成图文通知</h2>
        <p>发布部门：党委宣传部</p>
        <p>第一段介绍校园开放日活动整体安排与参观路线。</p>
        <img src="https://example.bjut.edu.cn/icons/badge.png" width="32" height="32">
        <img src="https://example.bjut.edu.cn/divider.svg">
        <figure>
          <img src="https://example.bjut.edu.cn/system/download.jsp?id=101" alt="开放日主会场">
          <figcaption>图1 开放日主会场现场照片</figcaption>
        </figure>
        <p>第二段说明学院实验室参观预约方式。</p>
        <img src="https://example.bjut.edu.cn/media/photo?seq=2" width="800" height="600">
        <p>第三段提示注意事项。</p>
      </article>
      <footer><img src="https://example.bjut.edu.cn/footer-qr.png"></footer>
    `);
    const detail = await page.evaluate(scanNoticeDetailDom, { expectedTitle: '合成图文通知' });
    assert.ok(detail.valid);
    const inventory = await page.evaluate(scanContentAssets, { expectedTitle: '合成图文通知', referenceBody: detail.body });
    const images = inventory.items.filter(item => item.kind === 'image');
    assert.equal(images.length, 2);
    assert.equal(images[0].asset_role, 'article_media');
    assert.equal(images[0].display_order, 0);
    assert.ok(!images[0].name.endsWith('.jsp'));
    assert.equal(images[0].anchor.alt, '开放日主会场');
    assert.equal(images[0].anchor.caption, '图1 开放日主会场现场照片');
    assert.match(images[0].anchor.prev_text, /第一段介绍校园开放日活动整体安排与参观路线/);
    assert.match(images[0].anchor.next_text, /第二段说明学院实验室参观预约方式/);
    assert.equal(images[1].display_order, 1);
    assert.equal(images[1].anchor.dom_width, 800);
    assert.equal(images[1].anchor.dom_height, 600);
    assert.match(images[1].anchor.prev_text, /第二段说明学院实验室参观预约方式/);
    assert.match(images[1].anchor.next_text, /第三段提示注意事项/);
  } finally {
    await browser.close();
  }
});
