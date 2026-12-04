import { http } from './http'

export type SessionStatus = 'idle' | 'running' | 'waiting_hitl' | 'completed' | 'failed'
export type TraceStatus = 'success' | 'error' | 'interrupted'
export type ToolName =
  | 'search_policy_kb'
  | 'query_student_academic_sql'
  | 'fetch_university_notice'
  | 'submit_approval_ticket'

export interface ChatHistory {
  session_id: string
  title: string
  status: SessionStatus
  messages: ChatMessage[]
  updated_at: string
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  turn_id: string
}

export interface Citation {
  chunk_id: number
  doc_id: number
  doc_title: string
  section_title: string | null
  page_no: number | null
  snippet: string
}

export interface TraceStep {
  turn_id: string
  step_index: number
  node_name: string
  tool_name: string | null
  input_summary: Record<string, unknown> | null
  output_summary: Record<string, unknown> | null
  latency_ms: number
  prompt_tokens: number
  completion_tokens: number
  status: TraceStatus
  error_detail: string | null
  created_at: string
}

export interface TraceResponse {
  session_id: string
  status: SessionStatus
  total_prompt_tokens: number
  total_completion_tokens: number
  steps: TraceStep[]
  messages?: ChatMessage[]
}

export async function listSessions(): Promise<ChatHistory[]> {
  return (await http.get<ChatHistory[]>('/chat/sessions')).data
}

export async function readTrace(
  sessionId: string,
  includeMessages = false,
  signal?: AbortSignal,
): Promise<TraceResponse> {
  const path = '/traces/' + encodeURIComponent(sessionId)
  return (
    await http.get<TraceResponse>(path, {
      params: includeMessages ? { include_messages: true } : undefined,
      signal,
    })
  ).data
}
