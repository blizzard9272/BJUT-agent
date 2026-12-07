// Same-origin only. Errors never fall back to local fixture answers.
let agentRequestVersion = 0, latestAgentRequest = null
export function resetAgentThread() {
  agentRequestVersion++
  latestAgentRequest = null
  try { sessionStorage.removeItem('bjut-agent-thread'); sessionStorage.removeItem('bjut-agent-request') } catch { /* no storage */ }
}
export function documentUrl(value) {
  try {
    const url = new URL(value)
    return ['https:', 'http:'].includes(url.protocol) ? url.href : null
  } catch { return null }
}

export function fileUrl(source) {
  const id = source?.document_id ?? source?.id
  const expected = `/api/documents/${id}/original`
  return source?.source_kind === 'file' && Number.isInteger(id) && id > 0
    && source.url === null && source.file_name && source.download_url === expected ? expected : null
}
export function validSource(source) {
  if (source?.origin === 'portal') {
    let url
    try { url = new URL(source.url) } catch { return false }
    const host = url.hostname.toLowerCase()
    return source.source_kind === 'web' && Number.isInteger(source.document_id) && source.document_id > 0
      && Number.isInteger(source.portal_revision) && source.portal_revision > 0
      && /^[a-f0-9]{64}$/.test(source.portal_fingerprint || '')
      && /^[a-f0-9]{64}$/.test(source.content_fingerprint || '')
      && typeof source.excerpt === 'string' && Boolean(source.excerpt.trim())
      && typeof source.locator === 'string' && Boolean(source.locator.trim())
      && url.protocol === 'https:' && !url.username && !url.password && ['', '443'].includes(url.port)
      && (host === 'bjut.edu.cn' || host.endsWith('.bjut.edu.cn')) && !source.download_url
  }
  const pdf = /\.pdf$/i.test(source?.file_name || '')
  const hit = source?.chunk_id !== undefined || source?.reviewed_fingerprint !== undefined
  if (pdf && hit) {
    if (!pdfPageUrl(source) || !source.locator?.startsWith(`第${source.page_number}页；`)) return false
  } else if (source?.page_number != null || source?.view_url != null) return false
  return source?.source_kind === 'file' ? Boolean(fileUrl(source))
    : !pdf && [undefined, 'web'].includes(source?.source_kind) && Boolean(documentUrl(source?.url)) && !source?.download_url
}

const portalCategoryValues = ['校发通知', '会议通知', '院部处通知', '教学通告', '公示公告', '学术海报', '学校工作信息', '院部处工作信息']
function validDocumentSummary(row) {
  return Boolean(row && Number.isInteger(row.id) && row.id > 0
    && typeof row.title === 'string' && row.title.trim() && ['web', 'file'].includes(row.source_kind)
    && typeof row.enabled === 'boolean' && (row.published_at === null || /^\d{4}-\d{2}-\d{2}$/.test(row.published_at))
    && row.collected_at && Number.isFinite(Date.parse(row.collected_at)) && validSource(row))
}
export function pdfPageUrl(source) {
  const page = source?.page_number, expected = `/api/documents/${source?.document_id}/pages/${page}`
  return fileUrl(source) && /\.pdf$/i.test(source.file_name) && Number.isInteger(page) && page >= 1 && page <= 50
    && source.view_url === expected ? expected : null
}
export function validPages(pages, body) {
  return Array.isArray(pages) && pages.length > 0 && pages.length <= 50
    && pages.every((p, i) => p && p.page_number === i + 1 && typeof p.body === 'string')
    && pages.filter(p => p.body).map(p => p.body).join('\n\n') === body
}
export function sameSource(left, right) {
  return ['origin','space_id','chunk_id','document_id','content_fingerprint','portal_fingerprint','portal_revision','status_revision','excerpt','context','locator','title','url','published_at','first_published_at','latest_published_at','list_published_at','first_published_at_raw','latest_published_at_raw','collected_at','source_kind','file_name','download_url','page_number','view_url']
    .every(key => (left?.[key] ?? (key === 'source_kind' ? 'web' : key === 'status_revision' ? 0 : null)) === (right?.[key] ?? (key === 'source_kind' ? 'web' : key === 'status_revision' ? 0 : null)))
}

