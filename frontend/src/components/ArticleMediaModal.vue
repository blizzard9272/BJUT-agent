<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { isSafeArticleMediaUrl, readDocumentMedia } from '../api'

const props = defineProps({
  open: Boolean,
  documentId: { type: Number, default: null },
  title: { type: String, default: '' },
})
const emit = defineEmits(['close'])

const dialog = ref(null)
const loading = ref(false)
const error = ref('')
const data = ref(null)
const zoomedItem = ref(null)

let controller = null
let generation = 0

const validMedia = computed(() =>
  (data.value?.media || []).filter(item => item.media_url && isSafeArticleMediaUrl(item.media_url)),
)

const displayTitle = computed(() => data.value?.parent_title || props.title || '本篇通知')

function bindingLabel(item) {
  const chunks = data.value?.chunks || []
  const indices = Array.isArray(item.bound_segment_indices) ? item.bound_segment_indices : []
  const labels = []
  for (const idx of indices) {
    const seg = chunks.find(c => c.segment_index === idx) || chunks[idx]
    if (seg?.locator && !labels.includes(seg.locator)) labels.push(seg.locator)
  }
  if (labels.length) return labels.join('、')
  const prevP = item.anchor?.prev_paragraph_index
  return prevP ? `正文第${prevP}段附近` : '正文关联配图'
}

async function loadMedia() {
  if (!props.open || !Number.isInteger(props.documentId)) return
  const current = ++generation
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  zoomedItem.value = null
  try {
    const result = await readDocumentMedia(props.documentId, controller.signal)
    if (current !== generation) return
    data.value = result
  } catch (failure) {
    if (current !== generation || failure.name === 'AbortError') return
    error.value = failure.message || '暂时无法加载本文全部配图，请稍后重试。'
  } finally {
    if (current === generation) loading.value = false
  }
}

function close() {
  zoomedItem.value = null
  if (dialog.value?.open) dialog.value.close()
  emit('close')
}

function onBackdrop(event) {
  if (event.target !== dialog.value) return
  const rect = dialog.value.getBoundingClientRect()
  if (
    event.clientX < rect.left
    || event.clientX > rect.right
    || event.clientY < rect.top
    || event.clientY > rect.bottom
  ) {
    close()
  }
}

