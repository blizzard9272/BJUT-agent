<script setup>
import SourceAttachment from './SourceAttachment.vue'
import ArticleMediaModal from './ArticleMediaModal.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import MarkdownContent from './MarkdownContent.vue'
import { fileUrl, documentUrl, isSafeArticleMediaUrl, pdfPageUrl } from '../api'
const props = defineProps({ open: Boolean, mobile: Boolean, source: { type: Object, required: true }, indexedAt: String })
const emit = defineEmits(['close', 'open-portal'])
const dialog = ref(null)
const galleryOpen = ref(false)
const relatedMedia = computed(() => (props.source?.related_media || []).filter(item => isSafeArticleMediaUrl(item?.url)))
const articleMediaTotal = computed(() => Number(props.source?.article_media_total || 0))
const sourceHost = computed(() => {
  try { return new URL(props.source.url).hostname }
  catch { return '未提供来源网址' }
})
function dateTime(value) {
  return value ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(value)) : '未提供'
}
let previousFocus = null
watch(() => [props.open, props.mobile, props.source], async ([open, mobile, source], previous = []) => {
  if (!open || source !== previous[2]) galleryOpen.value = false
  if (open && (!previous[0] || source !== previous[2])) previousFocus = document.activeElement
  await nextTick()
  if (!open || !dialog.value) return
  if (mobile && !dialog.value.open) dialog.value.showModal()
  else if (!mobile) dialog.value.querySelector('button')?.focus()
}, { immediate: true })
function closed() {
  emit('close')
  nextTick(() => {
    if (previousFocus?.isConnected && previousFocus !== document.body) previousFocus.focus()
    else document.getElementById('question')?.focus()
  })
}
function backdrop(event) {
  if (!props.mobile || event.target !== dialog.value) return
  const r = dialog.value.getBoundingClientRect()
  if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) closed()
}
function keydown(event) {
  if (props.open && !props.mobile && event.key === 'Escape' && !event.isComposing) {
    event.preventDefault()
    closed()
  }
}
window.addEventListener('keydown', keydown)
onBeforeUnmount(() => window.removeEventListener('keydown', keydown))
</script>

