<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import PdfPages from './PdfPages.vue'
import AttachmentWorkspace from './AttachmentWorkspace.vue'
import UpdateDocument from './UpdateDocument.vue'
import ReplaceFile from './ReplaceFile.vue'
import DocumentStatus from './DocumentStatus.vue'
import { documentUrl, fileUrl, readDocuments, readPersonalMaterials } from '../api'

const props = defineProps({ route: { type: String, required: true } })
const emit = defineEmits(['updated'])
const documents = ref([])
const detail = ref(null)
const loading = ref(false)
const error = ref('')
const search = ref('')
const kind = ref('all')
const status = ref('all')
const portalCategory = ref('all')
const portalCategoryValues = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息']
const total = ref(0)
const totalDocuments = ref(0)
const pageSize = 20
const page = ref(1)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const categoryOptions = ref([
  { value: 'all', label: '全部', count: 0 },
  { value: 'non_portal', label: '非门户资料', count: 0 },
  ...portalCategoryValues.map(value => ({ value, label: value, count: 0 })),
])
const heading = ref(null)
let controller, version = 0, returnId = null
const id = computed(() => {
  const match = props.route.split('?')[0].match(/^#materials\/(\d+)$/)
  return match ? Number(match[1]) : null
})
const visibleDocuments = computed(() => documents.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const hasFilters = computed(() => Boolean(search.value || kind.value !== 'all' || status.value !== 'all' || portalCategory.value !== 'all'))
function listHash(documentId = null) {
  const query = new URLSearchParams()
  if (search.value) query.set('q', search.value)
  if (kind.value !== 'all') query.set('kind', kind.value)
  if (status.value !== 'all') query.set('status', status.value)
  if (portalCategory.value !== 'all') query.set('portal', portalCategory.value)
  if (page.value > 1) query.set('page', page.value)
  return `#materials${documentId === null ? '' : `/${documentId}`}${query.size ? `?${query}` : ''}`
}
function updateFilters() {
  page.value = 1
  replaceListRoute()
}
function replaceListRoute() {
  window.history.replaceState(null, '', listHash())
  window.dispatchEvent(new HashChangeEvent('hashchange'))
}
function changePage(value) {
  const requested = Number(value)
  if (!Number.isInteger(requested) || requested < 1 || requested > pageCount.value || requested === page.value) return
  page.value = requested
  window.location.hash = listHash()
}
function resetFilters() {
  search.value = ''; kind.value = 'all'; status.value = 'all'; portalCategory.value = 'all'
  updateFilters()
}
function dateTime(value) {
  return value ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(value)) : '未提供'
}
function sourceLabel(row) {
  return row.source_kind === 'file' ? row.file_name : row.url ? new URL(row.url).hostname : '未提供原文链接'
}
async function load() {
  const current = ++version
  controller?.abort()
  controller = new AbortController()
  const request = controller
  const target = id.value
  const timeout = setTimeout(() => request.abort('timeout'), 10000)
  loading.value = true; error.value = ''; detail.value = null; documents.value = []
  try {
    const result = target === null
      ? await readPersonalMaterials({ query: search.value, sourceKind: kind.value,
        enabled: status.value, portalCategory: portalCategory.value, signal: request.signal })
      : await readDocuments(target, request.signal)
    if (current !== version) return
    if (target === null) {
      documents.value = result.items
      total.value = result.total
      totalDocuments.value = result.total_documents
      categoryOptions.value = result.portal_categories
      if (page.value > pageCount.value) {
        page.value = pageCount.value
        replaceListRoute()
      }
    } else detail.value = result
  } catch (failure) {
    if (current !== version) return
    error.value = request.signal.reason === 'timeout' ? '读取资料超时，请重试。' : failure instanceof TypeError ? '暂时无法读取资料，请检查服务后重试。' : failure.message
  } finally {
    clearTimeout(timeout)
    if (current === version) {
      loading.value = false
      await nextTick()
      if (current === version && target === null && returnId !== null) {
        document.getElementById(`document-${returnId}`)?.focus()
        returnId = null
      }
    }
  }
}
async function updated(documentId) {
  emit('updated', documentId)
  const current = version
  try {
    const row = await readDocuments(documentId)
    if (current === version && id.value === documentId) detail.value = row
  } catch { if (current === version) error.value = '资料已保存，请重新读取详情核对。' }
}
watch(() => props.route, async (route, previous) => {
  const query = new URLSearchParams(route.split('?')[1])
  const previousQuery = new URLSearchParams(previous?.split('?')[1])
  search.value = query.get('q') || ''
  kind.value = ['web', 'file'].includes(query.get('kind')) ? query.get('kind') : 'all'
  status.value = ['true', 'false'].includes(query.get('status')) ? query.get('status') : 'all'
  const requestedCategory = query.get('portal') || 'all'
  portalCategory.value = ['all', 'non_portal', ...portalCategoryValues].includes(requestedCategory) ? requestedCategory : 'all'
  const requestedPage = Number(query.get('page') || 1)
  page.value = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  const previousId = previous?.split('?')[0].match(/^#materials\/(\d+)$/)?.[1]
  if (previousId) returnId = Number(previousId)
  const pathChanged = !previous || route.split('?')[0] !== previous.split('?')[0]
  const filtersChanged = ['q', 'kind', 'status', 'portal'].some(key => query.get(key) !== previousQuery.get(key))
  if (pathChanged || filtersChanged) {
    load()
    if (pathChanged) {
      await nextTick()
      heading.value?.focus()
    }
  } else if (id.value === null && query.get('page') !== previousQuery.get('page')) {
    if (!loading.value) {
      page.value = Math.min(page.value, pageCount.value)
      if (page.value !== requestedPage) replaceListRoute()
    }
    await nextTick()
    heading.value?.focus({ preventScroll: true })
    heading.value?.scrollIntoView({ block: 'start' })
  }
}, { immediate: true })
onBeforeUnmount(() => { version++; controller?.abort() })
</script>

<template>
  <section class="admin-content materials-workspace" aria-labelledby="materials-heading">
    <div class="page-heading row space-between">
      <div><h1 id="materials-heading" ref="heading" tabindex="-1">{{ id === null ? '资料库' : '资料详情' }}</h1><p>{{ id === null ? '查看已收录的通知和资料' : '查看当前收录正文与原文来源' }}</p></div>
      <a v-if="id !== null" class="button" :href="listHash()">返回资料库</a>
      <div v-else class="actions"><a class="button" href="#materials/upload">上传公开文档</a><a class="button primary" href="#materials/import">添加官网资料</a></div>
    </div>
    <template v-if="id === null">
      <div class="toolbar">
        <div class="search-field"><AppIcon name="search" /><label class="sr-only" for="material-search">搜索资料标题</label><input id="material-search" v-model="search" type="search" placeholder="搜索资料标题" @input="updateFilters"></div>
        <label class="sr-only" for="kind-filter">来源类型</label><select id="kind-filter" v-model="kind" @change="updateFilters"><option value="all">全部来源</option><option value="web">官方网页</option><option value="file">上传资料</option></select>
        <label class="sr-only" for="status-filter">启用状态</label><select id="status-filter" v-model="status" @change="updateFilters"><option value="all">全部状态</option><option value="true">已启用</option><option value="false">已停用</option></select>
        <label class="sr-only" for="portal-category-filter">门户栏目</label><select id="portal-category-filter" v-model="portalCategory" @change="updateFilters"><option v-for="option in categoryOptions" :key="option.value" :value="option.value">{{ option.label }}（{{ option.count }}）</option></select>
        <button type="button" class="btn" :disabled="!hasFilters" @click="resetFilters">清除筛选</button>
        <button type="button" class="btn push" :disabled="loading" @click="load">重新读取列表</button>
      </div>
    </template>
    <div v-if="loading" class="panel materials-feedback" role="status" aria-live="polite">正在读取{{ id === null ? '资料列表' : '资料正文' }}…</div>
    <div v-else-if="error" class="notice error materials-feedback" role="alert"><AppIcon name="folder" /><div><strong>资料暂时无法显示</strong><p>{{ error }}</p><button type="button" class="btn" @click="load">重试读取</button></div></div>
    <template v-else-if="id === null">
      <div v-if="visibleDocuments.length" class="data-table-wrap">
        <table class="data-table" aria-label="已收录资料"><thead><tr><th scope="col">资料标题</th><th scope="col">来源</th><th scope="col">发布日期</th><th scope="col">收录时间（北京时间）</th><th scope="col">状态</th></tr></thead>
          <tbody><tr v-for="row in visibleDocuments" :key="row.id"><td><a :id="`document-${row.id}`" class="document-title" :href="listHash(row.id)">{{ row.title }}<span class="sub-link">查看详情 →</span></a></td><td data-label="来源"><span>{{ row.source_kind === 'web' ? '官方网页' : '上传资料' }}</span><small class="material-origin">{{ row.is_portal_document ? (row.portal_category || ('门户栏目待核对：' + row.portal_category_raw)) : '非门户资料' }}</small><small class="material-origin">{{ sourceLabel(row) }}</small></td><td data-label="发布日期">{{ row.published_at || '未提供' }}</td><td data-label="收录时间（北京时间）">{{ dateTime(row.collected_at) }}</td><td data-label="状态"><span class="badge" :class="{ neutral: !row.enabled }">{{ row.enabled ? '已启用' : '已停用' }}</span></td></tr></tbody>
        </table>
      </div>
      <div v-else class="panel empty-state"><AppIcon name="folder" /><h2>{{ hasFilters ? '没有匹配的资料' : '资料库暂时没有资料' }}</h2><p>{{ portalCategory !== 'all' && !search && kind === 'all' && status === 'all' && categoryOptions.find(option => option.value === portalCategory)?.count === 0 ? '该栏目暂无已收录资料。' : hasFilters ? '请调整标题、来源类型、启用状态或门户栏目。' : '当前尚未收录资料。' }}</p><button v-if="hasFilters" type="button" class="btn" @click="resetFilters">显示全部资料</button></div>
      <div class="materials-pagination">
        <p class="table-foot" role="status" aria-live="polite">共 {{ total }} 条资料<span v-if="hasFilters"> · 个人库 {{ totalDocuments }} 条</span><span v-if="total"> · 每页 {{ pageSize }} 条</span></p>
        <nav v-if="pageCount>1" class="pagination-controls" aria-label="资料分页">
          <button class="button" :disabled="page===1" @click="changePage(page-1)">上一页</button>
          <label>第 <select :value="page" aria-label="资料页码" @change="changePage($event.target.value)"><option v-for="number in pageCount" :key="number" :value="number">{{ number }}</option></select> / {{ pageCount }} 页</label>
          <button class="button" :disabled="page===pageCount" @click="changePage(page+1)">下一页</button>
        </nav>
      </div>
    </template>
    <article v-else-if="detail" class="material-detail">
      <div class="material-title"><span class="badge">{{ detail.source_kind === 'web' ? '官方网页' : '上传资料' }}</span><span class="badge" :class="{ neutral: !detail.enabled }">{{ detail.enabled ? '已启用' : '已停用' }}</span><h2>{{ detail.title }}</h2></div>
      <dl class="material-metadata"><div><dt>来源</dt><dd>{{ sourceLabel(detail) }}</dd></div><div><dt>发布日期</dt><dd>{{ detail.published_at || '未提供' }}</dd></div><div><dt>收录时间（北京时间）</dt><dd>{{ dateTime(detail.collected_at) }}</dd></div><div><dt>原文链接</dt><dd><a v-if="documentUrl(detail.url)" :href="documentUrl(detail.url)" target="_blank" rel="noopener noreferrer">{{ detail.url }}</a><span v-else>未提供</span></dd></div></dl>
      <a v-if="documentUrl(detail.url)" class="button primary" :href="documentUrl(detail.url)" target="_blank" rel="noopener noreferrer">{{ detail.source_kind === 'web' ? '打开官方原文' : '打开原文链接' }}</a>
      <a v-if="detail.enabled && fileUrl(detail)" class="button primary" :href="fileUrl(detail)" download>下载原件</a>
      <p v-if="detail.source_kind === 'file'" class="muted file-origin-note">上传资料 · {{ detail.file_size }} 字节；未提供官网来源或发布日期。</p>
      <UpdateDocument v-if="detail.source_kind === 'web' && detail.enabled" :key="detail.id" :document="detail" @updated="updated" />
      <ReplaceFile v-if="detail.source_kind === 'file' && detail.enabled" :key="detail.id" :document="detail" @updated="updated" />
      <DocumentStatus :key="detail.id" :document="detail" @updated="updated" />
      <p v-if="!detail.enabled" class="notice warning" role="status">本篇资料已停用，保留正文与原件，暂停下载、对应页查看和问答检索；可在上方显式恢复。</p>
      <section class="panel material-body" aria-labelledby="material-body-heading"><h3 id="material-body-heading">已收录正文</h3><PdfPages v-if="detail.pages" :pages="detail.pages" :document-id="detail.enabled ? detail.id : undefined" /><p v-else class="material-text">{{ detail.body || '未提供正文' }}</p><AttachmentWorkspace v-if="detail.enabled && detail.source_kind === 'web'" :document-id="detail.id" :fingerprint="detail.content_fingerprint" :route="route" /></section>
    </article>
  </section>
</template>

<style scoped>
#materials-heading{scroll-margin-top:100px}
.materials-pagination{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin-top:20px}
.materials-pagination .table-foot{margin:0}.pagination-controls{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pagination-controls label{display:flex;align-items:center;gap:7px;font-size:13px;color:var(--muted);white-space:nowrap}
.pagination-controls select{min-height:44px;width:auto;min-width:64px;border:1px solid var(--border);border-radius:8px;padding:8px;background:#fff;color:var(--ink)}
.pagination-controls .button{min-height:44px}
@media(max-width:767px){.materials-pagination{align-items:flex-start}.pagination-controls{gap:8px}.pagination-controls .button{padding-inline:12px}}
</style>
