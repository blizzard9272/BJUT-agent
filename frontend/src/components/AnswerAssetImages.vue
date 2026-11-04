<script setup>
import { computed } from 'vue'
const props = defineProps({ sources: Array, sourceIds: Array })
const pictures = computed(() => {
  const seen = new Set(), result = []
  for (const source of props.sources || []) {
    if (!(props.sourceIds || []).includes(source.citation_id)) continue
    for (const item of source.attachment?.media || []) {
      if (!/^\/api\/p33\/assets\/[a-f0-9]{32}\/preview\/b\d{4}\?version_id=[a-f0-9]{32}$/.test(item.url || '') || seen.has(item.url)) continue
      seen.add(item.url); result.push({ ...item, title: source.attachment.original_name, detail: source.attachment.detail_url })
    }
  }
  return result.slice(0, 3)
})
</script>
<template>
  <div v-if="pictures.length" class="answer-asset-images" aria-label="回答引用的原图">
    <figure v-for="picture in pictures" :key="picture.url"><img :src="picture.url" :alt="`${picture.title}，${picture.locator}`" loading="lazy"><figcaption>{{ picture.title }} · {{ picture.locator }} <a :href="picture.detail">查看原件与识别位置</a></figcaption></figure>
  </div>
</template>
<style scoped>
.answer-asset-images { margin: 14px 0; display: grid; gap: 12px; }
figure { margin: 0; padding: 10px; border: 1px solid var(--line, #d8e4e5); border-radius: 10px; }
img { display: block; max-width: 100%; max-height: 440px; object-fit: contain; }
figcaption { margin-top: 7px; font-size: .8rem; line-height: 1.6; color: var(--muted, #647477); overflow-wrap: anywhere; }
a { color: var(--accent, #087f89); }
</style>
