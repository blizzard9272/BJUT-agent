<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { approvePortalDestination, cancelPortalSync, connectPortal,
  readPortalStatus, readPortalSyncState, savePortalSettings,
  startIncrementalPortalSync, resumePortalSync, verifyPortal, startHistoricalSync, readProcessingIssues } from '../api'

const props=defineProps({route:{type:String,default:'#portal'}})
const subpage=computed(()=>props.route.split('?')[0])
const historicalFrom=ref('2026-10-10'),historicalTo=ref('2026-10-15')
const historicalJob=computed(()=>syncState.value?.historical_job)
async function historicalSync(){
  if(syncing.value||activeRun.value)return
  syncing.value=true
  await action(()=>startHistoricalSync(historicalFrom.value,historicalTo.value),'历史日期补采已启动；仅处理指定日期，日常增量水位保持。')
  syncing.value=false
}

const categories = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息']
const status = ref(null), issues = ref(null)
const syncState = ref(null)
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
const recordsBatch = computed(() => new URLSearchParams(props.route.split('?')[1] || '').get('batch') === 'backfill' ? 'backfill' : 'normal')
const job = computed(() => subpage.value === '#portal/runs' && recordsBatch.value === 'backfill'
  ? historicalJob.value : syncState.value?.job || null)
const normalRunning = computed(() => activeRun.value?.mode?.startsWith('time_') && activeRun.value.mode !== 'time_backfill')
const updateLabel = computed(() => syncing.value ? '处理中…' : normalRunning.value ? '正在更新…'
  : !connected.value ? status.value?.portal?.browser_open ? '检查连接' : '连接门户'
    : job.value?.resumable ? '继续更新' : job.value?.restart_required ? '重新更新' : '更新通知')
const updateDisabled = computed(() => loading.value || syncing.value || !!activeRun.value || !status.value
  || (connected.value && (!syncState.value?.incremental_ready
    || (job.value && !job.value.sweep_complete && !job.value.resumable && !job.value.restart_required))))
const pauseText = computed(() => job.value?.restart_required
  ? job.value.stop_reason === 'round_time_limit' ? '本轮已超时，已收录内容保留。' : '本轮已达到程序访问额度，已收录内容保留。'
  : !connected.value ? '连接门户后可继续更新。' : job.value?.resumable ? '进度已保存，点击“继续更新”。' : '本轮未完成，请查看更新记录。')
