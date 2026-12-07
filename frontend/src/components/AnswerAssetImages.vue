<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { isSafeArticleMediaUrl } from '../api'
import ArticleMediaModal from './ArticleMediaModal.vue'

const props = defineProps({ sources: Array, sourceIds: Array })

const zoomedPic = ref(null)
const lightboxDialog = ref(null)
const galleryTarget = ref(null)

const citedSources = computed(() => {
  const allowed = new Set(props.sourceIds || [])
  return (props.sources || []).filter(source => allowed.has(source.citation_id))
})

const answerMedia = computed(() => {
  const seenOcr = new Set()
  const ocrList = []
  const seenArticle = new Set()
  const articleList = []

  for (const source of citedSources.value) {
    for (const item of source.attachment?.media || []) {
      if (!/^\/api\/p33\/assets\/[a-f0-9]{32}\/preview\/b\d{4}\?version_id=[a-f0-9]{32}$/.test(item.url || '') || seenOcr.has(item.url)) {
        continue
      }
      seenOcr.add(item.url)
      ocrList.push({
        key: `ocr:${item.url}`,
        kind: 'ocr',
        url: item.url,
        alt: item.locator ? `${source.attachment.original_name} ${item.locator}` : source.attachment.original_name,
        title: source.attachment.original_name,
        locator: item.locator || '',
        detailUrl: source.attachment.detail_url || '',
        downloadUrl: '',
        description: '',
      })
    }

    for (const item of source.related_media || []) {
      if (!item || !isSafeArticleMediaUrl(item.url)) continue
      const key = item.asset_id || item.url
      if (seenArticle.has(key)) continue
      seenArticle.add(key)
      articleList.push({
        key: `article:${key}`,
        kind: 'article',
        url: item.url,
        alt: item.manual_description || item.alt_text || item.original_name || source.title || '通知配图',
        docId: item.parent_document_id ?? source.document_id,
        title: item.original_name || item.parent_title || source.title || '通知配图',
        locator: item.locator_label || '',
        detailUrl: item.detail_url || '',
        downloadUrl: item.download_url || '',
        description: item.manual_description || '',
      })
    }
  }

  const pictures = [...ocrList, ...articleList].slice(0, 3)

  const shownByDoc = new Map()
  for (const pic of pictures) {
    if (pic.kind === 'article' && Number.isInteger(pic.docId)) {
      shownByDoc.set(pic.docId, (shownByDoc.get(pic.docId) || 0) + 1)
    }
  }

  const seenDocs = new Set()
  const galleries = []
  for (const source of citedSources.value) {
    const docId = source.document_id
    const total = Number(source.article_media_total || 0)
    if (!Number.isInteger(docId) || total <= 0 || seenDocs.has(docId)) continue
    seenDocs.add(docId)
    const shown = shownByDoc.get(docId) || 0
    if (total > shown) {
      galleries.push({
        documentId: docId,
        title: source.title || '本篇通知',
        total,
        shown,
      })
    }
  }

  return { pictures, galleries }
})

function shortTitle(text) {
  const value = String(text || '').trim()
  return value.length > 14 ? `${value.slice(0, 14)}…` : value
}

function openZoom(picture) {
  zoomedPic.value = picture
  nextTick(() => {
    if (lightboxDialog.value && !lightboxDialog.value.open) lightboxDialog.value.showModal()
  })
}

function closeZoom() {
  if (lightboxDialog.value?.open) lightboxDialog.value.close()
  zoomedPic.value = null
}

function onZoomBackdrop(event) {
  if (event.target !== lightboxDialog.value) return
  const rect = lightboxDialog.value.getBoundingClientRect()
  if (
    event.clientX < rect.left
    || event.clientX > rect.right
    || event.clientY < rect.top
    || event.clientY > rect.bottom
  ) {
    closeZoom()
  }
}

