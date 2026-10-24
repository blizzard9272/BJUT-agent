<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { approvePortalDestination, cancelPortalSync, connectPortal, discoverPortal,
  readPortalRuns, readPortalStatus, readPortalSyncState, savePortalSettings,
  startInitialPortalSync, startIncrementalPortalSync, resumePortalSync, verifyPortal } from '../api'

const categories = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息']
const status = ref(null), runs = ref([])
const syncState = ref(null)
const discovery = ref([])
const searchAvailable = ref(false), searchUsed = ref(false)
const loading = ref(false), saving = ref(false), syncing = ref(false), error = ref(''), message = ref('')
const form = reactive({ enabled: false, interval_minutes: 60 })
const settingsDirty = ref(false)
let timer, mounted = true, refreshVersion = 0
const refreshWarning = ref('')
const connected = computed(() => status.value?.portal?.connected === true)
const portalReason = computed(() => status.value?.portal?.reason || '')
const portalStateLabel = computed(() => connected.value ? '已连接'
  : portalReason.value === 'login_required' ? '待登录'
    : portalReason.value === 'destination_unverified' || portalReason.value === 'destination_dns_changed' ? '待核验'
      : !portalReason.value || ['browser_disconnected', 'browser_closed'].includes(portalReason.value) ? '未连接' : '连接异常')
const activeRun = computed(() => status.value?.active_sync || null)
const latest = computed(() => status.value?.latest_run || null)
const job = computed(() => syncState.value?.job || null)
const coverageRows = computed(() => job.value?.categories || latest.value?.coverage?.categories || [])
const completedColumns = computed(() => coverageRows.value.filter(row => row.enumeration_complete).length)
const forwardedRequests = computed(() => Object.values(job.value?.metrics?.forwarded_by_type || {}).reduce((a,b) => a + Number(b), 0))
const latestCoverage = computed(() => latest.value?.coverage || {})
const proxyMetrics = computed(() => status.value?.portal?.proxy_metrics || {})
const unreadNoticeCount = computed(() => Math.max(syncState.value?.gap_count || 0, syncState.value?.gaps?.length || 0))
const sourcePendingCount = computed(() => syncState.value?.source_pending?.length || 0)
const pendingCount = computed(() => unreadNoticeCount.value + sourcePendingCount.value)
const resourceLabels = { document: '页面', script: '脚本', stylesheet: '样式', xhr: '数据请求',
  fetch: '数据读取', image: '图片', font: '字体', media: '音视频', websocket: '长连接', other: '其他' }
const resourceRows = computed(() => {
  const forwarded = job.value?.metrics?.forwarded_by_type || {}
  const omitted = job.value?.metrics?.omitted_by_type || {}
  return [...new Set([...Object.keys(forwarded), ...Object.keys(omitted)])].map(kind => ({
    kind, label: resourceLabels[kind] || kind, forwarded: forwarded[kind] || 0, omitted: omitted[kind] || 0,
  }))
})

