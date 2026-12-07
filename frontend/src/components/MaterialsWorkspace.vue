<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import PdfPages from './PdfPages.vue'
import AttachmentWorkspace from './AttachmentWorkspace.vue'
import MediaReviewWorkspace from './MediaReviewWorkspace.vue'
import UpdateDocument from './UpdateDocument.vue'
import ReplaceFile from './ReplaceFile.vue'
import { documentUrl, fileUrl, readDocumentMedia, readDocuments, readPersonalMaterials } from '../api'

const props = defineProps({ route: { type: String, required: true } })
const emit = defineEmits(['updated'])
const documents = ref([])
const detail = ref(null)
const hasCleanBody = computed(() => detail.value?.source_kind === 'web'
  && typeof detail.value?.cleaning?.clean_body === 'string')
const displayedBody = computed(() => hasCleanBody.value ? detail.value.cleaning.clean_body : detail.value?.body || '')
const noticeMetadata = computed(() => {
  if (!hasCleanBody.value) return []
  const metadata = detail.value.cleaning.metadata || {}
  return [
    ['first_published_at', '首次发布时间'], ['latest_published_at', '最新发布时间'],
    ['publishing_department', '发布部门'], ['read_count', '阅读人数'],
    ['signing_unit', '落款单位'], ['signed_at', '落款日期'],
  ].filter(([key]) => metadata[key] !== undefined && metadata[key] !== null && metadata[key] !== '')
    .map(([key, label]) => ({ key, label, value: metadata[key] }))
})
const loading = ref(false)
const error = ref('')
const search = ref('')
const kind = ref('all')
const portalCategory = ref('all')
const mediaReview = ref('all')
const publishedFrom = ref('')
const publishedTo = ref('')
const hasDateFilter = computed(() => Boolean(publishedFrom.value || publishedTo.value))
const dateRangeInvalid = computed(() => Boolean(publishedFrom.value && publishedTo.value && publishedFrom.value > publishedTo.value))
const portalCategoryValues = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息']
const mediaReviewValues = ['all', 'pending', 'suspected_text', 'has_media']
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
const mediaReviewCounts = ref({ all: 0, pending: 0, suspected_text: 0, has_media: 0 })
const mediaSummary = ref(null)
const heading = ref(null)
let controller, version = 0, returnId = null
const id = computed(() => {
  const match = props.route.split('?')[0].match(/^#materials\/(\d+)$/)
  return match ? Number(match[1]) : null
})
const activeTab = computed(() => {
  if (!detail.value?.enabled || detail.value?.source_kind !== 'web') return 'body'
  const query = new URLSearchParams((props.route || '').split('?')[1] || '')
  return query.get('tab') === 'media' ? 'media' : 'body'
})
const visibleDocuments = computed(() => documents.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const hasFilters = computed(() => Boolean(search.value || kind.value !== 'all' || portalCategory.value !== 'all' || mediaReview.value !== 'all' || hasDateFilter.value))
function listHash(documentId = null, extra = {}) {
  const query = new URLSearchParams()
  if (search.value) query.set('q', search.value)
  if (kind.value !== 'all') query.set('kind', kind.value)
  if (portalCategory.value !== 'all') query.set('portal', portalCategory.value)
  if (mediaReview.value !== 'all') query.set('media_review', mediaReview.value)
  if (publishedFrom.value) query.set('published_from', publishedFrom.value)
  if (publishedTo.value) query.set('published_to', publishedTo.value)
  if (page.value > 1) query.set('page', page.value)
  if (documentId !== null && extra.tab === 'media') query.set('tab', 'media')
  return `#materials${documentId === null ? '' : `/${documentId}`}${query.size ? `?${query}` : ''}`
}
function detailMediaHash(documentId) {
  return listHash(documentId, { tab: 'media' })
}
function switchDetailTab(tab) {
  if (id.value === null) return
  const [base, raw] = props.route.split('?')
  const query = new URLSearchParams(raw || '')
  if (tab === 'media') query.set('tab', 'media')
  else {
    query.delete('tab')
    query.delete('asset')
  }
  const targetHash = `${base}${query.size ? `?${query}` : ''}`
  window.history.replaceState(null, '', targetHash)
  window.dispatchEvent(new HashChangeEvent('hashchange'))
}
function updateFilters() {
  if (dateRangeInvalid.value) return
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
  search.value = ''; kind.value = 'all'; portalCategory.value = 'all'; mediaReview.value = 'all'
  clearDateFilter()
}
function clearDateFilter() {
  publishedFrom.value = ''
  publishedTo.value = ''
  updateFilters()
}
function dateTime(value) {
  return value ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(value)) : '未提供'
}
function sourceLabel(row) {
  return row.source_kind === 'file' ? row.file_name : row.url ? new URL(row.url).hostname : '未提供原文链接'
}
async function load() {
  const target = id.value
  if (target === null && dateRangeInvalid.value) return
  const current = ++version
  controller?.abort()
  controller = new AbortController()
  const request = controller
  const timeout = setTimeout(() => request.abort('timeout'), 10000)
  loading.value = true; error.value = ''; detail.value = null; documents.value = []; mediaSummary.value = null
  try {
    const result = target === null
      ? await readPersonalMaterials({ query: search.value, sourceKind: kind.value,
        portalCategory: portalCategory.value, mediaReview: mediaReview.value,
        publishedFrom: publishedFrom.value, publishedTo: publishedTo.value, signal: request.signal })
      : await readDocuments(target, request.signal)
    if (current !== version) return
    if (target === null) {
      documents.value = result.items
      total.value = result.total
      totalDocuments.value = result.total_documents
      categoryOptions.value = result.portal_categories
      if (result.media_review_counts) mediaReviewCounts.value = result.media_review_counts
      if (!dateRangeInvalid.value && page.value > pageCount.value) {
        page.value = pageCount.value
        replaceListRoute()
      }
    } else {
      detail.value = result
      if (result.enabled && result.source_kind === 'web') {
        readDocumentMedia(result.id, request.signal)
          .then(mediaData => { if (current === version) mediaSummary.value = mediaData.summary || null })
          .catch(() => {})
      }
    }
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
  const requestedCategory = query.get('portal') || 'all'
  portalCategory.value = ['all', 'non_portal', ...portalCategoryValues].includes(requestedCategory) ? requestedCategory : 'all'
  const requestedMediaReview = query.get('media_review') || 'all'
  mediaReview.value = mediaReviewValues.includes(requestedMediaReview) ? requestedMediaReview : 'all'
  publishedFrom.value = query.get('published_from') || ''
  publishedTo.value = query.get('published_to') || ''
  const requestedPage = Number(query.get('page') || 1)
  page.value = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  const previousId = previous?.split('?')[0].match(/^#materials\/(\d+)$/)?.[1]
  if (previousId) returnId = Number(previousId)
  const pathChanged = !previous || route.split('?')[0] !== previous.split('?')[0]
  const filtersChanged = ['q', 'kind', 'portal', 'media_review', 'published_from', 'published_to']
    .some(key => query.get(key) !== previousQuery.get(key))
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
        <label class="sr-only" for="portal-category-filter">门户栏目</label><select id="portal-category-filter" v-model="portalCategory" @change="updateFilters"><option v-for="option in categoryOptions" :key="option.value" :value="option.value">{{ option.label }}（{{ option.count }}）</option></select>
        <label class="sr-only" for="media-review-filter">配图状态</label>
        <select id="media-review-filter" v-model="mediaReview" @change="updateFilters">
          <option value="all">全部配图状态（{{ mediaReviewCounts.all }}）</option>
          <option value="pending">配图待审核（{{ mediaReviewCounts.pending }}）</option>
          <option value="suspected_text">疑似文字图（{{ mediaReviewCounts.suspected_text }}）</option>
          <option value="has_media">含正文配图（{{ mediaReviewCounts.has_media }}）</option>
        </select>
        <button type="button" class="btn" :disabled="!hasFilters" @click="resetFilters">清除筛选</button>
        <button type="button" class="btn push" :disabled="loading || dateRangeInvalid" @click="load">重新读取列表</button>
        <div class="material-date-filter" role="group" aria-label="发布日期区间">
          <label>发布开始日期<input v-model="publishedFrom" type="date" :aria-invalid="dateRangeInvalid" :aria-describedby="dateRangeInvalid ? 'material-date-error' : undefined" @change="updateFilters"></label>
          <label>发布结束日期<input v-model="publishedTo" type="date" :aria-invalid="dateRangeInvalid" :aria-describedby="dateRangeInvalid ? 'material-date-error' : undefined" @change="updateFilters"></label>
          <button type="button" class="btn" :disabled="!hasDateFilter" @click="clearDateFilter">清空日期</button>
        </div>
      </div>
    </template>
    <p v-if="id === null && dateRangeInvalid" id="material-date-error" class="notice error materials-feedback" role="alert">开始日期不能晚于结束日期。</p>
    <div v-else-if="loading" class="panel materials-feedback" role="status" aria-live="polite">正在读取{{ id === null ? '资料列表' : '资料正文' }}…</div>
    <div v-else-if="error" class="notice error materials-feedback" role="alert"><AppIcon name="folder" /><div><strong>资料暂时无法显示</strong><p>{{ error }}</p><button type="button" class="btn" @click="load">重试读取</button></div></div>
    <template v-else-if="id === null">
      <div v-if="visibleDocuments.length" class="data-table-wrap">
        <table class="data-table" aria-label="已收录资料"><thead><tr><th scope="col">资料标题</th><th scope="col">来源</th><th scope="col">发布日期</th><th scope="col">收录时间（北京时间）</th><th scope="col">状态</th></tr></thead>
          <tbody><tr v-for="row in visibleDocuments" :key="row.id"><td><a :id="`document-${row.id}`" class="document-title" :href="listHash(row.id)">{{ row.title }}<span class="sub-link">查看详情 →</span></a><a v-if="row.media_total > 0" class="media-list-badge" :class="{ alert: row.media_suspected_text_count > 0, warn: row.media_suspected_text_count === 0 && row.media_pending_count > 0 }" :href="detailMediaHash(row.id)">{{ row.media_suspected_text_count > 0 ? `疑似文字图 ${row.media_suspected_text_count}` : row.media_pending_count > 0 ? `配图待审 ${row.media_pending_count}/${row.media_total}` : `正文配图 ${row.media_total}` }}</a></td><td data-label="来源"><span>{{ row.source_kind === 'web' ? '官方网页' : '上传资料' }}</span><small class="material-origin">{{ row.is_portal_document ? (row.portal_category || ('门户栏目待核对：' + row.portal_category_raw)) : '非门户资料' }}</small><small class="material-origin">{{ sourceLabel(row) }}</small></td><td data-label="发布日期">{{ row.published_at || '未提供' }}</td><td data-label="收录时间（北京时间）">{{ dateTime(row.collected_at) }}</td><td data-label="状态"><span class="badge" :class="{ neutral: !row.enabled }">{{ row.enabled ? '已启用' : '已停用' }}</span></td></tr></tbody>
        </table>
      </div>
      <div v-else class="panel empty-state"><AppIcon name="folder" /><h2>{{ hasFilters ? '没有匹配的资料' : '资料库暂时没有资料' }}</h2><p>{{ portalCategory !== 'all' && !search && kind === 'all' && mediaReview === 'all' && !hasDateFilter && categoryOptions.find(option => option.value === portalCategory)?.count === 0 ? '该栏目暂无已收录资料。' : hasFilters ? '请调整标题、来源类型、门户栏目、配图状态或发布日期。' : '当前尚未收录资料。' }}</p><button v-if="hasFilters" type="button" class="btn" @click="resetFilters">显示全部资料</button></div>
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
      <p v-if="!detail.enabled" class="notice warning" role="status">本篇资料为历史不可用资料，保留正文与原件，不参与下载、对应页查看或问答。此处不提供状态变更。</p>
      <div v-if="detail.enabled && detail.source_kind === 'web'" class="detail-tabs" role="tablist" aria-label="通知详情视图切换">
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'body'"
          class="detail-tab"
          :class="{ active: activeTab === 'body' }"
          @click="switchDetailTab('body')"
        >
          正文与附件
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'media'"
          class="detail-tab"
          :class="{ active: activeTab === 'media' }"
          @click="switchDetailTab('media')"
        >
          配图审核与绑定
          <span
            v-if="mediaSummary && mediaSummary.total > 0"
            class="tab-pill"
            :class="{
              alert: mediaSummary.suspected_text_count > 0,
              warn: mediaSummary.suspected_text_count === 0 && mediaSummary.pending_count > 0,
            }"
          >
            {{ mediaSummary.suspected_text_count > 0 ? `疑似文字图 ${mediaSummary.suspected_text_count}` : mediaSummary.pending_count > 0 ? `待审 ${mediaSummary.pending_count}/${mediaSummary.total}` : `共 ${mediaSummary.total} 张` }}
          </span>
        </button>
      </div>
      <MediaReviewWorkspace
        v-if="activeTab === 'media'"
        :document-id="detail.id"
        :fingerprint="detail.content_fingerprint"
        :route="route"
        @summary="mediaSummary = $event"
        @updated="updated"
      />
      <section v-else class="panel material-body" aria-labelledby="material-body-heading">
        <h3 id="material-body-heading">正文</h3>
        <PdfPages v-if="detail.pages" :pages="detail.pages" :document-id="detail.enabled ? detail.id : undefined" />
        <template v-else>
          <dl v-if="noticeMetadata.length" class="material-metadata notice-metadata" aria-label="通知发布与落款信息">
            <div v-for="field in noticeMetadata" :key="field.key"><dt>{{ field.label }}</dt><dd>{{ field.value }}</dd></div>
          </dl>
          <p class="material-text material-clean-text">{{ displayedBody || (hasCleanBody ? '本篇通知暂无正文内容，发布信息见上方，可展开查看采集原文。' : '未提供正文') }}</p>
          <details v-if="hasCleanBody" :key="detail.id" class="material-original">
            <summary>查看采集原文（含网页导航等原始内容）</summary>
            <p class="material-text">{{ detail.body || '未提供原文' }}</p>
          </details>
        </template>
        <AttachmentWorkspace v-if="detail.enabled && detail.source_kind === 'web'" :document-id="detail.id" :fingerprint="detail.content_fingerprint" :route="route" />
      </section>
    </article>
  </section>
</template>

<style scoped>
#materials-heading{scroll-margin-top:100px}
.material-date-filter{flex-basis:100%;display:flex;align-items:flex-end;flex-wrap:wrap;gap:12px}
.material-date-filter label{display:grid;gap:6px;font-size:13px;color:var(--muted)}
.material-date-filter input{min-width:150px}
.material-date-filter .btn{min-height:46px}
.materials-pagination{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin-top:20px}
.materials-pagination .table-foot{margin:0}.pagination-controls{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pagination-controls label{display:flex;align-items:center;gap:7px;font-size:13px;color:var(--muted);white-space:nowrap}
.pagination-controls select{min-height:44px;width:auto;min-width:64px;border:1px solid var(--border);border-radius:8px;padding:8px;background:#fff;color:var(--ink)}
.pagination-controls .button{min-height:44px}
.media-list-badge{display:inline-flex;align-items:center;margin-top:4px;padding:2px 8px;border-radius:999px;font-size:12px;line-height:1.5;background:#eef3f4;color:var(--ink);text-decoration:none}
.media-list-badge.warn{background:#fff5db;color:#8a5b00}
.media-list-badge.alert{background:#fdecec;color:#a62b2b}
.detail-tabs{display:flex;flex-wrap:wrap;gap:8px;margin-top:22px;border-bottom:1px solid var(--line,#d8e4e5);padding-bottom:10px}
.detail-tab{display:inline-flex;align-items:center;gap:8px;padding:8px 16px;border:1px solid var(--border,#d8e4e5);border-radius:10px;background:var(--surface,#fff);color:var(--ink);font:inherit;font-weight:500;cursor:pointer}
.detail-tab.active{background:var(--accent,#087f89);border-color:var(--accent,#087f89);color:#fff}
.tab-pill{padding:1px 8px;border-radius:999px;font-size:12px;background:rgba(8,127,137,.12);color:var(--accent,#087f89)}
.tab-pill.warn{background:#fff5db;color:#8a5b00}
.tab-pill.alert{background:#fdecec;color:#a62b2b}
.detail-tab.active .tab-pill{background:rgba(255,255,255,.22);color:#fff}
.notice-metadata{margin-block:16px 24px}
.material-original{margin-block:20px;border-top:1px solid var(--border);padding-top:8px}
.material-original summary{cursor:pointer;min-height:44px;align-content:center;color:var(--muted)}
.material-original summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
@media(max-width:767px){.materials-pagination{align-items:flex-start}.pagination-controls{gap:8px}.pagination-controls .button{padding-inline:12px}}
</style>
