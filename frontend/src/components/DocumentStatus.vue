<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { importRequest } from '../api'

const props = defineProps({ document: { type: Object, required: true } })
const emit = defineEmits(['updated'])
const info = ref(null), preview = ref(null), result = ref(null), busy = ref(''), error = ref(''), feedback = ref('')
const uncertain = ref(false), comparison = ref(null), entry = ref(null)
let controller, version = 0
const needsIndex = computed(() => result.value && (result.value.bm25_status !== 'ready' || result.value.semantic_status === 'degraded'))
function validPreview(data) {
  return data?.document_id === props.document.id && /^[a-f0-9]{32}$/.test(data.preview_id)
    && typeof data.target_enabled === 'boolean' && data.document?.title
    && typeof data.document.enabled === 'boolean' && data.target_enabled !== data.document.enabled
    && Number.isFinite(Date.parse(data.expires_at)) && Array.isArray(data.affected_faqs)
}
function validResult(data) {
  return data?.document_id === props.document.id && typeof data.enabled === 'boolean'
    && data.status === (data.enabled ? 'restored' : 'disabled') && data.message
    && ['ready','failed','pending'].includes(data.bm25_status)
    && ['ready','disabled','degraded','pending'].includes(data.semantic_status) && Array.isArray(data.affected_faq_ids)
}
async function request(action, path, options = {}) {
  const current = ++version, active = controller = new AbortController()
  const timer = setTimeout(() => active.abort('timeout'), 45000)
  busy.value = action; error.value = ''
  try {
    const data = await importRequest(path, { ...options, namespace: 'document-states', signal: active.signal })
    return current === version ? data : null
  } catch (failure) {
    if (current !== version) return null
    error.value = failure.httpStatus === 404 ? '当前后端尚未启用资料停用与恢复，请使用本阶段隔离验收地址。'
      : failure.code ? failure.message : action === 'confirm'
        ? '保存结果暂时无法确认，请重试同一确认或重新读取记录核对；不会重复切换状态。' : '连接失败或等待超时，请重试。'
    if (action === 'confirm') {
      uncertain.value = !failure.code
      if (['preview_expired','stale_preview','invalid_source'].includes(failure.code)) { preview.value = null; uncertain.value = false }
    }
    return null
  } finally {
    clearTimeout(timer)
    if (current === version) busy.value = ''
  }
}
async function loadInfo() {
  if (busy.value) return
  const data = await request('info', String(props.document.id), { method: 'GET' })
  if (!data) return
  if (data.document_id !== props.document.id || typeof data.enabled !== 'boolean'
    || !Number.isInteger(data.revision) || data.pending_preview && !validPreview(data.pending_preview)
    || data.last_result && !validResult(data.last_result)) { error.value = '状态记录格式异常，请重新读取。'; return }
  const changed = data.enabled !== props.document.enabled || info.value && data.revision !== info.value.revision
  info.value = data; preview.value = data.pending_preview; result.value = data.last_result; uncertain.value = false
  if (changed) emit('updated', props.document.id)
}
async function showImpact() {
  if (busy.value || uncertain.value || preview.value) return
  const data = await request('preview', `${props.document.id}/preview`, { body: { enabled: !props.document.enabled } })
  if (!data) return
  if (!validPreview(data)) { error.value = '影响预览格式异常，请重新读取记录。'; return }
  preview.value = data; feedback.value = ''
  await nextTick(); comparison.value?.focus()
}
async function confirm() {
  if (busy.value || !preview.value) return
  const data = await request('confirm', `previews/${preview.value.preview_id}/confirm`)
  if (!data) return
  if (!validResult(data)) { uncertain.value = true; error.value = '结果格式异常，请重试同一确认或重新读取记录。'; return }
  result.value = data; preview.value = null; uncertain.value = false; feedback.value = ''
  emit('updated', props.document.id)
  await loadInfo()
}
async function cancel() {
  if (busy.value || uncertain.value || !preview.value) return
  if (!await request('cancel', `previews/${preview.value.preview_id}`, { method: 'DELETE' })) return
  preview.value = null; feedback.value = '已取消，资料状态、正文、原件、索引及标准问答均未改变。'
  await loadInfo(); await nextTick(); entry.value?.focus()
}
async function retryIndex() {
  if (busy.value) return
  const data = await request('index', `${props.document.id}/reindex`)
  if (validResult(data)) result.value = data
}
loadInfo()
onBeforeUnmount(() => { version++; controller?.abort() })
</script>

