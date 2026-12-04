import {
  CircleCheck,
  CircleClose,
  Clock,
  DocumentChecked,
  Loading,
  Lock,
  MoreFilled,
  Unlock,
  Warning,
} from '@element-plus/icons-vue'
import type { ToolName } from '../api/chat'
import type { TicketType } from '../api/tickets'

export const statuses = {
  idle: { label: '未开始', icon: MoreFilled, tone: 'muted' },
  pending: { label: '待处理', icon: Clock, tone: 'muted' },
  indexing: { label: '索引中', icon: Loading, tone: 'info' },
  ready: { label: '就绪', icon: CircleCheck, tone: 'success' },
  failed: { label: '失败', icon: CircleClose, tone: 'error' },
  running: { label: '运行中', icon: Loading, tone: 'info' },
  waiting_hitl: { label: '待审批', icon: Clock, tone: 'warning' },
  pending_hitl: { label: '待审批', icon: Clock, tone: 'warning' },
  completed: { label: '已完成', icon: CircleCheck, tone: 'success' },
  approved: { label: '已通过', icon: DocumentChecked, tone: 'success' },
  rejected: { label: '已驳回', icon: CircleClose, tone: 'error' },
  success: { label: '成功', icon: CircleCheck, tone: 'success' },
  error: { label: '出错', icon: CircleClose, tone: 'error' },
  interrupted: { label: '已挂起', icon: Warning, tone: 'warning' },
  public: { label: '公开', icon: Unlock, tone: 'info' },
  admin_only: { label: '仅管理员', icon: Lock, tone: 'muted' },
} as const

export type StatusValue = keyof typeof statuses

export const toolNames: Record<ToolName, string> = {
  search_policy_kb: '检索教务制度',
  query_student_academic_sql: '核对学业记录',
  fetch_university_notice: '读取教务公告',
  submit_approval_ticket: '登记预审工单',
}

export const ticketTypes: Record<TicketType, string> = {
  scholarship: '奖学金预审',
  credit_recognition: '学分认定',
  retake_waiver: '免修申请',
  other: '其他申请',
}

export function toolLabel(name: string): string {
  return toolNames[name as ToolName] ?? name
}

/** 服务端使用 TK 加轮次 ID 生成工单号，可绑定同一会话的多张历史工单。 */
export function turnIdFromTicket(ticketNo: string): string | null {
  return /^TK([0-9a-f]{32})$/i.exec(ticketNo)?.[1] ?? null
}

const timeFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

const numberFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })

export function displayTime(value: string): string {
  const date = new Date(/[zZ]$|[+-]\d{2}:\d{2}$/.test(value) ? value : value + 'Z')
  return Number.isNaN(date.getTime()) ? '—' : timeFormatter.format(date)
}

export function numberText(value: number | null | undefined, unit = ''): string {
  return value == null ? '—' : numberFormatter.format(value) + unit
}

export function percentText(value: number | null | undefined): string {
  return value == null ? '—' : numberText(value * 100, '%')
}
