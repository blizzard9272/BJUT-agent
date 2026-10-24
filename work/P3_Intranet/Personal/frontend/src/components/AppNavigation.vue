<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({ menuOpen: Boolean, materialsOpen: Boolean, portalOpen: Boolean, runtimeNotice: String, runtimeIdentity: String })
const emit = defineEmits(['update:menuOpen', 'home', 'chat', 'materials', 'portal'])
const menuButton = ref(null)
const sidebar = ref(null)
const narrow = window.matchMedia('(max-width: 767px)')
function closeMenu() {
  emit('update:menuOpen', false)
  nextTick(() => menuButton.value?.focus())
}
function home() {
  emit('home')
  if (props.menuOpen) closeMenu()
}
function navigate(page) {
  emit(page)
  if (props.menuOpen) closeMenu()
}
function keydown(event) {
  if (!props.menuOpen) return
  if (event.key === 'Escape') {
    event.preventDefault()
    closeMenu()
  }
  if (event.key === 'Tab') {
    const items = [...sidebar.value.querySelectorAll('a[href],button:not(:disabled)')]
    const first = items[0]
    const last = items.at(-1)
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault(); last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus()
    }
  }
}
function resize() { if (!narrow.matches && props.menuOpen) closeMenu() }
watch(() => props.menuOpen, async open => {
  if (open) { await nextTick(); sidebar.value?.querySelector('a')?.focus() }
})
window.addEventListener('keydown', keydown)
narrow.addEventListener('change', resize)
onBeforeUnmount(() => {
  window.removeEventListener('keydown', keydown)
  narrow.removeEventListener('change', resize)
})
</script>

<template>
  <aside id="navigation" ref="sidebar" class="sidebar" aria-label="主导航">
    <a class="brand" href="/" aria-label="返回首页" @click.prevent="home"><img src="/assets/svg/bjut-wordmark.svg" alt="北京工业大学" width="197" height="39"></a>
    <p class="brand-caption">公开信息查询助手</p>
    <a href="/" class="button primary new-chat" @click.prevent="home">&nbsp; 创建新对话</a>
    <nav class="side-nav">
      <a href="#" class="side-link" :class="{ active: !materialsOpen && !portalOpen }" :aria-current="!materialsOpen && !portalOpen ? 'page' : undefined" @click.prevent="navigate('chat')"><AppIcon name="chat" />问答助手</a>
      <a href="#materials" class="side-link" :class="{ active: materialsOpen }" :aria-current="materialsOpen ? 'page' : undefined" @click.prevent="navigate('materials')"><AppIcon name="folder" />资料管理</a>
      <a href="#portal" class="side-link" :class="{ active: portalOpen }" :aria-current="portalOpen ? 'page' : undefined" @click.prevent="navigate('portal')"><AppIcon name="search" />校园门户</a>
    </nav>
    <div class="side-group"><p class="side-group-label">当前会话</p><a class="side-history" href="#" @click.prevent="navigate('chat')">招生章程与办事信息</a></div>
  </aside>
  <button class="sidebar-scrim" type="button" aria-label="关闭导航" tabindex="-1" @click="closeMenu" />
  <header class="topbar" :inert="menuOpen">
    <button ref="menuButton" type="button" class="icon-button menu-toggle" aria-label="打开导航" :aria-expanded="menuOpen" aria-controls="navigation" @click="emit('update:menuOpen', true)"><AppIcon name="menu" /></button>
    <a class="mobile-brand" href="/" @click.prevent="home"><img src="/assets/svg/bjut-wordmark.svg" alt="北京工业大学"></a>
    <a class="topbar-title" href="/" @click.prevent="home">北工大信息查询 Agent</a>
    <span v-if="runtimeNotice" class="runtime-notice" role="note" :title="runtimeIdentity || runtimeNotice" :aria-label="runtimeIdentity ? `运行身份 ${runtimeIdentity}；${runtimeNotice}` : runtimeNotice">{{ runtimeNotice }}</span>
  </header>
</template>
