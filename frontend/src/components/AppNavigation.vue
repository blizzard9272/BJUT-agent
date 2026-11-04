<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import ConversationDialog from './ConversationDialog.vue'
const props = defineProps({ menuOpen: Boolean, materialsOpen: Boolean, portalOpen: Boolean, runtimeNotice: String, runtimeIdentity: String, managed: Boolean, conversations: Object })
const emit = defineEmits(['update:menuOpen', 'home', 'chat', 'materials', 'portal', 'conversation', 'reload-conversations', 'more-conversations', 'conversation-updated'])
const menuButton = ref(null), sidebar = ref(null), actionMenu = ref(null), menu = ref(null), editTarget = ref(null)
const narrow = window.matchMedia('(max-width: 767px)')
const mobileView = ref(narrow.matches)
const collapsed = ref(false)
try { collapsed.value = localStorage.getItem('bjut-sidebar-collapsed') === 'true' } catch { /* storage is optional */ }
function toggleSidebar() {
  closeActions(false)
  if (mobileView.value) { closeMenu(); return }
  collapsed.value = !collapsed.value
  try { localStorage.setItem('bjut-sidebar-collapsed', String(collapsed.value)) } catch { /* keep in memory */ }
}
let previousTrigger = null
function closeActions(restore = true) {
  menu.value = null
  if (restore) nextTick(() => previousTrigger?.isConnected && previousTrigger.focus())
}
function closeMenu() { closeActions(false); emit('update:menuOpen', false); nextTick(() => menuButton.value?.focus()) }
function home() { closeActions(false); emit('home'); if (props.menuOpen) closeMenu() }
function navigate(page) { closeActions(false); emit(page); if (props.menuOpen) closeMenu() }
function selectConversation(id) { closeActions(false); emit('conversation', id); if (props.menuOpen) closeMenu() }
async function openActions(item, event, context = false) {
  const row = event.currentTarget.closest('.history-row') || event.currentTarget
  const button = row.querySelector('.history-more') || event.currentTarget
  if (!context && menu.value?.item.thread_id === item.thread_id) { closeActions(); return }
  previousTrigger = button
  const rect = button.getBoundingClientRect()
  menu.value = { item: { ...item }, left: Math.max(8, Math.min(context ? event.clientX : rect.right - 164, innerWidth - 172)), top: Math.max(8, Math.min(context ? event.clientY : rect.bottom + 6, innerHeight - 108)) }
  await nextTick(); actionMenu.value?.querySelector('[role="menuitem"]')?.focus()
}
async function manage(action) {
  const item = menu.value.item
  closeActions(false)
  if (props.menuOpen) emit('update:menuOpen', false)
  await nextTick()
  editTarget.value = { item, action }
}
function closeDialog() {
  editTarget.value = null
  nextTick(() => { if (narrow.matches) menuButton.value?.focus(); else if (previousTrigger?.isConnected) previousTrigger.focus() })
}
function outside(event) { if (menu.value && !actionMenu.value?.contains(event.target) && !event.target.closest('.history-more')) closeActions(false) }
function keydown(event) {
  if (editTarget.value) return
  if (menu.value) {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeActions(); return }
    if (event.key === 'Tab') { closeActions(false); return }
    const nodes = [...(actionMenu.value?.querySelectorAll('[role="menuitem"]') || [])]
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault()
      const i = nodes.indexOf(document.activeElement)
      const n = event.key === 'Home' ? 0 : event.key === 'End' ? nodes.length - 1 : (i + (event.key === 'ArrowUp' ? -1 : 1) + nodes.length) % nodes.length
      nodes[n]?.focus(); return
    }
  }
  if (!props.menuOpen || menu.value) return
  if (event.key === 'Escape') { event.preventDefault(); closeMenu() }
  if (event.key === 'Tab') {
    const nodes = [...sidebar.value.querySelectorAll('a[href],button:not(:disabled)')]
    if (event.shiftKey && document.activeElement === nodes[0]) { event.preventDefault(); nodes.at(-1)?.focus() }
    else if (!event.shiftKey && document.activeElement === nodes.at(-1)) { event.preventDefault(); nodes[0]?.focus() }
  }
}
function scrolled(event) { if (menu.value && !actionMenu.value?.contains(event.target)) closeActions(false) }
function resize() { mobileView.value = narrow.matches; closeActions(false); if (!narrow.matches && props.menuOpen) closeMenu() }
watch(() => props.menuOpen, async open => { if (open) { await nextTick(); sidebar.value?.querySelector('a')?.focus() } })
watch(() => [props.materialsOpen, props.portalOpen], () => closeActions(false))
window.addEventListener('keydown', keydown)
window.addEventListener('pointerdown', outside)
window.addEventListener('resize', resize)
window.addEventListener('scroll', scrolled, true)
narrow.addEventListener('change', resize)
onBeforeUnmount(() => {
  window.removeEventListener('keydown', keydown); window.removeEventListener('pointerdown', outside)
  window.removeEventListener('resize', resize); window.removeEventListener('scroll', scrolled, true)
  narrow.removeEventListener('change', resize)
})
</script>
<template>
  <aside id="navigation" ref="sidebar" class="sidebar" :class="{ 'conversation-sidebar': managed, 'sidebar-collapsed': managed && collapsed && !mobileView }" aria-label="主导航">
    <div class="sidebar-brand-row">
      <a class="brand" href="/" aria-label="返回首页" @click.prevent="home"><img v-if="managed && collapsed && !mobileView" src="/assets/svg/bjut-seal.svg" alt="北京工业大学校徽" width="36" height="36"><img v-else src="/assets/svg/bjut-wordmark.svg" alt="北京工业大学" width="197" height="39"></a>
      <button v-if="managed" type="button" class="sidebar-toggle" :aria-label="collapsed && !mobileView ? '展开侧栏' : '收起侧栏'" :title="collapsed && !mobileView ? '展开侧栏' : '收起侧栏'" :aria-expanded="!collapsed || mobileView" aria-controls="sidebar-history" @click="toggleSidebar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><rect x="3.5" y="4" width="17" height="16" rx="3" /><path d="M9 4v16" /><path v-if="collapsed && !mobileView" d="m12 9 3 3-3 3" /><path v-else d="m16 9-3 3 3 3" /></svg></button>
    </div>
    <p class="brand-caption">公开信息查询助手</p>
    <a href="/" class="button primary new-chat" aria-label="创建新对话" title="创建新对话" @click.prevent="home"><svg xmlns="http://www.w3.org/2000/svg" class="new-chat-icon" width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 0.599609C3.91309 0.599609 0.599609 3.91309 0.599609 8C0.599609 9.13376 0.855461 10.2098 1.3125 11.1719L1.5918 11.7588L2.76562 11.2012L2.48633 10.6143C2.11034 9.82278 1.90039 8.93675 1.90039 8C1.90039 4.63106 4.63106 1.90039 8 1.90039C11.3689 1.90039 14.0996 4.63106 14.0996 8C14.0996 11.3689 11.3689 14.0996 8 14.0996C7.31041 14.0996 6.80528 14.0514 6.35742 13.9277C5.91623 13.8059 5.49768 13.6021 4.99707 13.2529C4.26492 12.7422 3.21611 12.5616 2.35156 13.1074L2.33789 13.1162L2.32422 13.126L1.58789 13.6436L2.01953 14.9297L3.0459 14.207C3.36351 14.0065 3.83838 14.0294 4.25293 14.3184C4.84547 14.7317 5.39743 15.011 6.01172 15.1807C6.61947 15.3485 7.25549 15.4004 8 15.4004C12.0869 15.4004 15.4004 12.0869 15.4004 8C15.4004 3.91309 12.0869 0.599609 8 0.599609ZM7.34473 4.93945V7.34961H4.93945V8.65039H7.34473V11.0605H8.64551V8.65039H11.0605V7.34961H8.64551V4.93945H7.34473Z" fill="currentColor" /></svg><span>创建新对话</span></a>
    <div v-if="managed" id="sidebar-history" class="side-group managed-history">
      <p class="side-group-label">历史会话</p>
      <div class="history-list">
        <p v-if="conversations?.loading" class="history-message" role="status">读取中…</p>
        <div v-if="conversations?.error" class="history-message" role="alert">{{ conversations.error }}<button type="button" class="btn" @click="$emit('reload-conversations')">重试</button></div>
        <p v-else-if="!conversations?.loading && !conversations?.items?.length" class="history-message">暂无会话，发送问题后自动保存。</p>
        <div v-for="item in conversations?.items || []" :key="item.thread_id" class="history-row" :class="{ 'selected-conversation': conversations.active === item.thread_id, 'actions-open': menu?.item.thread_id === item.thread_id }" @contextmenu.prevent="openActions(item, $event, true)">
          <a class="side-history" :href="'#chat/' + item.thread_id" :title="item.title" :aria-current="conversations.active === item.thread_id && !materialsOpen && !portalOpen ? 'page' : undefined" @click.prevent="selectConversation(item.thread_id)">{{ item.title }}</a>
          <button class="history-more" type="button" :aria-label="`管理会话：${item.title}`" aria-haspopup="menu" :aria-expanded="menu?.item.thread_id === item.thread_id" :aria-controls="menu?.item.thread_id === item.thread_id ? 'conversation-action-menu' : undefined" @click.stop="openActions(item, $event)" @keydown.down.prevent="openActions(item, $event)"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.6" /><circle cx="12" cy="12" r="1.6" /><circle cx="19" cy="12" r="1.6" /></svg></button>
        </div>
        <button v-if="conversations?.hasMore" type="button" class="btn history-load-more" :disabled="conversations.loading" @click="$emit('more-conversations')">更多会话</button>
      </div>
    </div>
    <div v-else class="side-group"><p class="side-group-label">当前会话</p><a class="side-history" href="#" @click.prevent="navigate('chat')">招生章程与办事信息</a></div>
  </aside>
  <button class="sidebar-scrim" type="button" aria-label="关闭导航" tabindex="-1" @click="closeMenu" />
  <header class="topbar workspace-topbar" :inert="menuOpen">
    <button ref="menuButton" type="button" class="icon-button menu-toggle" aria-label="打开导航" :aria-expanded="menuOpen" aria-controls="navigation" @click="emit('update:menuOpen', true)"><AppIcon name="menu" /></button>
    <nav class="header-navigation" aria-label="功能导航">
      <a href="#chat" class="header-link" :class="{ active: !materialsOpen && !portalOpen }" :aria-current="!materialsOpen && !portalOpen ? 'page' : undefined" @click.prevent="navigate('chat')"><AppIcon name="chat" /><span>问答助手</span></a>
      <a href="#materials" class="header-link" :class="{ active: materialsOpen }" :aria-current="materialsOpen ? 'page' : undefined" @click.prevent="navigate('materials')"><AppIcon name="folder" /><span>资料管理</span></a>
      <a href="#portal" class="header-link" :class="{ active: portalOpen }" :aria-current="portalOpen ? 'page' : undefined" @click.prevent="navigate('portal')"><AppIcon name="search" /><span>校园门户</span></a>
    </nav>
    <span v-if="runtimeNotice" class="runtime-notice" role="note" :title="runtimeIdentity || runtimeNotice" :aria-label="runtimeIdentity ? `运行身份 ${runtimeIdentity}；${runtimeNotice}` : runtimeNotice">{{ runtimeNotice }}</span>
  </header>
  <Teleport to="body">
    <div v-if="menu" id="conversation-action-menu" ref="actionMenu" class="conversation-action-menu" role="menu" aria-label="会话操作" :style="{ left: menu.left + 'px', top: menu.top + 'px' }">
      <button type="button" role="menuitem" @click="manage('rename')">重命名</button>
      <button type="button" role="menuitem" class="delete-action" @click="manage('delete')">删除</button>
    </div>
    <ConversationDialog v-if="editTarget" :conversation="editTarget.item" :action="editTarget.action" @close="closeDialog" @updated="change => $emit('conversation-updated', change)" />
  </Teleport>