const coverageRows = computed(() => job.value?.categories || [])
const completedColumns = computed(() => coverageRows.value.filter(row => row.enumeration_complete).length)
function pending(scope) { return issues.value?.items.filter(row => row.scope === scope).length ?? null }
function selectRecords(event) { location.hash = '#portal/runs?batch=' + event.target.value }
function showError(failure, fallback) {
  error.value = failure instanceof TypeError ? '本机服务连接失败，请确认服务仍在运行。' : (failure?.message || fallback)
}
async function refresh({ quiet = false } = {}) {
  if (!mounted) return
  const version = ++refreshVersion
  if (!quiet) { loading.value = true; error.value = '' }
  try {
    const [next, nextSyncState, nextIssues] = await Promise.all([
      readPortalStatus(),
      subpage.value !== '#portal/settings' ? readPortalSyncState() : Promise.resolve(null),
      subpage.value === '#portal' ? readProcessingIssues().catch(() => null) : Promise.resolve(null),
    ])
    if (!mounted || version !== refreshVersion) return
    refreshWarning.value = ''
    status.value = next
    syncState.value = nextSyncState
    issues.value = nextIssues
    if (next.settings && !settingsDirty.value && !saving.value) {
      form.enabled = next.settings.enabled
      form.interval_minutes = next.settings.interval_minutes
    }
  } catch (failure) {
    refreshWarning.value = '状态暂未刷新，以下为上次保存的进度；请检查本机服务后刷新。'
    if (!quiet) showError(failure, '读取门户状态失败。')
  } finally { if (mounted && version === refreshVersion) loading.value = false }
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
    entry_locator_stale_or_ambiguous: '当前门户入口或列表无法唯一定位，请在连接设置核对。',
  })[reason] || '门户连接未通过，请查看状态并重试。'
}
function verify() {
  return action(async () => {
    const result = await verifyPortal()
    if (!result.connected) throw Object.assign(new Error(reasonText(result.reason)), { code: result.reason })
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
async function timeSync() {
  if (syncing.value || activeRun.value) return
  syncing.value = true; error.value = ''; message.value = ''
  try {
    await startIncrementalPortalSync()
    message.value = '更新已启动，离开页面后仍会继续。'
    await refresh({ quiet: true })
  } catch (failure) { showError(failure, '更新未能启动。'); await refresh({ quiet: true }) }
  finally { if (mounted) syncing.value = false }
}
async function resumeTimeSync(runId) {
  if (syncing.value || activeRun.value) return
  syncing.value = true; error.value = ''; message.value = ''
  try {
    await resumePortalSync(runId)
    message.value = '已从保存的进度继续。'
    await refresh({ quiet: true })
  } catch (failure) { showError(failure, '更新未能继续。'); await refresh({ quiet: true }) }
  finally { if (mounted) syncing.value = false }
}
async function handleUpdate() {
  if (updateDisabled.value) return
  if (!connected.value) {
    syncing.value = true
    try { await (status.value?.portal?.browser_open ? verify() : connect()) }
    finally { if (mounted) syncing.value = false }
    return
  }
  if (job.value?.resumable) return resumeTimeSync(job.value.run_id)
  return timeSync()
}
async function cancel() {
  await action(() => cancelPortalSync(), '已请求取消当前同步。已收到内容会保留，更新记录会标注未完成。')
}
watch(() => props.route, () => { error.value = ''; message.value = ''; refresh() })
onMounted(() => {
  refresh()
  timer = setInterval(() => refresh({ quiet: true }), 3000)
})
onBeforeUnmount(() => { mounted = false; clearInterval(timer) })
</script>

<template>
  <section class="admin-content portal-workspace" aria-labelledby="portal-heading">
    <div class="page-heading row space-between">
      <div><h1 id="portal-heading" tabindex="-1">{{ subpage==='#portal/settings'?'连接设置':subpage==='#portal/runs'?'更新记录':'通知更新' }}</h1><p>{{ subpage==='#portal/settings'?'管理门户连接与自动更新。':subpage==='#portal/runs'?'查看通知更新的日期、结果和新增篇数。':'更新八个栏目的通知，已收录内容在资料管理中查阅。' }}</p></div>
    </div>
    <p v-if="refreshWarning" class="notice error" role="alert">{{ refreshWarning }}</p>
    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-if="message" class="notice success" role="status">{{ message }}</p>
    <section v-if="subpage==='#portal'" class="portal-card" aria-labelledby="daily-heading">
      <div class="portal-card-heading">
        <div>
          <div class="daily-title"><h2 id="daily-heading">日常更新</h2><span class="badge" :class="{ neutral: !connected }">{{ portalStateLabel }}</span></div>
          <p class="source-meta">上次整轮核对至 {{ syncState?.successful_watermark || '尚未建立' }} · 累计已收录 {{ status?.portal_notices ?? 0 }} 篇</p>
          <p v-if="!connected" class="connection-hint">{{ reasonText(portalReason) }}</p>
        </div>
        <div class="portal-buttons">
          <button class="button primary" type="button" :disabled="updateDisabled" @click="handleUpdate">{{ updateLabel }}</button>
          <button v-if="normalRunning" class="button danger" type="button" @click="cancel">取消更新</button>
        </div>
      </div>
      <div v-if="job" class="coverage-box" role="status" aria-live="polite">
        <div class="update-summary">
          <strong>{{ normalRunning ? '正在更新通知' : job.sweep_complete ? '本轮本次更新已结束' : job.restart_required ? '本轮已停止（未检查完）' : '检查已暂停' }}</strong>
          <span>新入库 {{ job.totals.added || 0 }} 篇 · 内容变更 {{ job.totals.updated || 0 }} 篇</span>
        </div>
        <p>本轮更新范围：{{ job.date_from }} — {{ job.date_to }}</p>
        <template v-if="normalRunning">
          <progress :value="completedColumns" max="8" aria-label="已遍历栏目"></progress>
          <p>已处理 {{ completedColumns }}/8 个栏目 · 核对 {{ job.totals.notices_read || 0 }} 篇，离开页面后仍会继续。</p>
        </template>
        <p v-if="!job.sweep_complete">{{ pauseText }}</p>
        <p v-else-if="job.sweep_complete">范围已遍历，正文与附件是否完整请查看异常记录。</p>
      </div>
      <p v-if="activeRun && !normalRunning" class="source-meta">{{ activeRun.mode==='recovery'?'单条异常正在处理，请完成后再更新。':'历史补采正在运行，请完成后再更新。' }}</p>
      <div class="result-links"><a href="#portal/runs?batch=normal">查看日常更新记录 →</a><template v-if="issues"><a v-if="pending('normal')" href="#portal/issues?scope=normal">{{ pending('normal') }} 项需处理 →</a><span v-else>暂无待处理问题</span></template><a v-else href="#portal/issues?scope=normal">查看异常处理 →</a></div>
    </section>
    <section v-if="subpage==='#portal' && historicalJob" class="portal-card historical-result">
      <div class="update-summary"><h2>{{ historicalJob.status==='running'&&activeRun?.mode==='time_backfill'?'历史补采进行中':historicalJob.sweep_complete?'最近历史补采：范围已遍历':historicalJob.restart_required?'最近历史补采：本轮已结束':'最近历史补采：已暂停' }}</h2><span>{{ historicalJob.date_from }} — {{ historicalJob.date_to }}</span></div>
      <p class="source-meta">新增 {{ historicalJob.totals?.added||0 }} · 更新 {{ historicalJob.totals?.updated||0 }}。正文与附件覆盖另行核对。</p>
      <div class="result-links"><a href="#portal/runs?batch=backfill">查看补采更新记录 →</a><template v-if="issues"><a v-if="pending('backfill')" href="#portal/issues?scope=backfill">{{ pending('backfill') }} 项需处理 →</a><span v-else>暂无待处理问题</span></template><a v-else href="#portal/issues?scope=backfill">查看异常处理 →</a></div>
      <div v-if="activeRun?.mode==='time_backfill'||historicalJob.resumable" class="portal-buttons"><button v-if="activeRun?.mode==='time_backfill'" class="button danger" @click="cancel">取消补采</button><button v-else class="button" :disabled="!connected||syncing||!!activeRun" @click="resumeTimeSync(historicalJob.run_id)">恢复这轮补采</button></div>
    </section>
    <details v-if="subpage==='#portal'" class="portal-card historical-sync">
      <summary>按日期补采</summary><p class="source-meta">采集所选历史日期的八个栏目，不改变日常更新日期。</p>
      <form class="historical-form" @submit.prevent="historicalSync"><label>开始日期<input v-model="historicalFrom" type="date" required :disabled="!!activeRun"></label><label>结束日期<input v-model="historicalTo" type="date" required :disabled="!!activeRun"></label><button class="button primary" :disabled="!connected||syncing||!!activeRun||!!(historicalJob&&!historicalJob.sweep_complete&&!historicalJob.restart_required)">补采指定日期</button></form>
    </details>
    <details v-if="subpage==='#portal/settings'" open class="portal-card"><summary>门户连接与自动更新</summary>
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
    <section v-if="subpage==='#portal/runs'" class="portal-card update-record">
      <div class="portal-card-heading"><h2>{{ recordsBatch==='normal'?'最近一次日常更新':'最近一次历史补采' }}</h2><label class="records-filter">任务类型<select :value="recordsBatch" @change="selectRecords"><option value="normal">日常更新</option><option value="backfill">历史补采</option></select></label></div>
      <p v-if="recordsBatch==='normal'" class="source-meta">累计已收录 {{ status?.portal_notices ?? 0 }} 篇 · 上次整轮核对至 {{ syncState?.successful_watermark || '尚未建立' }}</p>
      <div v-if="job" class="coverage-box">
        <div class="update-summary"><strong>{{ job.status==='running'&&activeRun?.id===job.run_id?'正在更新':job.sweep_complete?'本次更新已结束':'本次更新未完成' }}</strong><span>更新范围：{{ job.date_from }} — {{ job.date_to }}</span></div>
        <p>新入库 {{ job.totals.added||0 }} 篇 · 内容变更 {{ job.totals.updated||0 }} 篇</p>
        <p v-if="!job.sweep_complete">已入库的资料可正常查看。{{ job.restart_required?'可返回通知更新重新开始。':'可返回通知更新继续。' }}</p>
        <p v-else>正文与附件未读到的内容单独保留在异常记录中。</p>
      </div>
      <p v-else class="source-meta">暂无这类任务的汇总结果。</p>
      <div class="result-links"><a :href="`#portal/issues?scope=${recordsBatch}`">查看异常处理 →</a></div>
    </section>
  </section>
</template>
<style scoped>
.portal-workspace { max-width:1160px; min-width:0; }
.historical-form{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;margin-top:18px}.historical-form label{display:grid;gap:6px;font-size:13px;color:var(--muted)}.historical-form input{min-height:44px;border:1px solid var(--border);border-radius:9px;background:#fff;padding:8px 12px}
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
.result-links { display:flex; flex-wrap:wrap; align-items:center; gap:8px 18px; margin-top:16px; font-size:.875rem; }
.result-links a { display:inline-flex; align-items:center; min-height:44px; }
.result-links span { color:var(--muted); }
.historical-result .portal-buttons { margin-top:10px; }
.records-filter { display:flex; align-items:center; gap:10px; color:var(--muted); font-size:.875rem; white-space:nowrap; }
.records-filter select { min-height:44px; padding:8px 12px; background:#fff; border:1px solid var(--border); border-radius:8px; }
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
@media(max-width:760px) {
  .result-links { gap:0 14px; }.result-links>a:first-child { flex-basis:100%; }
  .portal-card { padding:16px; }
  .portal-card-heading { align-items:flex-start; flex-direction:column; }
  .portal-settings { grid-template-columns:1fr; }
  .portal-settings>button { grid-column:1; justify-self:start; }
  .origin-approval li { align-items:flex-start; flex-direction:column; }
}
</style>
