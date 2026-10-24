<script setup>
import { ref } from 'vue'
import AppIcon from './AppIcon.vue'
const model = defineModel({ type: String, default: '' })
const props = defineProps({ mobile: Boolean })
const emit = defineEmits(['submit', 'empty'])
const input = ref(null)
function submit() {
  if (!model.value.trim()) {
    emit('empty')
    input.value?.focus()
    return
  }
  emit('submit', model.value.trim())
}
function keydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault()
    submit()
  }
}
defineExpose({ focus: () => input.value?.focus() })
</script>

<template>
  <form id="question-form" class="composer" @submit.prevent="submit">
    <label class="sr-only" for="question">请输入问题</label>
    <textarea id="question" ref="input" v-model="model" name="question" rows="1" maxlength="1000" :placeholder="props.mobile ? '输入问题…' : '输入问题，例如：2027 年硕士招生章程在哪里查看？'" @keydown="keydown" />
    <div class="composer-footer"><span class="composer-hint">Enter 发送</span><button type="submit" class="send-button" aria-label="发送问题"><AppIcon name="arrow" /></button></div>
  </form>
</template>