function showError(failure, fallback) {
  error.value = failure instanceof TypeError ? '本机服务连接失败，请确认服务仍在运行。' : (failure?.message || fallback)
}
async function refresh({ quiet = false } = {}) {
  if (!mounted) return
  const version = ++refreshVersion
  if (!quiet) { loading.value = true; error.value = '' }
  try {
    const [next, resultRuns, nextSyncState] = await Promise.all([
      readPortalStatus(), readPortalRuns(), 
      readPortalSyncState(),
    ])
    if (!mounted || version !== refreshVersion) return
    refreshWarning.value = ''
    status.value = next
    runs.value = Array.isArray(resultRuns) ? resultRuns : []
    syncState.value = nextSyncState
    if (next.settings && !settingsDirty.value && !saving.value) {
      form.enabled = next.settings.enabled
      form.interval_minutes = next.settings.interval_minutes
    }
  } catch (failure) {
    refreshWarning.value = '状态暂未刷新，以下为上次保存的进度；请检查本机服务后刷新。'
    if (!quiet) showError(failure, '读取门户状态失败。')
  } finally { if (mounted && !quiet) loading.value = false }
}
async function action(work, successText) {
  error.value = ''; message.value = ''
  try {
    const value = await work()
    if (successText) message.value = successText
    await refresh({ quiet: true })
    return value
  } catch (failure) { showError(failure, '门户操作未完成。'); return null }
}
function connect() {
  return action(async () => {
    const result = await connectPortal()
    if (result.reason === 'destination_unverified' || result.reason === 'destination_dns_changed') {
      message.value = '独立 Edge 已打开。先核对并允许下方显示的精确校园地址，再检查登录状态。'
    } else if (result.login_required) {
      message.value = '登录窗口已打开。请在该窗口登录门户，再选择“检查连接”。'
    } else if (!result.connected) {
      throw new Error(reasonText(result.reason))
    } else {
      message.value = '独立 Edge 已连接，门户页面结构检查通过。'
    }
    return result
  }, '')
}
function reasonText(reason) {
  if (!reason) return '请先打开独立 Edge。'
  return ({
    browser_disconnected: '独立 Edge 尚未连接。', browser_closed: '独立 Edge 已关闭，请重新打开。',
    destination_unverified: '校园目的地址尚未逐项核验。', destination_dns_changed: '校园地址解析已变化，请重新核验当前 IP 集合。',
    destination_scope_denied: '门户请求超出允许范围，已阻止。', destination_address_unsafe: '校园域名解析到不可接受的地址，已阻止。',
    dns_resolution_failed: '校园域名解析失败。', proxy_authentication_failed: '本机代理认证失败。',
    proxy_connection_failed: '本机代理连接失败。', proxy_tunnel_failed: '校园安全隧道未建立。',
    tls_certificate_invalid: '目标站点 TLS 证书验证失败。',
    destination_connect_failed: '当前校园地址无法连接。', navigation_timeout: '门户页面加载超时。',
    navigation_failed: '门户页面加载失败。', external_destination_blocked: '门户请求了未允许的外部地址，已阻止。',
    portal_structure_unrecognized: '门户页面已打开，但栏目结构未识别。', login_required: '请在独立 Edge 窗口完成门户登录。',
  })[reason] || '门户连接未通过，请查看状态并重试。'
}
function verify() {
  return action(async () => {
    const result = await verifyPortal()
    if (!result.connected) throw Object.assign(new Error(reasonText(result.reason)), { code: result.reason })
    const discovered = await discoverPortal()
    discovery.value = discovered.categories || []
    searchAvailable.value = Boolean(discovered.search_form_available)
    searchUsed.value = Boolean(discovered.search_used)
    return result
  }, '门户连接检查通过，可以更新通知。')
}
function approveDestination(destination) {
  const label = `${destination.host} · HTTPS:${destination.port} · ${destination.addresses.join(' / ')}`
  return action(() => approvePortalDestination(destination.destination_id), `已允许精确目的地址：${label}。DNS 地址集合变化后会重新核验。`)
}
async function saveSettings() {
  if (!status.value?.settings) return
  saving.value = true; error.value = ''; message.value = ''
  try {
    const { page_limit, item_limit, request_limit, delay_ms } = status.value.settings
    const result = await savePortalSettings({ enabled: form.enabled, interval_minutes: form.interval_minutes,
      categories: [...categories], page_limit, item_limit, request_limit, delay_ms })
    form.enabled = result.enabled
    form.interval_minutes = result.interval_minutes
    settingsDirty.value = false
    message.value = '自动更新设置已保存。'
    await refresh({ quiet: true })
  } catch (failure) { showError(failure, '保存同步设置失败。') }
  finally { saving.value = false }
}
async function timeSync(kind) {
  if (syncing.value || activeRun.value) return
  syncing.value = true; error.value = ''; message.value = ''
  try {
    const result = kind === 'initial' ? await startInitialPortalSync() : await startIncrementalPortalSync()
    message.value = (kind === 'initial' ? '首次七日同步' : '更新通知') + '已启动（' + result.run_id.slice(0, 8) + '）；后端将受控续跑整轮，刷新页面可继续查看。'
    await refresh({ quiet: true })
  } catch (failure) { showError(failure, '时间范围同步未能启动。') }
  finally { if (mounted) syncing.value = false }
}
async function resumeTimeSync(runId) {
  if (syncing.value || activeRun.value) return
  syncing.value = true; error.value = ''; message.value = ''
  try {
    const result = await resumePortalSync(runId)
    message.value = '已从本机保存的分页进度续跑（' + result.run_id.slice(0, 8) + '）。'
    await refresh({ quiet: true })
  } catch (failure) { showError(failure, '同步进度续跑未能启动。') }
  finally { if (mounted) syncing.value = false }
}
async function cancel() {
  await action(() => cancelPortalSync(), '已请求取消当前同步。已收到内容会保留，运行记录会标注未完成。')
}
function formatTime(value) {
  if (!value) return '未提供'
  const time = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  return Number.isNaN(time.valueOf()) ? '未提供' : new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai',
  }).format(time)
}
function statusLabel(value) {
  return ({ complete: '完整', incomplete: '未完整', failed: '失败', cancelled: '已取消', running: '运行中', queued: '排队中' })[value] || '未知'
}
function formatDuration(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '未提供'
  const seconds = Math.max(0, Math.round(Number(value)))
  return seconds < 60 ? `${seconds}秒` : `${Math.floor(seconds / 60)}分${seconds % 60 ? `${seconds % 60}秒` : ''}`
}
onMounted(() => {
  refresh()
  timer = setInterval(() => refresh({ quiet: true }), 3000)
})
onBeforeUnmount(() => { mounted = false; clearInterval(timer) })
</script>