export async function importRequest(path, { method = 'POST', body, signal, namespace = 'document-imports', file } = {}) {
  const response = await fetch('/api/' + namespace + (path ? '/' + path : ''), {
    method, signal, cache: 'no-store',
    ...(file ? { headers: { 'Content-Type': 'application/octet-stream' }, body: file }
      : body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  })
  let data
  try { data = await response.json() } catch { throw new Error('导入服务返回异常，请稍后重试。') }
  if (!response.ok) {
    const error = new Error(data.detail?.message || '暂时无法处理导入，请稍后重试。')
    error.code = data.detail?.code
    error.httpStatus = response.status
    error.documentId = data.detail?.document_id
    throw error
  }
  return data
}

export async function readDocuments(id, signal) {
  const response = await fetch(id === null ? '/api/documents' : `/api/documents/${id}`, { signal, cache: 'no-store' })
  if (!response.ok) throw new Error(response.status === 404 ? '这条资料不存在或已移除，请返回资料库。' : '暂时无法读取资料，请检查服务后重试。')
  const data = await response.json()
  const rows = id === null ? data : [data]
  if (!Array.isArray(rows) || rows.some(row => !validDocumentSummary(row))
    || (id !== null && (data.id !== id || typeof data.body !== 'string'
      || (/\.pdf$/i.test(data.file_name || '') ? !validPages(data.pages, data.body) : data.pages != null)))) {
    throw new Error('资料数据格式异常，请重试。')
  }
  return data
}

export async function readPersonalMaterials({ query = '', sourceKind = 'all', enabled = 'all', portalCategory = 'all',
  mediaReview = 'all', publishedFrom = '', publishedTo = '', signal } = {}) {
  const params = new URLSearchParams()
  if (query.trim()) params.set('q', query.trim())
  if (sourceKind !== 'all') params.set('source_kind', sourceKind)
  if (enabled !== 'all') params.set('enabled', enabled)
  if (portalCategory !== 'all') params.set('portal_category', portalCategory)
  if (['pending', 'suspected_text', 'has_media'].includes(mediaReview)) params.set('media_review', mediaReview)
  if (publishedFrom) params.set('published_from', publishedFrom)
  if (publishedTo) params.set('published_to', publishedTo)
  const response = await fetch('/api/p33/materials?' + params.toString(), { signal, cache: 'no-store' })
  if (!response.ok) throw new Error('暂时无法读取资料列表，请检查服务后重试。')
  const data = await response.json()
  const expectedValues = ['all', 'non_portal', ...portalCategoryValues]
  if (!data || !Array.isArray(data.items) || !Number.isInteger(data.total) || data.total < 0
    || data.total !== data.items.length || !Number.isInteger(data.total_documents) || data.total_documents < data.total
    || !Array.isArray(data.portal_categories) || data.portal_categories.length !== expectedValues.length
    || data.portal_categories.some((option, index) => !option || option.value !== expectedValues[index]
      || typeof option.label !== 'string' || !Number.isInteger(option.count) || option.count < 0)
    || data.items.some(row => !validDocumentSummary(row)
      || typeof row.is_portal_document !== 'boolean'
      || !(row.portal_category_raw === null || typeof row.portal_category_raw === 'string')
      || !(row.portal_category === null || portalCategoryValues.includes(row.portal_category))
      || (!row.is_portal_document && (row.portal_category !== null || row.portal_category_raw !== null))
      || (row.source_kind === 'file' && row.is_portal_document))) {
    throw new Error('资料栏目数据格式异常，请重试。')
  }
  return data
}

export async function readSearch(query, signal) {
  const response = await fetch('/api/search', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, limit: 5 }), signal, cache: 'no-store',
  })
  if (!response.ok) {
    if (response.status === 503) throw new Error('本地检索索引暂不可用，请准备或重建索引后重试。')
    throw new Error('暂时无法检索本地资料，请稍后重试。')
  }
  const data = await response.json()
  if (data.kind !== 'retrieval' || data.query !== query || !['ok', 'no_results'].includes(data.status)
    || !Array.isArray(data.hits) || data.hits.length > 5 || !data.indexed_at
    || (data.status === 'no_results' && data.hits.length)
    || data.hits.some(hit => !Number.isInteger(hit.chunk_id) || !hit.excerpt || !hit.locator || !hit.content_fingerprint || !validSource(hit))) {
    throw new Error('检索数据暂不可用，请重试。')
  }
  return data
}

