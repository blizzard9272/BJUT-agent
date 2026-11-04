<script setup>
defineProps({ sources: { type: Array, default: () => [] } })
</script>

<template>
  <template v-for="source in sources" :key="source.document_id">
    <details v-if="source.unparsed_attachments?.length" class="notice-description" open>
      <summary>所属通知正文说明（不是附件正文）</summary>
      <p>{{ source.excerpt }}</p>
    </details>
    <article v-for="file in source.unparsed_attachments || []" :key="file.asset_id" class="unread-attachment">
      <strong>{{ file.original_name }}</strong>
      <p class="source-meta">所属通知：{{ file.parent_title }}</p>
      <p class="source-meta">{{ file.download_url ? '原件已保存，文件内容未解析。' : '文件内容未读取，原件尚未保存。' }}附件内部事实不能由文件名或通知说明推断。</p>
      <a v-if="file.download_url" class="button" :href="file.download_url" download>下载原件</a>
      <a class="button" :href="file.detail_url">查看所属通知及附件状态</a>
    </article>
  </template>
</template>

<style scoped>
.unread-attachment { border:1px solid var(--border); border-radius:10px; padding:16px; margin:14px 0; overflow-wrap:anywhere; }
.unread-attachment .button { margin:6px 8px 0 0; }
.notice-description { margin:14px 0; font-size:13px; line-height:1.8; }
.notice-description summary { cursor:pointer; color:var(--muted); }
.notice-description p { white-space:pre-wrap; max-height:180px; overflow:auto; padding:10px 12px; background:var(--soft); border-radius:8px; }
</style>
