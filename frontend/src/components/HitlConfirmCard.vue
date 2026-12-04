<script setup lang="ts">
import { Check, Close, DocumentChecked, Loading, Warning } from '@element-plus/icons-vue'
import { ElMessageBox } from 'element-plus'
import 'element-plus/es/components/message-box/style/css'
import { computed, ref } from 'vue'
import { errorText, isRecord } from '../api/http'
import { isCitation } from '../api/sse'
import type { PendingTicket } from '../api/sse'
import type { DecisionAction, DecisionReceipt, Ticket } from '../api/tickets'
import { useAuthStore } from '../stores/auth'
import { useTicketStore } from '../stores/ticket'
import type { CitationTarget } from '../utils/citations'
import { ticketTypes } from '../utils/presentation'
import EvidenceTree from './EvidenceTree.vue'
import SafeMarkdown from './SafeMarkdown.vue'
import SourceList from './SourceList.vue'
import StatusTag from './StatusTag.vue'

const props = defineProps<{
  ticket?: Ticket
  pending?: PendingTicket | null
  showReceipt?: boolean
}>()
const emit = defineEmits<{
  settled: [ticket: Ticket, receipt: DecisionReceipt]
  source: [target: CitationTarget]
}>()
const auth = useAuthStore()
const tickets = useTicketStore()
const prompting = ref(false)
const decisionError = ref('')

const status = computed(() => props.ticket?.status ?? props.pending?.status)
const evidence = computed(() =>
  auth.isAdmin ? (props.ticket?.evidence_json ?? props.pending?.evidence) : undefined,
)
const citationIds = computed(() => {
  const ids = evidence.value?.citations
  return Array.isArray(ids)
    ? ids.filter((id): id is number => Number.isSafeInteger(id) && id > 0)
    : []
})
const sources = computed(() => {
  const details = evidence.value?.details
  return isRecord(details) && Array.isArray(details.policy_sources)
    ? details.policy_sources.filter(isCitation)
    : []
})
const receipt = computed(() => (props.ticket ? tickets.receipts[props.ticket.id] : undefined))
const busy = computed(() => (props.ticket ? tickets.deciding.has(props.ticket.id) : false))

/** 必须由当前管理员确认决议，驳回意见随着回执送回会话。 */
async function confirm(action: DecisionAction): Promise<void> {
  const ticket = props.ticket
  if (!auth.isAdmin || ticket?.status !== 'pending_hitl' || busy.value || prompting.value) return
  prompting.value = true
  decisionError.value = ''
  try {
    let comment = ''
    if (action === 'approve') {
      await ElMessageBox.confirm('确认批准工单 ' + ticket.ticket_no + '？', '批准预审', {
        type: 'warning',
        confirmButtonText: '确认批准',
        cancelButtonText: '取消',
      })
    } else {
      const result: unknown = await ElMessageBox.prompt(
        '填写申请人需要补充的资料或修改事项。',
        '驳回工单',
        {
          inputType: 'textarea',
          inputPlaceholder: '请输入修改意见',
          confirmButtonText: '确认驳回',
          cancelButtonText: '取消',
          inputValidator: (value: string) => {
            const text = value?.trim()
            if (!text) return '请填写修改意见'
            return text.length <= 2000 || '意见最多 2000 字符'
          },
        },
      )
      if (!isRecord(result) || typeof result.value !== 'string') return
      comment = result.value
    }
    const result = await tickets.decide(ticket, action, comment)
    if (result) emit('settled', ticket, result)
  } catch (error) {
    if (error !== 'close' && error !== 'cancel') decisionError.value = errorText(error)
  } finally {
    prompting.value = false
  }
}

function openReceiptSource(chunkId: number): void {
  const citation = receipt.value?.citations.find((source) => source.chunk_id === chunkId)
  emit('source', citation ? { citation } : { chunkId })
}
</script>