<template>
  <component :is="mobile ? 'dialog' : 'aside'" v-if="open" ref="dialog" class="source-drawer" aria-labelledby="source-heading" @cancel.prevent="closed" @click="backdrop">
    <div class="drawer-head"><h2 id="source-heading">来源详情</h2><button type="button" class="icon-button" aria-label="关闭来源详情" @click="closed"><AppIcon name="close" /></button></div>
    <span class="badge">{{ source.origin === 'portal' ? '校园门户通知' : source.source_kind === 'attachment' ? '本地附件' : source.source_kind === 'local_document' ? '本地资料' : source.attachment ? '通知关联附件' : source.source_kind === 'file' ? '上传资料' : '官方网页' }}</span>
    <h2 v-if="!source.attachment" class="source-title">{{ source.title }}</h2>
    <div v-if="!source.attachment" class="source-meta"><p>来源：{{ source.attachment?.original_name || (source.source_kind === 'file' ? source.file_name : sourceHost) }}</p><template v-if="source.origin === 'portal'"><p>首次发布：{{ source.first_published_at_raw || source.first_published_at || '未提供' }}</p><p>最新更新：{{ source.latest_published_at_raw || source.latest_published_at || '未提供' }}</p><p>栏目日期：{{ source.list_published_at || '未提供' }}</p></template><p v-else>发布时间：{{ source.published_at || '未提供' }}</p><p>首次收录：{{ dateTime(source.collected_at) }}</p><template v-if="indexedAt"><p>{{ source.locator }}</p><p v-if="source.admission_year">招生年度：{{ source.admission_year }}（标题标示）</p><p>索引准备：{{ dateTime(indexedAt) }}</p></template></div>
    <p v-if="!indexedAt && source.locator" class="source-meta">{{ source.locator }}</p>
    <template v-if="!source.attachment"><hr class="rule"><h3>{{ indexedAt ? '检索依据的摘录' : '回答所依据的摘录' }}</h3><p v-if="indexedAt && source.context" class="source-meta">所属上文（原文）：{{ source.context }}</p><div class="preview-box faq-excerpt"><MarkdownContent :content="source.excerpt" trim-navigation /></div>
      <section v-if="relatedMedia.length || articleMediaTotal > 0" class="source-media-block" aria-label="关联原文配图">
        <div class="source-media-head">
          <strong>关联原文配图</strong>
          <span v-if="articleMediaTotal > 0" class="source-meta">本文共 {{ articleMediaTotal }} 张有效配图</span>
        </div>
        <div v-if="relatedMedia.length" class="source-media-list">
          <figure v-for="item in relatedMedia" :key="item.asset_id || item.url" class="source-media-item">
            <span class="source-meta">{{ item.locator_label || '正文关联配图' }}</span>
            <button type="button" class="source-media-thumb" :aria-label="`查看本文全部配图：${item.original_name}`" @click="galleryOpen = true">
              <img :src="item.url" :alt="item.manual_description || item.original_name" loading="lazy">
            </button>
            <p v-if="item.manual_description" class="source-media-desc">关联配图说明：{{ item.manual_description }}</p>
          </figure>
        </div>
        <button v-if="articleMediaTotal > 0" type="button" class="btn source-gallery-btn" @click="galleryOpen = true">
          查看本文全部配图（共 {{ articleMediaTotal }} 张）
        </button>
      </section>
    </template>
    <SourceAttachment v-if="source.attachment" :info="source.attachment" />
    <details v-if="source.attachment" class="source-quote-details"><summary>查看本段引用的文字摘录</summary><MarkdownContent :content="source.excerpt" trim-navigation /></details>
    <div v-if="!source.attachment" class="source-actions">
      <a v-if="pdfPageUrl(source)" class="button primary" :href="pdfPageUrl(source)" target="_blank" rel="noopener noreferrer">查看原件第{{ source.page_number }}页</a>
      <template v-if="fileUrl(source)"><a class="button primary" :href="fileUrl(source)" download>下载原件</a><a class="button" :href="`#materials/${source.document_id}`" @click="closed">查看资料正文</a></template>
      <button v-else-if="source.origin === 'portal'" type="button" class="button primary" @click="$emit('open-portal', source.document_id)">在独立门户窗口打开原文</button>
      <a v-else-if="source.origin === 'local' && Number.isInteger(source.document_id)" class="button primary" :href="`#materials/${source.document_id}`" @click="closed">查看资料正文</a>
      <a v-else-if="documentUrl(source.url)" class="button primary" :href="documentUrl(source.url)" target="_blank" rel="noopener noreferrer">打开官方原文</a>
      <a v-if="Number.isInteger(source.document_id) && articleMediaTotal > 0" class="button" :href="`#materials/${source.document_id}?tab=media`" @click="closed">审核本篇配图</a>
    </div>
    <p v-if="source.page_number" class="source-meta">对应原件第 {{ source.page_number }} 页；查看器打开该页的单页视图，显示 1/1。下载可取得完整原件。</p>
    <ArticleMediaModal
      v-if="!source.attachment && Number.isInteger(source.document_id)"
      :open="galleryOpen"
      :document-id="source.document_id"
      :title="source.title || ''"
      @close="galleryOpen = false"
    />
  </component>
</template>
<style scoped>
.source-media-block { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line, #e1e9ec); display: grid; gap: 10px; }
.source-media-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; }
.source-media-list { display: grid; gap: 10px; }
.source-media-item { margin: 0; padding: 8px; border: 1px solid var(--line, #d8e4e5); border-radius: 8px; display: grid; gap: 6px; }
.source-media-thumb { display: block; width: 100%; padding: 0; border: 0; background: transparent; cursor: zoom-in; }
.source-media-thumb img { display: block; max-width: 100%; max-height: 220px; object-fit: contain; border-radius: 6px; }
.source-media-desc { margin: 0; padding: 6px 8px; border-radius: 6px; background: #f4f9f9; border-left: 3px solid var(--accent, #087f89); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.source-gallery-btn { width: 100%; color: var(--accent, #087f89); border-color: #b7d7da; background: #f3faf9; }
</style>
