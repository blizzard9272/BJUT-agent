<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  approveArticleMedia,
  deleteArticleMedia,
  fetchArticleMedia,
  isSafeArticleMediaUrl,
  markDocumentMediaReviewed,
  readAssetJob,
  readDocumentMedia,
  readMediaBlacklist,
  removeMediaBlacklist,
  triggerArticleMediaOcr,
  updateArticleMedia,
  verifyArticleMedia,
} from '../api'

const props = defineProps({
  documentId: { type: Number, required: true },
  fingerprint: { type: String, default: '' },
  route: { type: String, default: '' },
})
const emit = defineEmits(['summary', 'updated'])

const loading = ref(false)
const busyId = ref('')
const batchBusy = ref(false)
const error = ref('')
const notice = ref('')
const chunks = ref([])
const mediaList = ref([])
const summary = ref({
  total: 0,
  pending_count: 0,
  approved_count: 0,
  suspected_text_count: 0,
  ocr_ready_count: 0,
  undownloaded_count: 0,
})
const docFingerprint = ref('')
const drafts = reactive({})
const pendingDestinations = reactive({})
const focusedSegment = ref(null)
const highlightedAsset = ref('')

const blacklistOpen = ref(false)
const blacklistLoading = ref(false)
const blacklistItems = ref([])
const blacklistError = ref('')

const lightboxDialog = ref(null)
const lightboxItem = ref(null)

let generation = 0
let controller = null
let pollTimer = null

const activeFingerprint = computed(() => docFingerprint.value || props.fingerprint || '')

const boundCountBySegment = computed(() => {
  const counts = new Map()
  for (const item of mediaList.value) {
    const indices = drafts[item.id]?.bound_segment_indices ?? item.bound_segment_indices ?? []
    for (const idx of indices) {
      counts.set(idx, (counts.get(idx) || 0) + 1)
    }
  }
  return counts
})

function syncDrafts(items) {
  const keep = new Set()
  for (const item of items) {
    keep.add(item.id)
    drafts[item.id] = {
      bound_segment_indices: [...(item.bound_segment_indices || [])].sort((a, b) => a - b),
      manual_description: item.manual_description || '',
    }
  }
  for (const key of Object.keys(drafts)) {
    if (!keep.has(key)) delete drafts[key]
  }
}

function sameIntList(left = [], right = []) {
  const a = [...left].sort((x, y) => x - y)
  const b = [...right].sort((x, y) => x - y)
  return a.length === b.length && a.every((val, idx) => val === b[idx])
}

function isDirty(item) {
  const draft = drafts[item.id]
  if (!draft) return false
  return (
    !sameIntList(draft.bound_segment_indices, item.bound_segment_indices || [])
    || (draft.manual_description || '').trim() !== (item.manual_description || '').trim()
  )
}

function matchesFocusedSegment(item) {
  if (focusedSegment.value === null) return false
  const indices = drafts[item.id]?.bound_segment_indices ?? item.bound_segment_indices ?? []
  return indices.includes(focusedSegment.value)
}

function toggleSegmentFocus(idx) {
  focusedSegment.value = focusedSegment.value === idx ? null : idx
}

function toggleBinding(assetId, segIdx) {
  const draft = drafts[assetId]
  if (!draft) return
  const next = new Set(draft.bound_segment_indices)
  if (next.has(segIdx)) next.delete(segIdx)
  else next.add(segIdx)
  draft.bound_segment_indices = [...next].sort((a, b) => a - b)
}

function deepLinkAsset() {
  const query = new URLSearchParams((props.route || '').split('?')[1] || '')
  const asset = query.get('asset') || ''
  return /^[a-f0-9]{32}$/.test(asset) ? asset : ''
}

