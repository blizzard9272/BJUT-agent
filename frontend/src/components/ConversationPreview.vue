<script setup>
import { computed } from 'vue'
import MarkdownContent from './MarkdownContent.vue'
import AnswerAssetImages from './AnswerAssetImages.vue'
import UnreadAttachments from './UnreadAttachments.vue'
import { buildAnswerPresentation } from '../answerPresentation'
const props = defineProps({ question: String, answer: Object, retrieval: Object, generated: Object, mode: String, loading: Boolean, error: String, checking: Boolean, retryable: { type: Boolean, default: true } })
const presentation = computed(() => buildAnswerPresentation(props.generated))
const answerSourceIds = computed(() => {
  const seen = new Set()
  const ids = []
  for (const paragraph of presentation.value.paragraphs || []) {
    for (const id of paragraph.source_ids || []) {
      if (seen.has(id)) continue
      seen.add(id)
      ids.push(id)
    }
  }
  return ids
})
const candidate = computed(() => props.generated?.agent?.candidate || null)
const review = computed(() => candidate.value?.semantic_review || null)
const sourceKinds = computed(() => {
  const sources = props.generated?.sources || []
  const kinds = []
  if (sources.some(source => source.origin === 'local')) kinds.push('本地资料')
  if (sources.some(source => source.origin === 'external')) kinds.push('北工大官网')
  if (sources.some(source => source.origin === 'portal')) kinds.push('校园门户')
  return kinds
})
const webNotice = computed(() => props.generated?.agent?.web?.notice
  || props.generated?.agent?.web_notice
  || candidate.value?.routing?.web_notice
  || '')
const webTrace = computed(() => {
  const trace = props.generated?.agent?.web?.trace
  if (!trace) return null
  const queries = Array.isArray(trace.queries) ? trace.queries.filter(item => item && item.query) : []
  const pages = Array.isArray(trace.pages) ? trace.pages.filter(item => item && (item.url || item.title)) : []
  return queries.length || pages.length ? { queries, pages } : null
})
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
        <template v-if="error"><p role="alert">{{ error }}</p><button v-if="retryable" type="button" class="btn" @click="$emit('retry')">{{ mode === 'qa' ? '重试回答' : '重试检索' }}</button></template>
        <div v-else-if="loading" class="answer-loading" role="status">
          <span>{{ mode === 'qa' ? '正在判断问题并查找所需资料…' : '正在查找相关资料' }}</span>
          <span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span>
        </div>
        <template v-else>
        <template v-if="generated">
          <p v-if="generated.status !== 'ok' && generated.status !== 'no_results'" :role="generated.status === 'error' ? 'alert' : 'status'">{{ generated.message }}</p>
          <p v-if="webNotice" class="source-meta agent-web-notice" role="status">{{ webNotice }}</p>
          <p v-if="sourceKinds.length || review" class="source-meta answer-usage" role="status">
            <template v-if="sourceKinds.length">本轮来源：{{ sourceKinds.join(' + ') }}。</template>
            <template v-else-if="candidate?.routing?.mode === 'knowledge'">本轮为常识解释，未使用检索来源。</template>
            <template v-if="review"> {{ review.triggered ? '已执行语义复核。' : '无需语义复核。' }}</template>
          </p>
          <p v-if="generated.agent?.web?.enabled && generated.agent.web.reads > 0" class="source-meta" role="status">已读取 {{ generated.agent.web.reads }} 个公开官网页面作为来源。</p>
          <details v-if="webTrace" class="web-trace">
            <summary>查看本轮检索过程（{{ webTrace.pages.length }} 页）</summary>
            <ol class="web-trace-steps">
              <li v-for="(step, index) in webTrace.queries" :key="'q' + index">
                <span class="web-trace-label">官网站内搜索</span>
                <span class="web-trace-query">{{ step.query }}</span>
                <ul v-if="step.results?.length" class="web-trace-candidates">
                  <li v-for="item in step.results.slice(0, 5)" :key="item.url">
                    {{ item.title }}<template v-if="item.year">（{{ item.year }} 年）</template>
                  </li>
                </ul>
              </li>
              <li v-for="page in webTrace.pages" :key="'p' + page.url">
                <span class="web-trace-label">读取正文</span>
                <span class="web-trace-query">{{ page.title || page.url }}</span>
                <span class="web-trace-meta">{{ page.characters }} 字 · {{ page.complete ? '整页' : '相关段落' }}</span>
              </li>
            </ol>
          </details>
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
            <div class="paragraph-citations" aria-label="本段来源">
              <button v-for="id in paragraph.source_ids" :key="id" type="button" class="citation" :aria-label="`查看回答来源${id}`" :aria-busy="checking" @click="$emit('source', generated.sources.findIndex(source => source.citation_id === id))">[{{ id }}]</button>
            </div>
          </section>
          <AnswerAssetImages :sources="generated.sources" :source-ids="answerSourceIds" />
          <UnreadAttachments :sources="generated.sources" />
          <section v-if="generated.unknowns.length" class="answer-unknowns" aria-label="本轮资料范围与待确认事项">
            <p class="answer-unknowns-title">本轮资料范围与待确认事项：</p>
            <ul><li v-for="(unknown, index) in generated.unknowns" :key="index">{{ unknown }}</li></ul>
          </section>
          <div class="answer-actions"><button v-if="generated.status === 'ok'" type="button" @click="$emit('copy')">复制答案</button><button v-if="retryable && generated.status === 'error' && !['internal_model_unconfigured', 'space_egress_denied', 'm62_authorization_required', 'm62_budget_exhausted', 'web_disabled', 'web_scope_denied', 'web_budget_exhausted', 'web_query_blocked'].includes(generated.error_code)" type="button" @click="$emit('retry')">重试回答</button></div>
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

        </template>
      </div></div>
    </article>
  </div>
</template>

<style scoped>
.subject-start { margin-top: 1.25rem; }
.generated-subject-title { margin: 0 0 0.625rem; line-height: 1.7; }
.web-trace { margin: 0.5rem 0 0.75rem; font-size: 0.8125rem; color: var(--muted, #5a6b72); }
.web-trace summary { cursor: pointer; color: var(--ink, #16343c); }
.web-trace-steps { margin: 0.5rem 0 0; padding-left: 1.1rem; display: grid; gap: 0.35rem; }
.web-trace-label { display: inline-block; margin-right: 0.4rem; padding: 0 0.35rem; border-radius: 4px; background: rgba(11, 125, 143, 0.1); color: #0b7d8f; font-size: 0.75rem; }
.web-trace-query { color: var(--ink, #16343c); }
.web-trace-meta { margin-left: 0.4rem; font-size: 0.75rem; }
.web-trace-candidates { margin: 0.25rem 0 0; padding-left: 1rem; display: grid; gap: 0.15rem; }
.web-trace-candidates li { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
