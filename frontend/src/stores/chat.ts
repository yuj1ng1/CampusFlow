import { computed, reactive, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '../api/chat'
import type { ChatHistory, Citation, TraceResponse } from '../api/chat'
import { errorText } from '../api/http'
import { streamChat } from '../api/sse'
import type { PendingTicket, ProgressEvent, TurnStats } from '../api/sse'
import type { DecisionReceipt, Ticket } from '../api/tickets'
import { turnIdFromTicket } from '../utils/presentation'
import { useAuthStore } from './auth'

export interface ConversationTurn {
  id: string
  question: string
  answer: string
  citations: Citation[]
  events: ProgressEvent[]
  stats: TurnStats | null
  pending: PendingTicket | null
  notice: string
}

interface LiveTurn extends ConversationTurn {
  sessionId: string | null
}

function emptyTurn(id: string, question = ''): ConversationTurn {
  return {
    id,
    question,
    answer: '',
    citations: [],
    events: [],
    stats: null,
    pending: null,
    notice: '',
  }
}

/** 维护本标签页的事件流与会话回放，服务端记录是轮次及审批终态的依据。 */
export const useChatStore = defineStore('chat', () => {
  const auth = useAuthStore()
  const sessions = ref<ChatHistory[]>([])
  const selectedId = ref<string | null>(null)
  const historyError = ref('')
  const loadingHistory = ref(false)
  const traces = reactive<Record<string, TraceResponse>>({})
  const traceErrors = reactive<Record<string, string>>({})
  const loadingTrace = reactive(new Set<string>())
  const localTurns = ref<Record<string, LiveTurn>>({})
  const active = ref<LiveTurn | null>(null)
  let controller: AbortController | null = null
  let generation = 0
  let listVersion = 0
  const traceVersions = new Map<string, number>()

  const selectedSession = computed(() =>
    sessions.value.find((row) => row.session_id === selectedId.value),
  )
  const turns = computed<ConversationTurn[]>(() => {
    const result = new Map<string, ConversationTurn>()
    for (const message of selectedSession.value?.messages ?? []) {
      const turn = result.get(message.turn_id) ?? emptyTurn(message.turn_id)
      if (message.role === 'user') turn.question = message.content
      else turn.answer = message.content
      result.set(turn.id, turn)
    }
    for (const local of Object.values(localTurns.value)) {
      if (local.sessionId !== selectedId.value) continue
      const persisted = result.get(local.id)
      result.set(local.id, { ...local, answer: persisted?.answer || local.answer })
    }
    return Array.from(result.values())
  })
  const streaming = computed(() => active.value !== null)
  const streamingHere = computed(
    () => streaming.value && active.value?.sessionId === selectedId.value,
  )
  const activeTurnId = computed(() => active.value?.id ?? null)

  async function refreshSessions(): Promise<void> {
    const version = ++listVersion
    loadingHistory.value = true
    historyError.value = ''
    try {
      const history = await api.listSessions()
      if (listVersion === version) sessions.value = history
    } catch (error) {
      if (listVersion === version) historyError.value = errorText(error)
    } finally {
      if (listVersion === version) loadingHistory.value = false
    }
  }

  async function loadTrace(id: string): Promise<void> {
    const current = generation
    const version = (traceVersions.get(id) ?? 0) + 1
    traceVersions.set(id, version)
    loadingTrace.add(id)
    delete traceErrors[id]
    try {
      const trace = await api.readTrace(id)
      if (generation === current && traceVersions.get(id) === version) traces[id] = trace
    } catch (error) {
      if (generation === current && traceVersions.get(id) === version)
        traceErrors[id] = errorText(error)
    } finally {
      if (generation === current && traceVersions.get(id) === version) loadingTrace.delete(id)
    }
  }

  function selectSession(id: string | null): void {
    if (active.value?.sessionId === null) return
    if (id === null) delete localTurns.value.draft
    selectedId.value = id
    if (id) void loadTrace(id)
  }

  async function ask(rawQuery: string): Promise<void> {
    const query = rawQuery.trim()
    const status = selectedSession.value?.status
    if (
      !query ||
      query.length > 4000 ||
      streaming.value ||
      status === 'running' ||
      status === 'waiting_hitl'
    ) {
      return
    }

    const origin = selectedId.value
    const current = generation
    const request = new AbortController()
    const live = reactive<LiveTurn>({ ...emptyTurn('draft', query), sessionId: origin })
    controller = request
    active.value = live
    localTurns.value.draft = live

    try {
      await streamChat({ query, session_id: origin ?? undefined }, request.signal, (event) => {
        if (generation !== current) return
        switch (event.type) {
          case 'session_init': {
            const { session_id, turn_id } = event.data
            live.id = turn_id
            live.sessionId = session_id
            localTurns.value[turn_id] = live
            delete localTurns.value.draft

            if (origin === null || !sessions.value.some((row) => row.session_id === session_id)) {
              sessions.value.unshift({
                session_id,
                title: query.slice(0, 255),
                status: 'running',
                messages: [],
                updated_at: new Date().toISOString(),
              })
            } else {
              const session = sessions.value.find((row) => row.session_id === session_id)
              if (session) session.status = 'running'
            }
            if (selectedId.value === origin) selectedId.value = session_id
            break
          }
          case 'token':
            live.answer += event.data.delta
            break
          case 'citations':
            live.citations = event.data.items
            break
          case 'hitl_required': {
            // 普通学生的回放只使用工单进度与可见引用，和列表接口的字段权限一致。
            const payload = auth.isAdmin ? event.data : { ...event.data, evidence: {} }
            live.pending = payload
            live.events.push({ type: event.type, data: payload })
            break
          }
          case 'done':
            live.stats = event.data
            live.events.push(event)
            break
          default:
            live.events.push(event)
        }
      })
      if (request.signal.aborted && generation === current) {
        live.notice = '已停止接收。可刷新会话查看服务端处理结果。'
      }
    } catch (error) {
      if (generation === current) live.notice = errorText(error)
    } finally {
      if (generation === current) {
        active.value = null
        controller = null
        await Promise.all([
          refreshSessions(),
          live.sessionId ? loadTrace(live.sessionId) : Promise.resolve(),
        ])
      }
    }
  }

  function stop(): void {
    controller?.abort()
  }

  function applyReceipt(ticket: Ticket, receipt: DecisionReceipt): void {
    const owned = sessions.value.find((row) => row.session_id === ticket.session_id)
    const turnId = turnIdFromTicket(ticket.ticket_no)
    if (owned && turnId) {
      const local = localTurns.value[turnId]
      const question = owned.messages.find(
        (row) => row.turn_id === turnId && row.role === 'user',
      )?.content
      localTurns.value[turnId] = {
        ...(local ?? emptyTurn(turnId, question)),
        sessionId: owned.session_id,
        pending: null,
        answer: receipt.answer,
        citations: receipt.citations,
        notice: '',
      }
      void loadTrace(owned.session_id)
    }
    void refreshSessions()
  }

  function reset(): void {
    generation++
    listVersion++
    stop()
    controller = null
    active.value = null
    selectedId.value = null
    localTurns.value = {}
    sessions.value = []
    historyError.value = ''
    loadingHistory.value = false
    loadingTrace.clear()
    traceVersions.clear()
    for (const id of Object.keys(traces)) delete traces[id]
    for (const id of Object.keys(traceErrors)) delete traceErrors[id]
  }

  return {
    sessions,
    selectedId,
    selectedSession,
    turns,
    traces,
    traceErrors,
    loadingTrace,
    loadingHistory,
    historyError,
    streaming,
    streamingHere,
    activeTurnId,
    ask,
    stop,
    reset,
    refreshSessions,
    loadTrace,
    selectSession,
    applyReceipt,
  }
})
