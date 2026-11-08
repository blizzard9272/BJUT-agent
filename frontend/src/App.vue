<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AppNavigation from './components/AppNavigation.vue'
import MaterialsWorkspace from './components/MaterialsWorkspace.vue'
import ImportArticle from './components/ImportArticle.vue'
import UploadDocument from './components/UploadDocument.vue'
import PortalWorkspace from './components/PortalWorkspace.vue'
import WorkspaceSubnav from './components/WorkspaceSubnav.vue'
import ProcessingIssues from './components/ProcessingIssues.vue'
import ChatWorkspace from './components/ChatWorkspace.vue'
const menuOpen=ref(false), locationHash=ref(''), routeNotice=ref(''), runtimeIdentity=ref('')
const runtimeNotice=ref(''), personalSpaceId=ref(''), runtimeError=ref(''), managedChat=ref(null), toast=ref('')
const chatSidebar=ref({items:[],active:'',loading:true,error:'',hasMore:false})
let channel, timer, materialsHash='#materials', chatScroll=0, chatFocus=null
function normalize(hash) {
  let value=hash.replace(/^#materials\/issues(?=\?|$)/,'#portal/issues')
  if (/^#(?:materials\/faqs|materials\/(?:\d+\/)?(?:status|restore)|faqs?)(?:[/?]|$)/.test(value)) {
    routeNotice.value='标准问答及资料停用／恢复功能已移除，历史资料保持。';return '#materials'
  }
  const [route,raw]=value.split('?'), query=new URLSearchParams(raw)
  if(query.has('status')) {query.delete('status');routeNotice.value='状态筛选已移除；原停用资料仍保持不可用。';value=route+(query.size?'?'+query:'')}
  return value
}
const materialsOpen=computed(()=>/^#materials(?:\/(?:\d+|import|upload))?(?:\?|$)/.test(locationHash.value))
const portalOpen=computed(()=>/^#portal(?:$|[/?])/.test(locationHash.value))
const workspaceOpen=computed(()=>materialsOpen.value||portalOpen.value)
const issuesOpen=computed(()=>/^#portal\/issues(?:\?|$)/.test(locationHash.value))
const importOpen=computed(()=>locationHash.value.split('?')[0]==='#materials/import')
const uploadOpen=computed(()=>locationHash.value.split('?')[0]==='#materials/upload')
function routeChanged(){
  const wasWorkspace=workspaceOpen.value
  if(!wasWorkspace){chatScroll=window.scrollY;chatFocus=document.activeElement}
  if(materialsOpen.value)materialsHash=locationHash.value
  locationHash.value=normalize(window.location.hash)
  if(locationHash.value!==window.location.hash)history.replaceState(null,'',locationHash.value)
  nextTick(()=>{if(wasWorkspace&&!workspaceOpen.value){window.scrollTo(0,chatScroll);if(chatFocus?.isConnected)chatFocus.focus({preventScroll:true})}else if(workspaceOpen.value&&!wasWorkspace)window.scrollTo(0,0)})
}
routeChanged()
function notify(message){toast.value=message;clearTimeout(timer);timer=setTimeout(()=>toast.value='',4000)}
function openMaterials(){window.location.hash=materialsHash}
function openPortal(){window.location.hash='#portal'}
function home(){managedChat.value?.newChat();window.location.hash='#chat';menuOpen.value=false}
function documentUpdated(id,broadcast=true){void managedChat.value?.refresh();if(broadcast)channel?.postMessage({documentId:id});notify('资料已变更，相关问题请重新提问。')}
async function loadRuntime(){
  runtimeError.value=''
  try{const response=await fetch('/api/runtime',{cache:'no-store'});if(!response.ok)throw Error();const info=await response.json();
    if(info.data_space?.data_domain!=='internal_personal'||!info.data_space.space_id)throw Error()
    personalSpaceId.value=info.data_space.space_id;runtimeIdentity.value=info.instance_id||'';runtimeNotice.value=info.generation_mode==='cloud'?'公开／合成资料隔离试用 · 云端 '+info.model:'个人资料域 · 本机 Ollama · 门户独立窗口'
  }catch{runtimeError.value='无法读取当前个人资料域，请核对服务后重试。'}
}
watch(menuOpen,value=>document.body.classList.toggle('mobile-menu-open',value))
const phoneQuery=window.matchMedia('(max-width:767px)'), mobile=ref(phoneQuery.matches)
function mediaChanged(e){mobile.value=e.matches;menuOpen.value=false}
onMounted(()=>{void loadRuntime();window.addEventListener('hashchange',routeChanged);phoneQuery.addEventListener('change',mediaChanged)
  if('BroadcastChannel' in window){channel=new BroadcastChannel('bjut-document-changes');channel.onmessage=e=>{if(Number.isInteger(e.data?.documentId))documentUpdated(e.data.documentId,false)}}})
onBeforeUnmount(()=>{window.removeEventListener('hashchange',routeChanged);phoneQuery.removeEventListener('change',mediaChanged);channel?.close();clearTimeout(timer);document.body.classList.remove('mobile-menu-open')})
</script>
<template>
  <a class="skip-link" href="#main-content">跳到主要内容</a>
  <AppNavigation v-model:menu-open="menuOpen" :materials-open="materialsOpen" :portal-open="portalOpen" :runtime-notice="runtimeNotice" :runtime-identity="runtimeIdentity" :managed="true" :conversations="chatSidebar" @home="home" @chat="managedChat?.resume()" @materials="openMaterials" @portal="openPortal" @conversation="managedChat?.open($event)" @conversation-updated="managedChat?.conversationUpdated($event)" @reload-conversations="managedChat?.loadList()" @more-conversations="managedChat?.loadList(true)" />
  <p v-if="routeNotice" class="notice" role="status">{{ routeNotice }}</p>
  <main v-if="runtimeError" id="main-content" class="app-main"><p role="alert">{{ runtimeError }}</p><button type="button" class="btn" @click="loadRuntime">重新读取</button></main>
  <main v-if="personalSpaceId" v-show="!workspaceOpen" :id="workspaceOpen?undefined:'main-content'" class="app-main" :inert="menuOpen||workspaceOpen" tabindex="-1"><ChatWorkspace ref="managedChat" :mobile="mobile" :space-id="personalSpaceId" :visible="!workspaceOpen" @sidebar="chatSidebar=$event" @notify="notify" /></main>
  <main v-if="materialsOpen" id="main-content" class="app-main" :inert="menuOpen" tabindex="-1"><ImportArticle v-if="importOpen" /><UploadDocument v-else-if="uploadOpen" /><MaterialsWorkspace v-else :route="locationHash" @updated="documentUpdated" /></main>
  <main v-else-if="portalOpen" id="main-content" class="app-main" :inert="menuOpen" tabindex="-1"><WorkspaceSubnav :route="locationHash" /><ProcessingIssues v-if="issuesOpen" :route="locationHash" /><PortalWorkspace v-else :route="locationHash" /></main>
  <div v-if="toast" class="toast" role="status">{{ toast }}</div>
</template>