<template>
  <section v-if="status" class="hitl surface" aria-label="人工预审工单">
    <header class="hitl-head">
      <span class="hitl-icon"><DocumentChecked class="icon" /></span>
      <div>
        <h3>人工预审工单</h3>
        <p class="mono quiet wrap">{{ ticket?.ticket_no ?? pending?.ticket_no }}</p>
      </div>
      <StatusTag :value="status" />
    </header>
    <dl class="hitl-facts">
      <div>
        <dt>申请学号</dt>
        <dd>{{ ticket?.student_no ?? pending?.student_no }}</dd>
      </div>
      <div>
        <dt>申报类型</dt>
        <dd>{{ ticket ? ticketTypes[ticket.ticket_type] : '待获取' }}</dd>
      </div>
      <div>
        <dt>Agent 结论</dt>
        <dd>{{ ticket?.agent_conclusion ?? pending?.conclusion }}</dd>
      </div>
    </dl>
    <p v-if="ticket?.review_comment" class="review-note">
      <strong>审批意见</strong> {{ ticket.review_comment }}
    </p>
    <template v-if="evidence && Object.keys(evidence).length">
      <details class="hitl-evidence">
        <summary>逐项核验依据</summary>
        <EvidenceTree :value="evidence" />
      </details>
      <SourceList :citations="sources" :chunk-ids="citationIds" @open="emit('source', $event)" />
    </template>

    <div v-if="decisionError" class="alert" role="alert">
      <Warning class="icon" /> {{ decisionError }}
    </div>
    <div v-if="auth.isAdmin && ticket?.status === 'pending_hitl'" class="actions hitl-actions">
      <button
        class="btn primary"
        type="button"
        :disabled="busy || prompting"
        @click="confirm('approve')"
      >
        <component :is="busy ? Loading : Check" class="icon" :class="{ spin: busy }" />
        {{ busy ? '正在登记决议' : '批准' }}
      </button>
      <button
        class="btn danger"
        type="button"
        :disabled="busy || prompting"
        @click="confirm('reject')"
      >
        <Close class="icon" /> 驳回并填写修改意见
      </button>
    </div>
    <p v-else-if="!auth.isAdmin && status === 'pending_hitl'" class="quiet">等待教务管理员审核。</p>
    <p v-else-if="auth.isAdmin && status === 'pending_hitl'" class="quiet">正在获取工单详情。</p>

    <section v-if="showReceipt && receipt" class="hitl-receipt">
      <h3>Agent 最终回执</h3>
      <SafeMarkdown
        :source="receipt.answer"
        :citation-ids="receipt.citations.map((item) => item.chunk_id)"
        enable-citations
        @citation="openReceiptSource"
      />
      <SourceList :citations="receipt.citations" @open="emit('source', $event)" />
    </section>
  </section>
</template>

<style scoped>
.hitl {
  display: grid;
  gap: 12px;
  min-width: 0;
  padding: 14px;
  border-left: 3px solid #c49a51;
}
.hitl-head {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}
.hitl-head > div {
  flex: 1;
  min-width: 0;
}
.hitl-icon {
  display: grid;
  width: 31px;
  height: 31px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 7px;
  background: #fff2df;
  color: var(--warning);
}
.hitl-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 122px), 1fr));
  gap: 7px 14px;
  margin: 0;
}
.hitl-facts dt {
  font-size: 12px;
  color: var(--muted);
}
.hitl-facts dd {
  margin: 1px 0 0;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.hitl-evidence {
  padding: 8px 11px;
  border: 1px solid var(--soft-line);
  border-radius: 8px;
  min-width: 0;
}
.hitl-evidence summary {
  cursor: pointer;
  color: var(--ink);
  font-weight: 600;
}
.hitl-evidence[open] summary {
  margin-bottom: 7px;
}
.hitl-actions {
  padding-top: 1px;
}
.review-note {
  color: var(--body);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.hitl-receipt {
  display: grid;
  gap: 8px;
  padding-top: 11px;
  border-top: 1px solid var(--line);
}
</style>
