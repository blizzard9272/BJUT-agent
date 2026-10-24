<script setup>
import { ref, watch } from 'vue'
const props = defineProps({ pages: { type: Array, required: true }, documentId: Number })
const number = ref(1)
watch(() => props.pages, () => { number.value = 1 })
</script>

<template>
  <div class="pdf-pages">
    <div class="pdf-page-controls">
      <button type="button" class="btn" :disabled="number === 1" @click="number--">上一页</button>
      <label>物理页码 <select v-model="number" aria-label="物理页码"><option v-for="page in pages" :key="page.page_number" :value="page.page_number">第 {{ page.page_number }} 页{{ page.body ? '' : '（无可提取文字）' }}</option></select></label>
      <span>共 {{ pages.length }} 页</span>
      <button type="button" class="btn" :disabled="number === pages.length" @click="number++">下一页</button>
    </div>
    <p class="muted">原件第 {{ number }} 页 · 按提取顺序展示，请核对多栏、表格及脚注。</p>
    <div class="preview-box import-preview-body upload-preview-body material-text" tabindex="0" :aria-label="`第${number}页提取正文`">{{ pages[number - 1].body || '本页无可提取文字，未参与检索；可能为空白或图片页，暂不支持 OCR。' }}</div>
    <template v-if="documentId">
      <a class="button" :href="`/api/documents/${documentId}/pages/${number}`" target="_blank" rel="noopener noreferrer">查看原件第{{ number }}页</a>
      <p class="muted">浏览器打开原件中的这一页，页内内容保持原样；查看器显示 1/1 是本次单页视图。全文请下载原件。若浏览器不支持 PDF 预览，可下载后核对。</p>
    </template>
  </div>
</template>
