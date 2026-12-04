import type { Citation } from './chat'
import { http } from './http'

export type TicketStatus = 'pending_hitl' | 'approved' | 'rejected'
export type TicketType = 'scholarship' | 'credit_recognition' | 'retake_waiver' | 'other'
export type DecisionAction = 'approve' | 'reject'

export interface Ticket {
  id: number
  ticket_no: string
  session_id: string
  student_no: string
  ticket_type: TicketType
  status: TicketStatus
  agent_conclusion: string
  review_comment: string | null
  created_at: string
  evidence_json?: Record<string, unknown> | null
  reviewer_id?: number | null
}

export interface DecisionReceipt {
  id: number
  ticket_no: string
  status: 'approved' | 'rejected'
  answer: string
  citations: Citation[]
}

export async function listTickets(): Promise<Ticket[]> {
  return (await http.get<Ticket[]>('/tickets')).data
}

export async function decideTicket(
  id: number,
  action: DecisionAction,
  comment: string,
): Promise<DecisionReceipt> {
  // 人工决议可能等待模型生成修订答复，保留超过模型请求预算的客户端等待时间。
  return (
    await http.post<DecisionReceipt>(
      '/tickets/' + id + '/decision',
      {
        action,
        comment,
      },
      { timeout: 300_000 },
    )
  ).data
}
