<script setup>
import { computed, ref, watch } from 'vue'
const props = defineProps({ assetId: String, versionId: String, block: Object, compact: Boolean })
const preview = computed(() => /^[a-f0-9]{32}$/.test(props.assetId || '') && /^b\d{4}$/.test(props.block?.id || '') && props.block.preview ? `/api/p33/assets/${props.assetId}/preview/${props.block.id}${props.versionId ? '?version_id='+props.versionId : ''}` : '')
const rows = computed(() => props.block?.table?.rows || [])
const selectedCell = ref('')
watch(() => [props.assetId, props.versionId, props.block?.id], () => { selectedCell.value = '' })
function cellLocation(row, col) {
  let label='', n=col+1
  while(n>0) { n--; label=String.fromCharCode(65+n%26)+label; n=Math.floor(n/26) }
  const start=props.block?.table?.row_start || 1
  const originalRow=start>1 ? (row===0 ? 1 : start+row-1) : row+1
  return props.block?.sheet ? `工作表“${props.block.sheet}” ${label}${originalRow}` : `原表第${originalRow}行、第${col+1}列`
}
function cellAt(row, col) {
  const cells = props.block?.table?.cells || []
  const owner = cells.find(cell => row >= cell.row && row < cell.row + cell.rowspan && col >= cell.col && col < cell.col + cell.colspan)
  if (owner && (owner.row !== row || owner.col !== col)) return null
  return owner || { text: rows.value[row]?.[col] ?? '', rowspan: 1, colspan: 1 }
}
const box = computed(() => {
  const b = props.block?.bbox, size = props.block?.image_size
  if (!b || !size || b.length !== 4 || size.some(n => !Number.isFinite(n) || n <= 0)) return null
  return { left: `${Math.max(0, b[0] / size[0] * 100)}%`, top: `${Math.max(0, b[1] / size[1] * 100)}%`, width: `${Math.max(0, (b[2] - b[0]) / size[0] * 100)}%`, height: `${Math.max(0, (b[3] - b[1]) / size[1] * 100)}%` }
})
</script>

<template>
  <section class="attachment-evidence" :aria-label="block?.locator || '附件依据'">
    <div class="evidence-toolbar"><span>{{ block?.locator }}</span><span v-if="rows.length">{{ rows.length }} 行 · {{ Math.max(...rows.map(row => row.length)) }} 列</span><span v-if="block?.trusted === false">识别需核对</span></div>
    <div v-if="rows.length" class="asset-table-scroll" tabindex="0" aria-label="可横向滚动的原表结构">
      <table><tbody><tr v-for="(row, ri) in rows" :key="ri"><template v-for="(_, ci) in row" :key="ci"><td v-if="cellAt(ri, ci)" :rowspan="cellAt(ri, ci).rowspan" :colspan="cellAt(ri, ci).colspan" :title="cellLocation(ri,ci)" :class="{ 'selected-cell': selectedCell === cellLocation(ri,ci) }" tabindex="0" @click="selectedCell=cellLocation(ri,ci)" @keydown.enter.prevent="selectedCell=cellLocation(ri,ci)" @keydown.space.prevent="selectedCell=cellLocation(ri,ci)">{{ cellAt(ri, ci).text }}</td></template></tr></tbody></table>
    </div>
    <p v-if="selectedCell" class="source-meta" role="status">当前位置：{{ selectedCell }}</p>
    <pre v-if="!rows.length && !compact" class="asset-text">{{ block?.text }}</pre>
    <figure v-if="preview" class="asset-picture">
      <div class="asset-picture-inner"><img :src="preview" :alt="`${block.locator}原图预览`" loading="lazy"><span v-if="box" class="asset-region" :style="box" aria-hidden="true" /></div>
      <figcaption>原图预览<span v-if="box">，标框为本段文字所在区域</span>。原件可独立下载。</figcaption>
    </figure>
  </section>
</template>

<style scoped>
.attachment-evidence { min-width: 0; margin: 12px 0; }
.evidence-toolbar { display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; padding:10px 0; color:var(--muted); font-size:12px; }
.asset-table-scroll { max-height:480px; scrollbar-gutter:auto; }
table { width:max-content; }
td { max-width:420px; line-height:1.7; }
tr:first-child td { position:sticky; top:0; z-index:1; background:var(--soft,#f1f7f7); }
tr:nth-child(even) td { background:#f8fafb; }
td:hover { background:#eef5f8; }
.asset-table-scroll { overflow-x: auto; max-width: 100%; border: 1px solid var(--line, #d8e4e5); border-radius: 8px; }
table { border-collapse: collapse; min-width: 100%; font-size: .9rem; }
td { border: 1px solid var(--line, #d8e4e5); padding: 9px 12px; min-width: 80px; vertical-align: top; white-space: pre-wrap; }
.selected-cell,td:focus-visible { outline:2px solid var(--accent,#087f89); outline-offset:-2px; background:var(--soft,#f1f7f7); }
tr:first-child { background: var(--soft, #f1f7f7); font-weight: 600; }
.asset-text { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; line-height: 1.8; }
.asset-picture { margin: 14px 0; }
.asset-picture-inner { position: relative; width: 100%; max-width: 900px; }
.asset-picture img { display: block; width: 100%; height: auto; }
.asset-region { position: absolute; border: 2px solid var(--accent, #087f89); background: #0b9a9a16; pointer-events: none; }
figcaption { font-size: .8rem; color: var(--muted, #647477); margin-top: 6px; }
</style>
