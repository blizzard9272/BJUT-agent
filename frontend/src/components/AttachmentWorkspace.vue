<script setup>
import { computed, ref, watch, onBeforeUnmount, nextTick } from 'vue'
import AttachmentEvidence from './AttachmentEvidence.vue'
const props = defineProps({ documentId: Number, fingerprint: String, route: String })
const rows = ref([]), loading = ref(false), busy = ref(false), error = ref(''), notice = ref('')
const visibleRows = computed(() => rows.value.filter(row => row.asset_role !== 'article_media' || (row.blocks && row.blocks.length > 0)))
const selected = ref(null), content = ref(null), selectedBlock = ref(''), history = ref([]), uploadInput = ref(null)
const reader=ref(null)
let timer, generation = 0, replacement = null
const names = { original_only: '原件已收录，内容未解析', discovered: '待获取原件', permission_required: '来源待核验', media_ready: '正文配图（可在「配图审核与绑定」管理）', queued: '等待处理', running: '正在解析', indexing: '正在准备检索', ready: '可用于问答', partial: '部分内容可用于问答', needs_review: '原件已保存，内容需核对', failed: '处理未完成', index_failed: '原件已保存，暂不可检索', interrupted: '处理已中断，可继续', stale: '通知已变化，需重新发现', unsupported:'格式暂不支持自动解析' }
async function request(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { 'X-Parent-Fingerprint': props.fingerprint || '', ...(options.headers || {}) } })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.detail?.message || data.detail || '附件操作未完成，请稍后重试。')
  return data
}
function deepLink() {
  const q = new URLSearchParams((props.route || '').split('?')[1] || '')
  const id = q.get('asset'); selectedBlock.value = q.get('block') || ''
  return /^[a-f0-9]{32}$/.test(id || '') ? id : null
}
async function load() {
  const current = ++generation; clearTimeout(timer); loading.value = true; error.value = ''
  try {
    const data = await request(`/api/p33/documents/${props.documentId}/assets`)
    if (current !== generation) return
    rows.value = data.assets
    const id = deepLink()
    if (id && rows.value.some(row => row.id === id)) await open(id)
    const active = rows.value.find(row => ['queued', 'running', 'indexing'].includes(row.status) && row.job_id)
    if (active) timer = setTimeout(() => poll(active.job_id, current), 1500)
  } catch (e) { if (current === generation) error.value = e.message }
  finally { if (current === generation) loading.value = false }
}
async function open(id) {
  selected.value = id; content.value = null; history.value = []; error.value = ''
  try {
    const versions=await request(`/api/p33/assets/${id}/versions`)
    if (selected.value !== id) return
    history.value=versions.versions
    content.value={ original_name:rows.value.find(row=>row.id===id)?.original_name || '附件', parent_title:`通知 ${props.documentId}`, version_id:versions.current_version, blocks:[] }
    const result = await request(`/api/p33/assets/${id}/blocks`)
    if (selected.value !== id) return
    content.value = result
    if (!result.blocks.some(block => block.id === selectedBlock.value)) selectedBlock.value = result.blocks[0]?.id || ''
    await nextTick();reader.value?.scrollIntoView({block:'start',behavior:'smooth'});reader.value?.focus({preventScroll:true})
  } catch (e) { error.value = e.message }
}
async function action(id, verb) {
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const result = await request(`/api/p33/assets/${id}/${verb}`, { method: 'POST' })
    if (result.job_id) {
      notice.value = '原件处理已提交；小文件解析后可用于问答，大文件仅保存供下载。'
      await load()
    } else await load()
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
async function discover() {
  busy.value = true; error.value = ''; notice.value = ''
  try { const result=await request(`/api/p33/documents/${props.documentId}/assets/discover`, { method: 'POST' }); await load(); notice.value = result.inventory_complete ? '已检查通知中的图片、表格与附件；未获取的原件会单独列出。' : '本轮已登记识别到的资源，尚未确认完整覆盖；请核对原通知。' }
  catch (e) { error.value = e.message } finally { busy.value = false }
}
async function approve(row) {
  busy.value = true; error.value = ''
  try { await request(`/api/p33/assets/${row.id}/approve`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ destination_id: row.destination.destination_id }) }); await load(); notice.value = '此来源已允许，可再点击获取并入库。' }
  catch (e) { error.value = e.message } finally { busy.value = false }
}
function chooseFile(id = null) { replacement = id; uploadInput.value?.click() }
async function upload(event) {
  const file = event.target.files?.[0]; event.target.value = ''; if (!file) return
  if (file.size > 32 * 1024 * 1024) { error.value = '原件最大32 MiB；超过5 MiB只保存原件，不解析内容。'; return }
  busy.value = true; error.value = ''
  try {
    const query = new URLSearchParams({ filename: file.name }); if (replacement) query.set('asset_id', replacement)
    await request(`/api/p33/documents/${props.documentId}/assets/import?${query}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'Idempotency-Key': crypto.randomUUID().replaceAll('-', '') }, body: file })
    notice.value = '原件已提交，正在本机保存或解析。'; await load()
  } catch (e) { error.value = e.message } finally { busy.value = false; replacement = null }
}
async function poll(id, current) {
  if (current !== generation) return
  try {
    const job = await request(`/api/p33/asset-jobs/${id}`)
    if (current !== generation) return
    if (['queued', 'running', 'indexing'].includes(job.status)) timer = setTimeout(() => poll(id, current), 1500)
    else await load()
  } catch (e) { if (current === generation) error.value = e.message }
}
watch(() => [props.documentId, props.fingerprint], () => { selected.value = null; content.value = null; load() }, { immediate: true })
watch(() => props.route, () => { const id = deepLink(); if (id && id !== selected.value) open(id) })
onBeforeUnmount(() => { generation++; clearTimeout(timer) })
</script>

<template>
  <section class="attachment-workspace" aria-labelledby="asset-heading">
    <div class="asset-heading"><div><h3 id="asset-heading">图片、表格与附件</h3><p class="source-meta">原件独立保存，并与本条通知关联。仅可靠解析内容参与问答。</p></div><div class="asset-buttons"><button type="button" class="btn" :disabled="busy || loading" @click="discover">发现图片及附件</button><button type="button" class="btn" :disabled="busy" @click="chooseFile()">上传并关联</button><button type="button" class="btn" :disabled="loading" @click="load">刷新状态</button></div></div>
    <input ref="uploadInput" type="file" accept=".pdf,.doc,.docx,.xls,.xlsx,.jpg,.jpeg,.png,.txt,.md" hidden @change="upload">
    <p v-if="error" class="asset-error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p><p v-if="loading" role="status">正在读取附件状态…</p>
    <p v-if="!loading && !visibleRows.length && !error" class="source-meta">尚未登记附件。可检查原通知，或上传本机原件并关联。</p>
    <article v-for="row in visibleRows" :key="row.id" class="asset-card">
      <div class="asset-file-heading"><span class="asset-file-type" aria-hidden="true">{{ row.original_name.split('.').pop().toUpperCase() }}</span><strong>{{ row.original_name }}</strong><span class="badge">{{ names[row.status] || row.status }}</span></div>
      <p class="source-meta">{{ row.source_mode === 'local' ? '本机提供的关联附件' : `通知内资源 · ${row.source_host}` }}</p>
      <p v-if="row.content_scope === 'unread'" class="source-meta">附件内容尚未读取，不能据此回答内部条款或数据；可依据所属通知说明用途。</p>
      <p v-if="row.message" role="status">{{ row.message }}</p><details v-if="row.warnings.length" class="asset-notes"><summary>读取说明（{{ row.warnings.length }}）</summary><p v-for="warning in row.warnings" :key="warning" class="source-meta">{{ warning }}</p></details>
      <p v-if="row.index?.vector === 'degraded'" class="source-meta" role="status">关键词索引已准备好；语义索引未完成，可显式重试。</p>
      <div class="asset-buttons">
        <button v-if="row.current_version" type="button" class="btn" @click="open(row.id)">{{ row.blocks.length ? '查看解析与位置' : '查看原件版本' }}</button>
        <a v-if="row.download_url" class="button" :href="row.download_url" download>下载原件</a>
        <details class="asset-more"><summary>更多操作</summary><div class="asset-secondary-actions"><button v-if="row.source_mode === 'portal'" type="button" class="btn" :disabled="busy" @click="action(row.id, 'verify')">核验来源</button>
        <button v-if="row.source_mode === 'portal' && !['queued','running','indexing','unsupported'].includes(row.status)" type="button" class="btn" :disabled="busy" @click="action(row.id, 'fetch')">获取并入库</button>
        <button v-if="['failed','index_failed','interrupted','needs_review'].includes(row.status) || row.index?.vector === 'degraded'" type="button" class="btn" :disabled="busy" @click="action(row.id, 'retry')">继续处理</button>
        <button v-if="row.current_version" type="button" class="btn" :disabled="busy" @click="chooseFile(row.id)">上传新版本</button>
        </div></details>
      </div>
      <div v-if="row.destination?.destination_id && !row.destination.approved" class="asset-permission">
        <p>请核对附件来源：{{ row.destination.host }} · HTTPS {{ row.destination.port }}</p><p class="source-meta">当前地址：{{ row.destination.addresses?.join('、') }}。只允许此处显示的具体目的地。</p>
        <button type="button" class="btn" :disabled="busy" @click="approve(row)">允许此附件来源</button>
      </div>
    </article>
    <section v-if="content" ref="reader" class="asset-reader" tabindex="-1" aria-label="附件原文与定位">
      <h4>{{ content.original_name }}</h4><p class="source-meta">所属通知：{{ content.parent_title }}</p>
      <p v-if="!content.blocks.length" role="status">此附件尚无可用于问答的解析内容，请下载原件查看；不在会话中展开文件正文。</p>
      <label v-if="content.blocks.length">定位位置 <select v-model="selectedBlock"><option v-for="block in content.blocks" :key="block.id" :value="block.id">{{ block.locator }}{{ block.kind === 'ocr' ? ' · '+block.text.slice(0,24) : '' }}</option></select></label>
      <template v-for="block in content.blocks" :key="block.id"><AttachmentEvidence v-if="block.id === selectedBlock" :asset-id="selected" :version-id="content.version_id" :block="block" /></template>
      <details v-if="history.length"><summary>原件版本（{{ history.length }}）</summary><ul><li v-for="version in history" :key="version.id">{{ version.id === content.version_id ? '当前版本' : '历史版本' }} · {{ version.original_name }} <a :href="`/api/p33/assets/${selected}/versions/${version.id}/original`" download>下载此版本</a></li></ul></details>
    </section>
  </section>
</template>

<style scoped>
.attachment-workspace { margin-top: 28px; border-top: 1px solid var(--line, #d8e4e5); padding-top: 22px; }
.asset-heading { display: flex; justify-content: space-between; gap: 14px; align-items: start; flex-wrap: wrap; }
h3, h4 { margin: 0 0 8px; }
.asset-buttons { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 10px; }
.asset-card, .asset-reader { border: 1px solid var(--line, #d8e4e5); border-radius: 12px; padding: 16px; margin-top: 12px; min-width: 0; overflow-wrap: anywhere; }
.badge { margin-left: 10px; }
.asset-file-heading { display:flex; align-items:center; gap:12px; }
.asset-file-heading strong { flex:1; min-width:0; font-size:14px; line-height:1.6; }
.asset-file-type { flex:none; display:grid; place-items:center; width:46px; height:50px; border:1px solid #c9dce1; border-radius:9px; background:#edf6f5; color:var(--accent); font-size:10px; font-weight:700; letter-spacing:.4px; }
.asset-card { background:var(--surface,#fff); }
.asset-card .asset-buttons { padding-top:12px; border-top:1px solid var(--border); }
.asset-notes { font-size:12px; color:var(--muted); }
.asset-more { margin:0; font-size:12px; color:var(--muted); position:relative; }
.asset-more summary { padding:10px 6px; cursor:pointer; }
.asset-secondary-actions { display:flex; flex-wrap:wrap; gap:8px; padding:10px; background:var(--soft); border-radius:8px; }
.asset-more[open] { flex-basis:100%; }
.asset-reader { background:var(--surface,#fff); padding:22px; }
.asset-reader h4 { font-size:18px; }
.asset-reader>label { display:flex; align-items:center; gap:10px; font-size:12px; color:var(--muted); }
.asset-reader>label select { flex:1; min-width:0; }
.asset-error { color: var(--danger, #a83f3f); }
.asset-permission { padding: 12px; border-radius: 8px; background: var(--soft, #f1f7f7); margin-top: 12px; }
select { max-width: 100%; padding: 8px; margin: 8px; border: 1px solid var(--line, #d8e4e5); border-radius: 7px; font: inherit; color: inherit; background: var(--surface, #fff); }
button:disabled { opacity: .55; cursor: wait; }
details { margin-top: 14px; } li { margin: 8px 0; }
@media(max-width:600px) { .asset-card,.asset-reader { padding: 12px; } .asset-buttons .btn,.asset-buttons .button { font-size: .84rem; } }
</style>