function scrollToHighlighted() {
  const targetId = deepLinkAsset()
  highlightedAsset.value = targetId
  if (!targetId) return
  nextTick(() => {
    const el = document.getElementById(`media-card-${targetId}`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
}

function scheduleOcrPoll(items, currentGen) {
  clearTimeout(pollTimer)
  const active = items.find(
    item => ['queued', 'running', 'indexing'].includes(item.ocr_status) && item.job_id,
  )
  if (!active) return
  pollTimer = setTimeout(() => void pollOcrJob(active.job_id, currentGen), 2000)
}

async function pollOcrJob(jobId, currentGen) {
  if (currentGen !== generation) return
  try {
    const job = await readAssetJob(jobId)
    if (currentGen !== generation) return
    if (['queued', 'running', 'indexing'].includes(job.status)) {
      pollTimer = setTimeout(() => void pollOcrJob(jobId, currentGen), 2000)
    } else {
      await load({ silent: true })
    }
  } catch {
    if (currentGen === generation) {
      pollTimer = setTimeout(() => void load({ silent: true }), 3000)
    }
  }
}

async function load({ silent = false } = {}) {
  const current = ++generation
  clearTimeout(pollTimer)
  controller?.abort()
  controller = new AbortController()
  if (!silent) {
    loading.value = true
    error.value = ''
  }
  try {
    const data = await readDocumentMedia(props.documentId, controller.signal)
    if (current !== generation) return
    chunks.value = data.chunks || []
    mediaList.value = data.media || []
    summary.value = data.summary || summary.value
    docFingerprint.value = data.parent_fingerprint || props.fingerprint || ''
    syncDrafts(mediaList.value)
    emit('summary', summary.value)
    scrollToHighlighted()
    scheduleOcrPoll(mediaList.value, current)
  } catch (failure) {
    if (current !== generation || failure.name === 'AbortError') return
    error.value = failure.message || '读取配图审核信息失败，请重试。'
  } finally {
    if (current === generation) loading.value = false
  }
}

async function saveItem(item) {
  const draft = drafts[item.id]
  if (!draft) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    const res = await updateArticleMedia(
      item.id,
      {
        bound_segment_indices: draft.bound_segment_indices,
        manual_description: draft.manual_description,
        review_status: 'approved',
      },
      activeFingerprint.value,
    )
    notice.value = res.index_updated
      ? '已保存配图绑定与文字描述，并已同步更新关键词与语义检索索引。'
      : '已保存配图绑定与审核状态。'
    await load({ silent: true })
    emit('updated', props.documentId)
  } catch (failure) {
    error.value = failure.message || '保存配图信息失败，请刷新后重试。'
  } finally {
    busyId.value = ''
  }
}

function pendingDestinationFor(item) {
  const local = pendingDestinations[item.id]
  if (local && local.destination_id && !local.approved) return local
  const saved = item.destination
  if (saved && saved.destination_id && !saved.approved) return saved
  return null
}

async function fetchSameHostMedia(item, targetHost) {
  const normalizedHost = String(targetHost || item.source_host || '').trim().toLowerCase()
  const targets = mediaList.value.filter(
    m => !m.current_version && (m.id === item.id || (normalizedHost && (m.source_host || '').toLowerCase() === normalizedHost)),
  )
  if (!targets.length) return
  let okCount = 0
  let skipCount = 0
  const errors = []
  for (const target of targets) {
    try {
      const res = await fetchArticleMedia(target.id, activeFingerprint.value)
      if (res.status === 'skipped') skipCount++
      else okCount++
    } catch (failure) {
      errors.push(failure.message || target.original_name)
    }
    delete pendingDestinations[target.id]
  }
  await load({ silent: true })
  emit('updated', props.documentId)
  if (errors.length && !okCount && !skipCount) {
    error.value = `补下载失败：${errors[0]}`
  } else {
    const parts = [`已允许来源 ${normalizedHost || '校内域名'}`]
    if (okCount) parts.push(`成功补下载 ${okCount} 张配图`)
    if (skipCount) parts.push(`跳过 ${skipCount} 张废图/黑名单图`)
    if (errors.length) parts.push(`${errors.length} 张未完成（${errors[0]}）`)
    notice.value = `${parts.join('，')}。`
  }
}

async function verifySource(item, { autoPrompt = true } = {}) {
  busyId.value = item.id
  if (autoPrompt) {
    error.value = ''
    notice.value = ''
  }
  try {
    const res = await verifyArticleMedia(item.id, activeFingerprint.value)
    if (res.approved) {
      await fetchSameHostMedia(item, res.destination?.host || item.source_host)
    } else if (res.destination?.destination_id) {
      pendingDestinations[item.id] = res.destination
      notice.value = `已核验来源 ${res.destination.host}，请核对卡片内显示的完整 IP 后点击「确认允许此来源并补下载同主机配图」。`
    } else {
      const reasonText = res.reason === 'destination_address_unsafe'
        ? '该域名解析到了禁止访问的内网/保留地址，无法放行。'
        : res.reason === 'dns_resolution_failed'
          ? '校园域名解析失败，请稍后重试。'
          : '该图片来源不在允许的校内域名（HTTPS 443）范围内，不能放行。'
      error.value = reasonText
    }
  } catch (failure) {
    error.value = failure.message || '核验图片来源失败，请检查门户采集器连接状态。'
  } finally {
    busyId.value = ''
  }
}

async function approveAndFetchSameHost(item, dest) {
  if (!dest?.destination_id) return
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await approveArticleMedia(item.id, dest.destination_id, activeFingerprint.value)
    await fetchSameHostMedia(item, dest.host || item.source_host)
  } catch (failure) {
    error.value = failure.message || '放行来源未完成；若域名解析变化，请重新点击「核验并允许来源」。'
  } finally {
    busyId.value = ''
  }
}

async function fetchMissingItem(item) {
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  let shouldVerify = false
  try {
    const res = await fetchArticleMedia(item.id, activeFingerprint.value)
    if (res.status === 'skipped') {
      const reasonMap = {
        media_blacklisted: '该图片命中重复废图黑名单，已按规则跳过入库。',
        small_image: '该图片尺寸过小（<100px），已自动判定为装饰图并跳过。',
        decorative_strip: '该图片属于极端长宽比装饰横幅/分割线，已跳过。',
      }
      notice.value = reasonMap[res.reason] || `未下载该图片（${res.reason || '已过滤'}）。`
    } else {
      notice.value = '配图补下载成功，已生成安全缩略图。'
    }
    delete pendingDestinations[item.id]
    await load({ silent: true })
    emit('updated', props.documentId)
  } catch (failure) {
    if (['unverified_destination_blocked', 'destination_unverified', 'asset_fetch_requires_permission'].includes(failure.code)) {
      shouldVerify = true
    } else {
      error.value = failure.message || '手动补下载未完成，请核对门户登录状态或稍后重试。'
    }
  } finally {
    busyId.value = ''
  }
  if (shouldVerify) {
    await verifySource(item, { autoPrompt: false })
  }
}

async function triggerOcr(item) {
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await triggerArticleMediaOcr(item.id, activeFingerprint.value)
    notice.value = '已提交 OCR 识别任务；识别期间原有缩略图与段落绑定保持不变。'
    await load({ silent: true })
  } catch (failure) {
    error.value = failure.message || '提交 OCR 任务失败，请稍后重试。'
  } finally {
    busyId.value = ''
  }
}

