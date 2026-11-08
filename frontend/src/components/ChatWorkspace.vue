<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import QuestionComposer from './QuestionComposer.vue'
import ConversationPreview from './ConversationPreview.vue'
import SourcePanel from './SourcePanel.vue'
import { conversationRequest, runConversationTurn, validateTurns } from '../conversations'
import { copyableAnswerText } from '../answerPresentation'
import { openPortalSource } from '../api'

const props = defineProps({ mobile: Boolean, spaceId: { type: String, required: true }, visible: Boolean })
const emit = defineEmits(['sidebar', 'notify'])
const items = ref([]), listError = ref(''), listLoading = ref(false), listCursor = ref(null)
const active = ref(''), meta = ref(null), turns = ref([]), older = ref(null), loading = ref(/^#chat\/[a-f0-9]{32}$/.test(location.hash)), error = ref('')
const question = ref(''), composer = ref(null), selectedSource = ref(null), preparing = ref(false)
const turnList = ref(null)
const inFlight = new Map(), controllers = new Set()
const draftKey = 'bjut-conversation-drafts:' + props.spaceId
const currentKey = 'bjut-conversation-current:' + props.spaceId
const pendingKey = 'bjut-conversation-prepare:' + props.spaceId
const webKey = 'bjut-web-enabled:' + props.spaceId
const web = ref(readStorage(webKey, false) === true)
watch(web, value => writeStorage(webKey, Boolean(value)))
let version = 0, listVersion = 0, disposed = false, poll, refreshBusy = false, historyController, lastRead = 0
const busy = computed(() => preparing.value || turns.value.some(row => row.status === 'running'))
const canSend = computed(() => !loading.value && !busy.value && !error.value)
const limitReached = computed(() => turns.value.at(-1)?.turn_no >= 32)
const restoring = computed(() => loading.value && !turns.value.length)
const newConversation = computed(() => !active.value && !preparing.value && !loading.value)
function readStorage(key, fallback = null) { try { return JSON.parse(localStorage.getItem(key) || 'null') ?? fallback } catch { return fallback } }
function writeStorage(key, value) { try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* DB remains authoritative */ } }
function saveDraft() { const drafts = readStorage(draftKey, {}); drafts[active.value || 'new'] = question.value; writeStorage(draftKey, drafts) }
function publish() { emit('sidebar', { items: items.value, active: active.value, loading: listLoading.value, error: listError.value, hasMore: Boolean(listCursor.value) }) }
watch([items, active, listLoading, listError, listCursor], publish, { deep: true })
watch(question, saveDraft)
function routeId() { return /^#chat\/([a-f0-9]{32})$/.exec(location.hash)?.[1] || '' }
async function scrollToLatest() { await nextTick(); if (turnList.value) turnList.value.scrollTop = turnList.value.scrollHeight }
function setRoute(tid) { const hash = tid ? '#chat/' + tid : '#chat'; if (location.hash !== hash) location.hash = hash }
async function loadList(more = false) {
  const v = ++listVersion
  listLoading.value = true; listError.value = ''
  try {
    const data = await conversationRequest(more && listCursor.value ? '?before=' + listCursor.value : '')
    if (disposed || v !== listVersion) return
    items.value = more ? [...items.value, ...data.items.filter(row => !items.value.some(old => old.thread_id === row.thread_id))] : data.items
    listCursor.value = data.next_cursor
  } catch (e) { if (!disposed && v === listVersion) listError.value = e.message || '读取会话失败。' }
  finally { if (!disposed && v === listVersion) listLoading.value = false }
}
function newChat(updateRoute = true) {
  historyController?.abort()
  saveDraft(); version++; active.value = ''; meta.value = null; turns.value = []; older.value = null
  loading.value = false; selectedSource.value = null; error.value = ''
  question.value = readStorage(draftKey, {}).new || ''; writeStorage(currentKey, ''); if (updateRoute) setRoute('')
  nextTick(() => composer.value?.focus())
}
async function open(tid, updateRoute = true) {
  historyController?.abort()
  const controller = historyController = new AbortController()
  const sameConversation = active.value === tid
  saveDraft(); const v = ++version
  active.value = tid; loading.value = true
  if (!sameConversation) { meta.value = null; turns.value = []; older.value = null }
  selectedSource.value = null; error.value = ''
  question.value = readStorage(draftKey, {})[tid] || ''; writeStorage(currentKey, tid)
  if (updateRoute) setRoute(tid)
  try {
    const data = validateTurns(await conversationRequest('/' + tid + '/turns', { signal: controller.signal }))
    if (disposed || v !== version) return
    meta.value = data.conversation; turns.value = data.items; older.value = data.next_cursor
    lastRead = Date.now()
    void scrollToLatest()
  } catch (e) { if (!disposed && v === version && e.name !== 'AbortError') error.value = e.message || '读取历史失败，请重试。' }
  finally { if (!disposed && v === version) loading.value = false }
}
async function refresh() {
  if (!active.value || loading.value || refreshBusy || disposed || document.hidden || !props.visible) return
  refreshBusy = true
  const tid = active.value, v = version
  const nearBottom = !turnList.value || turnList.value.scrollHeight - turnList.value.scrollTop - turnList.value.clientHeight < 120
  try {
    const data = validateTurns(await conversationRequest('/' + tid + '/turns'))
    if (disposed || v !== version) return
    meta.value = data.conversation
    const incoming = new Map(data.items.map(row => [row.request_id, row]))
    // Reload all visible pages so older source permissions are revalidated too.
    let cursor = data.next_cursor
    const oldest = turns.value[0]?.turn_no || Infinity
    while (cursor && cursor > oldest) {
      const page = validateTurns(await conversationRequest('/' + tid + '/turns?before=' + cursor))
      if (disposed || v !== version) return
      page.items.forEach(row => incoming.set(row.request_id, row)); cursor = page.next_cursor
    }
    turns.value = [...incoming.values()].sort((a, b) => a.turn_no - b.turn_no)
    lastRead = Date.now()
    older.value = cursor; error.value = ''
    if (nearBottom) void scrollToLatest()
    if (selectedSource.value) {
      const row = turns.value.find(row => row.request_id === selectedSource.value.request_id)
      if (!row?.sources_valid || !row.result?.sources[selectedSource.value.index]) selectedSource.value = null
    }
  } catch (e) { if (v === version && !disposed) error.value = e.message || '暂时无法刷新会话状态。' }
  finally { refreshBusy = false }
}
async function loadOlder() {
  if (!older.value || loading.value) return
  const tid = active.value, v = version; loading.value = true
  try {
    const data = validateTurns(await conversationRequest('/' + tid + '/turns?before=' + older.value))
    if (disposed || v !== version) return
    turns.value = [...data.items, ...turns.value]; older.value = data.next_cursor
  } catch (e) { if (v === version) error.value = e.message }
  finally { if (v === version) loading.value = false }
}
async function execute(query, ids, explicitRetry = false, useWeb = false) {
  if (inFlight.has(ids.request_id)) return
  const displayed = turns.value.find(row => row.request_id === ids.request_id)
  if (displayed) { displayed.status = 'running'; displayed.can_retry = false }
  const controller = new AbortController(); controllers.add(controller); inFlight.set(ids.request_id, controller)
  const timeout = setTimeout(() => controller.abort(), 330000)
  try {
    await runConversationTurn(query, ids, explicitRetry, controller.signal, useWeb)
    // Always re-read authoritative persisted results rather than attaching to current UI state.
  } catch (e) {
    if (!disposed && active.value === ids.thread_id) error.value = e.name === 'AbortError'
      ? '等待已结束，后台可能仍在执行。请刷新状态后决定是否继续。' : (e.message || '暂时无法取得回答，请刷新状态。')
  } finally {
    clearTimeout(timeout); controllers.delete(controller); inFlight.delete(ids.request_id)
    if (!disposed) { await refresh(); await loadList() }
  }
}
async function send(text) {
  if (!text.trim() || preparing.value || busy.value || limitReached.value) return
  const v = version, tid = active.value
  preparing.value = true; error.value = ''
  const saved = readStorage(pendingKey)
  const pending = saved?.query === text && saved?.thread_id === (tid || null) && Boolean(saved?.web) === web.value ? saved : {
    query: text, thread_id: tid || null, client_token: crypto.randomUUID().replaceAll('-', ''), web: web.value,
  }
  writeStorage(pendingKey, pending)
  try {
    const ids = await conversationRequest('/requests', { method: 'POST', body: pending })
    writeStorage(pendingKey, null)
    await loadList()
    if (disposed) return
    if (v === version) {
      // Remove only this conversation's submitted draft.
      const drafts = readStorage(draftKey, {}); delete drafts[tid || 'new']; writeStorage(draftKey, drafts)
      question.value = ''; active.value = ids.thread_id; writeStorage(currentKey, ids.thread_id); setRoute(ids.thread_id)
      const data = validateTurns(await conversationRequest('/' + ids.thread_id + '/turns'))
      if (v === version) { meta.value = data.conversation; turns.value = data.items; older.value = data.next_cursor; void scrollToLatest() }
    }
    void execute(text, ids, false, pending.web === true)
  } catch (e) { if (!disposed && v === version) error.value = e.message || '无法提交问题，请重试。' }
  finally { if (!disposed) preparing.value = false }
}
async function retry(row) {
  if (!row.can_retry) return
  error.value = ''
  void execute(row.query, row, row.explicit_retry, row.web === true)
  row.status = 'running'; row.can_retry = false
}
async function conversationUpdated(change) {
  if (active.value === change.thread_id) {
    if (change.action === 'delete') newChat(props.visible)
    else { if (meta.value) meta.value.title = change.title; await refresh() }
  }
  await loadList()
}
const drawerSource = computed(() => {
  if (!selectedSource.value) return null
  const row = turns.value.find(row => row.request_id === selectedSource.value.request_id)
  return row?.sources_valid ? row.result?.sources[selectedSource.value.index] : null
})
async function showSource(row, index) {
  const tid = active.value, v = version
  await refresh()
  if (tid !== active.value || v !== version || error.value) return
  const current = turns.value.find(turn => turn.request_id === row.request_id)
  if (current?.sources_valid && current.result?.sources[index]) selectedSource.value = { request_id: row.request_id, index }
}
async function copy(row) {
  const tid = active.value, v = version
  await refresh()
  if (tid !== active.value || v !== version) return
  const current = turns.value.find(turn => turn.request_id === row.request_id)
  if (!current?.sources_valid || !current.result || error.value) return
  try { await navigator.clipboard.writeText(copyableAnswerText(current.result)); emit('notify', '答案已复制。') }
  catch { emit('notify', '复制失败，请手动选择文字。') }
}
function dateTime(timestamp) { return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai' }).format(new Date(timestamp * 1000)) }
function routeChanged() { const tid = routeId(); if (tid && tid !== active.value) void open(tid, false); else if (location.hash === '#chat' && active.value) newChat() }
function resume() { setRoute(active.value); void refresh() }
async function portal(id) { try { await openPortalSource(id); emit('notify', '已在独立门户窗口打开原文。') } catch (e) { emit('notify', e.message) } }
function changed() { selectedSource.value = null; void refresh() }
watch(() => props.visible, visible => { if (visible) void refresh(); else selectedSource.value = null })
defineExpose({ newChat, open, resume, loadList, refresh, conversationUpdated })
onMounted(async () => {
  const tid = location.hash === '#chat' ? '' : routeId() || readStorage(currentKey, '')
  if (tid) await Promise.all([loadList(), open(tid, !location.hash || location.hash.startsWith('#chat'))])
  else { question.value = readStorage(draftKey, {}).new || ''; await loadList() }
  if (disposed) return
  poll = setInterval(() => {
    // Finished history still revalidates sources, without continuously reading the full index.
    if (busy.value || (!error.value && Date.now() - lastRead >= 30000)) void refresh()
  }, 4000)
  window.addEventListener('hashchange', routeChanged); window.addEventListener('focus', changed)
  document.addEventListener('visibilitychange', changed)
})
onBeforeUnmount(() => {
  saveDraft(); disposed = true; version++; listVersion++; clearInterval(poll)
  controllers.forEach(c => c.abort())
  historyController?.abort()
  window.removeEventListener('hashchange', routeChanged); window.removeEventListener('focus', changed)
  document.removeEventListener('visibilitychange', changed)
})
</script>

<template>
  <div class="conversation-workspace managed-chat" :class="{ 'has-source': Boolean(drawerSource) }">
    <section class="chat-main conversation-column" :class="{ 'new-conversation': newConversation }" aria-label="会话问答">
      <div v-if="error" class="conversation-notice" role="alert">{{ error }} <button type="button" class="btn" @click="active ? open(active) : (error = '')">重新读取</button></div>
      <div v-if="restoring" class="conversation-restoring" aria-busy="true">
        <div class="restore-status" role="status"><span class="restore-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>正在恢复会话…</span></div>
        <div class="message-skeleton" aria-hidden="true">
          <div class="skeleton-user"><span></span><span></span></div>
          <div class="skeleton-answer"><span></span><span></span><span></span><span></span></div>
          <div class="skeleton-answer secondary"><span></span><span></span><span></span></div>
        </div>
      </div>
      <p v-else-if="loading" class="older-loading" role="status">正在读取更早的问答…</p>
      <button v-if="older" class="btn older-turns" type="button" :disabled="loading" @click="loadOlder">查看更早的问答</button>
      <div v-if="newConversation" class="chat-welcome"><h2>想了解北工大的什么？</h2><p>从本地资料中查找答案，每次提问和来源都会保存在当前会话中。</p></div>
      <div v-show="!restoring && !newConversation" ref="turnList" class="conversation-turns">
        <section v-for="row in turns" :key="row.request_id" class="conversation-turn" :data-request-id="row.request_id" :aria-label="`第${row.turn_no}轮问答`">
          <span class="sr-only">{{ dateTime(row.created_at) }}</span>
          <ConversationPreview :question="row.query" :mode="'qa'" :generated="row.sources_valid ? row.result : null" :retryable="row.can_retry"
            :web="row.web === true" :loading="row.status === 'running'" @source="index => showSource(row, index)" @copy="copy(row)" @retry="retry(row)" @focus="composer?.focus()" />
          <div v-if="!row.sources_valid" class="conversation-notice" role="status">这条历史回答的依据已变化或不可访问，内容已隐藏。请重新提问核对当前资料。</div>
          <div v-if="row.status === 'paused'" class="conversation-notice" role="status">这条提问在产生回答前中断，未调用外部服务；可以直接提交新问题，或只对本次尝试再执行一次。<button v-if="row.can_retry" type="button" class="btn" @click="retry(row)">重试本次提问</button></div>
          <p v-if="row.status === 'expired'" class="conversation-notice" role="status">本次提问已超时，可以提交新问题；原调用记录保留。</p>
          <p v-if="row.result?.status === 'error' && !row.can_retry" class="conversation-notice">此轮不能继续重试，请提交新问题。</p>
        </section>
      </div>
      <div class="chat-composer-dock">
        <p v-if="busy" class="composer-status" role="status">本会话有一条提问正在执行或等待继续。可以切换查看其他会话。</p>
        <p v-if="limitReached" class="composer-status" role="status">已达到本会话32次提问上限，请创建新对话。</p>
        <label class="web-switch" :class="{ on: web }">
          <input v-model="web" type="checkbox" :disabled="busy || preparing" />
          <span>联网查询公开网页</span>
          <small>{{ web ? '会检索并读取北工大官网公开页面' : '仅使用现有资料回答' }}</small>
        </label>
        <QuestionComposer ref="composer" v-model="question" compact :mobile="mobile" :disabled="!canSend || limitReached" @submit="send" @empty="emit('notify', '请先输入问题。')" />
      </div>
    </section>
    <SourcePanel v-if="drawerSource" :source="drawerSource" :open="visible" :mobile="mobile" @close="selectedSource = null" @open-portal="portal" />
  </div>
</template>

<style scoped>
.conversation-turns { flex:1; min-height:0; overflow-y:auto; width:100%; max-width:var(--conversation-width); margin:0 auto; scrollbar-width:none; -ms-overflow-style:none; }
.conversation-turns::-webkit-scrollbar { display:none; width:0; height:0; }
.conversation-notice { padding:12px 16px; margin:10px 0; background:var(--surface-soft, #f1f7f8); border-radius:10px; line-height:1.8; overflow-wrap:anywhere; }
.conversation-turn { border-bottom:1px solid var(--line, #e1e9ec); padding-bottom:16px; }
.chat-welcome { width:100%; max-width:var(--conversation-width); text-align:center; margin:auto auto 0; padding:0 0 28px; flex-shrink:0; }
.chat-welcome h2 { font-size:28px; line-height:1.5; margin:0 0 10px; }
.chat-welcome p { margin:0; font-size:14px; }
.managed-chat .new-conversation { padding-bottom:100px; }
.new-conversation .chat-composer-dock { padding-top:0; margin-top:0; margin-bottom:auto; }
.chat-welcome p,.composer-status { color:var(--muted, #5b7078); line-height:1.7; }
.composer-status { font-size:13px; margin:8px 0; }
.web-switch { display:flex; align-items:center; gap:8px; flex-wrap:wrap; font-size:13px; color:var(--muted,#5b7078); margin:0 0 8px; cursor:pointer; }
.web-switch input { width:15px; height:15px; accent-color:var(--accent,#0b7d8f); margin:0; }
.web-switch.on { color:var(--ink,#16343c); }
.web-switch small { font-size:12px; opacity:.8; }
.older-turns { align-self:center; }
.managed-chat :deep(.chat-body) { padding-bottom:10px; }
.managed-chat :deep(.chat-body) { overflow:visible; flex:none; }
.managed-chat :deep(.chat-message) { margin-bottom:0; }
.conversation-restoring { flex:1; min-height:0; overflow:hidden; width:100%; max-width:var(--conversation-width); margin:0 auto; padding-top:12px; }
.restore-status { display:inline-flex; align-items:center; gap:9px; padding:8px 12px; border-radius:10px; background:var(--soft, #f1f8fa); color:var(--muted); font-size:13px; line-height:20px; }
.restore-dots { display:flex; align-items:center; gap:3px; }
.restore-dots i { width:4px; height:4px; border-radius:50%; background:var(--accent); animation:restore-pulse 1.2s ease-in-out infinite; }
.restore-dots i:nth-child(2) { animation-delay:.15s; }.restore-dots i:nth-child(3) { animation-delay:.3s; }
.message-skeleton { padding:20px 0; }
.skeleton-user { width:34%; min-width:130px; padding:16px; border-radius:16px; background:#edf9fc; margin:0 0 38px auto; }
.message-skeleton span { display:block; height:13px; margin-bottom:12px; border-radius:6px; background:linear-gradient(100deg, #e7eff4 25%, #f4f8fa 45%, #e7eff4 65%); background-size:220% 100%; animation:restore-shimmer 1.8s linear infinite; }
.message-skeleton span:last-child { margin-bottom:0; width:55%; }
.skeleton-user span { height:9px; background:#d8eff5; }
.skeleton-answer { width:84%; }
.skeleton-answer span:nth-child(2) { width:88%; }.skeleton-answer span:nth-child(3) { width:94%; }
.skeleton-answer.secondary { width:72%; margin-top:56px; }
.older-loading { font-size:13px; color:var(--muted); text-align:center; }
@keyframes restore-pulse { 0%,80%,100% { opacity:.35; } 40% { opacity:1; } }
@keyframes restore-shimmer { to { background-position:-220% 0; } }
@media(prefers-reduced-motion:reduce) { .restore-dots i,.message-skeleton span { animation:none; } }
@media(max-width:767px) { .conversation-notice { margin-left:12px; margin-right:12px; } .chat-welcome h2 { font-size:23px; }.chat-welcome p { font-size:13px; }.managed-chat .new-conversation { padding-bottom:70px; }.skeleton-answer { width:94%; } }
</style>
