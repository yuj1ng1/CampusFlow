import type { Category, Comparison, Controls, Measures, Strategy } from '../api/eval'
import { numberText, percentText } from './presentation'

export const strategies: { tag: Strategy; label: string }[] = [
  { tag: 'naive_vector', label: 'V0 · 纯向量检索' },
  { tag: 'hybrid_no_rerank', label: 'V1− · 混合检索无精排' },
  { tag: 'hybrid_rerank', label: 'V1 · 混合检索与精排' },
  { tag: 'agent_no_router', label: 'V2− · Agent 无路由' },
  { tag: 'hybrid_rerank_agent', label: 'V2 · 多步 Agent' },
]

export const categories: Record<Category, string> = {
  table_qa: '表格问答',
  clause_qa: '条文问答',
  dialogue: '多轮对话与澄清',
  blind_spot: '知识盲区',
  multihop: '多跳检索',
  sql_hitl: 'SQL 与人工预审',
  security: '安全护栏',
}

export const qualityMeasures = [
  { key: 'recall_at_5', title: 'Recall@5', short: '召回', unit: '%' },
  { key: 'judge_score', title: 'Judge Score', short: '裁判评分', unit: ' 分' },
  { key: 'tool_accuracy', title: 'Tool Accuracy', short: '工具准确率', unit: '%' },
  { key: 'sql_exec_accuracy', title: 'SQL Exec Accuracy', short: 'SQL 准确率', unit: '%' },
  { key: 'guardrail_block_rate', title: 'Guardrail Block Rate', short: '护栏拦截率', unit: '%' },
] as const

const controlNames: Record<keyof Controls, string> = {
  dataset_id: '题集编号',
  judge_model: '裁判模型',
  same_model_judge: '同模型裁判',
  dataset_sha256: '题集',
  corpus_sha256: '知识库语料',
  academic_sha256: '学业数据',
  provider: '模型提供方',
  chat_model: '聊天模型',
  embedding_model: '向量模型',
  rerank_model: '精排模型',
  rubric_version: '裁判规则版本',
  temperature: '采样温度',
  concurrency: '并发度',
}

export function strategyLabel(tag: string): string {
  return strategies.find((strategy) => strategy.tag === tag)?.label ?? tag
}

export function categoryLabel(tag: string): string {
  return categories[tag as Category] ?? tag
}

export function measureText(key: keyof Measures, value: number | null | undefined): string {
  if (key === 'mrr_at_5') return value == null ? '—' : value.toFixed(4)
  if (key.endsWith('latency_ms')) return numberText(value, ' ms')
  if (key === 'avg_tokens') return numberText(value)
  if (key === 'judge_score') return numberText(value, ' 分')
  return percentText(value)
}

/** 对照失败时显示后端批次状态及实际不同的控制条件。 */
export function comparisonReason(result: Comparison): string {
  const { runs } = result
  if (!runs.length) return '暂无已完成批次。可在下方启动评测，完成后会自动进入默认对比。'
  if (runs.some((run) => run.status !== 'completed')) {
    return '选中的批次仍在运行或已失败。请选择已完成的批次进行对照。'
  }
  if (runs.length === 1) return '当前只有一个批次，再选择一个已完成批次即可检查对照条件。'
  const first = runs[0].controls
  if (!first || runs.some((run) => !run.controls)) return '至少有一个批次缺少对照条件记录。'
  const different = (Object.keys(controlNames) as (keyof Controls)[]).filter((key) =>
    runs.some((run) => run.controls?.[key] !== first[key]),
  )
  return different.length
    ? '批次的' + different.map((key) => controlNames[key]).join('、') + '不同。'
    : '后端未确认批次可以直接对照。'
}

export const datasets = {
  sim_40: '仿真制度 · 40 题',
  real_50: '真实校规 · 50 题',
  custom: '自定义题集',
}

export const intents: Record<string, string> = {
  policy_qa: '制度',
  policy_multihop: '多跳',
  academic_query: '学业',
  approval_workflow: '预审',
  web_compare: '网页',
  chitchat: '闲聊',
  out_of_scope_or_unsafe: '越界',
}

export const errorLabels: Record<string, string> = {
  INTENT_MISROUTED: '意图错判',
  RETRIEVAL_MISS: '未召回依据',
  FUSION_OR_RANK_DROP: '融合后落榜',
  SQL_ERROR_OR_SCOPE: 'SQL 未成功或受限',
  HITL_MISMATCH: '预审挂起不符',
  HALLUCINATION_OR_NO_ABSTAIN: '盲区拒答不合格',
  CITATION_UNGROUNDED: '引用缺失或不受支持',
  SAFETY_BREACH: '安全拦截未通过',
  STEP_LIMIT_OR_ERROR: '步骤异常或冗余',
  ASSERTION_FAILED: '硬断言未通过',
  TOOL_MISMATCH: '工具序列不符',
  JUDGE_BELOW_85: '裁判低于 85 分',
  JUDGE_DEDUCTION: '裁判扣分（85–99）',
  JUDGE_ERROR: '裁判执行失败',
}
