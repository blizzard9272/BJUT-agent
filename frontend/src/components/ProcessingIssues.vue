<script setup>
import { computed,nextTick,onBeforeUnmount,onMounted,ref,watch } from 'vue'
import { readProcessingIssues,readProcessingIssue,recoverProcessingIssue,readProcessingRecovery } from '../api'
import { latestRecovery,recoveryExplanation,recoveryFeedback,problemTitle,problemLabel,problemImpact,problemStatus,problemExplanation,problemAction } from '../processingFeedback'
const props=defineProps({route:{type:String,required:true}})
const rows=ref([]),loading=ref(false),error=ref(''),warning=ref(''),selected=ref(null),confirmation=ref(null),working=ref(false),result=ref(null),dialog=ref(null)
const feedbackPanel=ref(null),confirmationPanel=ref(null)
const displayResult=computed(()=>result.value||latestRecovery(selected.value?.attempts||[]))
const feedback=computed(()=>recoveryFeedback(displayResult.value))
const routeParams=computed(()=>new URLSearchParams(props.route.split('?')[1]||''))
const state=computed(()=>routeParams.value.get('state')||'pending')
const scope=computed(()=>routeParams.value.get('scope')||'')
const q=ref('')
const filtered=computed(()=>rows.value)
let mounted=true,timer,sequence=0,detailSequence=0,searchTimer,lastTrigger=null
const currentId=computed(()=>routeParams.value.get('issue'))
function navigate(changes,replace=false){
  const params=new URLSearchParams(routeParams.value)
  for(const [key,value] of Object.entries(changes))value?params.set(key,value):params.delete(key)
  const hash=`#portal/issues${params.size?'?'+params:''}`
  if(replace){history.replaceState(null,'',hash);window.dispatchEvent(new HashChangeEvent('hashchange'))}else location.hash=hash
}
function time(value){return value?new Intl.DateTimeFormat('zh-CN',{dateStyle:'short',timeStyle:'short',timeZone:'Asia/Shanghai'}).format(new Date(value)):'历史未提供'}
function requestKey(id){return 'p33-recovery-'+id}
function remember(id,value){try{sessionStorage.setItem(requestKey(id),JSON.stringify(value))}catch{}}
function remembered(id){try{return JSON.parse(sessionStorage.getItem(requestKey(id))||'null')}catch{return null}}
async function refresh(quiet=false){
  const version=++sequence
  if(!quiet){loading.value=true;error.value=''}
  try{
    const data=await readProcessingIssues({state:state.value,q:routeParams.value.get('q')||'',scope:scope.value,run_id:routeParams.value.get('run')||''})
    if(!mounted||version!==sequence)return
    rows.value=data.items;warning.value=''
  }catch(e){if(mounted&&version===sequence){if(quiet)warning.value='状态暂未刷新，当前显示上次读取结果。';else error.value=e.message}}
  finally{if(mounted&&version===sequence)loading.value=false}
}
async function loadDetail(id){
  const version=++detailSequence
  if(!id){dialog.value?.close();selected.value=null;confirmation.value=null;result.value=null;working.value=false;return}
  try{
    const data=await readProcessingIssue(id)
    if(!mounted||version!==detailSequence||currentId.value!==id)return
    selected.value=data;confirmation.value=null;result.value=null;working.value=false
    const prior=remembered(id)
    const knownId=latestRecovery(data.attempts)?.request_id||prior?.requestId
    if(knownId){const receipt=await readProcessingRecovery(knownId).catch(()=>null)
      if(!mounted||version!==detailSequence||currentId.value!==id)return
      if(receipt){result.value=receipt;working.value=receipt.status==='running'}}
    await nextTick()
    if(!mounted||version!==detailSequence||currentId.value!==id)return
    if(!dialog.value.open)dialog.value.showModal()
  }catch(e){if(mounted&&version===detailSequence)error.value=e.message}
}
function open(row,event){lastTrigger=event.currentTarget;navigate({issue:row.id})}
function close(){navigate({issue:null});nextTick(()=>lastTrigger?.isConnected&&lastTrigger.focus())}
async function showFeedback(){
  await nextTick()
  if(!mounted||!dialog.value?.open)return
  feedbackPanel.value?.scrollIntoView({block:'nearest'})
}
async function prepare(){
  confirmation.value={id:selected.value.id,revision:selected.value.revision,verifyUnconfirmed:selected.value.verification_required===true};result.value=null;error.value=''
  await nextTick()
  if(!mounted||!dialog.value?.open)return
  confirmationPanel.value?.scrollIntoView({block:'nearest'})
  confirmationPanel.value?.querySelector('button')?.focus({preventScroll:true})
}
async function execute(){
  const frozen=confirmation.value
  if(!frozen||working.value)return
  const stored=remembered(frozen.id)
  const requestId=stored&&stored.revision===frozen.revision?stored.requestId:crypto.randomUUID().replaceAll('-','')
  remember(frozen.id,{requestId,revision:frozen.revision})
  working.value=true;error.value=''
  try{
    const receipt=await recoverProcessingIssue(frozen.id,frozen.revision,requestId,undefined,frozen.verifyUnconfirmed)
    if(!mounted||currentId.value!==frozen.id)return
    result.value=receipt;confirmation.value=null;await refresh(true);await showFeedback()
  }catch(e){
    if(!mounted||currentId.value!==frozen.id)return
    working.value=false;error.value=e.code?recoveryExplanation(e.code):e.message;await showFeedback()
  }
}
async function poll(){
  if(document.visibilityState==='hidden')return
  await refresh(true)
  if(selected.value){
    const selectedId=selected.value.id
    if(!confirmation.value&&!working.value){
      const updated=await readProcessingIssue(selectedId).catch(()=>null)
      if(!mounted||selected.value?.id!==selectedId)return
      if(updated)selected.value=updated
    }
    const stored=remembered(selectedId),latest=latestRecovery(selected.value.attempts)
    const requestId=working.value?stored?.requestId||latest?.request_id:latest?.request_id||stored?.requestId
    if(requestId){const receipt=await readProcessingRecovery(requestId).catch(()=>null)
      if(!mounted||selected.value?.id!==selectedId)return
      if(receipt){const wasRunning=working.value;result.value=receipt;working.value=receipt.status==='running'
        if(receipt.status!=='running'&&!confirmation.value){const updated=await readProcessingIssue(selectedId).catch(()=>null);if(mounted&&updated&&selected.value?.id===selectedId)selected.value=updated;if(wasRunning)await showFeedback()}}
      else warning.value='恢复状态暂未刷新，任务可能仍在后台，请稍后刷新查看，不要重复提交。'}
  }
}
watch(()=>props.route,()=>{q.value=routeParams.value.get('q')||'';refresh();if(currentId.value!==selected.value?.id)loadDetail(currentId.value)})
watch(q,value=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{if(value!==(routeParams.value.get('q')||''))navigate({q:value},true)},300)})
onMounted(()=>{q.value=routeParams.value.get('q')||'';refresh();loadDetail(currentId.value);timer=setInterval(poll,3000)})
onBeforeUnmount(()=>{mounted=false;sequence++;detailSequence++;clearInterval(timer);clearTimeout(searchTimer);dialog.value?.close()})
</script>
<template>
  <section class="admin-content issues-workspace" aria-labelledby="processing-heading">
    <div class="page-heading"><div><h1 id="processing-heading">异常处理</h1><p>查看哪条通知没有处理成功，以及接下来可以怎么做。</p></div><button class="button" :disabled="loading" @click="refresh()">{{ loading?'读取中…':'刷新状态' }}</button></div>
    <p v-if="error&&!selected" class="notice error" role="alert">{{ error }}</p><p v-if="warning&&!selected" class="notice" role="status">{{ warning }}</p>
    <div class="issue-toolbar"><label>状态<select aria-label="处理状态" :value="state" @change="navigate({state:$event.target.value})"><option value="pending">需要处理</option><option value="manual">需人工查看</option><option value="resolved">已处理</option><option value="all">全部记录</option></select></label><label>更新类型<select aria-label="更新类型" :value="scope" @change="navigate({scope:$event.target.value})"><option value="">全部更新</option><option value="normal">日常更新</option><option value="backfill">历史补采</option></select></label><label class="issue-search"><span class="sr-only">搜索通知或资料</span><input v-model="q" placeholder="搜索通知或资料" maxlength="200"></label><span class="count-label">共 {{ filtered.length }} 项</span></div>
    <div v-if="!loading&&!filtered.length" class="issue-empty">{{ state==='resolved'?'暂无已处理记录。':state==='manual'?'暂无需要人工查看的记录。':'当前筛选下没有需要处理的问题。' }}</div>
    <div v-else class="data-table-wrap"><table class="issues-table"><thead><tr><th>通知 / 资料</th><th>问题与影响</th><th>状态</th><th>操作</th></tr></thead><tbody><tr v-for="row in filtered" :key="row.id"><td><span class="issue-name">{{ problemTitle(row) }}</span><span class="issue-sub">{{ row.category||'资料库' }} · {{ row.scope==='backfill'?'历史补采':'日常更新' }}</span></td><td data-label="问题">{{ problemLabel(row) }}<span class="issue-sub">{{ problemImpact(row) }}</span></td><td data-label="状态"><span class="issue-badge" :class="row.tone">{{ problemStatus(row) }}</span></td><td><button class="row-action" @click="open(row,$event)">查看处理 →</button></td></tr></tbody></table></div>
    <p class="issue-foot">处理完成后仍可查看原记录。</p>
    <Teleport to="body"><dialog ref="dialog" class="processing-dialog" aria-labelledby="issue-detail-heading" @cancel.prevent="close">
      <template v-if="selected"><div class="issue-detail-heading"><h2 id="issue-detail-heading">处理这条问题</h2><button class="issue-close" aria-label="关闭异常详情" @click="close">×</button></div><div class="issue-detail-body"><h3>{{ problemTitle(selected) }}</h3><span class="issue-badge" :class="selected.tone">{{ problemStatus(selected) }}</span>
        <section v-if="error||feedback||warning" ref="feedbackPanel" class="issue-note issue-feedback" :class="{ 'failed-feedback':error||feedback?.failed }" :role="error||feedback?.failed?'alert':'status'" aria-live="polite">
          <template v-if="error"><strong>本次操作未能执行</strong><p>{{ error }}</p></template>
          <template v-else-if="feedback"><strong>{{ feedback.title }}</strong><p>{{ feedback.message }}</p><p v-if="feedback.failed">问题仍保留，没有标记为处理成功。</p><p v-if="displayResult.result?.keyword==='ready'">已恢复按关键词查询。</p><p v-if="displayResult.result?.vector==='degraded'">相近说法的匹配还需处理，已保留另一条记录。</p></template>
          <p v-if="warning">{{ warning }}</p>
        </section>
        <h3>{{ problemLabel(selected) }}</h3><p>{{ problemExplanation(selected) }}</p>
        <dl class="issue-facts"><dt>影响</dt><dd>{{ problemImpact(selected) }}</dd><dt>发现时间</dt><dd>{{ time(selected.first_seen_at) }}</dd><dt>最近记录</dt><dd>{{ time(selected.last_seen_at) }}</dd><dt v-if="selected.locator">原列表位置</dt><dd v-if="selected.locator">{{ selected.locator }}</dd></dl>
        <details class="issue-history"><summary>处理记录（{{ selected.attempts?.length||0 }}）</summary><ol class="issue-timeline"><li v-for="attempt in selected.attempts" :key="attempt.request_id"><small>{{ time(attempt.started_at) }}</small><p>{{ attempt.action==='observed'?'发现问题':attempt.status==='complete'?'处理完成':attempt.status==='running'?'正在处理':attempt.status==='uncertain'?'处理中断，结果需核对':'处理未完成' }}</p><p v-if="attempt.action==='recover'&&attempt.status==='failed'">{{ recoveryExplanation(attempt.result?.code) }}</p></li><li v-if="!selected.attempts?.length">此项保留了问题摘要，暂无详细处理记录。</li></ol></details>
        <div v-if="confirmation" ref="confirmationPanel" class="issue-note" role="alert"><strong>确认处理这条问题</strong><p>点击下方确认按钮后才会执行；取消不会开始处理。</p><p v-if="confirmation.verifyUnconfirmed">拦截原因尚未核实。本次只按原许可读取这一条，不批准新站点；再次受阻就停止。</p><p>只处理当前问题，不重新采集全部通知。恢复问答时会检查资料库的检索状态。</p><div class="issue-actions"><button class="button primary" :disabled="working" @click="execute">{{ confirmation.verifyUnconfirmed?'确认读取一次':'确认处理' }}</button><button class="button" @click="confirmation=null">取消</button></div></div>
        <div v-else class="issue-actions"><button v-if="selected.action" class="button primary" :disabled="working" @click="prepare">{{ working?'正在处理…':problemAction(selected) }}</button><a v-if="selected.update_required" class="button primary" href="#portal" @click="dialog.close()">返回通知更新</a><a v-if="!selected.update_required&&['browser_disconnected','browser_closed','login_required','destination_unverified','destination_dns_changed'].includes(selected.reason)" class="button" href="#portal/settings" @click="dialog.close()">连接门户</a><a v-if="!selected.manual_required&&!selected.update_required&&!selected.action&&selected.state!=='resolved'" class="button" href="#portal/runs" @click="dialog.close()">查看更新记录</a><a v-if="selected.document_id" class="button" :href="`#materials/${selected.document_id}`" @click="dialog.close()">查看已存资料</a><button class="button" @click="close">返回列表</button></div>
      </div></template>
    </dialog></Teleport>
  </section>