<template>
  <section class="admin-content portal-workspace" aria-labelledby="portal-heading">
    <div class="page-heading row space-between">
      <div><h1 id="portal-heading" tabindex="-1">校园门户</h1><p>更新通知，在资料管理中分类查看与查阅原文。</p></div>
      <a class="button" href="#materials">资料管理</a>
    </div>
    <p v-if="refreshWarning" class="notice error" role="alert">{{ refreshWarning }}</p>
    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-if="message" class="notice success" role="status">{{ message }}</p>
    <section class="portal-card" aria-labelledby="daily-heading">
      <div class="portal-card-heading">
        <div>
          <div class="daily-title"><h2 id="daily-heading">通知更新</h2><span class="badge" :class="{ neutral: !connected }">{{ portalStateLabel }}</span></div>
          <p class="source-meta">最近更新：{{ formatTime(syncState?.last_success_at || (latestCoverage.sweep_complete ? latest?.ended_at : null)) }} · 已收录 {{ status?.portal_notices ?? 0 }} 篇</p>
          <p v-if="!connected" class="connection-hint">{{ reasonText(portalReason) }}</p>
        </div>
        <div class="portal-buttons">
          <button class="button primary" type="button" :disabled="!connected || !syncState?.incremental_ready || syncing || activeRun || (job && !job.sweep_complete)" @click="timeSync('incremental')">{{ activeRun ? '正在更新…' : '更新通知' }}</button>
          <button v-if="activeRun" class="button danger" type="button" @click="cancel">取消更新</button>
          <button v-if="!activeRun && (job?.resumable || (!job && latestCoverage.resumable))" class="button" type="button" :disabled="!connected || syncing" @click="resumeTimeSync(job?.run_id || latest.id)">恢复更新</button>
          <button v-if="!connected" class="button" type="button" :disabled="loading || activeRun" @click="connect">打开独立 Edge</button>
        </div>
      </div>
      <div v-if="job" class="coverage-box" role="status" aria-live="polite">
        <div class="update-summary">
          <strong>{{ activeRun ? '正在更新通知' : job.sweep_complete ? '本轮更新结束' : '更新已暂停' }}</strong>
          <span>新增 {{ job.totals.added || 0 }} · 更新 {{ job.totals.updated || 0 }} · 未变 {{ job.totals.unchanged || 0 }}</span>
        </div>
        <template v-if="activeRun">
          <progress :value="completedColumns" max="8" aria-label="已遍历栏目"></progress>
          <p>已处理 {{ completedColumns }}/8 个栏目 · 核对 {{ job.totals.notices_read || 0 }} 篇，离开页面后仍会继续。</p>
        </template>
        <p v-if="!job.sweep_complete && job.stop_reason">暂停原因：{{ job.stop_reason }}。进度已保存。</p>
        <p v-else-if="job.sweep_complete && syncState?.gap_count">仍有 {{ syncState.gap_count }} 条待核实，见下方待办。</p>
      </div>
    </section>
    <details class="portal-card pending-items">
      <summary>待处理事项<span v-if="syncState">（{{ pendingCount }}）</span></summary>
      <p v-if="!syncState">暂未取得待办状态。</p>
      <template v-else>
        <template v-if="unreadNoticeCount">
          <p>{{ unreadNoticeCount }} 条通知未能读取，失败记录已保留。</p>
          <ul class="pending-list"><li v-for="gap in syncState.gaps || []" :key="gap.gap_id">{{ gap.category }} · {{ gap.state === 'unconfirmed_block' ? '待核实拦截' : '读取未完成' }}</li></ul>
        </template>
        <template v-if="sourcePendingCount">
          <p>{{ sourcePendingCount }} 篇资料来源待核对。</p>
          <ul class="pending-list"><li v-for="row in syncState.source_pending" :key="row.document_id"><a :href="`#materials/${row.document_id}`">ID{{ row.document_id }}：查看已存资料</a> · {{ row.category }}</li></ul>
        </template>
        <p v-if="!pendingCount">暂无待处理事项。</p>
      </template>
    </details>
    <details class="portal-card"><summary>门户连接与自动更新</summary>
      <p>在专用 Edge 窗口登录门户后，即可更新通知。</p>
      <div class="portal-buttons">
        <button class="button" type="button" :disabled="loading || activeRun" @click="connect">打开门户登录</button>
        <button class="button" type="button" :disabled="loading || activeRun" @click="verify">检查连接</button>
      </div>
      <div v-if="status?.portal?.pending_destinations?.length" class="origin-approval">
        <strong>待核验的精确校园目的地址</strong>
        <p>每条授权只绑定显示的主机、HTTPS 443 和完整 IP 集合。请先确认这确属本次校园门户流程；IP 变化后会再次阻止并要求核验。</p>
        <ul><li v-for="destination in status.portal.pending_destinations" :key="destination.destination_id">
          <div><code>{{ destination.host }} · {{ destination.protocol.toUpperCase() }}:{{ destination.port }}</code>
            <small>当前解析：{{ destination.addresses.map((ip, index) => `${ip}（${destination.address_classes[index]}）`).join('、') }}</small></div>
          <button class="button" type="button" :disabled="loading" @click="approveDestination(destination)">核验并允许此精确地址</button>
        </li></ul>
      </div>

      <form class="portal-settings" @input="settingsDirty = true" @submit.prevent="saveSettings">
        <label class="portal-switch"><input v-model="form.enabled" type="checkbox" :disabled="saving || !status?.settings">自动更新通知</label>
        <label v-if="form.enabled">更新间隔（分钟）<input v-model.number="form.interval_minutes" type="number" min="1" max="10080" required :disabled="saving"></label>
        <button class="button primary" type="submit" :disabled="saving || !status?.settings">{{ saving ? '保存中…' : '保存设置' }}</button>
        <p class="source-meta settings-hint">自动更新全部八个栏目。需保持本机服务运行、门户登录有效。</p>
      </form>
    </details>
    <details class="portal-card diagnostics-card">
      <summary>运行明细与诊断 <span class="diagnostics-count">{{ runs.length }} 条记录</span></summary>
      <div class="diagnostics-content">
        <dl v-if="job" class="metrics-grid">
          <div><dt>请求预算</dt><dd>{{ job.totals.request_count || 0 }}<small> / {{ job.request_limit }}</small></dd><p>实际放行 {{ forwardedRequests }} 次</p></div>
          <div><dt>本轮耗时</dt><dd>{{ formatDuration(job.elapsed_seconds) }}</dd><p>上限 {{ formatDuration(job.seconds_limit) }}</p></div>
          <div><dt>执行分段</dt><dd>{{ job.segments }}<small> / {{ job.segment_limit }}</small></dd><p>已遍历 {{ completedColumns }}/8 个栏目</p></div>
          <div><dt>正文核对</dt><dd>{{ job.totals.notices_read || 0 }}<small> 篇</small></dd><p>新增 {{ job.totals.added || 0 }} · 更新 {{ job.totals.updated || 0 }} · 未变 {{ job.totals.unchanged || 0 }}</p></div>
        </dl>
        <dl class="diagnostics-meta">
          <div><dt>固定基线</dt><dd>{{ syncState?.baseline?.date_from || '未建立' }} 至 {{ syncState?.baseline?.date_to || '未建立' }}</dd></div>
          <div><dt>成功水位</dt><dd>{{ syncState?.successful_watermark || '未建立' }}</dd></div>
          <div><dt>自动更新</dt><dd>{{ status?.settings?.enabled ? '已启用' : '已关闭' }}</dd></div>
        </dl>
        <section class="diagnostic-notes" aria-labelledby="coverage-notes-heading">
          <h3 id="coverage-notes-heading">覆盖与限制</h3>
          <p v-if="syncState">正文覆盖{{ syncState.body_coverage_complete ? '无待处理缺口' : '仍不完整' }}；整轮结束不代表全部正文完整。</p>
          <ul v-if="syncState?.gaps?.length"><li v-for="gap in syncState.gaps" :key="gap.gap_id">{{ gap.category }}：{{ gap.reason }} · {{ gap.automatic_retry ? '等待有限重试' : '已暂停自动点击，缺口保留' }}。</li></ul>
          <p v-if="sourcePendingCount">来源待核对的资料当前列表未观测到，原资料保留，尚未确认身份。</p>
          <p>图片内容与未读附件不计入文字覆盖；自然跨日样本与正文变化原因仍待补充。</p>
          <p v-if="job?.reserved_requests">本段预留最多 {{ job.reserved_requests }} 个请求预算，收到回执后结算。</p>
          <p v-if="job?.request_count_is_upper_bound">中断后无法确认的请求已按预留上限扣减 {{ job.uncertain_request_allowance }}；预算计数是上界，不是实际发送数。</p>
        </section>
        <div class="diagnostics-columns">
          <section class="diagnostics-section" aria-labelledby="resources-heading">
            <h3 id="resources-heading">资源请求</h3>
            <table v-if="resourceRows.length" class="resource-table" aria-labelledby="resources-heading">
              <thead><tr><th scope="col">类型</th><th scope="col">实际放行</th><th scope="col">省略传输</th></tr></thead>
              <tbody><tr v-for="row in resourceRows" :key="row.kind"><th scope="row">{{ row.label }}</th><td>{{ row.forwarded }}</td><td>{{ row.omitted }}</td></tr></tbody>
            </table>
            <p v-else class="diagnostics-empty">本轮尚无资源统计。</p>
          </section>
          <section class="diagnostics-section" aria-labelledby="transport-heading">
            <h3 id="transport-heading">导航与连接</h3>
            <dl class="transport-list">
              <div><dt>导航请求</dt><dd>{{ job?.metrics?.navigation_requests || 0 }}</dd></div>
              <div><dt>首页导航</dt><dd>{{ job?.metrics?.homepage_navigations || 0 }}</dd></div>
              <div><dt>列表恢复导航</dt><dd>{{ job?.metrics?.list_restore_navigations || 0 }}</dd></div>
              <div><dt>已验证列表复用</dt><dd>{{ job?.metrics?.verified_list_reuses || 0 }}</dd></div>
              <div><dt>代理 CONNECT</dt><dd>{{ proxyMetrics.connect_requests || 0 }}</dd></div>
              <div><dt>已建立隧道</dt><dd>{{ proxyMetrics.tunnels_established || 0 }}</dd></div>
              <div><dt>上游连接失败</dt><dd>{{ proxyMetrics.upstream_failures || 0 }}</dd></div>
            </dl>
          </section>
        </div>
        <section class="diagnostics-section" aria-labelledby="runs-heading">
          <h3 id="runs-heading">最近运行记录 <span class="diagnostics-caption">{{ runs.length }} 段</span></h3>
          <ol v-if="runs.length" class="run-list"><li v-for="run in runs" :key="run.id">
            <div class="run-heading"><span class="run-status" :data-status="run.status">{{ statusLabel(run.status) }}</span><time :datetime="run.ended_at || run.started_at">{{ formatTime(run.ended_at || run.started_at) }}</time></div>
            <p class="run-counts">核对 {{ run.notices_read }} 篇 · 预算 {{ run.request_count }} / {{ run.request_limit }}</p>
            <code v-if="run.error_code || run.coverage?.error_code" class="run-error">{{ run.error_code || run.coverage?.error_code }}</code>
          </li></ol>
          <p v-else class="diagnostics-empty">暂无运行记录。</p>
        </section>
        <div class="diagnostics-footnote">
          <p>预算包含许可范围内的浏览器资源尝试，不等于正文篇数或网络包数；实际放行与代理握手分别统计。</p>
          <p>离开页面不停止任务；取消后可恢复。请求、时长或段数触限后停止，恢复不重置额度。</p>
        </div>
      </div>
    </details>
  </section>
