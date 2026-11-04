<script setup>
import { nextTick, onMounted, ref } from 'vue'
import { conversationRequest } from '../conversations'
const props = defineProps({ conversation: { type: Object, required: true }, action: { type: String, required: true } })
const emit = defineEmits(['close', 'updated'])
const dialog = ref(null), input = ref(null), title = ref(props.conversation.title), error = ref(''), saving = ref(false)
// Preserve the revision captured when the action opened, across list refreshes.
const target = { ...props.conversation }
async function save() {
  if (saving.value || (props.action === 'rename' && !title.value.trim())) return
  saving.value = true; error.value = ''
  try {
    const remove = props.action === 'delete'
    await conversationRequest('/' + target.thread_id + (remove ? '?revision=' + target.revision : ''), {
      method: remove ? 'DELETE' : 'PATCH', ...(!remove ? { body: { title: title.value.trim(), revision: target.revision } } : {}),
    })
    emit('updated', { thread_id: target.thread_id, action: props.action, title: title.value.trim() })
    emit('close')
  } catch (e) { error.value = e.message || '操作失败，请稍后重试。' }
  finally { saving.value = false }
}
function close() { if (!saving.value) emit('close') }
function backdrop(event) {
  if (event.target !== dialog.value) return
  const r = dialog.value.getBoundingClientRect()
  if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) close()
}
onMounted(async () => { dialog.value.showModal(); await nextTick(); if (props.action === 'rename') { input.value?.focus(); input.value?.select() } })
</script>
<template>
  <dialog ref="dialog" class="conversation-dialog" aria-labelledby="conversation-dialog-heading" @cancel.prevent="close" @click="backdrop">
    <form @submit.prevent="save">
      <h2 id="conversation-dialog-heading">{{ action === 'rename' ? '重命名会话' : '删除会话' }}</h2>
      <template v-if="action === 'rename'"><label for="conversation-name">会话名称</label><input id="conversation-name" ref="input" v-model="title" maxlength="80" required :disabled="saving" :aria-invalid="Boolean(error)" aria-describedby="conversation-dialog-error"></template>
      <template v-else><p class="delete-title">{{ target.title }}</p><p>删除后，该会话将从历史列表中移除，后台历史记录和调用账本仍保留。</p></template>
      <p v-if="error" id="conversation-dialog-error" class="dialog-error" role="alert">{{ error }}</p>
      <div class="dialog-actions"><button class="btn" type="button" :disabled="saving" @click="close">取消</button><button class="button primary" type="submit" :class="{ 'delete-confirm': action === 'delete' }" :disabled="saving || (action === 'rename' && !title.trim())">{{ saving ? '保存中…' : action === 'rename' ? '保存' : '确认删除' }}</button></div>
    </form>
  </dialog>
</template>
<style scoped>
.conversation-dialog { width:min(420px, calc(100vw - 32px)); max-height:calc(100dvh - 48px); padding:24px; border:1px solid var(--border); border-radius:16px; color:var(--ink); box-shadow:0 16px 64px #12364c24; }
.conversation-dialog::backdrop { background:#102c404d; }
h2 { margin:0 0 24px; font-size:18px; }
label { display:block; margin-bottom:8px; font-size:14px; }
input { display:block; width:100%; padding:12px; border:1px solid var(--border); border-radius:8px; font:inherit; color:inherit; }
p { line-height:1.8; color:var(--muted); }
.delete-title { color:var(--ink); font-weight:600; overflow-wrap:anywhere; }
.dialog-error { color:var(--error); }
.dialog-actions { display:flex; justify-content:flex-end; gap:12px; margin-top:24px; }
.dialog-actions button { min-height:44px; }
.delete-confirm { background:var(--error); border-color:var(--error); }
</style>
