<script setup>
import { onBeforeUnmount, ref } from 'vue'
const state = ref(null)
const busy = ref(false)
const error = ref('')
const labels = { ready: '检索索引已就绪', building: '正在更新检索索引', interrupted: '索引更新中断，可重试恢复', stale: '资料已变化，索引待更新', degraded: '语义索引未就绪，当前使用关键词检索' }
const reasons = { dense_update_failed: '本地语义索引更新失败', dense_model_mismatch: '本地模型与配置不一致', dense_model_pin_missing: '尚未固定本地模型版本', dense_sources_changed: '资料版本已变化', dense_index_not_ready: '语义索引缺失或已失效', dense_update_interrupted: '上次更新进程已中断', dense_index_updating: '更新完成后自动切换', dense_index_invalid: '语义索引校验失败', bm25_index_failed: '关键词索引重建失败' }
let stopped = false, timer
const controller = new AbortController()
async function refresh() {
  try {
    const response = await fetch('/api/index-status', { signal: controller.signal })
    if (!response.ok) throw new Error()
    state.value = await response.json()
    error.value = ''
  } catch { if (!stopped) error.value = '暂时无法读取索引状态。' }
  finally { if (!stopped) timer = setTimeout(refresh, 2000) }
}
async function retry() {
  busy.value = true; error.value = ''
  try {
    const response = await fetch('/api/index-status/retry', { method: 'POST', signal: controller.signal })
    if (!response.ok) throw new Error()
    state.value = await response.json()
  } catch { if (!stopped) error.value = '更新未完成，请核对索引状态后重试。' }
  finally { busy.value = false }
}
refresh()
onBeforeUnmount(() => { stopped = true; clearTimeout(timer); controller.abort() })
</script>

<template>
  <div v-if="error || (state && state.status !== 'disabled')" class="notice" role="status" aria-live="polite">
    <span>{{ error || labels[state.status] || '索引状态待核对' }}</span>
    <span v-if="state?.status === 'building'">；{{ state.phase === 'bm25' ? '正在建立关键词索引' : '正在计算新增或变化的片段' }}</span>
    <span v-if="state?.bm25_status === 'stale'">；关键词索引也需更新</span>
    <span v-if="state?.reason">（{{ reasons[state.reason] || state.reason }}）</span>
    <span v-if="state?.status === 'ready' && state.computed !== undefined"> · 新算 {{ state.computed }}，复用 {{ state.reused }} · {{ state.elapsed_ms }} ms</span>
    <button v-if="state && ['degraded', 'interrupted', 'stale'].includes(state.status)" class="button" :disabled="busy" @click="retry">{{ busy ? '正在恢复…' : '重试索引' }}</button>
  </div>
</template>
