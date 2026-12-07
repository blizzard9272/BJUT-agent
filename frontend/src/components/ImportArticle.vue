<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { documentUrl, importRequest, readSearch } from '../api'

const url = ref('')
const preview = ref(null)
const result = ref(null)
const error = ref('')
const duplicateId = ref(null)
const busy = ref(false)
const stage = ref('')
const heading = ref(null)
const query = ref('')
const searchResult = ref(null)
const searchError = ref('')
const searchBusy = ref(false)
const confirmUncertain = ref(false)
let controller, searchController, version = 0, searchVersion = 0
const canConfirm = computed(() => preview.value && !result.value && !busy.value)

async function request(action, path, body) {
  const current = ++version
  controller?.abort()
  const active = controller = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), ['confirm', 'index'].includes(action) ? 600000 : 45000)
  busy.value = true; stage.value = action; error.value = ''; duplicateId.value = null
  try {
    const data = await importRequest(path, { body, signal: active.signal })
    if (current !== version) return null
    return data
  } catch (failure) {
    if (current !== version) return null
    error.value = active.signal.reason === 'timeout' ? '等待超时，请重试。确认请求可能已保存，可查看资料列表核对，或重试同一确认。' : failure instanceof TypeError ? '连接失败，请检查服务后重试。确认请求可能已保存，重试同一确认不会重复新增。' : failure.message
    duplicateId.value = failure.documentId || null
    if (action === 'confirm') {
      confirmUncertain.value = !failure.code
      if (failure.code === 'preview_expired') preview.value = null
    }
    return null
  } finally {
    clearTimeout(timeout)
    if (current === version) { busy.value = false; stage.value = '' }
  }
}
function validatePreview(data) {
  return data && /^[a-f0-9]{32}$/.test(data.preview_id) && data.title && typeof data.body === 'string' && data.body
    && documentUrl(data.url) && Array.isArray(data.warnings) && data.content_fingerprint && data.expires_at
}
async function extract() {
  if (busy.value || !url.value.trim()) return
  if (preview.value) await discard()
  result.value = null; confirmUncertain.value = false; searchResult.value = null
  const data = await request('extract', 'preview', { url: url.value.trim() })
  if (!data) return
  if (!validatePreview(data)) { error.value = '预览数据格式异常，请重新提取。'; return }
  preview.value = data
  await nextTick(); document.getElementById('import-preview-heading')?.focus()
}
async function confirm() {
  if (!canConfirm.value) return
  const data = await request('confirm', `previews/${preview.value.preview_id}/confirm`)
  if (!data) return
  if (!['saved', 'saved_index_failed', 'already_exists'].includes(data.status) || !Number.isInteger(data.document_id)) {
    error.value = '保存结果暂时无法确认，请查看资料列表后再重试同一确认。'; confirmUncertain.value = true; return
  }
  result.value = data; confirmUncertain.value = false
  await nextTick(); heading.value?.focus()
}
async function retryIndex() {
  if (busy.value || !result.value) return
  const data = await request('index', `documents/${result.value.document_id}/retry-index`)
  if (data) result.value = data
}
async function discard() {
  const current = preview.value
  preview.value = null
  if (current && !result.value && !confirmUncertain.value) {
    try { await importRequest(`previews/${current.preview_id}`, { method: 'DELETE' }) } catch { /* Server preview expires; no document was confirmed. */ }
  }
}
async function cancel() {
  if (busy.value) return
  await discard()
  window.location.hash = '#materials'
}
async function verifySearch() {
  if (searchBusy.value || !query.value.trim()) return
  const current = ++searchVersion
  const active = searchController = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), 10000)
  searchBusy.value = true; searchError.value = ''; searchResult.value = null
  try {
    const data = await readSearch(query.value.trim(), active.signal)
    if (current === searchVersion) searchResult.value = data
  } catch (failure) {
    if (current === searchVersion) searchError.value = active.signal.reason === 'timeout' ? '检索超时，请重试。' : failure instanceof TypeError ? '检索连接失败，请重试。' : failure.message
  } finally { clearTimeout(timeout); if (current === searchVersion) searchBusy.value = false }
}
onBeforeUnmount(() => {
  version++; searchVersion++; controller?.abort(); searchController?.abort()
  if (preview.value && !result.value && stage.value !== 'confirm' && !confirmUncertain.value) {
    importRequest(`previews/${preview.value.preview_id}`, { method: 'DELETE' }).catch(() => {})
  }
})
</script>

