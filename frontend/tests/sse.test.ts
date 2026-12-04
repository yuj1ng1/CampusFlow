import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { bindAuth } from '../src/api/http'
import { streamChat } from '../src/api/sse'
import type { ChatEvent } from '../src/api/sse'

const init: ChatEvent = { type: 'session_init', data: { session_id: 'session', turn_id: 'turn' } }
const done: ChatEvent = {
  type: 'done',
  data: { total_latency_ms: 17, prompt_tokens: 2, completion_tokens: 3 },
}

function frame(event: ChatEvent): string {
  return 'event: ' + event.type + '\r\ndata: ' + JSON.stringify(event.data) + '\r\n\r\n'
}

function response(body: string): Response {
  const bytes = new TextEncoder().encode(body)
  const chunks = new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += 7) controller.enqueue(bytes.slice(i, i + 7))
      controller.close()
    },
  })
  return new Response(chunks, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } })
}

describe('带鉴权的对话事件流', () => {
  const expire = vi.fn()
  const fetch = vi.fn<typeof globalThis.fetch>()

  beforeEach(() => {
    vi.resetAllMocks()
    bindAuth({ token: () => 'test-bearer', expire })
    vi.stubGlobal('fetch', fetch)
  })

  afterEach(() => vi.unstubAllGlobals())

  it('逐帧接收拆分的九类事件和中文数据，并在 done 后正常结束', async () => {
    const events: ChatEvent[] = [
      init,
      { type: 'plan', data: { steps: ['先查制度'] } },
      {
        type: 'tool_start',
        data: { step: 1, tool: 'search_policy_kb', args: { query: '奖学金' } },
      },
      {
        type: 'tool_end',
        data: {
          step: 1,
          tool: 'search_policy_kb',
          status: 'success',
          latency_ms: 3,
          summary: '命中制度',
        },
      },
      { type: 'reflect', data: { step: 1, reason: '核验依据' } },
      {
        type: 'hitl_required',
        data: {
          ticket_id: 1,
          ticket_no: 'TKfixture',
          status: 'pending_hitl',
          student_no: 'fixture-student',
          conclusion: '建议预审',
          evidence: {},
        },
      },
      { type: 'token', data: { delta: '查看原文 [chunk_9]' } },
      {
        type: 'citations',
        data: {
          items: [
            {
              chunk_id: 9,
              doc_id: 2,
              doc_title: '制度',
              page_no: 1,
              section_title: null,
              snippet: '原文',
            },
          ],
        },
      },
      done,
    ]
    fetch.mockResolvedValue(response(': heartbeat\r\n\r\n' + events.map(frame).join('')))
    const received: ChatEvent[] = []
    await streamChat(
      { query: '奖学金', session_id: 'prior' },
      new AbortController().signal,
      (event) => received.push(event),
    )
    expect(received).toEqual(events)
    expect(fetch).toHaveBeenCalledOnce()
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/chat/stream')
    expect(fetch.mock.calls[0]?.[1]).toMatchObject({
      method: 'POST',
      body: JSON.stringify({ query: '奖学金', session_id: 'prior' }),
      headers: expect.objectContaining({ Authorization: 'Bearer test-bearer' }),
    })
  })

  it('遇到 401 返回业务错误且通知认证层清理', async () => {
    fetch.mockResolvedValue(
      new Response(JSON.stringify({ code: 'AUTH_REQUIRED', message: '登录已过期' }), {
        status: 401,
      }),
    )
    await expect(
      streamChat({ query: '问题' }, new AbortController().signal, vi.fn()),
    ).rejects.toMatchObject({ status: 401, code: 'AUTH_REQUIRED', message: '登录已过期' })
    expect(expire).toHaveBeenCalledWith('test-bearer')
    expect(fetch).toHaveBeenCalledOnce()
  })

  it('保留 409 业务状态并禁止自动重放 POST', async () => {
    fetch.mockResolvedValue(
      new Response(JSON.stringify({ code: 'SESSION_BUSY', message: '会话正在执行' }), {
        status: 409,
      }),
    )
    await expect(
      streamChat({ query: '问题' }, new AbortController().signal, vi.fn()),
    ).rejects.toMatchObject({ status: 409, code: 'SESSION_BUSY', message: '会话正在执行' })
    expect(expire).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledOnce()
  })

  it('缺少 done 的断流返回明确错误且不重试', async () => {
    fetch.mockResolvedValue(response(frame(init)))
    await expect(
      streamChat({ query: '问题' }, new AbortController().signal, vi.fn()),
    ).rejects.toMatchObject({ code: 'SSE_INCOMPLETE' })
    expect(fetch).toHaveBeenCalledOnce()
  })

  it('拒绝无效事件载荷与非 SSE 响应', async () => {
    fetch.mockResolvedValueOnce(response(frame(init) + 'event: token\ndata: {"delta":5}\n\n'))
    fetch.mockResolvedValueOnce(new Response('网页不是事件流'))
    for (let i = 0; i < 2; i++) {
      await expect(
        streamChat({ query: '问题' }, new AbortController().signal, vi.fn()),
      ).rejects.toMatchObject({ code: 'SSE_PROTOCOL' })
    }
  })

  it('用户中断只结束本次订阅', async () => {
    fetch.mockResolvedValue(response(frame(init) + frame(done)))
    const request = new AbortController()
    const receive = vi.fn(() => request.abort())
    await streamChat({ query: '问题' }, request.signal, receive)
    expect(receive).toHaveBeenCalledExactlyOnceWith(init)
    expect(fetch).toHaveBeenCalledOnce()
  })
})
