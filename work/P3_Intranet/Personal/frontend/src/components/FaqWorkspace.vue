<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { importRequest, readDocuments, documentUrl, fileUrl, pdfPageUrl } from '../api'

const props = defineProps({ route: { type: String, required: true } })
const emit = defineEmits(['updated'])
const rows = ref([]), documents = ref([]), record = ref(null), question = ref(''), answer = ref(''), sources = ref([])
const filter = ref('all'), search = ref(''), busy = ref(false), loading = ref(false), error = ref(''), message = ref('')
const selectedId = ref(''), candidate = ref(null), page = ref(1), excerpt = ref(''), original = ref(null)
const preview = ref(null), checked = ref(false), heading = ref(null)
let generation = 0, controller, savePayload, saveSignature
const path = computed(() => props.route.split('?')[0])
const editing = computed(() => path.value !== '#materials/faqs')
const fid = computed(() => /^#materials\/faqs\/\d+$/.test(path.value) ? Number(path.value.split('/').at(-1)) : null)
const filtered = computed(() => rows.value.filter(r => (filter.value === 'all' || (filter.value === 'reviewed' ? r.available : !r.available)) && r.question.includes(search.value.trim())))
const sourceBody = computed(() => candidate.value?.pages ? candidate.value.pages.find(p => p.page_number === page.value)?.body || '' : candidate.value?.body || '')
async function request(path = '', options = {}) {
  const abort = new AbortController(), signal = options.signal
  const cancel = () => abort.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) abort.abort()
  const timeout = setTimeout(cancel, 45000)
  try { return await importRequest(path, { namespace: 'faq-management', ...options, signal: abort.signal }) }
  catch (e) {
    if (abort.signal.aborted) throw new Error('等待标准问答服务超时；保存结果可能已生效，请重试同份操作或重新读取记录核对。')
    throw e
  } finally { clearTimeout(timeout); signal?.removeEventListener('abort', cancel) }
}
function date(value) { return value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '尚未复核' }
function fill(row) {
  record.value = row; question.value = row?.question || ''; answer.value = row?.answer || ''
  sources.value = row?.sources || []; preview.value = null; checked.value = false
}
function explain(e) { return e.httpStatus === 404 ? '当前后端尚未启用标准问答维护，请使用本阶段隔离验收入口。' : e instanceof TypeError ? '连接标准问答服务失败，保存结果可能已生效，请重试同份保存或重新读取记录。' : e.message || '请求失败，请检查服务后重试。' }
async function load() {
  const version = ++generation
  controller?.abort(); controller = new AbortController()
  const current = controller, timeout = setTimeout(() => current.abort(), 45000)
  loading.value = true; busy.value = false; error.value = ''; message.value = ''; fill(null)
  candidate.value = null; selectedId.value = ''; excerpt.value = ''; savePayload = null
  try {
    const [items, docs, row] = await Promise.all([request('', { method: 'GET', signal: current.signal }), readDocuments(null, current.signal),
      fid.value ? request(String(fid.value), { method: 'GET', signal: current.signal }) : null])
    if (version !== generation) return
    rows.value = items; documents.value = docs.filter(d => d.enabled); fill(row)
    await nextTick(); heading.value?.focus({ preventScroll: true }); window.scrollTo(0, 0)
  } catch (e) { if (version === generation) error.value = explain(e) }
  finally { clearTimeout(timeout); if (version === generation) loading.value = false }
}
async function choose() {
  if (busy.value) return
  candidate.value = null; excerpt.value = ''; error.value = ''
  if (!selectedId.value) return
  const version = generation; busy.value = true
  try {
    const data = await request(`sources/${selectedId.value}`, { method: 'GET' })
    if (version === generation) { candidate.value = data; page.value = data.pages?.find(p => p.body)?.page_number || 1 }
  } catch (e) { if (version === generation) error.value = explain(e) }
  finally { if (version === generation) busy.value = false }
}
function selection() {
  if (original.value) excerpt.value = sourceBody.value.slice(original.value.selectionStart, original.value.selectionEnd)
}
function add() {
  error.value = ''
  if (!excerpt.value.trim() || !sourceBody.value.includes(excerpt.value)) { error.value = '请选择或粘贴对应原文中的连续摘录。'; return }
  if (sources.value.some(s => s.document_id === candidate.value.id)) { error.value = '该资料已绑定，请先移除旧依据再重新选择。'; return }
  sources.value = [...sources.value, { ...candidate.value, document_id: candidate.value.id, excerpt: excerpt.value, page_number: candidate.value.pages ? page.value : null }]
  candidate.value = null; selectedId.value = ''; excerpt.value = ''
}
async function save() {
  if (busy.value) return
  error.value = ''; message.value = ''
  if (!question.value.trim() || !answer.value.trim() || !sources.value.length || sources.value.some(s => s.invalid)) {
    error.value = '问题、答案和真实来源均不能为空；失效依据请移除并重新绑定。'; return
  }
  const body = { expected_version: record.value?.version || null, question: question.value.trim(), answer: answer.value.trim(),
    sources: sources.value.map(s => ({ document_id: s.document_id, excerpt: s.excerpt, page_number: s.page_number ?? null,
      reviewed_fingerprint: s.reviewed_fingerprint, status_revision: s.status_revision, content_revisions: s.content_revisions })) }
  const signature = JSON.stringify(body)
  if (signature !== saveSignature || !savePayload) { savePayload = { ...body, request_id: crypto.randomUUID().replaceAll('-', '') }; saveSignature = signature }
  const version = generation, target = fid.value
  busy.value = true
  try {
    const row = await request(target ? String(target) : '', { method: target ? 'PUT' : 'POST', body: savePayload })
    emit('updated', row.id)
    if (version !== generation) return
    fill(row); message.value = '已保存待复核，前台暂停展示。请另行核对全部依据后启用。'
    if (!target) window.location.hash = `#materials/faqs/${row.id}`
  } catch (e) { if (version === generation) error.value = explain(e) }
  finally { if (version === generation) busy.value = false }
}
const dirty = computed(() => record.value && (question.value !== record.value.question || answer.value !== record.value.answer || JSON.stringify(sources.value) !== JSON.stringify(record.value.sources)))
async function review() {
  if (busy.value || !record.value || dirty.value) return
  const version = generation; busy.value = true; error.value = ''; message.value = ''
  try {
    const p = await request(`${record.value.id}/review-preview`, { body: { expected_version: record.value.version } })
    if (version === generation) { preview.value = p; checked.value = false; await nextTick(); heading.value?.focus({ preventScroll: true }); window.scrollTo(0, 0) }
  } catch (e) { if (version === generation) error.value = explain(e) }
  finally { if (version === generation) busy.value = false }
}
async function cancelReview() {
  if (busy.value) return
  const p = preview.value; preview.value = null; checked.value = false
  if (p) request(`previews/${p.preview_id}`, { method: 'DELETE' }).catch(() => {})
}
async function confirm() {
  if (busy.value || !preview.value || !checked.value) return
  const version = generation, p = preview.value; busy.value = true; error.value = ''
  try {
    const row = await request(`previews/${p.preview_id}/confirm`)
    emit('updated', row.id)
    if (version === generation) { fill(row); message.value = '复核通过并启用，前台可直接读取标准答案与依据，不调用模型。' }
  } catch (e) { if (version === generation) error.value = explain(e) }
  finally { if (version === generation) busy.value = false }
}
watch(() => props.route, load, { immediate: true })
onBeforeUnmount(() => { generation++; controller?.abort() })
</script>