<template>
  <section class="admin-content import-article" aria-labelledby="import-heading">
    <div class="page-heading row space-between"><div><h1 id="import-heading" ref="heading" tabindex="-1">{{ result ? '官网资料收录结果' : '添加官网资料' }}</h1><p>{{ result ? '核对保存与检索状态' : '填写公开链接，提取后预览，再确认收录' }}</p></div><a class="button" href="#materials">返回资料库</a></div>
    <div v-if="!result" class="steps" aria-label="导入进度"><span class="step" :class="{ active: !preview }">1 填写链接</span><span class="step" :class="{ active: preview }">2 预览核对</span><span class="step">3 确认收录</span></div>
    <div v-if="error" class="notice error import-notice" role="alert"><div><strong>本次操作未能完成</strong><p>{{ error }}</p><a v-if="duplicateId" class="button" :href="`#materials/${duplicateId}`">查看已有资料</a></div></div>
    <form v-if="!result" @submit.prevent="extract">
      <div class="import-entry"><label class="field" for="source-url"><span>官方公开链接</span><input id="source-url" v-model="url" type="url" maxlength="2048" required placeholder="https://…bjut.edu.cn/info/…" :disabled="busy || Boolean(preview)"><small>仅支持学校官网及其子域的公开文章；不读取内网、认证页面或附件。</small></label><button type="submit" class="btn primary" :disabled="busy || !url.trim() || Boolean(preview)">{{ stage === 'extract' ? '正在提取…' : '提取正文' }}</button></div>
    </form>
    <p v-if="busy" class="panel import-notice" role="status">{{ stage === 'extract' ? '正在读取官网正文，请稍候…' : stage === 'index' ? '正在重新建立检索索引…' : '正在保存并建立索引，请勿重复提交…' }}</p>
    <section v-if="preview && !result" class="panel import-preview" aria-labelledby="import-preview-heading">
      <div class="row space-between"><h2 id="import-preview-heading" tabindex="-1">正文预览</h2><span class="badge warning">待核对</span></div>
      <div v-for="warning in preview.warnings" :key="warning" class="notice warning import-notice"><p>{{ warning }}</p></div>
      <dl class="material-metadata"><div><dt>资料标题</dt><dd>{{ preview.title }}</dd></div><div><dt>发布日期</dt><dd>{{ preview.published_at || '未提供（留空）' }}</dd></div><div><dt>最终来源 URL</dt><dd><a :href="documentUrl(preview.url)" target="_blank" rel="noopener noreferrer">{{ preview.url }}</a></dd></div></dl>
      <div class="preview-box import-preview-body" tabindex="0" aria-label="提取正文">{{ preview.body }}</div><p class="muted">请核对标题、正文、日期与适用范围。确认后保存当前预览；图片与附件内容请到原文核对。预览十五分钟内有效，刷新页面或服务重启后请重新提取。</p>
      <div class="form-footer"><button type="button" class="btn" :disabled="busy || confirmUncertain" @click="discard">放弃预览，重新填写</button><button type="button" class="btn primary" :disabled="!canConfirm" @click="confirm">{{ stage === 'confirm' ? '正在收录…' : confirmUncertain ? '重试同一确认' : '确认收录' }}</button></div>
    </section>
    <div v-if="result" class="import-result">
      <div class="notice import-notice" :class="result.index_status === 'failed' ? 'warning' : 'success'" role="status"><div><strong>{{ result.status === 'saved_index_failed' ? '已保存，但暂不可检索' : result.status === 'already_exists' ? '资料已存在' : '资料已收录，可以检索' }}</strong><p>{{ result.message }}</p></div></div>
      <div class="actions"><a class="button primary" :href="`#materials/${result.document_id}`">查看资料详情</a><a class="button" href="#materials">查看资料库</a><a v-if="preview" class="button" :href="documentUrl(preview.url)" target="_blank" rel="noopener noreferrer">打开官方原文</a><button v-if="result.index_status === 'failed'" type="button" class="btn" :disabled="busy" @click="retryIndex">重试建立索引</button></div>
      <p v-if="result.index_status === 'failed'" class="muted import-notice">也可在后端目录运行 .\.venv\Scripts\python.exe retrieval.py rebuild；成功后再检索，无需重新导入。</p>
      <section v-if="result.index_status === 'ready'" class="panel import-search" aria-labelledby="import-search-heading"><h2 id="import-search-heading">核对检索结果</h2><p class="muted">输入正文中的关键词，查看资料依据；此处不生成回答。</p><form class="row" @submit.prevent="verifySearch"><label class="field" for="import-search"><span>检索关键词</span><input id="import-search" v-model="query" maxlength="1000" required placeholder="输入正文关键词"></label><button type="submit" class="btn" :disabled="searchBusy || !query.trim()">{{ searchBusy ? '检索中…' : '检索资料' }}</button></form><p v-if="searchError" role="alert">{{ searchError }}</p><div v-if="searchResult"><p role="status">{{ searchResult.message }}</p><article v-for="hit in searchResult.hits" :key="hit.chunk_id" class="source-card"><h3><a :href="`#materials/${hit.document_id}`">{{ hit.title }}</a></h3><p class="source-meta">{{ hit.locator }}</p><p v-if="hit.context" class="source-meta">所属上文（原文）：{{ hit.context }}</p><p class="faq-excerpt">{{ hit.excerpt }}</p></article></div></section>
    </div>
    <div v-if="!result" class="form-footer"><button type="button" class="btn" :disabled="busy" @click="cancel">{{ confirmUncertain ? '返回资料库核对' : '取消，不收录' }}</button></div>
  </section>
</template>
