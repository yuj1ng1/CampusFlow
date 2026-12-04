import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { listSessions, readTrace } from '../src/api/chat'
import { streamChat } from '../src/api/sse'
import { decideTicket, listTickets } from '../src/api/tickets'
import type { DecisionReceipt, Ticket } from '../src/api/tickets'
import { useAuthStore } from '../src/stores/auth'
import { useChatStore } from '../src/stores/chat'
import { useTicketStore } from '../src/stores/ticket'

vi.mock('../src/api/chat', () => ({ listSessions: vi.fn(), readTrace: vi.fn() }))
vi.mock('../src/api/sse', () => ({ streamChat: vi.fn() }))
vi.mock('../src/api/tickets', () => ({ decideTicket: vi.fn(), listTickets: vi.fn() }))

const turnId = '1'.repeat(32)
const ticket: Ticket = {
  id: 8,
  ticket_no: 'TK' + turnId,
  session_id: 'session',
  student_no: 'demo',
  ticket_type: 'scholarship',
  status: 'pending_hitl',
  agent_conclusion: '建议进入预审',
  review_comment: null,
  created_at: '2026-01-01T01:00:00',
}
const receipt: DecisionReceipt = {
  id: ticket.id,
  ticket_no: ticket.ticket_no,
  status: 'rejected',
  answer: '请补充依据',
  citations: [],
}

beforeEach(() => {
  vi.resetAllMocks()
  sessionStorage.clear()
  setActivePinia(createPinia())
  vi.mocked(listSessions).mockResolvedValue([])
  vi.mocked(listTickets).mockResolvedValue([])
  vi.mocked(readTrace).mockResolvedValue({
    session_id: 'session',
    status: 'completed',
    steps: [],
    total_prompt_tokens: 2,
    total_completion_tokens: 1,
  })
  useAuthStore().user = {
    id: 1,
    username: 'fixture',
    display_name: '测试账号',
    role: 'student',
    student_no: 'demo',
  }
})

describe('会话状态', () => {
  it('将流式分片与来源绑定到本轮，并加载真实会话和 Trace', async () => {
    const chat = useChatStore()
    const citation = {
      chunk_id: 14,
      doc_id: 3,
      doc_title: '制度',
      page_no: 2,
      section_title: '适用范围',
      snippet: '规定',
    }
    vi.mocked(listSessions).mockResolvedValue([
      {
        session_id: 'session',
        title: '问题',
        status: 'completed',
        updated_at: ticket.created_at,
        messages: [{ turn_id: turnId, role: 'user', content: '问题' }],
      },
    ])
    vi.mocked(streamChat).mockImplementation(async (_input, _signal, receive) => {
      receive({ type: 'session_init', data: { session_id: 'session', turn_id: turnId } })
      receive({ type: 'token', data: { delta: '查阅' } })
      receive({ type: 'token', data: { delta: '[chunk_14]' } })
      receive({ type: 'citations', data: { items: [citation] } })
      receive({
        type: 'done',
        data: { total_latency_ms: 11, prompt_tokens: 2, completion_tokens: 1 },
      })
    })
    await chat.ask('问题')
    expect(chat.selectedId).toBe('session')
    expect(chat.streaming).toBe(false)
    expect(chat.turns[0]).toMatchObject({
      id: turnId,
      answer: '查阅[chunk_14]',
      citations: [citation],
      stats: { total_latency_ms: 11 },
    })
    expect(chat.traces.session?.status).toBe('completed')
  })

  it('学生只保留工单只读字段，挂起时禁止继续发送，并支持恢复回执', async () => {
    const chat = useChatStore()
    vi.mocked(listSessions).mockResolvedValue([
      {
        session_id: 'session',
        title: '申请',
        status: 'waiting_hitl',
        updated_at: ticket.created_at,
        messages: [{ turn_id: turnId, role: 'user', content: '申请' }],
      },
    ])
    vi.mocked(streamChat).mockImplementation(async (_input, _signal, receive) => {
      receive({ type: 'session_init', data: { session_id: 'session', turn_id: turnId } })
      receive({
        type: 'hitl_required',
        data: {
          ticket_id: ticket.id,
          ticket_no: ticket.ticket_no,
          student_no: ticket.student_no,
          conclusion: '建议预审',
          status: 'pending_hitl',
          evidence: { details: '核验明细' },
        },
      })
    })
    await chat.ask('申请')
    expect(chat.turns[0]?.pending?.evidence).toEqual({})
    await chat.ask('继续')
    expect(streamChat).toHaveBeenCalledOnce()
    chat.applyReceipt(ticket, receipt)
    expect(chat.turns[0]).toMatchObject({ answer: receipt.answer, pending: null })
    chat.reset()
    expect(chat.sessions).toEqual([])
    expect(chat.turns).toEqual([])
  })

  it('取消当前接收后保留服务端状态的刷新入口', async () => {
    const chat = useChatStore()
    vi.mocked(streamChat).mockImplementation((_input, signal, receive) => {
      receive({ type: 'session_init', data: { session_id: 'session', turn_id: turnId } })
      return new Promise<void>((resolve) =>
        signal.addEventListener('abort', () => resolve(), { once: true }),
      )
    })
    const sending = chat.ask('问题')
    expect(chat.streamingHere).toBe(true)
    chat.stop()
    await sending
    expect(chat.streaming).toBe(false)
    expect(chat.turns[0]?.notice).toContain('已停止接收')
    expect(listSessions).toHaveBeenCalledOnce()
  })
})

describe('工单状态', () => {
  it('拦截学生写操作及管理员的空驳回意见', async () => {
    const auth = useAuthStore()
    const tickets = useTicketStore()
    await expect(tickets.decide(ticket, 'approve')).rejects.toMatchObject({ status: 403 })
    auth.user = { ...auth.user!, role: 'teacher_admin' }
    await expect(tickets.decide(ticket, 'reject', '  ')).rejects.toMatchObject({ status: 422 })
    expect(decideTicket).not.toHaveBeenCalled()
  })

  it('待审批工单只提交一次决议并立即保存回执', async () => {
    const auth = useAuthStore()
    auth.user = { ...auth.user!, role: 'teacher_admin' }
    const tickets = useTicketStore()
    vi.mocked(listTickets)
      .mockResolvedValueOnce([ticket])
      .mockResolvedValue([{ ...ticket, status: 'rejected' }])
    vi.mocked(decideTicket).mockResolvedValue(receipt)
    await tickets.refresh()
    const first = tickets.decide(ticket, 'reject', '  请补充依据  ')
    await expect(tickets.decide(ticket, 'reject', '请补充依据')).resolves.toBeNull()
    await expect(first).resolves.toEqual(receipt)
    expect(decideTicket).toHaveBeenCalledExactlyOnceWith(ticket.id, 'reject', '请补充依据')
    expect(tickets.receipts[ticket.id]?.answer).toBe(receipt.answer)
    expect(tickets.items[0]?.status).toBe('rejected')
  })
})
