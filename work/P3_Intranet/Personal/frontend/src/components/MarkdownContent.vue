<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../markdown'

const props = defineProps({
  content: { type: String, default: '' },
  trimNavigation: { type: Boolean, default: false },
})

// markdown-it escapes raw HTML and rejects unsafe URL schemes; only its parsed output reaches v-html.
const rendered = computed(() => renderMarkdown(props.content, { trimNavigation: props.trimNavigation }))
</script>

<template>
  <div class="markdown-content" v-html="rendered" />
</template>
