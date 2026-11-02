<script setup>
import { computed } from 'vue'
import MarkdownContent from './MarkdownContent.vue'
import AnswerAssetImages from './AnswerAssetImages.vue'
import UnreadAttachments from './UnreadAttachments.vue'
import { buildAnswerPresentation } from '../answerPresentation'
const props = defineProps({ question: String, answer: Object, retrieval: Object, generated: Object, mode: String, loading: Boolean, error: String, checking: Boolean, retryable: { type: Boolean, default: true } })
const presentation = computed(() => buildAnswerPresentation(props.generated))
defineEmits(['source', 'focus', 'copy', 'retry'])
</script>

<template>
  <div class="chat-body">
    <article class="chat-message">
      <div class="user-message-row">
        <div class="user-message">{{ question }}</div>
        <img class="user-avatar" src="/assets/svg/user-avatar.svg" alt="用户默认头像" width="34" height="34">
      </div>
      <div class="assistant-message"><img class="assistant-avatar" src="/assets/svg/bjut-seal.svg" alt="北工大信息助手"><div class="answer-content">
        <template v-if="error"><p role="alert">{{ error }}</p><button v-if="mode !== 'faq' && retryable" type="button" class="btn" @click="$emit('retry')">{{ mode === 'qa' ? '重试回答' : '重试检索' }}</button></template>
        <div v-else-if="loading" class="answer-loading" role="status">
          <span>{{ mode === 'qa' ? '正在整理相关资料' : '正在查找相关资料' }}</span>
          <span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span>
        </div>
        <template v-else>
        <template v-if="generated">
          <p v-if="generated.status !== 'ok' && generated.status !== 'no_results'" :role="generated.status === 'error' ? 'alert' : 'status'">{{ generated.message }}</p>
          <p v-if="generated.agent?.web_notice" class="source-meta agent-web-notice" role="status">{{ generated.agent.web_notice }}</p>
          <p v-if="generated.agent?.portal_sync" class="source-meta" role="status">
            门户同步：{{ generated.agent.portal_sync.complete ? '全栏目覆盖核验通过' : '覆盖未完整' }}；
            {{ generated.agent.portal_sync.date_from || '日期未知' }} 至 {{ generated.agent.portal_sync.date_to || '日期未知' }}；
            已枚举 {{ generated.agent.portal_sync.listed_count ?? 0 }} 条，读取正文 {{ generated.agent.portal_sync.read_count ?? generated.agent.portal_sync.notices_read ?? 0 }} 条；
            请求 {{ generated.agent.portal_sync.request_count ?? 0 }}/{{ generated.agent.portal_sync.request_limit ?? 0 }}；
            触发方式 {{ generated.agent.portal_sync.portal_sync_trigger || '未知' }}（规则触发 {{ generated.agent.portal_sync.policy_forced_call_count ?? 0 }}，模型工具调用 {{ generated.agent.portal_sync.native_model_tool_call_count ?? 0 }}）。
            未核验完整时，回答不代表全量汇总。
          </p>
          <p v-if="generated.retrieval?.embedding_status === 'm62_authorization_required'" class="source-meta" role="status">M6.2真实请求未授权，本次仅展示本地BM25依据；不会自动重试。</p>
          <p v-else-if="generated.retrieval?.embedding_status && !['ready', 'not_used', 'embedding_disabled', 'tracked_in_budget', 'space_egress_denied'].includes(generated.retrieval.embedding_status)" class="source-meta" role="status">语义检索暂不可用，本次使用关键词依据；未找到的同义问法可稍后重试。</p>
          <p v-if="presentation.introduction" class="answer-overview">{{ presentation.introduction }}</p>
          <section v-for="(paragraph, index) in presentation.paragraphs" :key="index" class="generated-paragraph" :class="{ 'subject-start': paragraph.subjectTitle }">
            <p v-if="paragraph.subjectTitle" class="generated-subject-title"><strong>{{ paragraph.subjectTitle }}</strong></p>
            <p v-for="context in paragraph.scope_contexts" :key="context" class="source-meta">本段所属上文（原文）：{{ context }}</p>
            <MarkdownContent :content="paragraph.text" />
            <AnswerAssetImages :sources="generated.sources" :source-ids="paragraph.source_ids" />
            <div class="paragraph-citations" aria-label="本段来源">
              <button v-for="id in paragraph.source_ids" :key="id" type="button" class="citation" :aria-label="`查看回答来源${id}`" :aria-busy="checking" @click="$emit('source', generated.sources.findIndex(source => source.citation_id === id))">[{{ id }}]</button>
            </div>
          </section>
          <UnreadAttachments :sources="generated.sources" />
          <section v-if="generated.unknowns.length" class="answer-unknowns" aria-label="本轮资料范围与待确认事项">
            <p class="answer-unknowns-title">本轮资料范围与待确认事项：</p>
            <ul><li v-for="(unknown, index) in generated.unknowns" :key="index">{{ unknown }}</li></ul>
          </section>
          <div class="answer-actions"><button v-if="generated.status === 'ok'" type="button" @click="$emit('copy')">复制答案</button><button v-if="retryable && generated.status === 'error' && !['internal_model_unconfigured', 'space_egress_denied', 'm62_authorization_required', 'm62_budget_exhausted'].includes(generated.error_code)" type="button" @click="$emit('retry')">重试回答</button></div>
        </template>
        <template v-else-if="retrieval">
          <h2>检索依据</h2><p class="retrieval-message" role="status">{{ retrieval.message }}</p>
          <section v-for="(hit, index) in retrieval.hits" :key="hit.chunk_id" class="source-card retrieval-hit">
            <h3>{{ hit.title }} <button type="button" class="citation" :aria-label="`查看来源${index + 1}`" :aria-busy="checking" @click="$emit('source', index)">[{{ index + 1 }}]</button></h3>
            <p class="source-meta">{{ hit.locator }} · 发布：{{ hit.published_at || '未提供' }}<template v-if="hit.first_published_at || hit.latest_published_at || hit.list_published_at"> · 首次 {{ hit.first_published_at || '未提供' }} / 最新 {{ hit.latest_published_at || '未提供' }} / 栏目日期 {{ hit.list_published_at || '未提供' }}</template><template v-if="hit.admission_year"> · 招生年度：{{ hit.admission_year }}（标题标示）</template></p>
            <p v-if="hit.context" class="source-meta">所属上文（原文）：{{ hit.context }}</p>
            <div class="preview-box faq-excerpt"><MarkdownContent :content="hit.excerpt" trim-navigation /></div>
          </section>
          <p v-if="checking" role="status">正在核对来源…</p>
          <div class="answer-actions"><button v-if="retrieval.hits.length" type="button" @click="$emit('source', 0)">查看来源</button><button type="button" @click="$emit('focus')">继续提问</button></div>
        </template>
        <template v-else-if="answer">
          <h2>标准答案</h2>
          <p v-for="(paragraph, index) in answer.answer.split('\n\n')" :key="index">{{ paragraph }}</p>
          <p style="margin-top:20px;color:var(--accent)">点击引用查看原文摘录 <button v-for="(source, index) in answer.sources" :key="source.id" type="button" class="citation" :aria-label="`查看来源${index + 1}`" :aria-busy="checking" @click="$emit('source', index)">[{{ index + 1 }}]</button></p>
          <p v-if="checking" role="status">正在核对来源…</p>
          <div class="answer-actions"><button type="button" @click="$emit('copy')">复制答案</button><button type="button" :aria-busy="checking" @click="$emit('source', 0)">查看来源</button><button type="button" @click="$emit('focus')">继续提问</button></div>
        </template>
        </template>
      </div></div>
    </article>
  </div>
</template>

<style scoped>
.subject-start { margin-top: 1.25rem; }
.generated-subject-title { margin: 0 0 0.625rem; line-height: 1.7; }
</style>
