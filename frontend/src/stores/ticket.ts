import { reactive, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '../api/tickets'
import type { DecisionAction, DecisionReceipt, Ticket } from '../api/tickets'
import { ApiError, errorText } from '../api/http'
import { useAuthStore } from './auth'

/** 工单列表服从后端角色过滤，人工决议以服务端回执更新状态。 */
export const useTicketStore = defineStore('ticket', () => {
  const auth = useAuthStore()
  const items = ref<Ticket[]>([])
  const loading = ref(false)
  const listError = ref('')
  const deciding = reactive(new Set<number>())
  const receipts = reactive<Record<number, DecisionReceipt>>({})
  let generation = 0
  let listVersion = 0

  async function refresh(): Promise<void> {
    const version = ++listVersion
    loading.value = true
    listError.value = ''
    try {
      const result = await api.listTickets()
      if (version === listVersion) items.value = result
    } catch (error) {
      if (version === listVersion) listError.value = errorText(error)
    } finally {
      if (version === listVersion) loading.value = false
    }
  }

  async function decide(
    ticket: Ticket,
    action: DecisionAction,
    comment = '',
  ): Promise<DecisionReceipt | null> {
    if (!auth.isAdmin) throw new ApiError(403, 'FORBIDDEN', '需要教务管理员权限')
    if (ticket.status !== 'pending_hitl' || deciding.has(ticket.id)) return null

    const trimmed = comment.trim()
    if (action === 'reject' && !trimmed) {
      throw new ApiError(422, 'REVIEW_COMMENT_REQUIRED', '请填写驳回意见')
    }
    if (trimmed.length > 2000) {
      throw new ApiError(422, 'REVIEW_COMMENT_TOO_LONG', '审批意见最多 2000 字符')
    }

    const current = generation
    deciding.add(ticket.id)
    try {
      const receipt = await api.decideTicket(ticket.id, action, trimmed)
      if (generation !== current) return null
      receipts[ticket.id] = receipt
      items.value = items.value.map((item) =>
        item.id === ticket.id ? { ...item, status: receipt.status, review_comment: trimmed } : item,
      )
      void refresh()
      return receipt
    } catch (error) {
      // 回执可能在网络中断后才到达，重新读取状态，避免提示重复提交。
      if (generation === current) void refresh()
      throw error
    } finally {
      if (generation === current) deciding.delete(ticket.id)
    }
  }

  function reset(): void {
    generation++
    listVersion++
    items.value = []
    loading.value = false
    listError.value = ''
    deciding.clear()
    for (const id of Object.keys(receipts)) delete receipts[Number(id)]
  }

  return { items, loading, listError, deciding, receipts, refresh, decide, reset }
})
