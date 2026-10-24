<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { importRequest, readSearch, documentUrl } from '../api'

const props = defineProps({ document: { type: Object, required: true } })
const emit = defineEmits(['updated'])
const info = ref(null), preview = ref(null), result = ref(null)
const busy = ref(''), error = ref(''), feedback = ref(''), uncertain = ref(false)
const comparison = ref(null), query = ref(''), evidence = ref(null), searchError = ref(''), searching = ref(false)
let version = 0, controller, searchController, searchVersion = 0
const canCheck = computed(() => !busy.value && !preview.value && !uncertain.value)
const needsIndex = computed(() => result.value && (result.value.bm25_status !== 'ready' || result.value.semantic_status === 'degraded'))
const bodyChanges = computed(() => {
  if (!preview.value) return { added: [], removed: [] }
  const before = preview.value.before.body.split(/\n\s*\n/), after = preview.value.after.body.split(/\n\s*\n/)
  function difference(left, right) {
    const counts = new Map()
    for (const paragraph of right) counts.set(paragraph, (counts.get(paragraph) || 0) + 1)
    return left.filter(paragraph => {
      const count = counts.get(paragraph) || 0
      if (count) { counts.set(paragraph, count - 1); return false }
      return true
    })
  }
  return { added: difference(after, before), removed: difference(before, after) }
})
function dateTime(value) {
  return value ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(value)) : '尚无记录'
}
function validPreview(value) {
  return value && /^[a-f0-9]{32}$/.test(value.preview_id) && value.document_id === props.document.id
    && Number.isFinite(Date.parse(value.expires_at)) && Array.isArray(value.warnings) && Array.isArray(value.affected_faqs)
    && [value.before, value.after].every(v => v && v.title && typeof v.body === 'string' && v.body
      && documentUrl(v.url) === documentUrl(props.document.url) && /^[a-f0-9]{64}$/.test(v.content_fingerprint))
}
function validResult(value) {
  return value && value.document_id === props.document.id && value.message && Array.isArray(value.affected_faq_ids)
    && ['updated', 'updated_semantic_degraded', 'updated_index_failed', 'updated_index_pending'].includes(value.status)
    && ['ready', 'failed', 'pending'].includes(value.bm25_status) && ['ready', 'degraded', 'disabled', 'pending'].includes(value.semantic_status)
}
async function request(action, path, method = 'POST') {
  const current = ++version, active = controller = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), 45000)
  busy.value = action; error.value = ''
  try {
    const data = await importRequest(path, { method, signal: active.signal, namespace: 'document-updates' })
    return current === version ? data : null
  } catch (failure) {
    if (current !== version) return null
    error.value = failure.code ? failure.message : action === 'confirm'
      ? '保存结果暂时无法确认。请重试同一确认，或重新读取资料核对；不会重复更新。'
      : '等待超时或连接失败，请检查服务后重试。'
    if (action === 'confirm') {
      uncertain.value = !failure.code
      if (['preview_expired', 'stale_preview'].includes(failure.code)) { preview.value = null; uncertain.value = false }
    }
    return null
  } finally { clearTimeout(timeout); if (current === version) busy.value = '' }
}
async function loadInfo() {
  const data = await request('info', `documents/${props.document.id}`, 'GET')
  if (!data) return
  if (data.document_id !== props.document.id || !Array.isArray(data.affected_faqs)
      || (data.pending_preview && !validPreview(data.pending_preview)) || (data.last_result && !validResult(data.last_result))) {
    error.value = '更新记录格式异常，请重试读取。'; return
  }
  const changedWhileWaiting = info.value && data.revision > info.value.revision
  info.value = data; preview.value = data.pending_preview; result.value = preview.value ? null : data.last_result
  if (changedWhileWaiting) emit('updated', props.document.id)
}
async function check() {
  if (!canCheck.value) return
  feedback.value = ''; result.value = null; evidence.value = null
  const data = await request('check', `documents/${props.document.id}/check`)
  if (!data) {
    const message = error.value
    await loadInfo(); error.value = message
    return
  }
  if (!['changed', 'unchanged'].includes(data.status) || data.document_id !== props.document.id
      || (data.status === 'changed' && !validPreview(data.preview))) {
    error.value = '检查结果格式异常，请重新读取更新记录。'; return
  }
  preview.value = data.preview; feedback.value = data.message
  info.value = { ...info.value, checked_at: data.checked_at, last_check_status: data.status, check_message: data.message }
  if (preview.value) { await nextTick(); comparison.value?.focus() }
  else await loadInfo()
}
async function confirm() {
  if (!preview.value || busy.value) return
  const data = await request('confirm', `previews/${preview.value.preview_id}/confirm`)
  if (!data) return
  if (!validResult(data)) { uncertain.value = true; error.value = '保存结果格式异常，请重试同一确认或重新读取资料核对。'; return }
  result.value = data; preview.value = null; uncertain.value = false; feedback.value = ''
  await loadInfo()
}
async function cancel() {
  if (!preview.value || busy.value || uncertain.value) return
  const data = await request('cancel', `previews/${preview.value.preview_id}`, 'DELETE')
  if (data) {
    preview.value = null; feedback.value = '已保留当前版本，正文、索引与标准问答均未改变。'
    await loadInfo()
  }
}
async function retryIndex() {
  if (busy.value) return
  const data = await request('index', `documents/${props.document.id}/retry-index`)
  if (data && validResult(data)) result.value = data
}
async function verifySearch() {
  if (searching.value || !query.value.trim()) return
  const current = ++searchVersion, active = searchController = new AbortController()
  const timeout = setTimeout(() => active.abort('timeout'), 15000)
  searching.value = true; searchError.value = ''; evidence.value = null
  try {
    const data = await readSearch(query.value.trim(), active.signal)
    if (current === searchVersion) evidence.value = data
  } catch (failure) { if (current === searchVersion) searchError.value = failure instanceof TypeError ? '检索连接失败，请重试。' : failure.message }
  finally { clearTimeout(timeout); if (current === searchVersion) searching.value = false }
}
loadInfo()
onBeforeUnmount(() => { version++; searchVersion++; controller?.abort(); searchController?.abort() })
</script>