</template>
<style scoped>
.portal-workspace { max-width:1160px; min-width:0; }
.portal-workspace .page-heading { flex-wrap:wrap; gap:16px; }
.portal-card { margin:20px 0; padding:22px; border:1px solid var(--border); border-radius:16px; background:#fff; }
.portal-card h2 { margin:0; font-size:1.15rem; }
.portal-card p { overflow-wrap:anywhere; }
.portal-card-heading { display:flex; align-items:center; justify-content:space-between; gap:18px; }
.daily-title { display:flex; align-items:center; flex-wrap:wrap; gap:12px; }
.portal-card-heading p,.coverage-box p { margin:8px 0; color:var(--muted); }
.connection-hint { font-size:.875rem; }
.update-summary { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px 20px; }
.update-summary span { color:var(--muted); }
.portal-buttons { display:flex; flex-wrap:wrap; gap:8px; }
.portal-buttons .button { min-height:44px; }
progress { display:block; width:100%; height:12px; margin:14px 0; accent-color:var(--accent); }
summary { cursor:pointer; font-weight:700; min-height:44px; display:list-item; align-content:center; }
.pending-list { padding-left:22px; }
.pending-list li { margin:8px 0; overflow-wrap:anywhere; }
.origin-approval { padding:14px 0; border-bottom:1px solid var(--border); }
.origin-approval ul { display:grid; gap:8px; margin:10px 0 0; padding:0; list-style:none; }
.origin-approval li { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.origin-approval li small { display:block; margin-top:5px; color:var(--muted); }
.portal-settings { display:grid; grid-template-columns:minmax(0,1fr) minmax(160px,240px) auto; align-items:center; gap:12px 20px; margin-top:20px; padding-top:18px; border-top:1px solid var(--border); }
.portal-settings>label:not(.portal-switch) { display:grid; gap:7px; font-weight:600; }
.portal-settings input[type=number] { min-height:44px; padding:8px 10px; border:1px solid var(--border); border-radius:8px; background:#fff; color:var(--ink); width:100%; }
.portal-switch { display:flex!important; align-items:center; gap:8px; min-height:44px; }
.portal-settings>button { justify-self:end; grid-column:3; min-height:44px; }
.settings-hint { grid-column:1/-1; margin:0; }
.coverage-box { margin-top:18px; padding:16px; border-radius:10px; background:var(--soft); }
.diagnostics-count { display:inline-block; margin-left:8px; padding:3px 9px; border-radius:20px; background:var(--soft); color:var(--muted); font-size:.8rem; font-weight:400; vertical-align:middle; }
.diagnostics-content { display:grid; gap:24px; margin-top:16px; min-width:0; }
.diagnostics-content h3 { margin:0 0 12px; font-size:.95rem; }
.metrics-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin:0; }
.metrics-grid>div { padding:16px; border:1px solid var(--border); border-radius:12px; background:var(--soft); min-width:0; }
.metrics-grid dt { color:var(--muted); font-size:.85rem; }
.metrics-grid dd { margin:8px 0; font-size:1.45rem; font-weight:700; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.metrics-grid dd small { font-size:.8rem; color:var(--muted); font-weight:400; }
.metrics-grid p { margin:0; font-size:.8rem; color:var(--muted); }
.diagnostics-meta { display:flex; flex-wrap:wrap; gap:14px 32px; margin:0; }
.diagnostics-meta dt { font-size:.8rem; color:var(--muted); margin-bottom:5px; }
.diagnostics-meta dd { margin:0; font-size:.875rem; overflow-wrap:anywhere; }
.diagnostic-notes { padding:16px; border:1px solid var(--border); border-radius:12px; }
.diagnostic-notes p,.diagnostic-notes ul { margin:8px 0 0; color:var(--muted); font-size:.85rem; line-height:1.7; }
.diagnostic-notes ul { padding-left:20px; overflow-wrap:anywhere; }
.diagnostics-columns { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:24px; }
.diagnostics-section { min-width:0; }
.resource-table { width:100%; border-collapse:collapse; font-size:.85rem; font-variant-numeric:tabular-nums; }
.resource-table th,.resource-table td { padding:10px 12px; border-bottom:1px solid var(--border); text-align:right; }
.resource-table th:first-child { text-align:left; }
.resource-table thead th { background:var(--soft); color:var(--muted); font-weight:500; }
.resource-table tbody th { font-weight:400; }
.transport-list { margin:0; font-size:.85rem; }
.transport-list>div { display:flex; justify-content:space-between; gap:16px; padding:10px 0; border-bottom:1px solid var(--border); }
.transport-list dt { color:var(--muted); }
.transport-list dd { margin:0; font-variant-numeric:tabular-nums; }
.diagnostics-caption { margin-left:6px; color:var(--muted); font-size:.8rem; font-weight:400; }
.run-list { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:0; padding:0; list-style:none; }
.run-list li { padding:14px 16px; border:1px solid var(--border); border-radius:10px; min-width:0; }
.run-heading { display:flex; align-items:center; flex-wrap:wrap; justify-content:space-between; gap:8px; }
.run-status { display:inline-block; padding:3px 9px; border-radius:6px; background:var(--soft); color:var(--ink); font-size:.8rem; }
.run-status[data-status=complete],.run-status[data-status=running] { color:var(--accent); }
.run-heading time { font-size:.8rem; color:var(--muted); }
.run-counts { margin:10px 0 0; color:var(--muted); font-size:.85rem; font-variant-numeric:tabular-nums; }
.run-error { display:block; margin-top:8px; color:var(--muted); font-size:.75rem; overflow-wrap:anywhere; }
.diagnostics-empty { color:var(--muted); font-size:.85rem; }
.diagnostics-footnote { padding-top:12px; border-top:1px solid var(--border); }
.diagnostics-footnote p { margin:6px 0; color:var(--muted); font-size:.8rem; line-height:1.7; }
@media(max-width:760px) {
  .portal-card { padding:16px; }
  .portal-card-heading { align-items:flex-start; flex-direction:column; }
  .portal-settings { grid-template-columns:1fr; }
  .portal-settings>button { grid-column:1; justify-self:start; }
  .origin-approval li { align-items:flex-start; flex-direction:column; }
  .metrics-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .metrics-grid>div { padding:12px; }
  .metrics-grid dd { font-size:1.2rem; }
  .diagnostics-columns,.run-list { grid-template-columns:1fr; }
  .resource-table th,.resource-table td { padding:10px 8px; }
}
</style>
