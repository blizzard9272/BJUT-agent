<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import PdfPages from './PdfPages.vue'
import { importRequest, readSearch, validPages, fileUrl, pdfPageUrl } from '../api'

const props = defineProps({ document: { type: Object, required: true } })
const emit = defineEmits(['updated'])
const info = ref(null), preview = ref(null), result = ref(null), choosing = ref(false)
const file = ref(null), title = ref(props.document.title), picker = ref(null), comparison = ref(null)
const busy = ref(''), error = ref(''), feedback = ref(''), uncertain = ref(false)
const query = ref(''), evidence = ref(null), searchError = ref(''), searching = ref(false)
let controller, searchController, version = 0, searchVersion = 0
const needsIndex = computed(() => result.value && (result.value.bm25_status !== 'ready' || result.value.semantic_status === 'degraded'))
const changes = computed(() => {
  if (!preview.value) return []
  const a = preview.value.before, b = preview.value.after
  return [a.title !== b.title && '标题已变化', a.file_name !== b.file_name && '原件文件名已变化',
    a.file_sha256 !== b.file_sha256 && '原件字节已变化', a.body !== b.body && '正文已变化',
    format(a) !== format(b) && `格式：${format(a)} → ${format(b)}`,
    !a.pages && b.pages && `新增 ${b.pages.length} 个物理页（含空白页）`,
    a.pages && !b.pages && '清除旧 PDF 页码及对应页入口',
    a.pages && b.pages && '替换全部物理页快照，旧页码引用失效'].filter(Boolean)
})
const paragraphs = computed(() => {
  if (!preview.value) return { removed: [], added: [] }
  const a = preview.value.before.body.split(/\n\s*\n/), b = preview.value.after.body.split(/\n\s*\n/)
  function difference(left, right) {
    const counts = new Map()
    right.forEach(p => counts.set(p, (counts.get(p) || 0) + 1))
    return left.filter(p => { const n = counts.get(p) || 0; if (n) { counts.set(p, n - 1); return false }; return true })
  }
  return { removed: difference(a, b), added: difference(b, a) }
})
function format(v) { return /\.pdf$/i.test(v.file_name) ? 'PDF' : /\.md$/i.test(v.file_name) ? 'Markdown' : 'TXT' }
function time(value) { return value ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(value)) : '尚无记录' }
function validPreview(v) {
  return v && v.document_id === props.document.id && /^[a-f0-9]{32}$/.test(v.preview_id)
    && Number.isFinite(Date.parse(v.expires_at)) && Array.isArray(v.affected_faqs) && Array.isArray(v.warnings)
    && [v.before, v.after].every(d => d?.title && d.body && d.source_kind === 'file' && d.url === null && d.published_at === null
      && /\.(txt|md|pdf)$/i.test(d.file_name) && d.file_size > 0 && /^[a-f0-9]{64}$/.test(d.file_sha256)
      && /^[a-f0-9]{64}$/.test(d.content_fingerprint) && (format(d) === 'PDF' ? validPages(d.pages, d.body) : d.pages == null))
}
function validResult(v) {
  return v?.document_id === props.document.id && v.message && Array.isArray(v.affected_faq_ids)
    && ['updated','updated_semantic_degraded','updated_index_failed','updated_index_pending'].includes(v.status)
    && ['ready','failed','pending'].includes(v.bm25_status) && ['ready','degraded','disabled','pending'].includes(v.semantic_status)
}
async function request(action, path, options = {}) {
  const current = ++version, active = controller = new AbortController()
  const timer = setTimeout(() => active.abort('timeout'), 45000)
  busy.value = action; error.value = ''
  try {
    const data = await importRequest(path, { ...options, signal: active.signal, namespace: 'file-updates' })
    return current === version ? data : null
  } catch (failure) {
    if (current !== version) return null
    error.value = failure.code ? failure.message : action === 'confirm'
      ? '保存结果暂时无法确认，请重试同一确认或重新读取记录核对；不会重复替换。' : '连接失败或等待超时，请重试。'
    if (action === 'confirm') {
      uncertain.value = !failure.code
      if (['preview_expired','stale_preview','invalid_source'].includes(failure.code)) { preview.value = null; uncertain.value = false; choosing.value = true }
    }
    return null
  } finally { clearTimeout(timer); if (current === version) busy.value = '' }
}
async function loadInfo() {
  const data = await request('info', `documents/${props.document.id}`, { method: 'GET' })
  if (!data) return
  if (data.document_id !== props.document.id || !Number.isInteger(data.revision)
    || data.pending_preview && !validPreview(data.pending_preview) || data.last_result && !validResult(data.last_result)) {
    error.value = '替换记录格式异常，请重试读取。'; return
  }
  const changed = info.value && data.revision > info.value.revision
  info.value = data; preview.value = data.pending_preview; result.value = data.last_result
  uncertain.value = false
  if (changed) { choosing.value = false; file.value = null; clearEvidence(); emit('updated', props.document.id) }
}
function clearEvidence() { searchVersion++; searchController?.abort(); searching.value = false; evidence.value = null; searchError.value = '' }
function choose(candidate) {
  if (busy.value || preview.value || uncertain.value || !candidate) return
  file.value = candidate; error.value = ''; feedback.value = ''; evidence.value = null
  if (!/\.(txt|md|pdf)$/i.test(candidate.name)) error.value = '仅支持 TXT、Markdown 和文字型 PDF。'
  else if (!candidate.size || candidate.size > (/\.pdf$/i.test(candidate.name) ? 5 : 1) * 1024 * 1024) error.value = '文件为空或超出限制：PDF 最大5 MiB，文本最大1 MiB。'
}
async function extract() {
  if (busy.value || !file.value || preview.value || uncertain.value) return
  choose(file.value); if (error.value) return
  const data = await request('preview', `documents/${props.document.id}/preview?` + new URLSearchParams({ filename: file.value.name, title: title.value.trim() }), { file: file.value })
  if (!data) return
  if (data.document_id !== props.document.id || !['changed','unchanged'].includes(data.status) || data.status === 'changed' && !validPreview(data.preview)) {
    error.value = '预览格式异常，请重新读取记录核对。'; return
  }
  feedback.value = data.message; preview.value = data.preview; evidence.value = null
  if (preview.value) { await nextTick(); comparison.value?.focus() }
  else await loadInfo() // Retain index recovery even after an unchanged upload.
}
async function confirm() {
  if (busy.value || !preview.value) return
  const data = await request('confirm', `previews/${preview.value.preview_id}/confirm`)
  if (!data) return
  if (!validResult(data)) { uncertain.value = true; error.value = '保存结果异常，请重试同一确认或重新读取记录。'; return }
  clearEvidence()
  if (!info.value) emit('updated', props.document.id)
  result.value = data; preview.value = null; choosing.value = false; uncertain.value = false; feedback.value = ''
  await loadInfo()
}
async function cancel() {
  if (busy.value || uncertain.value) return
  if (preview.value && !await request('cancel', `previews/${preview.value.preview_id}`, { method: 'DELETE' })) return
  preview.value = null; choosing.value = false; file.value = null; evidence.value = null
  feedback.value = '已保留当前版本，原件、正文、索引与标准问答均未改变。'
  await loadInfo()
}
async function retryIndex() {
  if (busy.value) return
  const data = await request('index', `documents/${props.document.id}/retry-index`)
  if (validResult(data)) result.value = data
}
async function verifySearch() {
  if (searching.value || !query.value.trim()) return
  const current = ++searchVersion, active = searchController = new AbortController()
  const timer = setTimeout(() => active.abort(), 15000)
  searching.value = true; searchError.value = ''; evidence.value = null
  try { const data = await readSearch(query.value.trim(), active.signal); if (current === searchVersion) evidence.value = data }
  catch (failure) { if (current === searchVersion) searchError.value = failure.message }
  finally { clearTimeout(timer); if (current === searchVersion) searching.value = false }
}
loadInfo()
onBeforeUnmount(() => { version++; searchVersion++; controller?.abort(); searchController?.abort() })
</script>

