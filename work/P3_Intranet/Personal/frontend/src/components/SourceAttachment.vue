<script setup>
import { ref, watch } from 'vue'
import AttachmentEvidence from './AttachmentEvidence.vue'
const props = defineProps({ info: Object })
const block = ref(null), error = ref(''), selected = ref('')
let version = 0
async function choose(position) {
  if (!position) return
  const current = ++version; block.value = null; error.value = ''; selected.value = position.block_id
  if (!/^\/api\/p33\/assets\/[a-f0-9]{32}\/blocks\/b\d{4}\?version_id=[a-f0-9]{32}$/.test(position.url || '')) return
  try {
    const response = await fetch(position.url), value = await response.json()
    if (current !== version) return
    if (!response.ok) throw new Error(value.detail?.message || '此附件依据已变化，请重新提问。')
    block.value = value.block
  } catch (e) { if (current === version) error.value = e.message }
}
watch(() => props.info, () => { version++; block.value = null; if (props.info?.positions?.length) choose(props.info.positions[0]) }, { immediate: true })
</script>
<template>
  <section v-if="info" class="source-attachment" aria-label="关联附件原件与位置">
    <p><strong>{{ info.original_name }}</strong></p><p class="source-meta">所属通知：{{ info.parent_title }}<span v-if="info.status === 'partial'"> · 部分内容已解析</span></p>
    <div class="source-actions"><a class="button primary" :href="info.download_url" download>下载附件原件</a><a class="button" :href="info.detail_url">查看所属通知及全部附件</a></div>
    <label v-if="info.positions?.length" class="asset-locations">原件位置 <select :value="selected" @change="choose(info.positions.find(position => position.block_id === $event.target.value))"><option v-for="position in info.positions" :key="position.block_id" :value="position.block_id">{{ position.locator }}</option></select></label>
    <p v-if="error" role="alert">{{ error }}</p>
    <AttachmentEvidence v-if="block" :asset-id="info.asset_id" :version-id="info.version_id" :block="block" />
    <a v-if="block?.page && /\.pdf$/i.test(info.original_name)" class="button" :href="`/api/p33/assets/${info.asset_id}/pages/${block.page}?version_id=${info.version_id}`" target="_blank" rel="noopener noreferrer">打开原件物理第{{ block.page }}页</a>
    <p v-for="warning in info.warnings" :key="warning" class="source-meta">{{ warning }}</p>
  </section>
</template>
<style scoped>
.source-attachment { border-top: 1px solid var(--line, #d8e4e5); padding-top: 14px; margin-top: 18px; }
.asset-locations { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
.asset-locations .btn { font-size: .82rem; white-space: normal; text-align: left; }
.asset-locations { display:grid; grid-template-columns:auto minmax(0,1fr); align-items:center; color:var(--muted); font-size:12px; }
select { padding:9px 12px; border:1px solid var(--border); border-radius:8px; background:white; color:var(--ink); min-width:0; width:100%; font:inherit; }
button[aria-pressed=true] { outline: 2px solid var(--accent, #087f89); outline-offset: 1px; }
</style>