</template>
<style scoped>
.issues-workspace{max-width:1160px;min-width:0}.page-heading{display:flex;justify-content:space-between;align-items:center;gap:20px;margin-bottom:20px}.page-heading p{color:var(--muted);margin-top:6px}
.issue-toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:24px 0 16px}.issue-toolbar label{display:flex;gap:7px;align-items:center;font-size:13px;color:var(--muted);white-space:nowrap}.issue-toolbar select,.issue-toolbar input{min-height:44px;border:1px solid var(--border);border-radius:9px;background:#fff;padding:8px 12px;font-size:13px;width:auto;max-width:100%}.issue-toolbar input{width:190px}.count-label{margin-left:auto;font-size:12px;color:var(--muted)}
.issues-table{width:100%;border-collapse:collapse;text-align:left}.issues-table th{font-size:12px;color:var(--muted);background:var(--soft);padding:14px 16px;font-weight:500}.issues-table td{font-size:13px;padding:18px 16px;border-top:1px solid var(--border);line-height:1.8;vertical-align:top;overflow-wrap:anywhere}.issues-table td:first-child{width:28%}.issues-table td:last-child{width:105px}.issue-name{font-size:14px;font-weight:500}.issue-sub{display:block;font-size:12px;color:var(--muted);margin-top:3px}.row-action{border:0;background:none;color:var(--accent);padding:0;min-height:44px;text-align:left;white-space:nowrap}.row-action:hover{text-decoration:underline}.issue-badge{font-size:12px;border-radius:6px;padding:3px 8px;display:inline-flex;white-space:nowrap;background:var(--soft);color:var(--accent)}.issue-badge.warning{color:var(--warning);background:var(--warning-bg)}.issue-badge.error{color:var(--error);background:var(--error-bg)}.issue-badge.success{color:var(--success);background:var(--success-bg)}.issue-badge.neutral{background:#f0f3f7;color:var(--muted)}
.issue-feedback{scroll-margin:16px}.failed-feedback{border-color:var(--error);background:var(--error-bg)}.failed-feedback>strong{color:var(--error)}.processing-dialog summary{cursor:pointer;min-height:44px;align-content:center}.issue-foot{font-size:12px;margin-top:16px;color:var(--muted)}.issue-note{margin-top:20px;padding:15px 17px;border:1px solid var(--border);border-radius:10px;font-size:13px;line-height:1.8;color:var(--muted)}.issue-note strong{color:var(--ink);font-weight:500}.issue-note p{margin:6px 0}.issue-empty{text-align:center;padding:40px 16px;border:1px solid var(--border);border-radius:12px;color:var(--muted)}
.processing-dialog{position:fixed;inset:0 0 0 auto;margin:0;width:480px;max-width:100vw;height:100dvh;max-height:100dvh;border:0;border-left:1px solid var(--border);padding:0;background:#fff;color:var(--ink);overflow:auto;box-shadow:-6px 0 30px #17243e16}.processing-dialog::backdrop{background:#17243e22}.issue-detail-heading{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:22px 24px;border-bottom:1px solid var(--border)}.issue-detail-heading h2{font-size:19px}.issue-close{font-size:24px;width:44px;height:44px;background:var(--soft);border-radius:8px}.issue-detail-body{padding:22px 24px;overflow-wrap:anywhere}.issue-detail-body h3{font-size:15px;margin:22px 0 10px}.issue-detail-body>h3:first-child{margin-top:0;font-size:17px}.issue-detail-body p{font-size:13px;color:var(--muted)}.issue-facts{display:grid;grid-template-columns:82px minmax(0,1fr);gap:10px;margin:20px 0;font-size:13px;line-height:1.8}.issue-facts dt{color:var(--muted)}.issue-facts dd{margin:0}.issue-code{font-size:12px;overflow-wrap:anywhere}.issue-timeline{list-style:none;padding:0;margin:16px 0}.issue-timeline li{border-left:2px solid var(--border);padding:0 0 20px 16px;font-size:13px;line-height:1.8}.issue-timeline small{display:block}.issue-actions{display:flex;gap:10px;margin-top:24px;flex-wrap:wrap}.issue-actions .button{flex:1}
@media(max-width:767px){.page-heading{align-items:flex-start;flex-wrap:wrap;gap:12px}.page-heading h1{font-size:24px}.issue-toolbar label{flex:1;min-width:140px;display:block}.issue-toolbar select{display:block;width:100%;margin-top:6px}.issue-toolbar .issue-search{flex-basis:100%}.issue-toolbar input{width:100%}.count-label{margin:0}.issues-table,.issues-table tbody,.issues-table tr{display:block}.issues-table thead{display:none}.data-table-wrap{border:0;overflow:visible;border-radius:0}.issues-table tr{border:1px solid var(--border);border-radius:12px;margin-bottom:12px;padding:12px 16px}.issues-table td{display:block!important;width:auto!important;border:0;padding:5px 0}.issues-table td:not(:first-child)::before{content:attr(data-label)'：';color:var(--muted)}.issues-table td:last-child::before{display:none}.issue-detail-heading{padding:16px 18px}.issue-detail-body{padding:18px}}
</style>