<template>
  <section class="web-update file-replacement" aria-labelledby="replacement-heading" :aria-busy="Boolean(busy)">
    <div class="row space-between update-heading"><div><h3 id="replacement-heading">文件新版本</h3><p class="muted">仅替换当前资料 ID {{ document.id }}；支持 TXT、Markdown、文字型 PDF 之间更换。</p></div><button type="button" class="btn primary" :disabled="Boolean(busy) || Boolean(preview) || uncertain" @click="choosing = true; title = document.title">上传新版本</button></div>
    <dl v-if="info" class="material-metadata update-times"><div><dt>首次收录（北京时间）</dt><dd>{{ time(document.collected_at) }}</dd></div><div><dt>成功更新时间（北京时间）</dt><dd>{{ time(info.updated_at) }}</dd></div></dl>
    <p v-if="busy" role="status">{{ { info: '正在读取替换记录…', preview: '正在读取并核对文件…', confirm: '正在保存同份预览原件并切换资料、更新索引，请勿重复提交…', index: '正在恢复检索索引…', cancel: '正在取消预览…' }[busy] }}</p>
    <div v-if="error" class="notice error update-notice" role="alert"><div><strong>本次操作未能完成</strong><p>{{ error }}</p><button type="button" class="btn" :disabled="Boolean(busy)" @click="loadInfo">重新读取替换记录</button></div></div>
    <p v-if="feedback" class="notice update-notice" role="status">{{ feedback }}</p>
    <form v-if="choosing && !preview" @submit.prevent="extract">
      <label class="field" for="replacement-file"><span>选择新版本文件</span><input id="replacement-file" ref="picker" type="file" accept=".txt,.md,.pdf" :disabled="Boolean(busy) || uncertain" @change="choose($event.target.files[0])"></label>
      <label class="field" for="replacement-title"><span>新版本资料标题</span><input id="replacement-title" v-model="title" maxlength="200" required :disabled="Boolean(busy) || uncertain"></label>
      <p class="muted">文本 UTF-8／BOM、1 MiB；PDF 5 MiB、50页，正文最多十万字符。确认前当前资料保持；普通上传同名文件仍独立新增。</p>
      <div class="form-footer"><button type="button" class="btn" :disabled="Boolean(busy)" @click="cancel">取消选择</button><button type="submit" class="btn primary" :disabled="Boolean(busy) || !file || !title.trim()">读取新版本并预览</button></div>
    </form>
    <section v-if="preview" class="update-comparison" aria-labelledby="replacement-preview-heading">
      <h3 id="replacement-preview-heading" ref="comparison" tabindex="-1">请核对新版本及替换影响</h3>
      <p class="muted">确认保存此份预览及同份原件字节，资料 ID 和首次收录时间保持。有效至 {{ time(preview.expires_at) }}。</p>
      <section class="panel update-diff" aria-label="关键变化"><h4>关键变化</h4><ul><li v-for="change in changes" :key="change">{{ change }}</li></ul><p>新原件确认后成为当前下载；旧依据与历史引用失效。旧原件保留，无版本管理入口。</p></section>
      <section v-if="preview.before.body !== preview.after.body" class="panel update-diff" aria-label="正文变化摘要"><h4>正文变化摘要</h4><p class="muted">按完整段落比较，请结合下方全文与物理页核对顺序。</p><div v-for="(texts, label) in { '移除或修订前段落': paragraphs.removed, '新增或修订后段落': paragraphs.added }" :key="label"><strong>{{ label }}（{{ texts.length }}）</strong><p v-for="(text, index) in texts" :key="index" class="faq-excerpt update-diff-text">{{ text }}</p></div></section>
      <div class="compare-grid">
        <article v-for="(value, label) in { '当前已收录版本': preview.before, '本次上传版本': preview.after }" :key="label" class="panel update-version"><h4>{{ label }}</h4><dl class="material-metadata"><div><dt>资料标题</dt><dd>{{ value.title }}</dd></div><div><dt>原件文件名</dt><dd>{{ value.file_name }}</dd></div><div><dt>文件格式与大小</dt><dd>{{ format(value) }} · {{ value.file_size }} 字节</dd></div><div><dt>正文</dt><dd>{{ value.body.length }} 字符{{ value.pages ? ` · ${value.pages.length} 个物理页` : '' }}</dd></div></dl><PdfPages v-if="value.pages" :pages="value.pages" /><div v-else class="preview-box update-body" tabindex="0" :aria-label="label + '正文'">{{ value.body }}</div></article>
      </div>
      <p v-for="warning in preview.warnings" :key="warning" class="muted">{{ warning }}</p>
      <section class="notice warning update-notice"><div><strong>关联标准问答影响：{{ preview.affected_faqs.length }} 条</strong><p>确认后关联标准答案暂停，变为待复核；不会自动批准。</p><ul v-if="preview.affected_faqs.length"><li v-for="faq in preview.affected_faqs" :key="faq.id">{{ faq.question }}（{{ faq.review_status === 'pending' ? '已待复核' : '确认后待复核' }}）</li></ul><p v-else>当前没有关联标准问答。</p></div></section>
      <div class="form-footer"><button type="button" class="btn" :disabled="Boolean(busy) || uncertain" @click="cancel">保留当前版本</button><button type="button" class="btn primary" :disabled="Boolean(busy)" @click="confirm">{{ uncertain ? '重试同一确认' : '确认替换' }}</button></div>
    </section>
    <section v-if="result && ((!preview && !choosing) || needsIndex)" class="update-result" aria-label="替换结果">
      <div class="notice update-notice" :class="needsIndex ? 'warning' : 'success'" role="status"><div><strong>{{ preview || choosing ? '上次已保存版本的索引状态' : result.bm25_status === 'ready' ? '文件资料已替换' : '新版本已保存，检索暂不可用' }}</strong><p v-if="preview || choosing">下方状态属于当前已保存版本；本次新选择的文件尚未确认替换。</p><p>{{ result.message }}</p><p>关键词索引：{{ { ready: '已就绪', failed: '失败，已暂停检索', pending: '尚未完成' }[result.bm25_status] }} · 语义索引：{{ { ready: '已就绪', disabled: '未启用', degraded: '暂不可用，已降级', pending: '尚未完成' }[result.semantic_status] }}</p><p>关联标准问答 {{ result.affected_faq_ids.length }} 条，保持待复核。</p><button v-if="needsIndex" type="button" class="btn" :disabled="Boolean(busy)" @click="retryIndex">{{ result.bm25_status === 'ready' ? '重试语义索引' : '重试建立索引' }}</button><a class="button" :href="`/api/documents/${document.id}/original`" download>下载当前原件</a></div></div>
      <section v-if="result.bm25_status === 'ready' && !preview && !choosing" class="panel import-search"><h3>核对新依据</h3><p class="muted">检索保存后的正文，此处不生成回答。</p><form class="row" @submit.prevent="verifySearch"><label class="field" for="replacement-search"><span>检索关键词</span><input id="replacement-search" v-model="query" maxlength="1000" required></label><button type="submit" class="btn" :disabled="searching || !query.trim()">{{ searching ? '检索中…' : '检索资料' }}</button></form><p v-if="searchError" role="alert">{{ searchError }}</p><div v-if="evidence"><p role="status">{{ evidence.message }}</p><article v-for="hit in evidence.hits" :key="hit.chunk_id" class="source-card"><h4>{{ hit.title }}{{ hit.document_id === document.id ? ' · 本篇资料' : '' }}</h4><p class="source-meta">上传资料 · {{ hit.file_name }} · {{ hit.locator }}</p><p v-if="hit.context" class="source-meta">所属上文：{{ hit.context }}</p><p class="faq-excerpt">{{ hit.excerpt }}</p><a v-if="pdfPageUrl(hit)" class="button" :href="pdfPageUrl(hit)" target="_blank" rel="noopener noreferrer">查看原件第{{ hit.page_number }}页</a><a v-if="fileUrl(hit)" class="button" :href="fileUrl(hit)" download>下载原件</a></article></div></section>
    </section>
  </section>
</template>
