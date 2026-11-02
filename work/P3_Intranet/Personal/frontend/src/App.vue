<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AppNavigation from './components/AppNavigation.vue'
import QuestionComposer from './components/QuestionComposer.vue'
import FaqPanel from './components/FaqPanel.vue'
import SourcePanel from './components/SourcePanel.vue'
import ConversationPreview from './components/ConversationPreview.vue'
import MaterialsWorkspace from './components/MaterialsWorkspace.vue'
import ImportArticle from './components/ImportArticle.vue'
import UploadDocument from './components/UploadDocument.vue'
import FaqWorkspace from './components/FaqWorkspace.vue'
import PortalWorkspace from './components/PortalWorkspace.vue'
import WorkspaceSubnav from './components/WorkspaceSubnav.vue'
import ProcessingIssues from './components/ProcessingIssues.vue'
import ChatWorkspace from './components/ChatWorkspace.vue'
import { readFaqs, readSearch, readAgentAnswer, resetAgentThread, sameSource, openPortalSource } from './api'
import { copyableAnswerText } from './answerPresentation'

const params = new URLSearchParams(window.location.search)
const runtimeNotice = ref('')
const runtimeIdentity = ref('')
const simulatedSpace = ref(false)
const personalSpace = ref(false)
const runtimeReady = ref(false)
const personalSpaceId = ref('')
const managedChat = ref(null)
const chatSidebar = ref({ items: [], active: '', loading: true, error: '', hasMore: false })
const localModelReady = ref(false)
function normalizeWorkspaceRoute(hash) {
  return hash.replace(/^#materials\/issues(?=\?|$)/, '#portal/issues')
}
const locationHash = ref(normalizeWorkspaceRoute(window.location.hash))
if(locationHash.value!==window.location.hash)history.replaceState(null,'',locationHash.value)
const materialsOpen = computed(() => /^#materials(?:\/(?:\d+|import|upload|issues|faqs(?:\/(?:new|\d+))?))?(?:\?|$)/.test(locationHash.value))
const issuesOpen = computed(() => /^#portal\/issues(?:\?|$)/.test(locationHash.value))
const portalOpen = computed(() => /^#portal(?:$|\/|\?)/.test(locationHash.value))
const workspaceOpen = computed(() => materialsOpen.value || portalOpen.value)
const faqManagementOpen = computed(() => /^#materials\/faqs(?:\/|\?|$)/.test(locationHash.value))
const importOpen = computed(() => locationHash.value.split('?')[0] === '#materials/import')
const uploadOpen = computed(() => locationHash.value.split('?')[0] === '#materials/upload')
let materialsHash = '#materials', chatScroll = 0, chatFocus = null
function routeChanged() {
  const wasWorkspace = workspaceOpen.value
  const wasMaterials = materialsOpen.value
  if (!wasWorkspace) { chatScroll = window.scrollY; chatFocus = document.activeElement }
  if (wasMaterials) materialsHash = locationHash.value
  locationHash.value = normalizeWorkspaceRoute(window.location.hash)
  if(locationHash.value!==window.location.hash)history.replaceState(null,'',locationHash.value)
  if (materialsOpen.value) materialsHash = locationHash.value
  nextTick(() => {
    if (!workspaceOpen.value && wasWorkspace) {
      window.scrollTo(0, chatScroll)
      if (chatFocus?.isConnected) chatFocus.focus({ preventScroll: true })
    } else if (workspaceOpen.value && !wasWorkspace) window.scrollTo(0, 0)
  })
}
function openMaterials() {
  const hash=materialsOpen.value?window.location.hash:materialsHash
  window.location.hash=/^#materials\/faqs(?:\/|\?|$)/.test(hash)?'#materials':hash
}
function openPortal() { window.location.hash = '#portal' }
function documentUpdated(documentId, broadcast = true) {
  const affected = retrieval.value?.hits.some(hit => hit.document_id === documentId)
    || answer.value?.sources.some(source => source.id === documentId)
  if (affected || answerLoading.value) {
    cancelAnswer(); sourceOpen.value = false
    answer.value = null; retrieval.value = null; generated.value = null
    answerError.value = personalSpace.value?'依据资料已变化，请重新提问。':'依据资料已更新或状态已变化，历史回答需重新查询；关联标准问答待复核。'
  }
  loadQuestions()
  if (broadcast) sourceChannel?.postMessage({ documentId })
  notify(personalSpace.value?'资料已变更，相关问题请重新提问。':'资料已变更，关联标准问答待复核。')
}
function resumeChat() {
  if (personalSpace.value && managedChat.value) managedChat.value.resume()
  else window.location.hash = ''
}
function openConversation(id) { managedChat.value?.open(id) }
function faqUpdated(faqId, broadcast = true) {
  if (answer.value?.id === faqId || (answerLoading.value && mode.value === 'faq' && pendingFaqId === faqId)) {
    cancelAnswer(); sourceOpen.value = false
    answer.value = null
    answerError.value = '标准问答已修改或重新复核，请重新选择问题。'
  }
  loadQuestions()
  if (broadcast) sourceChannel?.postMessage({ faqId })
}
function skipToMain() { document.getElementById('main-content')?.focus() }
window.addEventListener('hashchange', routeChanged)
const question = ref('')
const submitted = ref('')
const answer = ref(null)
const retrieval = ref(null)
const generated = ref(null)
const conversation = ref([])
const mode = ref('faq')
const questions = ref([])
const listLoading = ref(true)
const answerLoading = ref(false)
const sourceLoading = ref(false)
const listError = ref('')
const answerError = ref('')
const sourceOpen = ref(false)
const sourceIndex = ref(0)
const source = computed(() => generated.value ? generated.value.sources[sourceIndex.value] : retrieval.value ? retrieval.value.hits[sourceIndex.value] : answer.value?.sources[sourceIndex.value])
const admissions = computed(() => questions.value.find(item => item.sources.some(s => s.url?.includes('/1707/18191.htm'))))
const menuOpen = ref(false)
const faqOpen = ref(false)
const composer = ref(null)
const toast = ref('')
const live = ref('')
const phoneQuery = window.matchMedia('(max-width: 767px)')
const mobile = ref(phoneQuery.matches)
let timer, listController, answerController
let sourceChannel, historyTimer, historyChecking = false, historySignature = null, historySupported = true
let listVersion = 0, answerVersion = 0
let pendingFaqId = null
let initialPreview = true
function mediaChanged(event) { mobile.value = event.matches }
phoneQuery.addEventListener('change', mediaChanged)
function notify(message) {
  toast.value = message
  clearTimeout(timer)
  timer = setTimeout(() => { toast.value = '' }, 4200)
}
function empty() {
  live.value = ''
  nextTick(() => { live.value = '请先输入问题。' })
}
function cancelAnswer() {
  answerVersion++
  answerController?.abort()
  answerLoading.value = false
  sourceLoading.value = false
}
async function checkHistory() {
  if (!historySupported || historyChecking || document.visibilityState === 'hidden') return
  historyChecking = true
  const checkedVersion = answerVersion, checkedAnswer = answer.value, checkedRetrieval = retrieval.value
  let recheck = false
  const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 5000)
  try {
    const response = await fetch('/api/document-status', { cache: 'no-store', signal: controller.signal })
    if (response.status === 404) { historySupported = false; clearInterval(historyTimer); return }
    if (!response.ok) return
    const catalog = await response.json()
    if (!Array.isArray(catalog.documents) || !Array.isArray(catalog.faqs)) return
    // A delayed catalog must not validate an answer that arrived after this check began.
    if (checkedVersion !== answerVersion || checkedAnswer !== answer.value || checkedRetrieval !== retrieval.value) {
      recheck = true
      return
    }
    const signature = JSON.stringify(catalog)
    const changed = historySignature !== null && historySignature !== signature
    historySignature = signature
    const invalid = retrieval.value?.hits.some(hit => !catalog.documents.some(row => row.id === hit.document_id
      && row.enabled && row.content_fingerprint === hit.content_fingerprint && row.status_revision === (hit.status_revision ?? 0)))
      || answer.value && (!catalog.faqs.some(row => row.id === answer.value.id && row.review_status === 'reviewed'
          && row.available !== false
          && (answer.value.version == null || row.version === answer.value.version))
        || answer.value.sources.some(source => !catalog.documents.some(row => row.id === source.id
          && row.enabled && row.content_fingerprint === source.reviewed_fingerprint
          && row.status_revision === (source.status_revision ?? 0))))
    if (invalid) {
      cancelAnswer(); sourceOpen.value = false
      answer.value = null; retrieval.value = null; generated.value = null
      answerError.value = '依据资料已更新或状态已变化，历史回答需重新查询；关联标准问答待复核。'
    }
    if (changed) loadQuestions()
  } catch { /* The normal answer/source actions continue to show connection errors. */ }
  finally {
    clearTimeout(timeout); historyChecking = false
    if (recheck) queueMicrotask(checkHistory)
  }
}
async function loadQuestions() {
  const version = ++listVersion
  listController?.abort()
  if(personalSpace.value){questions.value=[];listLoading.value=false;listError.value='';return}
  const controller = listController = new AbortController()
  const timeout = setTimeout(() => controller.abort('timeout'), 10000)
  listLoading.value = true
  listError.value = ''
  try {
    const result = await readFaqs('/api/faqs', controller.signal)
    if (!Array.isArray(result)) throw new Error('问答列表暂不可用。')
    if (version === listVersion) questions.value = result
  } catch (error) {
    if (version !== listVersion) return
    questions.value = []
    listError.value = controller.signal.reason === 'timeout' ? '读取常见问题超时，请重试。' : '暂时无法读取常见问题，请检查服务后重试。'
  } finally {
    clearTimeout(timeout)
    if (version === listVersion) listLoading.value = false
  }
}
async function select(item, openAfter = false, index = 0) {
  initialPreview = false
  cancelAnswer()
  const version = answerVersion
  const controller = answerController = new AbortController()
  const timeout = setTimeout(() => controller.abort('timeout'), 10000)
  const isSourceCheck = openAfter && answer.value?.id === item.id
  pendingFaqId = item.id
  sourceOpen.value = false
  if (!isSourceCheck) {
    mode.value = 'faq'
    retrieval.value = null
    generated.value = null
    submitted.value = ''
    answer.value = null
    question.value = ''
    answerLoading.value = true
  } else sourceLoading.value = true
  answerError.value = ''
  listError.value = ''
  try {
    const result = await readFaqs(`/api/faqs/${item.id}`, controller.signal)
    if (version !== answerVersion) return
    if (Array.isArray(result) || result.id !== item.id) throw new Error('标准答案与所选问题不一致，请重试。')
    // Recheck the returned version before displaying a potentially delayed FAQ response.
    if (result.version) {
      const response = await fetch('/api/document-status', { signal: controller.signal, cache: 'no-store' })
      if (version !== answerVersion) return
      if (response.ok) {
        const catalog = await response.json()
        if (!catalog.faqs?.some(row => row.id === result.id && row.version === result.version && row.review_status === 'reviewed' && row.available !== false)) {
          throw new Error('标准答案或依据已变化，请重新选择问题。')
        }
      } else if (response.status !== 404) throw new Error('暂时无法核验标准答案版本，请重试。')
    }
    if (version !== answerVersion) return
    if (isSourceCheck && item.version && result.version !== item.version) throw new Error('标准答案已修改，请重新选择问题并核对全部依据。')
    answer.value = result
    faqOpen.value = false
    submitted.value = result.question
    checkHistory()
    sourceIndex.value = index < result.sources.length ? index : 0
    if (openAfter) {
      await nextTick()
      if (version !== answerVersion) return
      if (!isSourceCheck) document.querySelector('.citation')?.focus()
      sourceOpen.value = true
    }
  } catch (error) {
    if (version !== answerVersion) return
    answer.value = null
    const message = controller.signal.reason === 'timeout' ? '读取标准答案超时，请重试。' : (error instanceof TypeError ? '暂时无法读取标准答案，请检查服务后重试。' : error.message)
    answerError.value = message
    if (!submitted.value) listError.value = message
    notify(message)
  } finally {
    clearTimeout(timeout)
    if (version === answerVersion) { answerLoading.value = false; sourceLoading.value = false }
  }
}
function submit(text) {
  return generateAnswer(text)
}
async function generateAnswer(text, retry = false) {
  initialPreview = false
  cancelAnswer()
  const version = answerVersion
  const controller = answerController = new AbortController()
  const timeout = setTimeout(() => controller.abort('timeout'), /(?:最近|近)\s*两\s*天.*(?:汇总|总结|概览)|(?:汇总|总结|概览).*?(?:最近|近)\s*两\s*天/.test(text) ? 900000 : personalSpace.value ? 330000 : 120000)
  const history = conversation.value.slice(-4)
  const alreadyInHistory = history.length >= 2 && history[history.length - 2].role === 'user'
    && history[history.length - 2].content === submitted.value
  if (submitted.value && !alreadyInHistory && generated.value) {
    const previous = generated.value.paragraphs?.map(p => p.text).join('\n') || generated.value.unknowns?.join('\n') || ''
    if (previous) history.push({ role: 'user', content: submitted.value }, { role: 'assistant', content: previous })
  } else if (submitted.value && !alreadyInHistory && answer.value) {
    history.push({ role: 'user', content: submitted.value }, { role: 'assistant', content: answer.value.answer })
  }
  sourceOpen.value = false
  mode.value = 'qa'
  answer.value = null
  retrieval.value = null
  generated.value = null
  answerError.value = ''
  listError.value = ''
  faqOpen.value = false
  submitted.value = text
  question.value = ''
  answerLoading.value = true
  try {
    const result = await readAgentAnswer(text, controller.signal, history.slice(-4), retry)
    if (version !== answerVersion) return
    generated.value = result
    retrieval.value = result.retrieval
    const responseText = result.paragraphs.map(p => p.text).join('\n') || result.unknowns.join('\n')
    conversation.value = [...history.slice(-2), { role: 'user', content: text }, { role: 'assistant', content: responseText }].slice(-4)
    checkHistory()
  } catch (error) {
    if (version !== answerVersion) return
    answerError.value = controller.signal.reason === 'timeout' ? '等待回答超时，请重试；取消等待不代表供应商请求已停止。' : (error instanceof TypeError ? '暂时无法完成问答，请检查服务后重试。' : error.message)
  } finally {
    clearTimeout(timeout)
    if (version === answerVersion) answerLoading.value = false
  }
}
async function runSearch(text, openAfter = false, index = 0) {
  initialPreview = false
  cancelAnswer()
  const version = answerVersion
  const controller = answerController = new AbortController()
  const timeout = setTimeout(() => controller.abort('timeout'), 10000)
  const oldHit = openAfter ? retrieval.value?.hits[index] : null
  sourceOpen.value = false
  if (!openAfter) { mode.value = 'retrieval'; generated.value = null }
  answer.value = null
  answerError.value = ''
  listError.value = ''
  faqOpen.value = false
  submitted.value = text
  if (openAfter) sourceLoading.value = true
  else { retrieval.value = null; question.value = ''; answerLoading.value = true }
  try {
    const result = await readSearch(text, controller.signal)
    if (version !== answerVersion) return
    let nextIndex = 0
    if (openAfter) {
      nextIndex = result.hits.findIndex(hit => sameSource(hit, oldHit))
      if (nextIndex < 0) throw new Error('该检索依据已变化或不再可用，请重新检索。')
      if (generated.value && retrieval.value.hits.some(source => !result.hits.some(hit => sameSource(hit, source)))) {
        throw new Error('回答依据已变化或不再可用，请重新提问。')
      }
    }
    if (!openAfter || !generated.value) retrieval.value = result
    sourceIndex.value = openAfter && generated.value ? index : nextIndex
    if (openAfter) {
      await nextTick()
      if (version === answerVersion) sourceOpen.value = true
    }
  } catch (error) {
    if (version !== answerVersion) return
    retrieval.value = null
    generated.value = null
    answerError.value = controller.signal.reason === 'timeout' ? '检索超时，请重试。' : (error instanceof TypeError ? '暂时无法检索本地资料，请检查服务后重试。' : error.message)
  } finally {
    clearTimeout(timeout)
    if (version === answerVersion) { answerLoading.value = false; sourceLoading.value = false }
  }
}
function home() {
  if (personalSpace.value && managedChat.value) { managedChat.value.newChat(); return }
  resetAgentThread()
  conversation.value = []
  resumeChat()
  initialPreview = false
  cancelAnswer()
  sourceOpen.value = false
  faqOpen.value = false
  answer.value = null
  retrieval.value = null
  generated.value = null
  mode.value = 'faq'
  submitted.value = ''
  question.value = ''
  answerError.value = ''
  if (window.location.search) window.history.replaceState(null, '', window.location.pathname)
  loadQuestions()
}
function openSource(index = 0) {
  if (generated.value && !sourceLoading.value) {
    if (!generated.value.sources[index]) return notify('本次回答没有可查看的来源。')
    sourceIndex.value = index
    sourceOpen.value = true
    return
  }
  if (retrieval.value && !sourceLoading.value) {
    if (!retrieval.value.hits[index]) return notify('本次检索没有可查看的来源。')
    return runSearch(submitted.value, true, index)
  }
  if (answer.value && !sourceLoading.value) select(answer.value, true, index)
}
async function openPortalDocument(documentId) {
  try {
    await openPortalSource(documentId)
    notify('已在独立门户窗口打开原文。')
  } catch (error) {
    notify(error instanceof TypeError ? '本机门户服务连接失败。' : error.message)
  }
}
function faqKeydown(event) {
  if (!workspaceOpen.value && event.key === 'Escape' && faqOpen.value) {
    faqOpen.value = false
    nextTick(() => document.querySelector('.narrow-help')?.focus())
  }
}
window.addEventListener('keydown', faqKeydown)
async function copyAnswer() {
  await checkHistory()
  const text = generated.value?.status === 'ok' ? copyableAnswerText(generated.value) : answer.value?.answer
  if (!text) return
  try { await navigator.clipboard.writeText(text); notify('答案已复制。') }
  catch { notify('复制失败，请手动选择答案文字复制。') }
}
watch(menuOpen, value => { document.body.classList.toggle('mobile-menu-open', value) })
onMounted(async () => {
  fetch('/api/runtime').then(response => response.ok ? response.json() : null).then(info => {
    runtimeIdentity.value = info?.instance_id || ''
    simulatedSpace.value = info?.data_space?.data_domain === 'internal_simulated'
    personalSpace.value = info?.data_space?.data_domain === 'internal_personal'
    personalSpaceId.value = info?.data_space?.space_id || ''
    localModelReady.value = info?.local_model_only === true
    if (simulatedSpace.value) runtimeNotice.value = '模拟内网，未连接学校内网 · 默认禁止外发'
    if (localModelReady.value) runtimeNotice.value = '模拟通知 · 本机 Ollama 真实问答 · 禁止公网外发'
    if (personalSpace.value) runtimeNotice.value = '个人资料域 · 本机 Ollama · 门户独立窗口'
    if (info?.data_space?.data_domain === 'public') runtimeNotice.value = '公网隔离对照 · 现有公网能力'
    if (info?.mode === 'rag-real') runtimeNotice.value = '本地资料与北工大官网 Agent · 真实调用'
    if (info?.mode === 'demo') runtimeNotice.value = '演示副本 · 真实模型未启用'
    if (info?.mode === 'validation') runtimeNotice.value = '隔离联调 · 网页回放／回答模拟'
    if (info?.mode === 'm62-real-acceptance') runtimeNotice.value = info.provider_calls_allowed
      ? 'M6.2真实副本 · v1 · 预算限制'
      : 'M6.2真实副本 · v1 · 未授权'
  }).catch(() => {}).finally(() => { runtimeReady.value = true })
  if ('BroadcastChannel' in window) {
    sourceChannel = new BroadcastChannel('bjut-document-changes')
    sourceChannel.onmessage = event => {
      if (Number.isInteger(event.data?.documentId)) documentUpdated(event.data.documentId, false)
      if (Number.isInteger(event.data?.faqId)) faqUpdated(event.data.faqId, false)
    }
  }
  window.addEventListener('focus', checkHistory)
  document.addEventListener('visibilitychange', checkHistory)
  historyTimer = setInterval(checkHistory, 1500)
  checkHistory()
  await loadQuestions()
  if (initialPreview && params.get('preview') === 'source' && questions.value.length && !submitted.value) {
    const id = Number(params.get('faq'))
    const item = questions.value.find(item => item.id === id) || questions.value[0]
    select(item, true)
  }
})
onBeforeUnmount(() => {
  historySupported = false
  clearInterval(historyTimer)
  sourceChannel?.close()
  window.removeEventListener('focus', checkHistory)
  document.removeEventListener('visibilitychange', checkHistory)
  cancelAnswer()
  listVersion++
  listController?.abort()
  clearTimeout(timer)
  phoneQuery.removeEventListener('change', mediaChanged)
  window.removeEventListener('keydown', faqKeydown)
  window.removeEventListener('hashchange', routeChanged)
  document.body.classList.remove('mobile-menu-open')
})
</script>

<template>
  <a class="skip-link" href="#main-content" @click.prevent="skipToMain">跳到主要内容</a>
  <AppNavigation v-model:menu-open="menuOpen" :materials-open="materialsOpen" :portal-open="portalOpen" :runtime-notice="runtimeNotice" :runtime-identity="runtimeIdentity" :managed="personalSpace" :conversations="chatSidebar" @home="home" @chat="resumeChat" @materials="openMaterials" @portal="openPortal" @conversation="openConversation" @conversation-updated="managedChat?.conversationUpdated($event)" @reload-conversations="managedChat?.loadList()" @more-conversations="managedChat?.loadList(true)" />
  <main v-if="personalSpace && personalSpaceId" v-show="!workspaceOpen" :id="workspaceOpen ? undefined : 'main-content'" class="app-main" :inert="menuOpen || workspaceOpen" tabindex="-1">
    <ChatWorkspace ref="managedChat" :mobile="mobile" :space-id="personalSpaceId" :visible="!workspaceOpen" @sidebar="chatSidebar = $event" @notify="notify" />
  </main>
  <main v-if="runtimeReady && !personalSpace" v-show="!workspaceOpen" :id="workspaceOpen ? undefined : 'main-content'" class="app-main" :inert="menuOpen || workspaceOpen" tabindex="-1">
    <section v-if="!submitted" class="home-main">
      <div class="welcome-halo" aria-hidden="true" />
      <div class="home-stack">
        <img class="school-seal" src="/assets/svg/bjut-seal.svg" alt="北京工业大学校徽" width="72" height="72">
        <h1>{{ simulatedSpace ? '模拟通知资料空间' : mobile ? '想了解北工大的什么？' : '你好，想了解北工大的什么？' }}</h1>
        <p class="welcome-subtitle">{{ personalSpace ? '上传本地资料后可直接问答；登录校园门户后，可按问题读取通知正文并附本地来源。' : simulatedSpace ? localModelReady ? '模拟通知，非学校实际政策。本机模型检索并回答，附可核对来源。' : '模拟内网，未连接学校内网。可本地检索；获准模型未配置，生成已阻止。' : mobile ? '查公开资料，核对原文来源。' : '从学校公开资料中找答案，每条依据都可追溯。' }}</p>
        <QuestionComposer ref="composer" v-model="question" :mobile="mobile" @submit="submit" @empty="empty" />
        <div v-if="simulatedSpace" class="simulated-actions"><button type="button" class="btn" @click="runSearch(question.trim() || '紫藤')">仅本地检索</button><button type="button" class="btn" @click="openMaterials">查看模拟资料</button></div>
        <div v-else class="quick-prompts"><button type="button" class="btn" :disabled="!admissions" @click="select(admissions)">查看招生章程</button><button type="button" class="btn" @click="notify('办事指南暂未接入，请选择已核对的常见问题。')">查找办事指南</button><button type="button" class="btn" @click="notify('当前标准问答仅依据已收录的2027年硕士招生章程和1105报考点公告，未解析附件。')">了解资料范围</button></div>
        <FaqPanel mobile :questions="questions" :loading="listLoading" :selecting="answerLoading" :error="listError" @select="select" @retry="loadQuestions" />
      </div>
    </section>
    <div v-else class="conversation-workspace" :class="{ 'has-source': sourceOpen }">
      <section class="chat-main conversation-column" aria-label="对话">
        <div class="conversation-heading" aria-label="当前会话标题预留区">
          <h1 class="sr-only">问答</h1>
          <!-- TODO: 会话管理接入后，在此显示当前会话主题。 -->
        </div>
        <ConversationPreview :question="submitted" :answer="answer" :retrieval="retrieval" :generated="generated" :mode="mode" :loading="answerLoading" :error="answerError" :checking="sourceLoading" @source="openSource" @focus="composer?.focus()" @copy="copyAnswer" @retry="mode === 'qa' ? generateAnswer(submitted, true) : runSearch(submitted)" />
        <div class="chat-composer-dock"><button v-if="simulatedSpace" type="button" class="btn" @click="runSearch(question.trim() || submitted)">仅本地检索</button><QuestionComposer ref="composer" v-model="question" :mobile="mobile" @submit="submit" @empty="empty" /></div>
      </section>
      <SourcePanel v-if="source" :open="sourceOpen && !workspaceOpen" :mobile="mobile" :source="source" :reviewed-at="answer?.reviewed_at" :indexed-at="retrieval?.indexed_at" @close="sourceOpen = false" @open-portal="openPortalDocument" />
    </div>
    <FaqPanel v-if="!submitted" :revealed="faqOpen" :questions="questions" :loading="listLoading" :selecting="answerLoading" :error="listError" @select="select" @retry="loadQuestions" />
    <button v-if="!submitted && !mobile" class="btn narrow-help" type="button" :aria-expanded="faqOpen" aria-controls="faq-panel" @click="faqOpen = !faqOpen">常见问题</button>
    <button v-if="submitted && !mobile" class="btn narrow-help" type="button" @click="openSource()">来源 / 常见问题</button>
  </main>
  <main v-if="materialsOpen" id="main-content" class="app-main" :inert="menuOpen" tabindex="-1"><ImportArticle v-if="importOpen" /><UploadDocument v-else-if="uploadOpen" /><FaqWorkspace v-else-if="faqManagementOpen" :route="locationHash" @updated="faqUpdated" /><MaterialsWorkspace v-else :route="locationHash" @updated="documentUpdated" /></main>
  <main v-else-if="portalOpen" id="main-content" class="app-main" :inert="menuOpen" tabindex="-1"><WorkspaceSubnav :route="locationHash" /><ProcessingIssues v-if="issuesOpen" :route="locationHash" /><PortalWorkspace v-else :route="locationHash" /></main>
  <div class="sr-only" role="status" aria-live="polite">{{ live }}</div>
  <div v-if="toast" class="toast" role="status">{{ toast }}</div>
</template>
