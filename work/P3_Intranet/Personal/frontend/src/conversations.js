import { validateAgentAnswer } from './api'

export async function conversationRequest(path = '', { method = 'GET', body, signal, timeout = 10000 } = {}) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal?.addEventListener('abort', abort, { once: true })
  if (signal?.aborted) controller.abort()
  const timer = setTimeout(abort, timeout)
  try {
    const response = await fetch('/api/p33/conversations' + path, {
      method, signal: controller.signal, cache: 'no-store',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      ...(body ? { body: JSON.stringify(body) } : {}),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(data.detail?.message || '会话操作失败，请稍后重试。')
    return data
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

export async function runConversationTurn(query, ids, explicitRetry, signal) {
  const response = await fetch('/api/agent/ask', {
    method: 'POST', signal, cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, thread_id: ids.thread_id, request_id: ids.request_id, explicit_retry: explicitRetry }),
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