export async function readAnswer(query, signal) {
  const response = await fetch('/api/ask', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query }), signal, cache: 'no-store',
  })
  if (!response.ok) {
    if (response.status === 503) throw new Error('本地检索索引暂不可用，请准备或重建索引后重试。')
    throw new Error('暂时无法完成问答，请检查服务后重试。')
  }
  const data = await response.json()
  if (data.kind !== 'qa' || data.query !== query || !['ok','no_results','insufficient','error'].includes(data.status)
    || !Array.isArray(data.paragraphs) || !Array.isArray(data.sources) || !Array.isArray(data.unknowns)
    || !Array.isArray(data.retrieval?.hits) || data.retrieval.query !== query || !data.retrieval.indexed_at
    || (data.status !== 'ok' && (data.paragraphs.length || data.sources.length))
    || (data.status === 'ok' && (!data.paragraphs.length || !data.sources.length))
    || data.retrieval.hits.some(hit => !validSource(hit))
    || data.sources.some(source => !Number.isInteger(source.citation_id) || !source.excerpt || !source.locator || !validSource(source)
      || !data.retrieval.hits.some(hit => sameSource(hit, source)))
    || data.paragraphs.some(p => !p.text || !Array.isArray(p.scope_contexts) || !Array.isArray(p.source_ids) || !p.source_ids.length
      || p.source_ids.some(id => !data.sources.some(source => source.citation_id === id)))) {
    throw new Error('回答数据或引用暂不可用，请重试。')
  }
  return data
}

export async function readAgentAnswer(query, signal, history = [], retry = false) {
  const version = ++agentRequestVersion
  let saved
  try { saved = JSON.parse(sessionStorage.getItem('bjut-agent-request') || 'null') || latestAgentRequest } catch { saved = latestAgentRequest }
  let ids = retry && saved?.query === query ? saved : null
  if (!ids) {
    latestAgentRequest = null
    try { sessionStorage.removeItem('bjut-agent-request') } catch { /* no storage */ }
    let threadId
    try { threadId = sessionStorage.getItem('bjut-agent-thread') } catch { /* session storage can be unavailable */ }
    const prepared = await fetch('/api/agent/requests', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, cache: 'no-store',
      body: JSON.stringify({ query, thread_id: threadId || null }),
    })
    if (!prepared.ok) throw new Error('无法创建本次问答请求，请检查服务或重新打开会话。')
    ids = { ...await prepared.json(), query }
    if (!/^[a-f0-9]{32}$/.test(ids.thread_id) || !/^[a-f0-9]{32}$/.test(ids.request_id)) throw new Error('问答请求标识无效。')
    if (version === agentRequestVersion) try {
      latestAgentRequest = ids
      sessionStorage.setItem('bjut-agent-thread', ids.thread_id)
      sessionStorage.setItem('bjut-agent-request', JSON.stringify(ids))
    } catch { /* identifiers remain available for this invocation */ }
  }
  const response = await fetch('/api/agent/ask', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, thread_id: ids.thread_id, request_id: ids.request_id,
      explicit_retry: retry && saved?.requires_explicit_retry === true }), signal, cache: 'no-store',
  })
  if (!response.ok) throw new Error(response.status === 503 ? '本地资料索引暂不可用，请重启服务后重试。' : '暂时无法完成问答，请检查服务连接后重试。')
  const data = await response.json()
  if (version === agentRequestVersion) {
    latestAgentRequest = { ...ids, requires_explicit_retry: data.agent?.requires_explicit_retry === true }
    try { sessionStorage.setItem('bjut-agent-request', JSON.stringify(latestAgentRequest)) } catch { /* no persistent browser storage */ }
  }
  return validateAgentAnswer(data, query)
}

