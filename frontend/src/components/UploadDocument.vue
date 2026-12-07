<script setup>
import { nextTick, onBeforeUnmount, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import PdfPages from './PdfPages.vue'
import { fileUrl, validPages, importRequest, readSearch, setAgentDocumentConsent } from '../api'

const file = ref(null), title = ref(''), preview = ref(null), result = ref(null)
const error = ref(''), busy = ref(false), stage = ref(''), uncertain = ref(false), dragging = ref(false)
const allowExternalAI = ref(false), consentState = ref('未授权'), consentInfo = ref('')
const picker = ref(null), heading = ref(null), query = ref(''), searchResult = ref(null), searchError = ref(''), searchBusy = ref(false)
let controller, searchController, version = 0, searchVersion = 0
const request = (path, options = {}) => importRequest(path, { ...options, namespace: 'file-imports' })

function choose(candidate) {
  if (busy.value || preview.value || uncertain.value || !candidate) return
  error.value = ''; result.value = null; searchResult.value = null
  file.value = candidate; title.value = candidate.name.replace(/\.(txt|md|pdf)$/i, '')
  if (!/\.(txt|md|pdf)$/i.test(candidate.name)) error.value = '仅支持 .txt、.md 和文字型 .pdf。'
  else if (!candidate.size) error.value = '文件为空，请选择有正文的文件。'
  else if (candidate.size > (/\.pdf$/i.test(candidate.name) ? 5 : 1) * 1024 * 1024) error.value = '文件超过上限：PDF 最大5 MiB，文本最大1 MiB。'
}
function drop(event) {
  dragging.value = false
  if (event.dataTransfer.files.length !== 1) { error.value = '请每次选择一个文字文件。'; return }
  choose(event.dataTransfer.files[0])
}
async function perform(action, path, options = {}) {
  const current = ++version
  const active = controller = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), ['confirm', 'index'].includes(action) ? 600000 : 45000)
  busy.value = true; stage.value = action; error.value = ''
  try {
    const data = await request(path, { ...options, signal: active.signal })
    return current === version ? data : null
  } catch (failure) {
    if (current !== version) return null
    error.value = active.signal.reason === 'timeout' ? '等待超时，请重试；确认可能已保存，可重试同份确认或到资料库核对。'
      : failure instanceof TypeError ? '连接失败，请检查服务后重试；同份确认不会重复新增。' : failure.message
    if (action === 'confirm') {
      uncertain.value = !failure.code
      if (failure.code === 'preview_expired') preview.value = null
    }
    return null
  } finally {
    clearTimeout(timeout)
    if (current === version) { busy.value = false; stage.value = '' }
  }
}
async function extract() {
  if (busy.value || preview.value || !file.value) return
  if (!/\.(txt|md|pdf)$/i.test(file.value.name) || !file.value.size || file.value.size > (/\.pdf$/i.test(file.value.name) ? 5 : 1) * 1024 * 1024) { choose(file.value); return }
  const path = 'preview?' + new URLSearchParams({ filename: file.value.name, title: title.value.trim() })
  const data = await perform('preview', path, { file: file.value })
  if (!data) return
  if (!/^[a-f0-9]{32}$/.test(data.preview_id) || !data.body || !data.title || data.source_kind !== 'file'
    || data.url !== null || data.published_at !== null || data.file_name !== file.value.name || data.file_size !== file.value.size
    || !/^[a-f0-9]{64}$/.test(data.file_sha256) || !/^[a-f0-9]{64}$/.test(data.content_fingerprint)
    || !data.expires_at || !Array.isArray(data.warnings)
    || (/\.pdf$/i.test(file.value.name) ? !validPages(data.pages, data.body) : data.pages != null)) {
    error.value = '上传预览数据异常，请重新选择文件后重试。'; return
  }
  preview.value = data
  await nextTick(); document.getElementById('upload-preview-heading')?.focus()
}
async function confirm() {
  if (busy.value || !preview.value || result.value) return
  const data = await perform('confirm', `previews/${preview.value.preview_id}/confirm`)
  if (!data) return
  if (!['saved','saved_index_failed'].includes(data.status) || !Number.isInteger(data.document_id) || data.document_id<1
    || data.index_status !== (data.status === 'saved' ? 'ready' : 'failed')) {
    error.value = '保存结果无法确认，请重试同份确认或到资料库核对。'; uncertain.value = true; return
  }
  result.value = data; uncertain.value = false
  if (allowExternalAI.value) await grantConsent()
  await nextTick(); heading.value?.focus()
}
async function grantConsent() {
  if (!result.value || busy.value || !preview.value) return
  stage.value = 'consent'; busy.value = true
  try {
    const approved = await setAgentDocumentConsent(result.value.document_id, preview.value.content_fingerprint, true)
    consentState.value = '已授权'; consentInfo.value = approved.semantic_index?.status === 'ready' ? 'Embedding已就绪' : 'Embedding暂不可用，当前仍可使用本地关键词检索'
  } catch (failure) { consentState.value = '未授权'; consentInfo.value = failure.message }
  finally { busy.value = false; stage.value = '' }
}
async function revokeConsent() {
  if (!result.value || busy.value || consentState.value !== '已授权') return
  busy.value = true; stage.value = 'consent'
  try {
    await setAgentDocumentConsent(result.value.document_id, preview.value.content_fingerprint, false)
    consentState.value = '已撤销'; consentInfo.value = '后续问答不再向模型或Embedding发送本资料；本机原件和索引仍保留。'
  } catch (failure) { consentInfo.value = failure.message }
  finally { busy.value = false; stage.value = '' }
}
async function discard() {
  if (busy.value || uncertain.value) return
  const old = preview.value; preview.value = null; error.value = ''
  if (old && !result.value) await request(`previews/${old.preview_id}`, { method: 'DELETE' }).catch(() => {})
}
async function cancel() {
  if (busy.value) return
  await discard(); window.location.hash = '#materials'
}
async function retryIndex() {
  if (busy.value || !result.value) return
  const data = await perform('index', `documents/${result.value.document_id}/retry-index`)
  if (data) result.value = data
}
async function verifySearch() {
  if (searchBusy.value || !query.value.trim()) return
  const current = ++searchVersion, active = searchController = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), 10000)
  searchBusy.value = true; searchError.value = ''; searchResult.value = null
  try { const data = await readSearch(query.value.trim(), active.signal); if (current === searchVersion) searchResult.value = data }
  catch (failure) { if (current === searchVersion) searchError.value = active.signal.reason === 'timeout' ? '检索超时，请重试。' : failure.message }
  finally { clearTimeout(timeout); if (current === searchVersion) searchBusy.value = false }
}
onBeforeUnmount(() => {
  version++; searchVersion++; controller?.abort(); searchController?.abort()
  if (preview.value && !result.value && stage.value !== 'confirm' && !uncertain.value) request(`previews/${preview.value.preview_id}`, { method: 'DELETE' }).catch(() => {})
})
</script>

