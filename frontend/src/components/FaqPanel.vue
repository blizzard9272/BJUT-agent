<script setup>
defineProps({ mobile: Boolean, revealed: Boolean, questions: { type: Array, default: () => [] }, loading: Boolean, error: String, selecting: Boolean })
defineEmits(['select', 'retry'])
</script>

<template>
  <section v-if="mobile" class="mobile-faq-list">
    <h2>常见问题</h2>
    <p v-if="loading || selecting" role="status">{{ loading ? '正在读取常见问题…' : '正在读取标准答案…' }}</p>
    <p v-else-if="error" role="alert">{{ error }} <button class="btn" type="button" @click="$emit('retry')">重试</button></p>
    <p v-else-if="!questions.length">暂无可用的已核对标准问答。</p>
    <button v-for="item in questions" :key="item.id" class="btn" type="button" @click="$emit('select', item)">{{ item.question }}</button>
  </section>
  <aside v-else id="faq-panel" class="right-panel" :class="{ 'faq-revealed': revealed }" aria-label="常见问题">
    <h2>常见问题</h2><p class="right-panel-sub">招生信息 / 办事指南</p>
    <p v-if="loading || selecting" role="status">{{ loading ? '正在读取常见问题…' : '正在读取标准答案…' }}</p>
    <p v-else-if="error" role="alert">{{ error }} <button class="btn" type="button" @click="$emit('retry')">重试</button></p>
    <p v-else-if="!questions.length">暂无可用的已核对标准问答。</p>
    <button v-for="item in questions" :key="item.id" class="faq-shortcut" type="button" @click="$emit('select', item)"><span>{{ item.question }}</span><small>经核对的标准答案</small></button>
  </aside>
</template>
