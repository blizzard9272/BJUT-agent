<script setup>
import { onBeforeUnmount, ref } from 'vue'
import { readDocuments } from '../api'
import { localMaterialMatches } from '../localMaterialMatches'

const props = defineProps({ question: { type: String, required: true } })
const matches = ref(null)
const selected = ref(null)
const loading = ref(false)
const error = ref('')
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

async function find() {
  loading.value = true
  error.value = ''
  try {
    matches.value = localMaterialMatches(props.question, await readDocuments(null, controller.signal))
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    loading.value = false
  }
}

async function open(document) {
  loading.value = true
  error.value = ''
  selected.value = null
  try {
    const detail = await readDocuments(document.id, controller.signal)
    if (!detail.enabled || detail.content_fingerprint !== document.content_fingerprint) {
      matches.value = null
      throw new Error('资料已变更，请重新查找。')
    }
    selected.value = detail
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div>
    <p>你可以在本机资料库查找相关通知并阅读原文。</p>
    <button v-if="matches === null" type="button" class="btn" :disabled="loading" @click="find">查找本机资料</button>
    <p v-if="loading" role="status">正在读取本机资料…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="matches">
      <p v-if="!matches.length">未找到标题匹配的资料。<a href="#materials">打开资料库</a></p>
      <ul v-else>
        <li v-for="document in matches" :key="document.id">
          <button type="button" class="btn" :disabled="loading" @click="open(document)">{{ document.title }}</button>
        </li>
      </ul>
    </template>
    <section v-if="selected" aria-label="本机资料原文">
      <strong>本机资料原文</strong>
      <a :href="`#materials/${selected.id}`">查看资料详情及附件</a>
      <p class="material-text">{{ selected.body }}</p>
    </section>
  </div>
</template>
