import { validateAgentAnswer } from './api'

export async function conversationRequest(path = '', { method = 'GET', body, signal, timeout = 60000 } = {}) {
  const controller = new AbortController()
  let timedOut = false
  const abort = () => controller.abort(signal?.reason)
  signal?.addEventListener('abort', abort, { once: true })
  if (signal?.aborted) controller.abort()
  const timer = setTimeout(() => { timedOut = true; controller.abort() }, timeout)
  try {
    const response = await fetch('/api/p33/conversations' + path, {
      method, signal: controller.signal, cache: 'no-store',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      ...(body ? { body: JSON.stringify(body) } : {}),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail?.message || '会话操作失败，请稍后重试。')
    return data
  } catch (error) {
    if (timedOut) throw new Error(method === 'GET'
      ? '读取会话超时，请点击“重新读取”重试。'
      : '等待会话服务超时，操作可能已保存，请重新读取核对后重试。')
    if (controller.signal.aborted) throw new DOMException('会话读取已取消。', 'AbortError')
    if (error instanceof TypeError) throw new Error('暂时无法连接会话服务，请稍后重新读取。')
    throw error
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

export async function runConversationTurn(query, ids, explicitRetry, signal, web = false) {
  const response = await fetch('/api/agent/ask', {
    method: 'POST', signal, cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, thread_id: ids.thread_id, request_id: ids.request_id, explicit_retry: explicitRetry, web: Boolean(web) }),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail?.message || '问答服务暂不可用，请稍后重试。')
  return validateAgentAnswer(data, query)
}

export function validateTurns(data) {
  if (!data.conversation?.thread_id || !Array.isArray(data.items)) throw new Error('会话记录格式无效。')
  for (const row of data.items) {
    if (row.thread_id !== data.conversation.thread_id || !row.request_id || !Number.isInteger(row.turn_no)) {
      throw new Error('会话记录归属不一致。')
    }
    if (row.result) validateAgentAnswer(row.result, row.query)
  }
  return data
}