onBeforeUnmount(() => {
  if (lightboxDialog.value?.open) lightboxDialog.value.close()
})
</script>
<template>
  <div v-if="answerMedia.pictures.length || answerMedia.galleries.length" class="answer-asset-wrap">
    <div v-if="answerMedia.pictures.length" class="answer-asset-grid" aria-label="关联配图">
      <button
        v-for="picture in answerMedia.pictures"
        :key="picture.key"
        type="button"
        class="thumb-zoom-btn"
        :aria-label="`查看大图：${picture.alt}`"
        @click="openZoom(picture)"
      >
        <img :src="picture.url" :alt="picture.alt" loading="lazy">
      </button>
    </div>

    <div v-if="answerMedia.galleries.length" class="answer-media-more">
      <button
        v-for="g in answerMedia.galleries"
        :key="g.documentId"
        type="button"
        class="btn gallery-trigger"
        @click="galleryTarget = g"
      >
        {{ answerMedia.galleries.length === 1
          ? `查看本文全部配图（共 ${g.total} 张）`
          : `查看《${shortTitle(g.title)}》全部配图（共 ${g.total} 张）` }}
      </button>
    </div>

    <dialog
      ref="lightboxDialog"
      class="answer-media-lightbox"
      aria-label="配图大图预览"
      @cancel.prevent="closeZoom"
      @click="onZoomBackdrop"
    >
      <div v-if="zoomedPic" class="aml-inner">
        <div class="aml-bar">
          <strong>{{ zoomedPic.title }}</strong>
          <div class="aml-actions">
            <a v-if="zoomedPic.downloadUrl" class="button" :href="zoomedPic.downloadUrl" download>下载原图</a>
            <a v-if="zoomedPic.detailUrl" class="button" :href="zoomedPic.detailUrl" @click="closeZoom">查看出处</a>
            <button type="button" class="btn" @click="closeZoom">关闭</button>
          </div>
        </div>
        <img :src="zoomedPic.url" :alt="zoomedPic.alt">
        <p v-if="zoomedPic.description" class="aml-desc">
          关联配图说明：{{ zoomedPic.description }}
        </p>
      </div>
    </dialog>

    <ArticleMediaModal
      :open="Boolean(galleryTarget)"
      :document-id="galleryTarget?.documentId ?? null"
      :title="galleryTarget?.title || ''"
      @close="galleryTarget = null"
    />
  </div>
</template>
<style scoped>
.answer-asset-wrap {
  margin: 12px 0 14px;
  display: grid;
  gap: 10px;
}
.answer-asset-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 240px));
  gap: 10px;
  align-items: start;
}
.thumb-zoom-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 6px;
  border: 1px solid var(--line, #d8e4e5);
  border-radius: 10px;
  background: var(--surface, #fff);
  cursor: zoom-in;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.thumb-zoom-btn:hover {
  border-color: var(--accent, #087f89);
  box-shadow: 0 2px 10px rgba(8, 127, 137, 0.12);
}
.thumb-zoom-btn img {
  display: block;
  max-width: 100%;
  max-height: 260px;
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: 6px;
}
.answer-media-more {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.gallery-trigger {
  font-size: .84rem;
  color: var(--accent, #087f89);
  border-color: #b7d7da;
  background: #f3faf9;
}
.answer-media-lightbox {
  max-width: min(92vw, 960px);
  max-height: 90dvh;
  padding: 16px;
  border: 1px solid var(--border, #d8e4e5);
  border-radius: 12px;
  background: var(--surface, #fff);
}
.answer-media-lightbox::backdrop {
  background: rgba(15, 36, 42, 0.56);
}
.aml-inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.aml-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.aml-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.aml-inner img {
  max-width: 100%;
  max-height: 70dvh;
  object-fit: contain;
}
.aml-desc {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #f4f9f9;
  border-left: 3px solid var(--accent, #087f89);
  font-size: .84rem;
  line-height: 1.55;
  color: var(--ink, #16343c);
  overflow-wrap: anywhere;
}
@media (max-width: 540px) {
  .answer-asset-grid {
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  }
}
</style>
