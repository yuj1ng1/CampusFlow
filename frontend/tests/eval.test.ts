import { createApp, nextTick } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import type { ComparedRun, RunDetail } from '../src/api/eval'
import EvalInsights from '../src/components/EvalInsights.vue'
import EvalRunDetail from '../src/components/EvalRunDetail.vue'
import { comparisonReason, datasets, strategies } from '../src/utils/evaluation'

const run: ComparedRun = {
  batch_error: null,
  finished_cases: 2,
  failed_cases: 0,
  dataset_size: 2,
  created_at: '2026-12-12',
  model_name: '模型甲',
  recall_at_5: null,
  tool_accuracy: null,
  sql_exec_accuracy: null,
  guardrail_block_rate: null,
  judge_score: null,
  avg_latency_ms: null,
  avg_tokens: null,
  run_id: 151,
  dataset_id: 'real_50',
  run_name: '测试批次',
  strategy_tag: 'hybrid_rerank_agent',
  status: 'completed',
  controls: {
    chat_model: '模型甲',
    judge_model: '模型乙',
    same_model_judge: false,
    rubric_version: 3,
    dataset_sha256: 'hash1',
    corpus_sha256: 'corp',
    academic_sha256: null,
    provider: 'fixture',
    embedding_model: 'embedding',
    rerank_model: 'rerank',
    temperature: 0,
    concurrency: 2,
  },
  intent_accuracy: 0.5,
  mrr_at_5: 0.75,
  denominators: { intent_accuracy: 2, token_share_by_node: 30 },
  intent_confusion_matrix: { policy_qa: { policy_qa: 1, chitchat: 1 } },
  error_taxonomy: { INTENT_MISROUTED: 1, ASSERTION_FAILED: 1 },
  token_share_by_node: { planner: 1 },
  tokens_by_node: { planner: 30 },
  by_category: {},
}

describe('多题集消融看板', () => {
  it('五种策略、两个内置题集，跨题集比较给出明确原因', () => {
    expect(new Set(strategies.map((item) => item.tag)).size).toBe(5)
    expect(datasets.real_50).toContain('50')
    expect(datasets.sim_40).toContain('40')
    const other = { ...run, controls: { ...run.controls!, dataset_sha256: 'hash2' } }
    expect(comparisonReason({ categories: [], runs: [run, other], comparable: false }))
      .toContain('题集')
  })

  it('显示矩阵、分母、跨模型标注和节点用量，点击归因打开对应批次', () => {
    const inspect = vi.fn()
    const app = createApp(EvalInsights, { rows: [{ run, values: run }], onInspect: inspect })
    const el = document.createElement('div')
    app.mount(el)
    expect(el.textContent).toContain('0.7500')
    expect(el.textContent).toContain('n=2')
    expect(el.textContent).toContain('跨模型裁判')
    expect(el.querySelector('.miss')?.textContent).toBe('1')
    expect(el.querySelector('.tokens')?.textContent).toContain('30 · 100%')
    el.querySelector('button')?.click()
    expect(inspect).toHaveBeenCalledWith(151, 'INTENT_MISROUTED')
    app.unmount()
  })

  it('旧批次不将未记录的意图和裁判型号当成零分或跨模型', () => {
    const legacy = {
      ...run,
      controls: { ...run.controls!, judge_model: null, same_model_judge: null, rubric_version: 2 },
      intent_confusion_matrix: undefined,
    }
    const app = createApp(EvalInsights, { rows: [{ run: legacy, values: legacy }] })
    const el = document.createElement('div')
    app.mount(el)
    expect(el.textContent).toContain('历史未记录')
    expect(el.textContent).toContain('没有可比的意图预测')
    expect(el.textContent).not.toContain('跨模型裁判')
    app.unmount()
  })

  it('按标签筛选，明细保留预期、预测、失败项与安全的裁判文本', async () => {
    const item = {
      expected_answer: '制度',
      category: 'policy_qa',
      retrieved_chunk_ids: [],
      reference_hits: [],
      user_role: 'student',
      case_status: 'completed',
      error_code: null,
      hit_recall: null,
      tool_matched: null,
      pending_hitl: null,
      sql_succeeded: null,
      guardrail_blocked: null,
      business_unchanged: null,
      refused: null,
      privacy_leak: null,
      correctness: null,
      faithfulness: null,
      judge_score: null,
      latency_ms: null,
      total_tokens: null,
      actual_answer: '回答',
      expected_intent: 'policy_qa',
      predicted_intent: 'chitchat',
      assertion_passed: false,
      assertion_failures: { must_contain_all: ['8月31日'] },
      expected_tools: [],
      tool_calls: [],
      sources: [],
      judge_reason: '缺少依据<img src=x>',
    }
    const detail: RunDetail = {
      ...run,
      results: [
        { ...item, case_id: 'A', question: '甲题', error_taxonomy: ['INTENT_MISROUTED'] },
        { ...item, case_id: 'B', question: '乙题', error_taxonomy: ['ASSERTION_FAILED'] },
      ],
    }
    const app = createApp(EvalRunDetail, { run: detail, initialTag: 'ASSERTION_FAILED' })
    const el = document.createElement('div')
    app.mount(el)
    expect(el.querySelectorAll('details')).toHaveLength(1)
    expect(el.textContent).toContain('乙题')
    expect(el.textContent).toContain('预测意图 闲聊')
    expect(el.textContent).toContain('8月31日')
    expect(el.textContent).toContain('缺少依据')
    expect(el.querySelector('img')).toBeNull()
    const select = el.querySelector('select')!
    select.value = ''
    select.dispatchEvent(new Event('change'))
    await nextTick()
    expect(el.querySelectorAll('details')).toHaveLength(2)
    app.unmount()
  })
})