async function deleteItem(item, blacklistDuplicate) {
  if (blacklistDuplicate) {
    const ok = window.confirm(
      '确认删除此图片，并将其内容 SHA-256 指纹加入“跨文章重复废图黑名单”？（拉黑仅对后续新同步的通知生效）',
    )
    if (!ok) return
  } else {
    const ok = window.confirm(`确认删除配图「${item.original_name}」？`)
    if (!ok) return
  }
  busyId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    const res = await deleteArticleMedia(item.id, { blacklistDuplicate }, activeFingerprint.value)
    notice.value = res.blacklisted
      ? '已删除该配图，并已加入重复废图黑名单（仅对后续新同步生效）。'
      : '已删除该配图；如填写过人工描述或存在 OCR 子文档，索引已同步清理。'
    await load({ silent: true })
    if (blacklistOpen.value) void loadBlacklist()
    emit('updated', props.documentId)
  } catch (failure) {
    error.value = failure.message || '删除配图失败，请刷新后重试。'
  } finally {
    busyId.value = ''
  }
}

async function markAllReviewed() {
  batchBusy.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await markDocumentMediaReviewed(props.documentId, activeFingerprint.value)
    notice.value = `已将本篇共 ${res.updated_count} 张配图标记为「已审核」。`
    await load({ silent: true })
    emit('updated', props.documentId)
  } catch (failure) {
    error.value = failure.message || '标记已审核失败，请刷新后重试。'
  } finally {
    batchBusy.value = false
  }
}

async function loadBlacklist() {
  blacklistLoading.value = true
  blacklistError.value = ''
  try {
    const res = await readMediaBlacklist()
    blacklistItems.value = res.items || []
  } catch (failure) {
    blacklistError.value = failure.message || '读取黑名单列表失败。'
  } finally {
    blacklistLoading.value = false
  }
}

