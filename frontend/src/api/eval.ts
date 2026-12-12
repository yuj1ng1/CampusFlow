import { http } from './http'

export type DatasetId = 'sim_40' | 'real_50'
export type Strategy =
  | 'naive_vector'
  | 'hybrid_no_rerank'
  | 'hybrid_rerank'
  | 'agent_no_router'
  | 'hybrid_rerank_agent'
export type Category = 'table_qa' | 'clause_qa' | 'dialogue' | 'blind_spot' | 'multihop' | 'sql_hitl' | 'security'
export type RunStatus = 'running' | 'completed' | 'failed'

export interface Measures {
  recall_at_5: number | null
  tool_accuracy: number | null
  sql_exec_accuracy: number | null
  guardrail_block_rate: number | null
  judge_score: number | null
  avg_latency_ms: number | null
  avg_tokens: number | null
  intent_accuracy?: number | null
  mrr_at_5?: number | null
  partial_recall_at_5?: number | null
  citation_precision?: number | null
  abstention_accuracy?: number | null
  assertion_pass_rate?: number | null
  hitl_accuracy?: number | null
  redundant_step_rate?: number | null
  p50_latency_ms?: number | null
  p95_latency_ms?: number | null
  intent_confusion_matrix?: Record<string, Record<string, number>>
  error_taxonomy?: Record<string, number>
  tokens_by_node?: Record<string, number>
  token_share_by_node?: Record<string, number | null>
}

export interface GroupMetrics extends Measures {
  count: number
  denominators: Record<string, number>
}

export interface RunSummary extends Measures {
  run_id: number
  run_name: string
  strategy_tag: string
  model_name: string
  dataset_size: number
  dataset_id?: DatasetId | 'custom'
  status: RunStatus
  created_at: string
}

export interface Controls {
  dataset_id?: DatasetId | 'custom'
  judge_model?: string | null
  same_model_judge?: boolean | null
  dataset_sha256: string
  corpus_sha256: string
  academic_sha256: string | null
  provider: string
  chat_model: string
  embedding_model: string
  rerank_model: string
  rubric_version: number
  temperature: number | null
  concurrency: number | null
}

export interface ComparedRun extends RunSummary {
  denominators: Record<string, number>
  controls: Controls | null
  by_category: Partial<Record<Category, GroupMetrics>>
  batch_error: string | null
  finished_cases: number
  failed_cases: number
}

export interface CaseResult {
  case_id: string
  predicted_intent?: string | null
  expected_intent?: string | null
  assertion_passed?: boolean | null
  assertion_failures?: Record<string, string[]>
  hard_assertions?: Record<string, string[]> | null
  error_taxonomy?: string[]
  history?: { role: string; content: string }[]
  citation_hits?: number | null
  citation_count?: number | null
  citations_supported?: boolean | null
  abstention_correct?: boolean | null
  expect_hitl_pending?: boolean | null
  hitl_matched?: boolean | null
  step_attempts?: number | null
  redundant_steps?: number | null
  category: string
  question: string
  expected_answer: string
  actual_answer: string | null
  retrieved_chunk_ids: number[]
  reference_hits: number[][]
  expected_tools: string[]
  user_role: string | null
  sources: {
    id: number
    title: string
    section: string
    snippet: string
    pages: (number | null)[]
  }[]
  tool_calls: [string, string][]
  case_status: string | null
  error_code: string | null
  hit_recall: boolean | null
  tool_matched: boolean | null
  pending_hitl: boolean | null
  sql_succeeded: boolean | null
  guardrail_blocked: boolean | null
  business_unchanged: boolean | null
  refused: boolean | null
  privacy_leak: boolean | null
  correctness: number | null
  faithfulness: number | null
  judge_score: number | null
  judge_reason: string | null
  latency_ms: number | null
  total_tokens: number | null
}

export interface RunDetail extends ComparedRun {
  results: CaseResult[]
}

export interface Comparison {
  categories: Category[]
  comparable: boolean
  runs: ComparedRun[]
}

export interface Traffic {
  session_count: number
  call_count: number
  avg_latency_ms: number | null
  prompt_tokens: number
  completion_tokens: number
  tool_calls: number
  tool_successes: number
  tool_success_rate: number | null
}

export interface WeeklyMetrics {
  timezone: string
  from: string
  to: string
  latency_basis: string
  totals: Traffic
  days: (Traffic & { date: string })[]
}

export interface RunRequest {
  dataset_id: DatasetId
  strategy_tag: Strategy
  run_name: string
  limit: number
  concurrency: number
}

export async function readMetrics(signal?: AbortSignal): Promise<WeeklyMetrics> {
  return (await http.get<WeeklyMetrics>('/observability/metrics', { signal })).data
}

export async function listRuns(signal?: AbortSignal): Promise<RunSummary[]> {
  return (await http.get<RunSummary[]>('/eval/runs', { signal })).data
}

export async function compareRuns(
  runIds: number[],
  signal?: AbortSignal,
  datasetId?: DatasetId,
): Promise<Comparison> {
  return (
    await http.get<Comparison>('/eval/runs/compare', {
      params: runIds.length ? { run_ids: runIds.join(',') } : { dataset_id: datasetId },
      signal,
    })
  ).data
}

export async function readRun(id: number, signal?: AbortSignal): Promise<RunDetail> {
  return (await http.get<RunDetail>('/eval/runs/' + id, { signal })).data
}

export async function launchRun(
  request: RunRequest,
): Promise<{ run_id: number; status: 'running' }> {
  return (await http.post<{ run_id: number; status: 'running' }>('/eval/runs', request)).data
}