<template>
  <section class="admin-content upload-document" aria-labelledby="upload-heading">
    <div class="page-heading row space-between"><div><h1 id="upload-heading" ref="heading" tabindex="-1">{{ result ? '文档收录结果' : '上传公开文档' }}</h1><p>{{ result ? '核对原件、正文与检索状态' : '选择 TXT、Markdown 或文字型 PDF，预览核对后再收录' }}</p></div><a class="button" href="#materials">返回资料库</a></div>
    <div v-if="error" class="notice error import-notice" role="alert"><div><strong>本次操作未能完成</strong><p>{{ error }}</p></div></div>
    <form v-if="!result" @submit.prevent="extract">
      <div class="upload-zone" :class="{ dragging }" @dragover.prevent="dragging = true" @dragleave="dragging = false" @drop.prevent="drop">
        <input id="upload-file" ref="picker" type="file" accept=".txt,.md,.pdf" aria-label="选择学校公开资料" :disabled="busy || Boolean(preview) || uncertain" @change="choose($event.target.files[0])">
        <AppIcon name="file" /><div><h2>{{ file?.name || '选择文件或拖到这里' }}</h2><p>文本：UTF-8／BOM、1 MiB；PDF：5 MiB、50页；正文最多十万字符</p></div><button type="button" class="btn" :disabled="busy || Boolean(preview) || uncertain" @click="picker?.click()">选择文件</button>
      </div>
      <label class="field" for="upload-title"><span>资料标题</span><input id="upload-title" v-model="title" maxlength="200" required :disabled="busy || Boolean(preview) || uncertain" placeholder="填写便于检索的标题"></label>
      <p class="muted file-origin-note">标记为上传资料，发布日期留空；同名文件独立保存，不覆盖已有资料。Markdown 以纯文本预览和检索。</p>
      <button v-if="!preview" type="submit" class="btn primary" :disabled="busy || !file || !title.trim()">{{ stage === 'preview' ? '正在读取…' : '读取并预览' }}</button>
    </form>
    <p v-if="busy" class="panel import-notice" role="status">{{ stage === 'preview' ? '正在读取文字，请稍候…' : stage === 'index' ? '正在重新建立索引…' : '正在保存原件、正文并建立索引，请勿重复提交…' }}</p>
    <section v-if="preview && !result" class="panel upload-preview" aria-labelledby="upload-preview-heading">
      <div class="row space-between"><h2 id="upload-preview-heading" tabindex="-1">正文预览</h2><span class="badge">上传资料</span></div>
      <dl class="material-metadata"><div><dt>资料标题</dt><dd>{{ preview.title }}</dd></div><div><dt>原件文件名</dt><dd>{{ preview.file_name }} · {{ preview.file_size }} 字节</dd></div><div><dt>发布日期</dt><dd>未提供（留空）</dd></div></dl>
      <PdfPages v-if="preview.pages" :pages="preview.pages" />
      <div v-else class="preview-box import-preview-body upload-preview-body" tabindex="0" aria-label="提取正文">{{ preview.body }}</div>
      <p v-for="warning in preview.warnings" :key="warning" class="muted">{{ warning }}</p><p class="muted">请核对全文后确认；当前尚未写入正式资料。预览十五分钟内有效，确认前刷新或重启需重新上传。</p>
      <label class="muted"><input v-model="allowExternalAI" type="checkbox" :disabled="busy"> 若该资料已获准外发，勾选后允许百炼Embedding及问答模型接收本资料的必要片段；取消勾选时，Agent不会把文件内容发送给外部服务。</label>
      <div class="form-footer"><button type="button" class="btn" :disabled="busy || uncertain" @click="discard">放弃预览，重新选择</button><button type="button" class="btn primary" :disabled="busy" @click="confirm">{{ stage === 'confirm' ? '正在收录…' : uncertain ? '重试同份确认' : '确认收录' }}</button></div>
    </section>
    <div v-if="result" class="import-result">
      <div class="notice import-notice" :class="result.index_status === 'failed' ? 'warning' : 'success'" role="status"><div><strong>{{ result.index_status === 'failed' ? '原件和正文已保存，但暂不可检索' : '文档已收录，可以检索' }}</strong><p>{{ result.message }}</p></div></div>
      <p class="muted">外部AI使用：{{ consentState }}{{ consentInfo ? ` · ${consentInfo}` : '' }} <button v-if="consentState === '未授权'" type="button" class="btn" :disabled="busy" @click="grantConsent">授权此资料用于AI问答</button><button v-if="consentState === '已授权'" type="button" class="btn" :disabled="busy" @click="revokeConsent">撤销授权</button></p>
      <div class="actions"><a class="button primary" :href="`#materials/${result.document_id}`">查看资料详情</a><a class="button" :href="`/api/documents/${result.document_id}/original`" download>下载原件</a><a class="button" href="#materials">查看资料库</a><button v-if="result.index_status === 'failed'" type="button" class="btn" :disabled="busy" @click="retryIndex">重试建立索引</button></div>
      <p v-if="result.index_status === 'failed'" class="muted file-origin-note">请先重试建立索引；也可在后端运行 .\.venv\Scripts\python.exe retrieval.py rebuild。无需重新上传。</p>
      <section v-if="result.index_status === 'ready'" class="panel import-search" aria-labelledby="upload-search-heading"><h2 id="upload-search-heading">核对检索结果</h2><p class="muted">输入正文关键词查看依据，此处不生成回答。</p><form class="row" @submit.prevent="verifySearch"><label class="field" for="upload-search"><span>检索关键词</span><input id="upload-search" v-model="query" required maxlength="1000" placeholder="输入正文关键词"></label><button type="submit" class="btn" :disabled="searchBusy || !query.trim()">{{ searchBusy ? '检索中…' : '检索资料' }}</button></form><p v-if="searchError" role="alert">{{ searchError }}</p><div v-if="searchResult"><p role="status">{{ searchResult.message }}</p><article v-for="hit in searchResult.hits" :key="hit.chunk_id" class="source-card"><h3><a :href="`#materials/${hit.document_id}`">{{ hit.title }}</a></h3><p class="source-meta">{{ hit.source_kind === 'file' ? `上传资料 · ${hit.file_name}` : '官方网页' }} · {{ hit.locator }}</p><p v-if="hit.context" class="source-meta">所属上文（原文）：{{ hit.context }}</p><p class="faq-excerpt">{{ hit.excerpt }}</p><a v-if="fileUrl(hit)" :href="fileUrl(hit)" download>下载原件</a></article></div></section>
    </div>
    <div v-if="!result" class="form-footer"><button type="button" class="btn" :disabled="busy" @click="cancel">{{ uncertain ? '返回资料库核对' : '取消，不收录' }}</button></div>
  </section>
</template>