function toggleBlacklistPanel() {
  blacklistOpen.value = !blacklistOpen.value
  if (blacklistOpen.value) void loadBlacklist()
}

async function unblacklist(entry) {
  blacklistError.value = ''
  try {
    await removeMediaBlacklist(entry.sha256)
    notice.value = '已将该指纹移出黑名单（仅对后续新同步的通知生效）。'
    await loadBlacklist()
  } catch (failure) {
    blacklistError.value = failure.message || '移出黑名单失败。'
  }
}

function openLightbox(item) {
  lightboxItem.value = item
  nextTick(() => {
    if (lightboxDialog.value && !lightboxDialog.value.open) lightboxDialog.value.showModal()
  })
}

function closeLightbox() {
  if (lightboxDialog.value?.open) lightboxDialog.value.close()
  lightboxItem.value = null
}

function onLightboxBackdrop(event) {
  if (event.target !== lightboxDialog.value) return
  const r = lightboxDialog.value.getBoundingClientRect()
  if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) {
    closeLightbox()
  }
}

function formatTime(value) {
  if (!value) return '未知时间'
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      dateStyle: 'medium',
      timeStyle: 'short',
      timeZone: 'Asia/Shanghai',
    }).format(new Date(value))
  } catch {
    return String(value)
  }
}

function ocrBadge(status) {
  if (['queued', 'running', 'indexing'].includes(status)) return { text: 'OCR 处理中', cls: 'info' }
  if (['ready', 'partial'].includes(status)) return { text: 'OCR 已完成', cls: 'ok' }
  if (status === 'needs_review') return { text: 'OCR 无有效文字（仍展示）', cls: 'neutral' }
  if (['failed', 'interrupted'].includes(status)) return { text: 'OCR 未完成（仍展示）', cls: 'warn' }
  return null
}

watch(
  () => [props.documentId, props.fingerprint],
  () => {
    focusedSegment.value = null
    void load()
  },
  { immediate: true },
)

watch(
  () => props.route,
  () => scrollToHighlighted(),
)

onBeforeUnmount(() => {
  generation++
  clearTimeout(pollTimer)
  controller?.abort()
  if (lightboxDialog.value?.open) lightboxDialog.value.close()
})
</script>