<template>
  <section class="admin-content materials-workspace faq-workspace" aria-labelledby="faq-management-heading">
    <div class="page-heading row space-between"><div><h1 id="faq-management-heading" ref="heading" tabindex="-1">{{ preview ? '核对标准答案与全部依据' : editing ? (fid ? '编辑标准问答' : '新建标准问答') : '标准问答' }}</h1><p>保存后待复核，人工核对并启用后才在前台展示</p></div><a class="button" :href="editing ? '#materials/faqs' : '#materials'">{{ editing ? '返回问答列表' : '返回资料库' }}</a></div>
    <nav v-if="!editing" class="workspace-tabs" aria-label="资料分区"><a class="tab" href="#materials">资料库</a><span class="tab active" aria-current="page">标准问答</span></nav>
    <p v-if="error" class="notice error" role="alert">{{ error }}</p><p v-if="message" class="notice" role="status">{{ message }}</p>
    <p v-if="loading" role="status">正在读取标准问答…</p>
    <template v-else-if="!editing">
      <div class="toolbar"><label for="faq-search">搜索问题</label><input id="faq-search" v-model="search" type="search"><label for="faq-filter">复核状态</label><select id="faq-filter" v-model="filter"><option value="all">全部状态</option><option value="reviewed">已复核可用</option><option value="pending">待复核或来源失效</option></select><a class="button primary" href="#materials/faqs/new">新建标准问答</a><button class="btn" type="button" @click="load">重新读取列表</button></div>
      <div class="faq-records"><article v-for="r in filtered" :key="r.id" class="panel faq-record"><span class="badge" :class="{ neutral: !r.available }">{{ r.available ? '已复核可用' : '待复核' }}</span><h2><a :href="`#materials/faqs/${r.id}`">{{ r.question }}</a></h2><p>{{ r.sources.length }} 条依据 · {{ date(r.reviewed_at) }}</p><p v-if="r.source_error" class="muted">{{ r.source_error }}</p><a class="button" :href="`#materials/faqs/${r.id}`">查看并编辑</a></article></div><p v-if="!filtered.length" role="status">没有匹配的标准问答。</p>
    </template>
    <section v-else-if="preview" class="panel faq-review" aria-label="复核预览">
      <h2>{{ preview.faq.question }}</h2><p class="faq-answer-text">{{ preview.faq.answer }}</p>
      <article v-for="s in preview.faq.sources" :key="s.document_id" class="faq-evidence-card"><h3>{{ s.title }}</h3><p>{{ s.source_kind === 'file' ? `上传资料 · ${s.file_name}` : '官方网页' }} · {{ s.locator }}</p><blockquote>{{ s.excerpt }}</blockquote><a v-if="documentUrl(s.url)" :href="documentUrl(s.url)" target="_blank" rel="noopener noreferrer">打开官方原文</a><a v-if="fileUrl(s)" :href="fileUrl(s)" download>下载原件</a><a v-if="pdfPageUrl(s)" :href="pdfPageUrl(s)" target="_blank" rel="noopener noreferrer">查看原件第{{ s.page_number }}页</a></article>
      <p class="muted">请核对答案是否保留依据的时间、对象和条件；摘录匹配不能自动证明答案事实正确。复核预览十五分钟内有效。</p>
      <label class="faq-check"><input v-model="checked" type="checkbox" :disabled="busy">我已人工核对答案及全部依据</label><div class="actions"><button class="btn primary" type="button" :disabled="busy || !checked" @click="confirm">{{ busy ? '正在启用…' : '复核通过并启用' }}</button><button class="btn" type="button" :disabled="busy" @click="cancelReview">取消复核</button></div>
    </section>
    <form v-else class="panel faq-form" @submit.prevent="save">
      <fieldset :disabled="busy"><legend class="sr-only">问题、答案与真实来源</legend>
        <label for="faq-question">问题</label><textarea id="faq-question" v-model="question" rows="2" maxlength="1000" required />
        <label for="faq-answer">标准答案</label><textarea id="faq-answer" v-model="answer" rows="6" maxlength="20000" required />
        <h2>已绑定依据（{{ sources.length }}）</h2><p v-if="!sources.length" class="muted">至少选择一篇已启用资料并绑定真实连续摘录。</p>
        <article v-for="(s, i) in sources" :key="s.document_id" class="faq-evidence-card"><h3>{{ s.title }}</h3><p v-if="s.invalid" class="notice warning">该依据已失效，请移除并重新选择。</p><p v-else>{{ s.page_number ? `物理第${s.page_number}页` : s.locator || '保存时核定原文定位' }}</p><blockquote>{{ s.excerpt }}</blockquote><button class="btn" type="button" :aria-label="`移除依据：${s.title}`" @click="sources = sources.filter((_, index) => index !== i)">移除依据</button></article>
        <label for="faq-source">添加来源（仅已收录且启用的资料）</label><select id="faq-source" v-model="selectedId" @change="choose"><option value="">请选择资料</option><option v-for="d in documents" :key="d.id" :value="d.id">{{ d.source_kind === 'file' ? d.file_name : '官网' }} · {{ d.title }}</option></select>
        <section v-if="candidate" class="faq-source-picker" aria-label="选择原文摘录"><h3>{{ candidate.title }}</h3><template v-if="candidate.pages"><label for="faq-page">PDF物理页</label><select id="faq-page" v-model="page" @change="excerpt = ''"><option v-for="p in candidate.pages" :key="p.page_number" :value="p.page_number" :disabled="!p.body">第 {{ p.page_number }} 页{{ p.body ? '' : '（无可提取文字）' }}</option></select></template>
          <label for="faq-original">已收录原文（只读，可选中文字）</label><textarea id="faq-original" ref="original" :value="sourceBody" rows="8" readonly /><button class="btn" type="button" @click="selection">使用选中文字</button>
          <label for="faq-excerpt">真实连续摘录</label><textarea id="faq-excerpt" v-model="excerpt" rows="4" maxlength="10000" /><button class="btn" type="button" @click="add">绑定这段依据</button>
        </section>
        <div class="actions"><button class="btn primary" type="submit">{{ busy ? '正在处理…' : '保存待复核' }}</button><a class="button" href="#materials/faqs">取消编辑</a></div>
      </fieldset>
      <section v-if="record" class="faq-review-action"><p>{{ record.available ? '当前已复核；任何内容或来源修改保存后都会暂停。' : '当前待复核，前台不展示可用答案。' }} {{ date(record.reviewed_at) }}</p><p v-if="dirty" class="muted">存在未保存修改，请先保存待复核。</p><button class="btn" type="button" :disabled="busy || dirty || record.available || !!record.source_error" @click="review">核对并启用</button><button class="btn" type="button" :disabled="busy" @click="load">重新读取记录</button></section>
    </form>
  </section>
</template>