export function validateAgentAnswer(data, query) {
  const external = source => source?.origin === 'external' && ['web', 'public_web'].includes(source.source_kind)
    && Number.isInteger(source.citation_id) && source.citation_id > 0 && Boolean(source.title && source.excerpt && source.locator)
    && documentUrl(source.url) && /^https:\/\/(?:[a-z0-9-]+\.)*bjut\.edu\.cn(?::443)?(?:[/?#]|$)/i.test(source.url)
    && source.document_id == null && source.chunk_id == null && source.page_number == null && source.view_url == null
  const local = source => source?.origin === 'local' && Number.isInteger(source.citation_id) && source.citation_id > 0
    && Number.isInteger(source.chunk_id) && Boolean(source.excerpt && source.locator) && validSource(source)
  // Candidate evidence carries document versions instead of index chunks; it has
  // no chunk_id and must not be forced through the legacy index-hit shape.
  const candidateLocal = source => source?.origin === 'local'
    && ['local_document', 'attachment'].includes(source.source_kind)
    && Number.isInteger(source.citation_id) && source.citation_id > 0
    && Number.isInteger(source.document_id) && source.document_id > 0
    && source.chunk_id == null && source.view_url == null
    && Boolean(source.title && source.excerpt && source.locator)
  const portal = source => source?.origin === 'portal' && Number.isInteger(source.citation_id) && source.citation_id > 0
    && Boolean(source.excerpt && source.locator) && validSource(source)
  const knowledge = data?.agent?.candidate?.routing?.mode === 'knowledge'
  if (data.kind !== 'qa' || data.query !== query || !['ok', 'insufficient', 'error'].includes(data.status)
    || !Array.isArray(data.paragraphs) || !Array.isArray(data.sources) || !Array.isArray(data.unknowns)
    || !Array.isArray(data.retrieval?.hits) || data.retrieval.query !== query
    || data.sources.some(source => !(local(source) || candidateLocal(source) || external(source) || portal(source)))
    || data.retrieval.hits.some(hit => !(local(hit) || candidateLocal(hit) || portal(hit)))
    || data.paragraphs.some(p => !p.text || !Array.isArray(p.scope_contexts) || !Array.isArray(p.source_ids)
      || (p.source_ids.length ? p.source_ids.some(id => !data.sources.some(source => source.citation_id === id))
        : !(knowledge && !data.sources.length)))
    || (data.status !== 'ok' && data.paragraphs.length)) {
    throw new Error('回答数据或来源校验未通过，未显示生成内容。')
  }
  return data
}

async function portalRequest(path, { method = 'GET', body, signal } = {}) {
  const response = await fetch('/api/p33' + path, {
    method, signal, cache: 'no-store',
    ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(data.detail?.message || '门户服务暂不可用，请检查本机状态。')
    error.code = data.detail?.code
    error.httpStatus = response.status
    throw error
  }
  return data
}

export function readPortalStatus(signal) { return portalRequest('/status', { signal }) }
export function connectPortal(signal) { return portalRequest('/portal/connect', { method: 'POST', signal, body: {} }) }
export function verifyPortal(signal) { return portalRequest('/portal/verify', { method: 'POST', signal, body: {} }) }
export function approvePortalDestination(destinationId, signal) {
  if (typeof destinationId !== 'string' || !/^[a-f0-9]{64}$/.test(destinationId)) throw new Error('校园目的地址核验值无效。')
  return portalRequest('/portal/approve-destination', { method: 'POST', body: { destination_id: destinationId }, signal })
}
export function savePortalSettings(settings, signal) { return portalRequest('/sync-settings', { method: 'PUT', body: settings, signal }) }
export function startIncrementalPortalSync(signal) { return portalRequest('/sync/incremental', { method: 'POST', body: {}, signal }) }
export function resumePortalSync(runId, signal) {
  if (typeof runId !== 'string' || !/^[a-f0-9]{32}$/.test(runId)) throw new Error('同步任务标识无效。')
  return portalRequest('/runs/' + runId + '/resume', { method: 'POST', body: {}, signal })
}
export function readPortalSyncState(signal) { return portalRequest('/sync-state', { signal }) }
export function startHistoricalSync(dateFrom,dateTo,signal) {
  return portalRequest('/sync/backfill',{method:'POST',body:{date_from:dateFrom,date_to:dateTo},signal})
}
export function readProcessingIssues(options={},signal) {
  const query=new URLSearchParams()
  for(const [key,value] of Object.entries(options)) if(value)query.set(key==='scope'?'batch':key,value)
  return portalRequest('/processing-issues?'+query.toString(),{signal})
}
export function readProcessingIssue(id,signal) { return portalRequest('/processing-issues/'+id,{signal}) }
export function recoverProcessingIssue(id,revision,requestId,signal,verifyUnconfirmed=false) {
  return portalRequest('/processing-issues/'+id+'/recover',{method:'POST',body:{expected_revision:revision,request_id:requestId,verify_unconfirmed:verifyUnconfirmed},signal})
}
export function readProcessingRecovery(id,signal) { return portalRequest('/processing-recoveries/'+id,{signal}) }
export function cancelPortalSync(signal) { return portalRequest('/sync/cancel', { method: 'POST', body: {}, signal }) }
export function readPortalNotices({ dateFrom, dateTo, category, signal } = {}) {
  const params = new URLSearchParams()
  if (dateFrom) params.set('date_from', dateFrom)
  if (dateTo) params.set('date_to', dateTo)
  if (category) params.set('category', category)
  params.set('limit', '200')
  return portalRequest('/notices?' + params.toString(), { signal })
}
export function openPortalSource(documentId, signal) {
  if (!Number.isInteger(documentId) || documentId < 1) throw new Error('门户来源标识无效。')
  return portalRequest(`/portal/open/${documentId}`, { method: 'POST', body: {}, signal })
}

export async function setAgentDocumentConsent(documentId, fingerprint, allowed, signal) {
  const response = await fetch(`/api/agent/documents/${documentId}/consent`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, signal, cache: 'no-store',
    body: JSON.stringify({ allow_external_ai: allowed, expected_fingerprint: fingerprint }),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || data.document_id !== documentId || data.allowed !== allowed) {
    throw new Error(data.detail?.message || '资料已收录，但外部AI使用授权没有变更。')
  }
  return data
}

export function isSafeArticleMediaUrl(url) {
  return typeof url === 'string' && /^\/api\/p33\/assets\/[a-f0-9]{32}\/media\?version_id=[a-f0-9]{32}$/.test(url)
}

async function mediaRequest(path, { method = 'GET', body, fingerprint, signal } = {}) {
  const headers = {}
  if (fingerprint) headers['X-Parent-Fingerprint'] = fingerprint
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api/p33' + path, {
    method,
    signal,
    cache: 'no-store',
    headers,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(data.detail?.message || data.detail || '配图操作未完成，请稍后重试。')
    error.code = data.detail?.code
    error.httpStatus = response.status
    throw error
  }
  return data
}

export function readDocumentMedia(documentId, signal) {
  return mediaRequest(`/documents/${documentId}/media`, { signal })
}

export function updateArticleMedia(assetId, payload, fingerprint, signal) {
  return mediaRequest(`/assets/${assetId}/media`, { method: 'PATCH', body: payload, fingerprint, signal })
}

export function markDocumentMediaReviewed(documentId, fingerprint, signal) {
  return mediaRequest(`/documents/${documentId}/media/mark-reviewed`, { method: 'POST', fingerprint, signal })
}

export function deleteArticleMedia(assetId, { blacklistDuplicate = false, reason = 'duplicate_junk' } = {}, fingerprint, signal) {
  const params = new URLSearchParams({
    blacklist_duplicate: blacklistDuplicate ? 'true' : 'false',
    reason,
  })
  return mediaRequest(`/assets/${assetId}/media?${params.toString()}`, { method: 'DELETE', fingerprint, signal })
}

export function fetchArticleMedia(assetId, fingerprint, signal) {
  return mediaRequest(`/assets/${assetId}/media/fetch`, { method: 'POST', fingerprint, signal })
}

export function verifyArticleMedia(assetId, fingerprint, signal) {
  return mediaRequest(`/assets/${assetId}/verify`, { method: 'POST', fingerprint, signal })
}

export function approveArticleMedia(assetId, destinationId, fingerprint, signal) {
  return mediaRequest(`/assets/${assetId}/approve`, {
    method: 'POST',
    body: { destination_id: destinationId },
    fingerprint,
    signal,
  })
}

export function triggerArticleMediaOcr(assetId, fingerprint, signal) {
  return mediaRequest(`/assets/${assetId}/ocr`, { method: 'POST', fingerprint, signal })
}

export function readAssetJob(jobId, signal) {
  return mediaRequest(`/asset-jobs/${jobId}`, { signal })
}

export function readMediaBlacklist(signal) {
  return mediaRequest('/media-blacklist', { signal })
}

export function removeMediaBlacklist(sha256, signal) {
  return mediaRequest(`/media-blacklist/${sha256}`, { method: 'DELETE', signal })
}