<template>
  <section class="panel media-review-workspace" aria-labelledby="media-review-heading">
    <header class="mrw-header">
      <div>
        <h3 id="media-review-heading">配图审核与片段绑定</h3>
        <div class="mrw-summary-pills" role="status">
          <span class="m-pill">共 {{ summary.total }} 张</span>
          <span class="m-pill" :class="{ warn: summary.pending_count > 0 }">待审核 {{ summary.pending_count }}</span>
          <span v-if="summary.suspected_text_count > 0" class="m-pill alert">
            疑似文字图 {{ summary.suspected_text_count }}
          </span>
          <span v-if="summary.undownloaded_count > 0" class="m-pill warn">
            待补下载 {{ summary.undownloaded_count }}
          </span>
          <span class="m-pill ok">已审核 {{ summary.approved_count }}</span>
        </div>
      </div>
      <div class="mrw-top-actions">
        <button
          type="button"
          class="btn primary"
          :disabled="loading || batchBusy || summary.total === 0 || summary.pending_count === 0"
          @click="markAllReviewed"
        >
          标记本篇全部已审核
        </button>
        <button type="button" class="btn" :aria-expanded="blacklistOpen" @click="toggleBlacklistPanel">
          {{ blacklistOpen ? '收起黑名单管理' : '重复图黑名单' }}
        </button>
        <button type="button" class="btn" :disabled="loading" @click="load()">刷新</button>
      </div>
    </header>

    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice mrw-notice" role="status">{{ notice }}</p>

    <section v-if="blacklistOpen" class="mrw-blacklist" aria-label="跨文章重复废图黑名单">
      <div class="mrw-bl-head">
        <div>
          <strong>跨文章重复废图黑名单（SHA-256）</strong>
          <p class="source-meta">拉黑与移出黑名单均仅对后续新同步的通知生效，不影响已入库的历史通知图片。</p>
        </div>
        <button type="button" class="btn" :disabled="blacklistLoading" @click="loadBlacklist">刷新黑名单</button>
      </div>
      <p v-if="blacklistError" class="asset-error" role="alert">{{ blacklistError }}</p>
      <p v-else-if="blacklistLoading" class="source-meta" role="status">正在读取黑名单…</p>
      <p v-else-if="!blacklistItems.length" class="source-meta">当前没有已拉黑的重复图片指纹。</p>
      <ul v-else class="mrw-bl-list">
        <li v-for="entry in blacklistItems" :key="entry.sha256" class="mrw-bl-item">
          <div class="mrw-bl-info">
            <code>{{ entry.sha256.slice(0, 12) }}…</code>
            <span>{{ entry.original_name || '未命名图片' }}</span>
            <span class="source-meta">加入时间：{{ formatTime(entry.created_at) }}</span>
          </div>
          <button type="button" class="btn" @click="unblacklist(entry)">移出黑名单</button>
        </li>
      </ul>
    </section>

    <div v-if="loading" class="mrw-loading" role="status">正在读取正文片段与配图审核状态…</div>
    <div v-else class="media-review-grid">
      <section class="mrw-chunks-col" aria-label="正文切分片段">
        <div class="mrw-col-head">
          <h4>正文切分片段（共 {{ chunks.length }} 段）</h4>
          <p class="source-meta">点击片段可高亮对应配图；绑定关系基于原文段落/字符位置保存，重切片不丢失。</p>
        </div>
        <p v-if="!chunks.length" class="source-meta">当前通知暂无可展示的正文切分片段。</p>
        <div v-else class="mrw-chunk-list">
          <button
            v-for="seg in chunks"
            :key="seg.segment_index"
            type="button"
            class="mrw-chunk-card"
            :class="{ active: focusedSegment === seg.segment_index }"
            @click="toggleSegmentFocus(seg.segment_index)"
          >
            <div class="mrw-chunk-meta">
              <span class="mrw-seg-idx">片段 #{{ seg.segment_index + 1 }}</span>
              <span class="mrw-seg-loc">{{ seg.locator }}</span>
              <span v-if="boundCountBySegment.get(seg.segment_index)" class="m-badge ok">
                已绑 {{ boundCountBySegment.get(seg.segment_index) }} 张
              </span>
            </div>
            <p v-if="seg.context" class="source-meta">上文：{{ seg.context }}</p>
            <p class="mrw-chunk-text">{{ seg.text }}</p>
          </button>
        </div>
      </section>

      <section class="mrw-media-col" aria-label="配图审核清单">
        <div class="mrw-col-head">
          <h4>通知配图（共 {{ mediaList.length }} 张）</h4>
          <p v-if="focusedSegment !== null" class="source-meta">
            当前已高亮绑定至「片段 #{{ focusedSegment + 1 }}」的配图。
            <button type="button" class="link-btn" @click="focusedSegment = null">取消高亮</button>
          </p>
        </div>
        <p v-if="!mediaList.length" class="mrw-empty">本篇通知暂无已登记的正文配图。</p>
        <article
          v-for="item in mediaList"
          :id="`media-card-${item.id}`"
          :key="item.id"
          class="mrw-card"
          :class="{
            highlighted: highlightedAsset === item.id || matchesFocusedSegment(item),
            suspected: item.suspected_text_image,
          }"
        >
          <header class="mrw-card-head">
            <div class="mrw-card-title">
              <span class="mrw-order">#{{ item.display_order + 1 }}</span>
              <strong>{{ item.original_name }}</strong>
              <span v-if="item.image_width && item.image_height" class="source-meta">
                {{ item.image_width }}×{{ item.image_height }}
              </span>
            </div>
            <div class="mrw-badges">
              <span v-if="!item.current_version" class="m-badge warn">待补下载</span>
              <span v-if="!item.current_version && item.status === 'permission_required'" class="m-badge alert">
                来源待核验
              </span>
              <span v-else-if="item.current_version && item.review_status === 'approved'" class="m-badge ok">已审核</span>
              <span v-else-if="item.current_version" class="m-badge pending">待审核</span>
              <span v-if="item.suspected_text_image" class="m-badge alert">疑似文字图</span>
              <span v-if="ocrBadge(item.ocr_status)" class="m-badge" :class="ocrBadge(item.ocr_status).cls">
                {{ ocrBadge(item.ocr_status).text }}
              </span>
            </div>
          </header>

          <p v-if="item.suspected_text_image" class="mrw-suspected-tip">
            检测到短文配大图或竖长海报特征，建议检查图片是否包含通知正文未覆盖的关键文字；可填写下方“配图文字描述”或点击「识别图中文字(OCR)」。
          </p>

          <div class="mrw-preview-row">
            <div v-if="item.media_url && isSafeArticleMediaUrl(item.media_url)" class="mrw-thumb-wrap">
              <button
                type="button"
                class="mrw-thumb-btn"
                :aria-label="`查看大图：${item.original_name}`"
                @click="openLightbox(item)"
              >
                <img :src="item.media_url" :alt="item.manual_description || item.original_name" loading="lazy">
              </button>
              <div class="mrw-preview-links">
                <button type="button" class="link-btn" @click="openLightbox(item)">查看大图</button>
                <a v-if="item.download_url" :href="item.download_url" download>下载原图</a>
              </div>
            </div>
            <div v-else class="mrw-missing-box">
              <strong>该配图尚未下载本地副本</strong>
              <p class="source-meta">
                可能受单篇/单轮下载预算或来源核验限制；来源主机：{{ item.source_host || '校内门户' }}
              </p>
              <p v-if="item.message" class="source-meta">{{ item.message }}</p>
              <div v-if="pendingDestinationFor(item)" class="mrw-permission-box">
                <p>
                  <strong>请核对图片来源：</strong>
                  {{ pendingDestinationFor(item).host }} · HTTPS {{ pendingDestinationFor(item).port }}
                </p>
                <p class="source-meta">
                  当前地址：{{ (pendingDestinationFor(item).addresses || []).join('、') }}。仅放行此处显示的具体校园目的地。
                </p>
                <button
                  type="button"
                  class="btn primary"
                  :disabled="busyId === item.id"
                  @click="approveAndFetchSameHost(item, pendingDestinationFor(item))"
                >
                  确认允许此来源并补下载同主机配图
                </button>
              </div>
            </div>

            <div class="mrw-form-col">
              <div class="mrw-field">
                <div class="mrw-field-label">
                  <span>归属正文片段（可多选，跨切片边界时建议兼选上下两段）</span>
                  <span v-if="item.anchor?.manual_override" class="m-badge neutral">已人工调整</span>
                  <span v-if="isDirty(item)" class="m-badge warn">未保存更改</span>
                </div>
                <div v-if="chunks.length" class="mrw-bind-list">
                  <label v-for="seg in chunks" :key="seg.segment_index" class="mrw-bind-option">
                    <input
                      type="checkbox"
                      :checked="(drafts[item.id]?.bound_segment_indices || []).includes(seg.segment_index)"
                      :disabled="busyId === item.id"
                      @change="toggleBinding(item.id, seg.segment_index)"
                    >
                    <span>
                      <strong>#{{ seg.segment_index + 1 }}</strong> {{ seg.locator }} ·
                      {{ seg.text.slice(0, 26) }}{{ seg.text.length > 26 ? '…' : '' }}
                    </span>
                  </label>
                </div>
                <p v-else class="source-meta">暂无正文片段可供调整绑定。</p>
              </div>

              <label class="mrw-field">
                <span class="mrw-field-label">图片文字描述（保存后纳入关键词与语义检索，并以“关联配图说明”供模型参考）</span>
                <textarea
                  v-model="drafts[item.id].manual_description"
                  rows="2"
                  maxlength="2000"
                  :disabled="busyId === item.id"
                  placeholder="例如：2026年10月18日 9:00 科学楼二层大厅举行签约仪式，附各分论坛日程表……"
                />
              </label>
              <p v-if="item.anchor?.alt_text || item.anchor?.caption_text" class="source-meta">
                原文图注 / Alt：{{ item.anchor.caption_text || item.anchor.alt_text }}
              </p>
              <details v-if="item.ocr_preview_text" class="mrw-ocr-details">
                <summary>查看 OCR 识别摘要</summary>
                <p>{{ item.ocr_preview_text }}</p>
              </details>
            </div>
          </div>

          <footer class="mrw-card-actions">
            <template v-if="!item.current_version">
              <button
                v-if="item.status === 'permission_required'"
                type="button"
                class="btn primary"
                :disabled="busyId === item.id"
                @click="verifySource(item)"
              >
                核验并允许来源
              </button>
              <button
                type="button"
                class="btn"
                :class="{ primary: item.status !== 'permission_required' }"
                :disabled="busyId === item.id"
                @click="fetchMissingItem(item)"
              >
                立即补下载
              </button>
              <button
                type="button"
                class="btn danger-outline"
                :disabled="busyId === item.id"
                @click="deleteItem(item, false)"
              >
                删除
              </button>
            </template>
            <template v-else>
              <button
                type="button"
                class="btn primary"
                :disabled="busyId === item.id"
                @click="saveItem(item)"
              >
                保存
              </button>
              <button
                type="button"
                class="btn"
                :disabled="busyId === item.id || ['queued', 'running', 'indexing'].includes(item.ocr_status)"
                @click="triggerOcr(item)"
              >
                {{ ['queued', 'running', 'indexing'].includes(item.ocr_status) ? 'OCR 识别中…' : '识别图中文字(OCR)' }}
              </button>
              <button
                type="button"
                class="btn danger-outline"
                :disabled="busyId === item.id"
                @click="deleteItem(item, false)"
              >
                删除
              </button>
              <button
                type="button"
                class="btn danger"
                :disabled="busyId === item.id"
                @click="deleteItem(item, true)"
              >
                删除并拉黑同类重复图
              </button>
            </template>
          </footer>
        </article>
      </section>
    </div>

    <dialog
      ref="lightboxDialog"
      class="mrw-lightbox"
      aria-label="配图大图预览"
      @cancel.prevent="closeLightbox"
      @click="onLightboxBackdrop"
    >
      <div v-if="lightboxItem" class="mrw-lb-inner">
        <div class="mrw-lb-bar">
          <strong>{{ lightboxItem.original_name }}</strong>
          <div class="mrw-lb-actions">
            <a v-if="lightboxItem.download_url" class="button" :href="lightboxItem.download_url" download>下载原图</a>
            <button type="button" class="btn primary" @click="closeLightbox">关闭</button>
          </div>
        </div>
        <img :src="lightboxItem.media_url" :alt="lightboxItem.manual_description || lightboxItem.original_name">
        <p v-if="lightboxItem.manual_description" class="source-meta">
          <strong>关联配图说明：</strong>{{ lightboxItem.manual_description }}
        </p>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.media-review-workspace {
  margin-top: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.mrw-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line, #e1e9ec);
}
.mrw-header h3 {
  margin: 0 0 8px;
}
.mrw-summary-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.m-pill,
.m-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.5;
  background: var(--soft, #f1f7f7);
  color: var(--ink, #16343c);
}
.m-pill.ok,
.m-badge.ok {
  background: #e6f5ee;
  color: #156c42;
}
.m-pill.warn,
.m-badge.warn,
.m-badge.pending {
  background: #fff5db;
  color: #8a5b00;
}
.m-pill.alert,
.m-badge.alert {
  background: #fdecec;
  color: #a62b2b;
}
.m-badge.info {
  background: #e7f3fa;
  color: #0b638f;
}
.m-badge.neutral {
  background: #eff3f5;
  color: #53656c;
}
.mrw-top-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.mrw-notice {
  margin: 0;
  background: #eef8f7;
  color: #0f5f66;
}
.mrw-blacklist {
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 10px;
  padding: 14px;
  background: var(--soft, #f6fbfb);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mrw-bl-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
}
.mrw-bl-head p {
  margin: 4px 0 0;
}
.mrw-bl-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}
.mrw-bl-item {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  background: var(--surface, #fff);
  border: 1px solid var(--line, #e1e9ec);
  border-radius: 8px;
}
.mrw-bl-info {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}
.mrw-loading,
.mrw-empty {
  padding: 20px;
  text-align: center;
  color: var(--muted, #5b7078);
}
.media-review-grid {
  display: grid;
  grid-template-columns: minmax(260px, 0.9fr) minmax(0, 1.35fr);
  gap: 16px;
  align-items: start;
}
.mrw-col-head {
  margin-bottom: 10px;
}
.mrw-col-head h4 {
  margin: 0 0 4px;
}
.mrw-col-head p {
  margin: 0;
}
.mrw-chunk-list {
  display: grid;
  gap: 8px;
  max-height: 76dvh;
  overflow-y: auto;
  padding-right: 4px;
}
.mrw-chunk-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  text-align: left;
  padding: 10px 12px;
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 10px;
  background: var(--surface, #fff);
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.mrw-chunk-card.active {
  border-color: var(--accent, #087f89);
  background: #f0f9f9;
  box-shadow: 0 0 0 2px rgba(8, 127, 137, 0.14);
}
.mrw-chunk-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
.mrw-seg-idx {
  font-weight: 700;
  color: var(--accent, #087f89);
}
.mrw-seg-loc {
  color: var(--muted, #5b7078);
}
.mrw-chunk-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink, #16343c);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mrw-media-col {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.mrw-card {
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 12px;
  padding: 14px;
  background: var(--surface, #fff);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mrw-card.highlighted {
  border-color: var(--accent, #087f89);
  box-shadow: 0 0 0 2px rgba(8, 127, 137, 0.2);
}
.mrw-card.suspected {
  border-left: 4px solid #cf4a4a;
}
.mrw-card-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.mrw-card-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.mrw-card-title strong {
  overflow-wrap: anywhere;
}
.mrw-order {
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--soft, #edf6f5);
  color: var(--accent, #087f89);
  font-size: 12px;
  font-weight: 700;
}
.mrw-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.mrw-suspected-tip {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff6f6;
  color: #932e2e;
  font-size: 12.5px;
  line-height: 1.5;
}
.mrw-preview-row {
  display: grid;
  grid-template-columns: 180px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}
.mrw-thumb-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mrw-thumb-btn {
  display: block;
  width: 100%;
  padding: 4px;
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 8px;
  background: var(--soft, #f4f8fa);
  cursor: zoom-in;
}
.mrw-thumb-btn img {
  display: block;
  width: 100%;
  max-height: 180px;
  object-fit: contain;
  border-radius: 6px;
}
.mrw-preview-links {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
}
.mrw-preview-links a,
.link-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--accent, #087f89);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
}
.mrw-missing-box {
  padding: 14px;
  border: 1px dashed var(--border, #c5d6d8);
  border-radius: 8px;
  background: var(--soft, #f7fbfb);
  font-size: 12.5px;
  line-height: 1.55;
}
.mrw-permission-box {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid #d9c9a8;
  border-radius: 8px;
  background: #fffaf0;
  display: grid;
  gap: 6px;
}
.mrw-permission-box p {
  margin: 0;
}
.mrw-form-col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.mrw-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mrw-field-label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--muted, #5b7078);
}
.mrw-bind-list {
  display: grid;
  gap: 4px;
  max-height: 140px;
  overflow-y: auto;
  padding: 8px;
  border: 1px solid var(--line, #e1e9ec);
  border-radius: 8px;
  background: #fafdfd;
}
.mrw-bind-option {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 12.5px;
  line-height: 1.45;
  cursor: pointer;
}
.mrw-bind-option input {
  margin-top: 2px;
}
.mrw-field textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid var(--border, #cfe0e2);
  border-radius: 8px;
  font: inherit;
  font-size: 13px;
  line-height: 1.55;
  resize: vertical;
  background: var(--surface, #fff);
  color: var(--ink, #16343c);
}
.mrw-ocr-details {
  font-size: 12.5px;
  color: var(--muted, #5b7078);
}
.mrw-ocr-details p {
  margin: 6px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--soft, #f4f8fa);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mrw-card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--line, #e8eff0);
}
.btn.primary {
  background: var(--accent, #087f89);
  border-color: var(--accent, #087f89);
  color: #fff;
}
.btn.danger {
  background: #b73737;
  border-color: #b73737;
  color: #fff;
}
.btn.danger-outline {
  color: #a83232;
  border-color: #e2b8b8;
}
.asset-error {
  color: var(--danger, #a83f3f);
  margin: 0;
}
.mrw-lightbox {
  max-width: min(92vw, 960px);
  max-height: 90dvh;
  padding: 16px;
  border: 1px solid var(--border, #d8e4e5);
  border-radius: 12px;
  background: var(--surface, #fff);
}
.mrw-lightbox::backdrop {
  background: rgba(15, 36, 42, 0.56);
}
.mrw-lb-inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mrw-lb-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.mrw-lb-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.mrw-lb-inner img {
  max-width: 100%;
  max-height: 70dvh;
  object-fit: contain;
}
@media (max-width: 960px) {
  .media-review-grid {
    grid-template-columns: 1fr;
  }
  .mrw-chunk-list {
    max-height: 280px;
  }
}
@media (max-width: 640px) {
  .mrw-preview-row {
    grid-template-columns: 1fr;
  }
}
</style>
