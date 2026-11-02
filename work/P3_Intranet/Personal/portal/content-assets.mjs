// Pure DOM inventory, evaluated only inside the selected authorized notice frame.
export function scanContentAssets({ expectedTitle, referenceBody }) {
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const nodes = [], roots = [document], seen = new Set();
  while (roots.length && nodes.length < 18000) {
    const root = roots.shift();
    for (const node of root.querySelectorAll('*')) {
      if (seen.has(node)) continue;
      seen.add(node); nodes.push(node); if (node.shadowRoot) roots.push(node.shadowRoot);
      if (nodes.length >= 18000) break;
    }
  }
  const text = clean(referenceBody);
  const root = nodes.find(node => text && clean(node.innerText) === text && text.includes(clean(expectedTitle)));
  if (!root) return { items: [], complete: false, reason: 'asset_content_root_unconfirmed' };
  const elements = [];
  const visit = node => { elements.push(node); for (const child of node.children || []) visit(child); if (node.shadowRoot) for (const child of node.shadowRoot.children) visit(child) };
  visit(root);
  const items = [], urls = new Set();
  const allowed = /\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|jpe?g|png|gif|webp|svg|mp[34]|wav)(?=$|[?#])/i;
  const add = (raw, kind, name, location) => {
    if (!raw) return;
    if (/^data:image\/(png|jpeg);base64,/i.test(raw)) {
      const parts = raw.split(',');
      if (parts[1].length <= 7 * 1024 * 1024) items.push({ kind: 'inline_image', name: name + (/^data:image\/png/i.test(raw) ? '.png' : '.jpg'), bytes: parts[1], location });
      return;
    }
    let url; try { url = new URL(raw, document.baseURI).href } catch { return }
    if (!/^https:/i.test(url) || urls.has(url)) return;
    urls.add(url); items.push({ kind, url, name, location });
  };
  let image = 0, table = 0, link = 0;
  for (const node of elements) {
    const tag = node.tagName.toLowerCase();
    if (tag === 'table') {
      table++; if (node.outerHTML.length <= 200000) items.push({ kind: 'html_table', name: `正文表格-${table}.html`, html: node.outerHTML, location: `正文表格${table}` });
    } else if (tag === 'img') {
      image++;
      const raw = node.currentSrc || node.getAttribute('data-src') || node.getAttribute('data-original') || node.getAttribute('src');
      let suffix = ''; try { suffix = new URL(raw, document.baseURI).pathname.match(/\.[a-z0-9]{2,5}$/i)?.[0] || '' } catch {}
      add(raw, 'image', `正文图片-${image}${suffix}`, `正文图片${image}`);
    } else if (tag === 'a') {
      const raw = node.getAttribute('href'), name = clean(node.innerText || node.getAttribute('title'));
      if (raw && (allowed.test(raw) || allowed.test(name) || node.hasAttribute('download'))) add(raw, 'file', name || `附件-${++link}`, `正文链接${link + 1}`);
    } else if (['iframe', 'object', 'embed', 'video', 'audio'].includes(tag)) {
      add(node.getAttribute('src') || node.getAttribute('data'), 'embedded', clean(node.getAttribute('title')) || `嵌入资源-${tag}`, tag);
    }
  }
  return { items: items.slice(0, 100), complete: nodes.length < 18000 && items.length <= 100,
           discovered_count: items.length, reason: items.length > 100 ? 'asset_inventory_limit' : null };
}

// Downloads still go through the browser context's original authenticated proxy.
// APIRequestContext does not inherit page.route, so each redirect and byte limit is checked here.
export async function boundedAssetDownload({ context, url, authorize, charge, maximum = 32 * 1024 * 1024 }) {
  let current = url;
  for (let redirect = 0; redirect <= 3; redirect++) {
    const decision = await authorize(current);
    if (!decision.approved) throw Object.assign(new Error('unavailable'), { code: 'unverified_destination_blocked' });
    // APIRequestContext buffers a GET response before returning it. Check the
    // declared size with HEAD first, so known oversized originals never start
    // a GET. Recheck the actual GET headers/bytes as well.
    await charge();
    const head = await context.request.head(current, { maxRedirects: 0, maxRetries: 0, timeout: 15000,
      headers: { 'Accept-Encoding': 'identity' } });
    try {
      const headers = head.headers();
      if ([301,302,303,307,308].includes(head.status())) {
        if (!headers.location || redirect === 3) throw Object.assign(new Error('unavailable'), { code: 'asset_redirect_limit' });
        current = new URL(headers.location,current).href;continue;
      }
      if (!head.ok()) throw Object.assign(new Error('unavailable'), { code: 'portal_http_rejected' });
      const length=Number(headers['content-length']);
      if (!Number.isSafeInteger(length) || length<=0) throw Object.assign(new Error('unavailable'), { code: 'asset_length_unknown' });
      if (length>maximum) throw Object.assign(new Error('unavailable'), { code: 'asset_size_limit' });
    } finally { await head.dispose(); }
    await charge();
    const response = await context.request.get(current, { maxRedirects: 0, maxRetries: 0, timeout: 15000,
      // Playwright decodes gzip bodies; request identity bytes so Content-Length
      // describes the original being stored, including IIS-compressed XLS files.
      headers: { 'Accept-Encoding': 'identity' } });
    try {
      const headers = response.headers();
      if ([301, 302, 303, 307, 308].includes(response.status())) {
        if (!headers.location || redirect === 3) throw Object.assign(new Error('unavailable'), { code: 'asset_redirect_limit' });
        current = new URL(headers.location, current).href; continue;
      }
      if (!response.ok()) throw Object.assign(new Error('unavailable'), { code: 'portal_http_rejected' });
      const length = Number(headers['content-length']);
      if (!Number.isSafeInteger(length) || length <= 0) throw Object.assign(new Error('unavailable'), { code: 'asset_length_unknown' });
      if (length > maximum) throw Object.assign(new Error('unavailable'), { code: 'asset_size_limit' });
      const raw = await response.body();
      if (raw.length !== length || raw.length > maximum) throw Object.assign(new Error('unavailable'), { code: 'asset_size_limit' });
      if (/text\/html/i.test(headers['content-type'] || '') || /^\s*<(?:!doctype|html)/i.test(raw.subarray(0, 100).toString())) throw Object.assign(new Error('unavailable'), { code: 'asset_download_is_html' });
      return { bytes: raw.toString('base64'), size: raw.length, content_type: headers['content-type'] || null };
    } finally { await response.dispose(); }
  }
  throw Object.assign(new Error('unavailable'), { code: 'asset_redirect_limit' });
}