watch(
  () => [props.open, props.documentId],
  async ([open]) => {
    await nextTick()
    if (!dialog.value) return
    if (open) {
      if (!dialog.value.open) dialog.value.showModal()
      void loadMedia()
    } else {
      generation++
      controller?.abort()
      zoomedItem.value = null
      if (dialog.value.open) dialog.value.close()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  generation++
  controller?.abort()
  if (dialog.value?.open) dialog.value.close()
})
</script>

<template>
  <dialog
    ref="dialog"
    class="article-media-dialog"
    aria-labelledby="article-media-dialog-title"
    @cancel.prevent="close"
    @click="onBackdrop"
  >
    <div class="amd-shell">
      <header class="amd-header">
        <div>
          <h2 id="article-media-dialog-title">《{{ displayTitle }}》全部有效配图（共 {{ validMedia.length }} 张）</h2>
          <p class="source-meta">按原文阅读顺序列出当前已入库并可展示的正文配图；点击缩略图可查看大图。</p>
        </div>
        <button type="button" class="btn amd-close" aria-label="关闭配图弹层" @click="close">关闭</button>
      </header>

      <div v-if="loading" class="amd-state" role="status">正在读取本文全部配图…</div>
      <div v-else-if="error" class="amd-state error" role="alert">
        <p>{{ error }}</p>
        <button type="button" class="btn" @click="loadMedia">重试读取</button>
      </div>
      <div v-else-if="zoomedItem" class="amd-zoom">
        <div class="amd-zoom-bar">
          <div>
            <strong>第 {{ zoomedItem.display_order + 1 }} 张 · {{ zoomedItem.original_name }}</strong>
            <span class="source-meta"> · {{ bindingLabel(zoomedItem) }}</span>
            <span v-if="zoomedItem.image_width && zoomedItem.image_height" class="source-meta">
              · {{ zoomedItem.image_width }}×{{ zoomedItem.image_height }}
            </span>
          </div>
          <div class="amd-zoom-actions">
            <a v-if="zoomedItem.download_url" class="button" :href="zoomedItem.download_url" download>下载原图</a>
            <button type="button" class="btn primary" @click="zoomedItem = null">关闭大图</button>
          </div>
        </div>
        <div class="amd-zoom-frame">
          <img :src="zoomedItem.media_url" :alt="zoomedItem.manual_description || zoomedItem.original_name">
        </div>
        <p v-if="zoomedItem.manual_description" class="amd-caption-box">
          <strong>关联配图说明：</strong>{{ zoomedItem.manual_description }}
        </p>
        <p v-else-if="zoomedItem.anchor?.alt_text || zoomedItem.anchor?.caption_text" class="source-meta">
          原文图注：{{ zoomedItem.anchor.caption_text || zoomedItem.anchor.alt_text }}
        </p>
      </div>
      <div v-else-if="!validMedia.length" class="amd-state">本篇通知当前没有可展示的有效配图。</div>
      <div v-else class="amd-grid">
        <article v-for="(item, idx) in validMedia" :key="item.id" class="amd-card">
          <div class="amd-card-head">
            <span class="amd-order">第 {{ idx + 1 }} 张</span>
            <span class="amd-loc">{{ bindingLabel(item) }}</span>
            <span v-if="item.image_width && item.image_height" class="amd-dim">
              {{ item.image_width }}×{{ item.image_height }}
            </span>
          </div>
          <button
            type="button"
            class="amd-thumb-btn"
            :aria-label="`查看大图：${item.original_name}`"
            @click="zoomedItem = item"
          >
            <img :src="item.media_url" :alt="item.manual_description || item.original_name" loading="lazy">
          </button>
          <p v-if="item.manual_description" class="amd-caption-box">
            <strong>关联配图说明：</strong>{{ item.manual_description }}
          </p>
          <p v-else-if="item.anchor?.alt_text || item.anchor?.caption_text" class="amd-alt-note">
            原文图注：{{ item.anchor.caption_text || item.anchor.alt_text }}
          </p>
          <footer class="amd-card-foot">
            <span class="amd-filename" :title="item.original_name">{{ item.original_name }}</span>
            <div class="amd-links">
              <a :href="`#materials/${documentId}?tab=media&asset=${item.id}`" @click="close">前往配图审核</a>
              <a v-if="item.download_url" :href="item.download_url" download>下载原图</a>
            </div>
          </footer>
        </article>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.article-media-dialog {
  width: min(980px, calc(100vw - 24px));
  max-height: calc(100dvh - 32px);
  padding: 0;
  border: 1px solid var(--border, #d8e4e5);
  border-radius: var(--radius, 12px);
  background: var(--surface, #fff);
  color: var(--ink, #16343c);
  box-shadow: 0 22px 54px rgba(15, 42, 48, 0.22);
}
.article-media-dialog::backdrop {
  background: rgba(15, 36, 42, 0.54);
  backdrop-filter: blur(2px);
}
.amd-shell {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 34px);
  padding: 20px;
  gap: 14px;
  overflow-y: auto;
}
.amd-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  border-bottom: 1px solid var(--line, #e1e9ec);
  padding-bottom: 12px;
}
.amd-header h2 {
  margin: 0 0 4px;
  font-size: 18px;
  line-height: 1.4;
}
.amd-header p {
  margin: 0;
}
.amd-close {
  flex-shrink: 0;
}
.amd-state {
  padding: 24px 12px;
  text-align: center;
  color: var(--muted, #5b7078);
}
.amd-state.error {
  color: var(--danger, #a83f3f);
}
.amd-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 14px;
}
.amd-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 10px;
  background: var(--surface, #fff);
}
.amd-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
.amd-order {
  padding: 2px 7px;
  border-radius: 999px;
  background: #edf6f5;
  color: var(--accent, #087f89);
  font-weight: 600;
}
.amd-loc {
  color: var(--ink, #16343c);
  font-weight: 500;
}
.amd-dim {
  margin-left: auto;
  color: var(--muted, #5b7078);
}
.amd-thumb-btn {
  display: block;
  width: 100%;
  padding: 4px;
  border: 1px solid var(--line, #e1e9ec);
  border-radius: 8px;
  background: var(--soft, #f4f8fa);
  cursor: zoom-in;
}
.amd-thumb-btn img {
  display: block;
  width: 100%;
  max-height: 240px;
  object-fit: contain;
  border-radius: 6px;
}
.amd-caption-box {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #f4f9f9;
  border-left: 3px solid var(--accent, #087f89);
  font-size: 12.5px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.amd-alt-note {
  margin: 0;
  font-size: 12px;
  color: var(--muted, #5b7078);
  overflow-wrap: anywhere;
}
.amd-card-foot {
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px solid var(--line, #e8eff0);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
}
.amd-filename {
  color: var(--muted, #5b7078);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.amd-links {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.amd-links a {
  color: var(--accent, #087f89);
}
.amd-zoom {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.amd-zoom-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.amd-zoom-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.amd-zoom-frame {
  padding: 12px;
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 10px;
  background: var(--soft, #f4f8fa);
  text-align: center;
}
.amd-zoom-frame img {
  max-width: 100%;
  max-height: 62dvh;
  object-fit: contain;
}
@media (max-width: 640px) {
  .amd-shell {
    padding: 14px;
  }
  .amd-grid {
    grid-template-columns: 1fr;
  }
}
</style>
