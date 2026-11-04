<script setup>
import { nextTick, onMounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
const model = defineModel({ type: String, default: '' })
const props = defineProps({ mobile: Boolean, disabled: Boolean, compact: Boolean })
const emit = defineEmits(['submit', 'empty'])
const input = ref(null)
async function fitText() {
  if (!props.compact) return
  await nextTick()
  if (!input.value) return
  input.value.style.height = '24px'
  input.value.style.height = Math.min(160, Math.max(24, input.value.scrollHeight)) + 'px'
}
watch(model, fitText)
onMounted(fitText)
function submit() {
  if (props.disabled) return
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
  <form id="question-form" class="composer" :class="{ 'inline-composer': compact }" @submit.prevent="submit">
    <label class="sr-only" for="question">请输入问题</label>
    <textarea id="question" ref="input" v-model="model" name="question" rows="1" maxlength="1000" :disabled="props.disabled" :placeholder="props.mobile ? '输入问题…' : compact ? '输入问题，例如：图书馆周末几点开放？' : '输入问题，例如：2027 年硕士招生章程在哪里查看？'" @keydown="keydown" />
    <div class="composer-footer"><span class="composer-hint">Enter 发送</span><button type="submit" class="send-button" :disabled="props.disabled" aria-label="发送问题"><AppIcon name="arrow" /></button></div>
  </form>
</template>

<style scoped>
.composer.inline-composer { display:flex; flex-direction:row; align-items:center; gap:16px; min-height:72px; padding:12px 16px 12px 20px; border-radius:18px; box-shadow:0 6px 24px #0e749008; }
.inline-composer textarea { flex:1; min-width:0; width:auto; min-height:24px; max-height:160px; margin:0; padding:0; line-height:24px; resize:none; background:transparent; }
.composer.inline-composer:focus-within { border-color:var(--accent); box-shadow:0 0 0 3px #00aacc12; }
.inline-composer textarea:focus-visible { outline:none; box-shadow:none; }
.inline-composer .composer-footer { flex:none; display:flex; align-items:center; gap:16px; margin:0; padding:0; }
.inline-composer .composer-hint { white-space:nowrap; }
.inline-composer .send-button { width:44px; height:44px; flex:none; }
.inline-composer .send-button:disabled { opacity:.45; cursor:default; }
@media(max-width:767px) { .composer.inline-composer { gap:10px; padding:10px 12px 10px 16px; min-height:64px; } .inline-composer .composer-footer { gap:8px; } .inline-composer .composer-hint { display:none; } }
</style>
