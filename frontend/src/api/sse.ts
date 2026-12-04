import { fetchEventSource } from '@microsoft/fetch-event-source'
import type { EventSourceMessage } from '@microsoft/fetch-event-source'
import type { Citation, ToolName, TraceStatus } from './chat'
import { accessToken, ApiError, isRecord, responseError } from './http'

export interface ChatRequest {
  query: string
  session_id?: string
}

export interface PendingTicket {
  ticket_id: number
  ticket_no: string
  student_no: string
  conclusion: string
  evidence: Record<string, unknown>
  status: 'pending_hitl'
}

export interface TurnStats {
  total_latency_ms: number
  prompt_tokens: number
  completion_tokens: number
}

interface ChatEventData {
  session_init: { session_id: string; turn_id: string }
  plan: { steps: string[] }
  tool_start: { step: number; tool: ToolName; args: Record<string, unknown> }
  tool_end: {
    step: number
    tool: ToolName
    latency_ms: number
    status: TraceStatus
    summary: string
  }
  reflect: { step: number; reason: string }
  hitl_required: PendingTicket
  token: { delta: string }
  citations: { items: Citation[] }
  done: TurnStats
}

export type ChatEvent = {
  [Name in keyof ChatEventData]: { type: Name; data: ChatEventData[Name] }
}[keyof ChatEventData]

export type ProgressEvent = Exclude<ChatEvent, { type: 'session_init' | 'token' | 'citations' }>

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

const tools = new Set<unknown>([
  'search_policy_kb',
  'query_student_academic_sql',
  'fetch_university_notice',
  'submit_approval_ticket',
])

export function isCitation(value: unknown): value is Citation {
  return (
    isRecord(value) &&
    count(value.chunk_id) &&
    value.chunk_id > 0 &&
    count(value.doc_id) &&
    value.doc_id > 0 &&
    typeof value.doc_title === 'string' &&
    (value.section_title === null || typeof value.section_title === 'string') &&
    (value.page_no === null || count(value.page_no)) &&
    typeof value.snippet === 'string'
  )
}

const validators: Record<keyof ChatEventData, (value: Record<string, unknown>) => boolean> = {
  session_init: (v) => typeof v.session_id === 'string' && typeof v.turn_id === 'string',
  plan: (v) => Array.isArray(v.steps) && v.steps.every((step) => typeof step === 'string'),
  tool_start: (v) => count(v.step) && tools.has(v.tool) && isRecord(v.args),
  tool_end: (v) =>
    count(v.step) &&
    tools.has(v.tool) &&
    count(v.latency_ms) &&
    (v.status === 'success' || v.status === 'error' || v.status === 'interrupted') &&
    typeof v.summary === 'string',
  reflect: (v) => count(v.step) && typeof v.reason === 'string',
  hitl_required: (v) =>
    count(v.ticket_id) &&
    v.ticket_id > 0 &&
    typeof v.ticket_no === 'string' &&
    typeof v.student_no === 'string' &&
    typeof v.conclusion === 'string' &&
    isRecord(v.evidence) &&
    v.status === 'pending_hitl',
  token: (v) => typeof v.delta === 'string',
  citations: (v) => Array.isArray(v.items) && v.items.every(isCitation),
  done: (v) => count(v.total_latency_ms) && count(v.prompt_tokens) && count(v.completion_tokens),
}

function protocolError(): ApiError {
  return new ApiError(0, 'SSE_PROTOCOL', '对话服务返回了无法识别的事件')
}

/** 校验九类事件及其公开字段。 */
export function decodeEvent(message: EventSourceMessage): ChatEvent {
  let data: unknown
  try {
    data = JSON.parse(message.data)
  } catch {
    throw protocolError()
  }
  const type = message.event as keyof ChatEventData
  if (!Object.hasOwn(validators, type) || !isRecord(data) || !validators[type](data)) {
    throw protocolError()
  }
  return { type, data } as ChatEvent
}

/** 建立一次带鉴权的流式 POST，由 done、用户取消或连接异常收口。 */
export async function streamChat(
  request: ChatRequest,
  signal: AbortSignal,
  receive: (event: ChatEvent) => void,
): Promise<void> {
  if (signal.aborted) return

  const token = accessToken()
  if (token === null) {
    throw new ApiError(401, 'UNAUTHORIZED', '请登录后发起对话')
  }

  const connection = new AbortController()
  const stopConnection = () => connection.abort()
  signal.addEventListener('abort', stopConnection, { once: true })
  let started = false

  try {
    await fetchEventSource('/api/v1/chat/stream', {
      method: 'POST',
      headers: {
        accept: 'text/event-stream',
        'content-type': 'application/json',
        Authorization: 'Bearer ' + token,
      },
      body: JSON.stringify(request),
      signal: connection.signal,
      // 切换标签页及连接中断均不能重放会创建会话或工单的 POST。
      openWhenHidden: true,
      async onopen(response) {
        if (response.status !== 200) {
          const body: unknown = await response.json().catch(() => null)
          throw responseError(response.status, body, token)
        }
        const mediaType = response.headers.get('content-type')?.split(';')[0]?.trim().toLowerCase()
        if (mediaType !== 'text/event-stream' || !response.body) throw protocolError()
      },
      onmessage(message) {
        if ((!message.event && !message.data) || connection.signal.aborted) return
        const event = decodeEvent(message)
        if ((event.type === 'session_init') === started) throw protocolError()
        started = true
        receive(event)
        if (event.type === 'done') stopConnection()
      },
      onclose() {
        if (connection.signal.aborted) return
        throw new ApiError(0, 'SSE_INCOMPLETE', '连接已中断，请刷新会话查看本轮状态')
      },
      onerror(error: unknown) {
        if (error instanceof ApiError) throw error
        throw new ApiError(0, 'SSE_NETWORK', '对话连接暂不可用，请刷新会话查看状态')
      },
    })
  } finally {
    signal.removeEventListener('abort', stopConnection)
  }
}