<template>
  <section class="web-update" aria-labelledby="web-update-heading" :aria-busy="Boolean(busy)">
    <div class="row space-between update-heading"><div><h3 id="web-update-heading">官网更新核对</h3><p class="muted">先检查和预览，确认后才更新当前资料。</p></div><button type="button" class="btn primary" :disabled="!canCheck" @click="check">{{ busy === 'check' ? '检查中…' : '检查官网更新' }}</button></div>
    <dl v-if="info" class="material-metadata update-times"><div><dt>首次收录（北京时间）</dt><dd>{{ dateTime(document.collected_at) }}</dd></div><div><dt>最近成功收录（北京时间）</dt><dd>{{ dateTime(info.updated_at || document.collected_at) }}</dd></div><div><dt>成功更新时间（北京时间）</dt><dd>{{ dateTime(info.updated_at) }}</dd></div><div><dt>最近检查（北京时间）</dt><dd>{{ dateTime(info.checked_at) }}</dd></div></dl>
    <p v-if="busy && busy !== 'check'" role="status">{{ busy === 'confirm' ? '正在保存同份预览并更新索引，请勿重复提交…' : busy === 'index' ? '正在恢复检索索引…' : '正在读取更新记录…' }}</p>
    <div v-if="error" class="notice error update-notice" role="alert"><div><strong>本次操作未能完成</strong><p>{{ error }}</p><button type="button" class="btn" :disabled="Boolean(busy)" @click="loadInfo">重新读取更新记录</button></div></div>
    <p v-if="feedback" class="notice update-notice" role="status">{{ feedback }}</p>
    <p v-else-if="info?.check_message && !preview && !result" class="notice update-notice" :class="{ error: info.last_check_status === 'failed' }" role="status">{{ info.check_message }}</p>
    <section v-if="preview" class="update-comparison" aria-labelledby="update-preview-heading">
      <h3 id="update-preview-heading" ref="comparison" tabindex="-1">发现变化 · 请核对前后版本</h3>
      <p class="muted">确认保存下方本次读取的同份内容，不重新抓取。预览有效至 {{ dateTime(preview.expires_at) }}。</p>
      <section v-if="preview.before.body !== preview.after.body" class="panel update-diff" aria-label="正文变化摘要"><h4>正文变化摘要</h4><p class="muted">按完整段落比对；句子修订同时显示原段和新段，请结合下方全文核对阅读顺序。</p><template v-for="(paragraphs, label) in { '移除或修订前段落': bodyChanges.removed, '新增或修订后段落': bodyChanges.added }" :key="label"><div v-if="paragraphs.length"><strong>{{ label }}（{{ paragraphs.length }}）</strong><p v-for="(text, index) in paragraphs" :key="index" class="faq-excerpt update-diff-text">{{ text }}</p></div></template><p v-if="!bodyChanges.added.length && !bodyChanges.removed.length">段落顺序或分隔发生变化，请核对下方两份全文。</p></section>
      <div class="compare-grid">
        <article v-for="(value, label) in { '当前已收录版本': preview.before, '本次读取版本': preview.after }" :key="label" class="panel update-version"><h4>{{ label }}</h4><dl class="material-metadata"><div><dt>标题</dt><dd :class="{ 'update-changed': preview.before.title !== preview.after.title }">{{ value.title }}</dd></div><div><dt>发布日期</dt><dd :class="{ 'update-changed': preview.before.published_at !== preview.after.published_at }">{{ value.published_at || '未提供' }}</dd></div></dl><p class="muted">{{ value.body.length }} 字符{{ preview.before.body === preview.after.body ? ' · 正文未变' : ' · 正文有变化' }}</p><div class="preview-box update-body" tabindex="0" :aria-label="label + '正文'">{{ value.body }}</div></article>
      </div>
      <div v-for="warning in preview.warnings" :key="warning" class="notice warning update-notice"><p>{{ warning }}</p></div>
      <section class="notice warning update-notice"><div><strong>关联标准问答影响：{{ preview.affected_faqs.length }} 条</strong><p>确认后关联标准答案暂停，变为待复核；本次不会重新批准答案。</p><ul v-if="preview.affected_faqs.length"><li v-for="faq in preview.affected_faqs" :key="faq.id">{{ faq.question }}（{{ faq.review_status === 'pending' ? '已待复核' : '确认后待复核' }}）</li></ul><p v-else>当前没有关联标准问答。</p></div></section>
      <div class="form-footer"><button type="button" class="btn" :disabled="Boolean(busy) || uncertain" @click="cancel">保留当前版本</button><button type="button" class="btn primary" :disabled="Boolean(busy)" @click="confirm">{{ uncertain ? '重试同一确认' : '确认更新' }}</button></div>
    </section>
    <section v-if="result" class="update-result" aria-label="更新结果">
      <div class="notice update-notice" :class="result.bm25_status !== 'ready' || result.semantic_status === 'degraded' ? 'warning' : 'success'" role="status"><div><strong>{{ result.bm25_status === 'ready' ? '资料已更新' : '资料已保存，检索暂不可用' }}</strong><p>{{ result.message }}</p><p>关键词索引：{{ result.bm25_status === 'ready' ? '已就绪' : result.bm25_status === 'failed' ? '失败，已暂停检索' : '尚未完成' }} · 语义索引：{{ { ready: '已就绪', disabled: '未启用', degraded: '暂不可用，已降级', pending: '尚未完成' }[result.semantic_status] }}</p><p>受影响标准问答：{{ result.affected_faq_ids.length }} 条，保持待复核。</p><button v-if="needsIndex" type="button" class="btn" :disabled="Boolean(busy)" @click="retryIndex">{{ result.bm25_status === 'ready' ? '重试语义索引' : '重试建立索引' }}</button></div></div>
      <section v-if="result.bm25_status === 'ready'" class="panel import-search"><h3>核对新依据</h3><p class="muted">检索保存后的正文，不生成回答。</p><form class="row" @submit.prevent="verifySearch"><label class="field" for="update-search"><span>检索关键词</span><input id="update-search" v-model="query" maxlength="1000" required></label><button type="submit" class="btn" :disabled="searching || !query.trim()">{{ searching ? '检索中…' : '检索资料' }}</button></form><p v-if="searchError" role="alert">{{ searchError }}</p><div v-if="evidence"><p role="status">{{ evidence.message }}</p><article v-for="hit in evidence.hits" :key="hit.chunk_id" class="source-card"><h4>{{ hit.title }}{{ hit.document_id === document.id ? ' · 本篇资料' : '' }}</h4><p class="source-meta">{{ hit.locator }}</p><p v-if="hit.context" class="source-meta">所属上文：{{ hit.context }}</p><p class="faq-excerpt">{{ hit.excerpt }}</p></article></div></section>
    </section>
  </section>
</template>
