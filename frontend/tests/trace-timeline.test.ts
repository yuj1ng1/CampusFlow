import { createApp } from 'vue'
import { describe, expect, it } from 'vitest'
import TraceTimeline from '../src/components/TraceTimeline.vue'
import type { TraceStep } from '../src/api/chat'
import type { ProgressEvent } from '../src/api/sse'

describe('意图识别时间轴', () => {
  it('沿用 plan 步骤展示改写，历史节点可读且不执行模型返回的标签', () => {
    const query = 'C 类省级一等奖奖励多少学分？<img src=x>'
    const events: ProgressEvent[] = [
      { type: 'plan', data: { steps: ['意图识别 · 制度查询', '检索问题 · ' + query] } },
    ]
    const steps: TraceStep[] = [
      {
        turn_id: 'turn',
        step_index: 1,
        node_name: 'intent_router',
        tool_name: null,
        input_summary: null,
        output_summary: { intent: 'policy_qa', rewritten_query: query },
        latency_ms: 25,
        prompt_tokens: 16,
        completion_tokens: 8,
        status: 'success',
        error_detail: null,
        created_at: '2026-01-01',
      },
    ]
    for (const props of [{ events, active: true }, { steps }]) {
      const el = document.createElement('div')
      const app = createApp(TraceTimeline, props)
      app.mount(el)
      expect(el.querySelector('.trace-line strong')?.textContent).toBe('意图识别与问题改写')
      expect(el.querySelector('.trace-line p')?.textContent).toContain(query)
      expect(el.querySelector('img')).toBeNull()
      if (props.steps) {
        expect(el.textContent).toContain('25 ms')
        expect(el.textContent).toContain('输入 16 · 输出 8')
      }
      app.unmount()
    }
  })
})