</template>
<style scoped>
@media(min-width:1280px) { :global(:root:has(.conversation-sidebar)) { --sidebar-width:320px; } }
@media(min-width:768px) and (max-width:1279px) { :global(:root:has(.conversation-sidebar)) { --sidebar-width:280px; } }
@media(min-width:768px) { :global(:root:has(.sidebar-collapsed)) { --sidebar-width:72px; } }
.sidebar-brand-row { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-shrink:0; }
.sidebar-brand-row .brand { min-width:0; }
.sidebar-toggle { display:flex; align-items:center; justify-content:center; flex-shrink:0; width:36px; height:36px; padding:8px; border:0; border-radius:8px; background:transparent; color:var(--muted); cursor:pointer; }
.sidebar-toggle:hover { background:var(--selected); color:var(--ink); }
.sidebar-toggle svg { width:20px; height:20px; }
.new-chat { display:flex; align-items:center; justify-content:center; gap:8px; }
.new-chat-icon { flex-shrink:0; }
.sidebar-collapsed { align-items:center; padding-left:8px!important; padding-right:8px!important; }
.sidebar-collapsed .sidebar-brand-row { flex-direction:column; gap:12px; }
.sidebar-collapsed .brand { margin:0; }
.sidebar-collapsed .brand img { width:36px; height:36px; }
.sidebar-collapsed .brand-caption,.sidebar-collapsed .managed-history,.sidebar-collapsed .new-chat span { display:none; }
.conversation-sidebar.sidebar-collapsed .new-chat { width:44px; height:44px; min-height:44px; padding:0; margin:20px 0 0; border-radius:10px; }
.conversation-sidebar { display:flex; flex-direction:column; overflow:hidden; padding:26px 12px 16px; }
.conversation-sidebar .brand,.conversation-sidebar .brand-caption { flex-shrink:0; }
.conversation-sidebar .new-chat { width:calc(100% - 16px); margin:0 8px 20px; flex-shrink:0; }
.managed-history { display:flex; flex-direction:column; min-height:0; margin-top:0; flex:1; }
.managed-history .side-group-label { margin:12px 0 10px; padding:0 12px; flex-shrink:0; }
.history-list { overflow-y:auto; overflow-x:hidden; min-height:0; scrollbar-width:thin; scrollbar-color:#b9d2da transparent; }
.history-row { display:flex; align-items:center; position:relative; min-height:44px; border-radius:8px; margin:2px 0; }
.history-row:hover,.history-row:focus-within,.actions-open { background:var(--soft); }
.selected-conversation,.selected-conversation:hover { background:var(--selected); }
.history-row .side-history { flex:1; min-width:0; padding:11px 42px 11px 12px; line-height:22px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; text-decoration:none; }
.history-more { position:absolute; right:4px; top:4px; width:36px; height:36px; display:flex; align-items:center; justify-content:center; border:0; border-radius:6px; background:transparent; color:var(--muted); opacity:0; pointer-events:none; cursor:pointer; }
.history-more svg { width:20px; height:20px; fill:currentColor; }
.history-row:hover .history-more,.history-row:focus-within .history-more,.actions-open .history-more { opacity:1; pointer-events:auto; }
.history-more:hover { background:#dceef3; color:var(--ink); }
.history-message { font-size:13px; line-height:1.7; padding:0 12px; color:var(--muted); }
.history-load-more { margin:10px 12px; }
.header-navigation { display:flex; align-items:center; gap:8px; min-width:0; height:100%; }
.header-link { display:flex; gap:8px; align-items:center; justify-content:center; white-space:nowrap; padding:10px 16px; min-height:44px; border-radius:9px; color:var(--muted); text-decoration:none; }
.header-link:hover { background:var(--soft); color:var(--ink); text-decoration:none; }
.header-link.active { color:var(--accent); background:var(--selected); font-weight:600; }
.workspace-topbar .runtime-notice { margin-right:0; }
.conversation-action-menu { position:fixed; z-index:110; width:164px; padding:6px; background:#fff; border:1px solid var(--border); border-radius:10px; box-shadow:0 8px 28px #14394a24; }
.conversation-action-menu button { display:block; width:100%; min-height:40px; padding:9px 12px; text-align:left; border:0; border-radius:6px; background:transparent; font:inherit; color:var(--ink); cursor:pointer; }
.conversation-action-menu button:hover,.conversation-action-menu button:focus-visible { background:var(--soft); }
.conversation-action-menu .delete-action { color:var(--error); }
@media(max-width:900px) { .header-link { padding:10px 12px; } .header-link .icon { display:none; } .workspace-topbar .runtime-notice { max-width:140px; } }
@media(max-width:767px) {
  .conversation-sidebar { display:none; width:min(320px, calc(100vw - 48px)); }
  :global(.mobile-menu-open) .conversation-sidebar { display:flex; }
  .conversation-sidebar .new-chat { width:calc(100% - 16px); }
  .workspace-topbar { gap:8px; padding:0 12px; }
  .header-navigation { flex:1; justify-content:space-between; gap:2px; }
  .header-link { padding:10px 8px; font-size:14px; }
  .workspace-topbar .runtime-notice { display:none; }
  .history-more { opacity:1; pointer-events:auto; width:44px; height:44px; top:0; right:0; }
  .history-row .side-history { padding-right:48px; }
}
@media(hover:none) { .history-more { opacity:1; pointer-events:auto; } }
@media(prefers-reduced-motion:no-preference) { .history-more { transition:opacity .12s ease; } }
</style>
