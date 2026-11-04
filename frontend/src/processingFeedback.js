// User-facing explanations for safe receipt codes; never infer a new permission.
const explanations = {
  entry_locator_stale_or_ambiguous: '当前门户入口或列表条目无法唯一定位，尚未读取正文。请先到连接设置检查连接和当前栏目。',
  entry_target_not_found: '当前列表没有定位到原条目。请核对栏目与原列表位置，系统不会猜测点击其他通知。',
  retry_entry_moved: '原列表页未找到唯一匹配的标题指纹，需要重新核对条目位置；不能据此认定通知已删除。',
  gap_identity_ambiguous: '发现多个可能匹配的条目，系统已停止，避免读取错误通知。',
  processing_source_identity_unconfirmed: '没有取得可核验的对应正文。此回执未能确定具体定位或读取原因，不能据此认定通知已删除或访问被拒。',
  processing_source_identity_missing: '历史记录缺少可靠定位信息，本次未开始读取，请先核对来源。',
  unverified_destination_blocked: '浏览器在打开详情时报告客户端拦截，正文未读到。具体拦截地址或规则尚未核实，未增加目的地许可。',
  external_destination_blocked: '这条通知跳转到外部原文，超出当前采集范围。已移到“需人工查看”，不用反复登录或重试；正文尚未入库。',
  destination_unverified: '目标地址尚未核验，读取已停止；请先在连接设置核对精确地址。',
  destination_scope_denied: '目标超出当前许可范围，本次读取已停止。',
  destination_dns_changed: '目标地址解析发生变化，当前许可不再匹配，需要重新核对。',
  browser_disconnected: '专用门户窗口未连接，请到连接设置打开窗口并检查连接。',
  browser_closed: '专用门户窗口已关闭，读取未完成，请重新打开并检查连接。',
  login_required: '门户要求重新登录，请在本机专用窗口本人登录后检查连接。',
  portal_access_not_confirmed: '当前门户访问身份尚未确认，请在专用窗口检查登录与栏目入口。',
  navigation_timeout: '详情加载超时，尚未取得可确认的正文。',
  notice_detail_unrecognized: '已尝试打开详情，但未识别到与原通知匹配的正文，未保存为成功结果。',
  notice_read_failed: '本次没有读到可确认的正文，请查看失败阶段与处理记录。',
  request_limit: '本次定向核验达到请求上限后停止，不能把尚未读取的内容算作成功。',
  cancelled: '本次任务已取消，已完成的步骤和原记录保留。',
  processing_source_changed: '资料版本已经变化，旧恢复操作已拒绝；请刷新后核对当前版本。',
  processing_notice_outside_requested_dates: '当前通知日期已超出本次授权范围，没有入库或扩大采集日期。',
  processing_issue_changed: '异常状态已经变化，请刷新后重新确认；旧操作没有覆盖新状态。',
  sync_already_running: '已有采集或恢复任务运行中，本次没有重复启动。',
  processing_verification_required: '此拦截尚未核实，需要在确认面板明确确认一次核验后才会发起读取。',
}
export function recoveryExplanation(code) { return explanations[code] || '本次处理未完成，原始记录已保留；当前证据不足以确定更具体原因。' }
export function latestRecovery(attempts=[]) {
  const items=attempts.filter(item=>item.action==='recover')
  return items.length?items[items.length-1]:null
}
export function recoveryFeedback(receipt) {
  if(!receipt)return null
  const data=receipt.result||{}
  const title=receipt.status==='complete'?'本次处理完成':receipt.status==='running'?'正在处理，请稍候':receipt.status==='uncertain'?'处理中断，结果需核对':'本次处理未完成'
  return {title,message:receipt.status==='complete'?'这一步已处理完成，原记录保留。':receipt.status==='running'?'任务在后台运行；刷新页面可继续查看，不需要重复点击。':data.restriction_confirmed?'已确认原文地址超出当前采集范围，已转入“需人工查看”。无需反复登录或重试，正文尚未入库。':recoveryExplanation(data.code),failed:['failed','uncertain'].includes(receipt.status)}
}

export function problemTitle(row) {
  return /^未读取条目\s*·/.test(row.title||'') ? '待核对的通知' : row.title
}
export function problemLabel(row) {
  if(row.manual_required)return row.reason==='external_destination_blocked'?'外部原文未采集':'原文超出采集范围'
  if(row.update_required)return '通知更新中断'
  return ({read:'通知未读到',store:'资料未保存',keyword:'暂时不能用于问答',vector:'问答匹配不完整',
    attachment:'附件或图片未读到',source:'来源需要核对',enumeration:'更新尚未完成'})[row.stage]||'需要核对'
}
export function problemImpact(row) {
  if(row.manual_required)return '原文尚未收录，不能用于问答。'
  return ({read:'这条通知尚不能用于问答。',store:'这条资料还未保存到资料库。',keyword:'资料已保存，暂时不能用于问答。',
    vector:'按关键词可查到，相近说法可能查不到。',attachment:'这部分内容尚未读到，请查看原文。',
    source:'已存资料保留，来源需要核对。',enumeration:'这次更新还没完成，已入库资料保留。'})[row.stage]||'需要核对后才能确定影响。'
}
export function problemStatus(row) {
  if(row.manual_required)return '需人工查看'
  if(row.state==='resolved')return '已处理'
  if(row.state==='running')return '处理中'
  if(row.update_required)return '待继续更新'
  if(row.type==='已确认受限')return '需核对访问权限'
  if(row.reason==='attachment_format_not_covered')return '需查看原文'
  return row.action?'待处理':'需核对'
}
export function problemExplanation(row) {
  if(row.manual_required)return `${row.destination_label?'这条通知链接到'+row.destination_label+'，':'这条通知的原文地址'}超出当前采集范围。请在你平时使用的浏览器中打开校园门户查看原文，无需在这里重复登录或重试。`
  if(row.update_required)return '上次更新因连接中断而停止。返回通知更新连接门户，再继续或重新更新。'
  if(row.verification_required)return '尚未读到这条通知，拦截原因还没有核实。可以在原许可内尝试读取一次，再次受阻就停止。'
  if(row.type==='已确认受限')return '当前访问范围不允许读取，不能直接重试。请先核对访问权限。'
  if(row.reason==='attachment_format_not_covered')return '当前不支持读取这类图片或附件，请查看原文。'
  if(['browser_disconnected','browser_closed','login_required'].includes(row.reason))return '请先连接校园门户并确认登录，再处理这条通知。'
  return ({read:'还没有取得可核对的正文，暂不能用于问答。',store:'内容已经读到，但没有保存成功，可以尝试重新保存。',
    keyword:'资料已经保存，需要恢复它在问答中的使用。',vector:'关键词查询仍可使用，可以尝试补全相近说法的匹配。',
    source:'尚未确认这条资料当前的来源，已保存内容保留，请核对原文。',attachment:'正文与附件分别保留，未读到的附件需要单独核对。'})[row.stage]||'尚不能确定具体原因，请核对原文和处理记录。'
}
export function problemAction(row) {
  if(!row.action)return ''
  if(row.verification_required)return '尝试读取这条通知'
  return ({read:'重新读取这条通知',store:'重新保存',keyword:'恢复问答使用',vector:'补全问答匹配',attachment:'重新读取附件'})[row.stage]||'尝试处理'
}