<template>
  <section class="document-status" aria-labelledby="document-status-heading" :aria-busy="Boolean(busy)">
    <div class="row space-between update-heading"><div><h3 id="document-status-heading">资料{{ document.enabled ? '停用' : '恢复' }}</h3><p class="muted">{{ document.enabled ? '停用后退出问答检索与来源；资料和原件继续保留。' : '恢复前核验正文、指纹及原件，索引就绪后才参与检索。' }}关联标准问答保持待复核。</p></div>
      <div class="actions"><button ref="entry" type="button" class="btn" :disabled="!info || Boolean(busy) || Boolean(preview) || uncertain" @click="showImpact">{{ document.enabled ? '查看停用影响' : '查看恢复影响' }}</button><button type="button" class="btn" :disabled="Boolean(busy)" @click="loadInfo">重新读取状态</button></div>
    </div>
    <p v-if="busy" role="status">{{ { info: '正在读取状态…', preview: '正在核验资料并读取影响…', confirm: '正在保存状态并建立索引…', cancel: '正在取消预览…', index: '正在重试索引…' }[busy] }}</p>
    <p v-if="error" class="notice error update-notice" role="alert">{{ error }}</p>
    <p v-if="feedback" class="notice update-notice" role="status">{{ feedback }}</p>
    <section v-if="preview" class="panel status-impact" aria-labelledby="status-impact-heading">
      <h3 id="status-impact-heading" ref="comparison" tabindex="-1">{{ preview.target_enabled ? '恢复' : '停用' }}影响预览</h3>
      <p><strong>{{ preview.document.title }}</strong> · 资料 ID {{ preview.document_id }} · {{ preview.document.source_kind === 'web' ? '官方网页' : preview.document.file_name }}</p>
      <p>确认后状态：{{ preview.target_enabled ? '已启用（索引就绪后可检索）' : '已停用（退出问答检索与来源）' }}。ID、正文、原件及首次收录时间保持，不记录为内容成功更新。</p>
      <p>此前的官网更新和文件新版本预览均失效，恢复后也不能继续确认旧预览。受影响的历史回答需重新查询。</p>
      <div class="notice warning update-notice"><div><strong>关联标准问答影响：{{ preview.affected_faqs.length }} 条</strong><p>确认后保持待复核，恢复资料不会自动批准标准答案。</p><ul v-if="preview.affected_faqs.length"><li v-for="faq in preview.affected_faqs" :key="faq.id">{{ faq.question }}（{{ faq.review_status === 'reviewed' ? '确认后待复核' : '已待复核' }}）</li></ul><p v-else>当前没有关联标准问答。</p></div></div>
      <div class="form-footer"><button type="button" class="btn" :disabled="Boolean(busy) || uncertain" @click="cancel">取消，保持当前状态</button><button type="button" class="btn primary" :disabled="Boolean(busy)" @click="confirm">{{ uncertain ? '重试同一确认' : preview.target_enabled ? '确认恢复' : '确认停用' }}</button></div>
    </section>
    <section v-if="result && (!preview || needsIndex)" class="notice update-notice" :class="needsIndex ? 'warning' : 'success'" aria-label="状态保存结果" role="status"><div><strong>{{ needsIndex ? '状态已保存，索引需要恢复' : result.enabled ? '资料已恢复' : '资料已停用' }}</strong><p>{{ result.message }}</p><p>关键词索引：{{ { ready: '已就绪', failed: '失败，已暂停检索', pending: '尚未完成' }[result.bm25_status] }} · 语义索引：{{ { ready: '已就绪', disabled: '未启用', degraded: '暂不可用，已降级', pending: '尚未完成' }[result.semantic_status] }}</p><p>关联标准问答 {{ result.affected_faq_ids.length }} 条，保持待复核。</p><button v-if="needsIndex" type="button" class="btn" :disabled="Boolean(busy)" @click="retryIndex">{{ result.bm25_status === 'ready' ? '重试语义索引' : '重试建立索引' }}</button></div></section>
  </section>
</template>

<style scoped>
.document-status { margin: 30px 0; border-top: 1px solid var(--line, #e4eaee); padding-top: 24px; }
.document-status ul { padding-left: 22px; }
.document-status .form-footer { gap: 12px; flex-wrap: wrap; }
.status-impact { padding: 22px; margin-top: 20px; overflow-wrap: anywhere; }
.status-impact p { margin-top: 14px; line-height: 1.8; }
.status-impact h3 { scroll-margin-top: 96px; }
@media (max-width: 767px) { .status-impact { padding: 18px; } }
</style>
