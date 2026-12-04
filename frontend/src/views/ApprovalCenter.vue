<script setup lang="ts">
import {
  ChatDotRound,
  Clock,
  DocumentChecked,
  Files,
  Loading,
  Refresh,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ElDrawer } from 'element-plus'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { readTrace } from '../api/chat'
import type { TraceResponse } from '../api/chat'
import { errorText } from '../api/http'
import type { DecisionReceipt, Ticket, TicketStatus } from '../api/tickets'
import CitationDrawer from '../components/CitationDrawer.vue'
import HitlConfirmCard from '../components/HitlConfirmCard.vue'
import SafeMarkdown from '../components/SafeMarkdown.vue'
import SourceList from '../components/SourceList.vue'
import StatusTag from '../components/StatusTag.vue'
import TraceTimeline from '../components/TraceTimeline.vue'
import { useChatStore } from '../stores/chat'
import { useTicketStore } from '../stores/ticket'
import type { CitationTarget } from '../utils/citations'
import { referencedChunks } from '../utils/citations'
import { displayTime, statuses, ticketTypes } from '../utils/presentation'

const tickets = useTicketStore()
const chat = useChatStore()
const filter = ref<TicketStatus | 'all'>('all')
const filters = ['all', 'pending_hitl', 'approved', 'rejected'] as const
const selectedId = ref<number | null>(null)
const trace = ref<TraceResponse | null>(null)
const loadingTrace = ref(false)
const traceError = ref('')
const source = ref<CitationTarget | null>(null)
const sourceOpen = ref(false)
let traceRequest: AbortController | undefined

const selected = computed(() => tickets.items.find((ticket) => ticket.id === selectedId.value))
const shown = computed(() =>
  filter.value === 'all'
    ? tickets.items
    : tickets.items.filter((ticket) => ticket.status === filter.value),
)

async function loadTrace(keepCurrent = false): Promise<void> {
  traceRequest?.abort()
  if (!keepCurrent) trace.value = null
  traceError.value = ''
  loadingTrace.value = false
  const sessionId = selected.value?.session_id
  if (!sessionId) return
  const request = new AbortController()
  traceRequest = request
  loadingTrace.value = true
  try {
    const result = await readTrace(sessionId, true, request.signal)
    if (!request.signal.aborted) trace.value = result
  } catch (error) {
    if (!request.signal.aborted) traceError.value = errorText(error)
  } finally {
    if (!request.signal.aborted) loadingTrace.value = false
  }
}

function openSource(target: CitationTarget): void {
  source.value = target
  sourceOpen.value = true
}

function settle(ticket: Ticket, receipt: DecisionReceipt): void {
  chat.applyReceipt(ticket, receipt)
  void loadTrace(true)
}

onMounted(tickets.refresh)
onUnmounted(() => traceRequest?.abort())
watch(selectedId, () => void loadTrace())
</script>

<template>
  <div class="page">
    <header class="page-heading">
      <div>
        <h1>审批中心</h1>
        <p>核对预审依据、原文与会话，登记人工审批决议。</p>
      </div>
      <button class="btn" type="button" :disabled="tickets.loading" @click="tickets.refresh()">
        <component
          :is="tickets.loading ? Loading : Refresh"
          class="icon"
          :class="{ spin: tickets.loading }"
        />
        刷新工单
      </button>
    </header>

    <section class="surface approval-table" aria-label="人工预审工单列表">
      <div class="section-heading panel-pad approval-controls">
        <div class="actions filter-tabs" role="group" aria-label="工单状态筛选">
          <button
            v-for="item in filters"
            :key="item"
            class="btn compact"
            type="button"
            :class="{ 'tab-active': filter === item }"
            :aria-pressed="filter === item"
            @click="filter = item"
          >
            <component :is="item === 'all' ? Files : statuses[item].icon" class="icon" />
            {{ item === 'all' ? '全部' : statuses[item].label }}
          </button>
        </div>
        <span class="quiet">{{ shown.length }} 张工单</span>
      </div>
      <p v-if="tickets.listError" class="alert approval-error" role="alert">
        <Warning class="icon" /> {{ tickets.listError }}
      </p>
      <div v-if="shown.length" class="table-wrap" tabindex="0" aria-label="预审工单">
        <table class="data-table">
          <thead>
            <tr>
              <th scope="col">工单号</th>
              <th scope="col">申请学号</th>
              <th scope="col">申报类型</th>
              <th scope="col">Agent 结论</th>
              <th scope="col">状态</th>
              <th scope="col">审批意见</th>
              <th scope="col">创建时间</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="ticket in shown" :key="ticket.id">
              <td class="mono ticket-number">
                <button class="text-link wrap" type="button" @click="selectedId = ticket.id">
                  {{ ticket.ticket_no }}
                </button>
              </td>
              <td class="mono nowrap">{{ ticket.student_no }}</td>
              <td class="nowrap">{{ ticketTypes[ticket.ticket_type] }}</td>
              <td class="wrap">{{ ticket.agent_conclusion }}</td>
              <td><StatusTag :value="ticket.status" /></td>
              <td class="review-cell wrap">{{ ticket.review_comment || '—' }}</td>
              <td class="nowrap">{{ displayTime(ticket.created_at) }}</td>
              <td>
                <button
                  class="btn ghost compact nowrap"
                  type="button"
                  @click="selectedId = ticket.id"
                >
                  <View class="icon" /> 详情
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="tickets.loading" class="empty" role="status">
        <Loading class="icon spin" /> 正在读取工单
      </div>
      <div v-else-if="!tickets.listError" class="empty">
        <DocumentChecked class="icon" /><strong>{{
          filter === 'all' ? '暂无预审工单' : '此状态暂无工单'
        }}</strong>
        <p v-if="filter === 'all'">教务问答中的预审申请进入人工环节后会显示在这里。</p>
      </div>
    </section>

    <ElDrawer
      class="drawer"
      append-to-body
      size="min(740px, 100vw)"
      :model-value="selectedId !== null"
      title="工单详情"
      @update:model-value="!$event && (selectedId = null)"
    >
      <div v-if="selected" class="stack">
        <HitlConfirmCard :ticket="selected" show-receipt @settled="settle" @source="openSource" />
        <div class="quiet">
          <Clock class="icon" /> 创建于 {{ displayTime(selected.created_at) }}
        </div>
        <section v-if="traceError" class="alert" role="alert">
          <Warning class="icon" />{{ traceError }}
          <button class="btn compact" type="button" @click="loadTrace()">
            <Refresh class="icon" /> 重试
          </button>
        </section>
        <p v-if="loadingTrace" class="quiet" role="status">
          <Loading class="icon spin" /> 正在读取关联会话
        </p>
        <section v-if="trace" class="surface panel-pad">
          <h2 class="detail-heading"><ChatDotRound class="icon" /> 关联会话</h2>
          <p v-if="!trace.messages?.length" class="quiet">暂无对话消息</p>
          <article
            v-for="message in trace.messages ?? []"
            :key="message.turn_id + ':' + message.role"
            class="detail-message"
          >
            <strong>{{ message.role === 'user' ? '申请人提问' : '教务助手回复' }}</strong>
            <p v-if="message.role === 'user'" class="plain-message">{{ message.content }}</p>
            <template v-else>
              <SafeMarkdown
                :source="message.content"
                enable-citations
                @citation="openSource({ chunkId: $event })"
              />
              <SourceList :chunk-ids="referencedChunks(message.content)" @open="openSource" />
            </template>
          </article>
        </section>
        <section v-if="trace" class="surface panel-pad">
          <TraceTimeline :steps="trace.steps" />
        </section>
      </div>
    </ElDrawer>
    <CitationDrawer v-model:open="sourceOpen" :target="source" />
  </div>
</template>

<style scoped>
.approval-controls {
  margin-bottom: 0;
}
.approval-table table {
  min-width: 830px;
}
.ticket-number {
  min-width: 166px;
  max-width: 220px;
}
.review-cell {
  max-width: 260px;
  min-width: 90px;
}
.approval-error {
  margin: 0 14px 12px;
}
.filter-tabs button.tab-active {
  color: var(--accent);
  border-color: #cfd8fa;
  background: var(--tint);
}
.detail-heading {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 9px;
}
.detail-heading .icon {
  color: var(--accent);
}
.detail-message {
  display: grid;
  min-width: 0;
  gap: 6px;
  padding-block: 8px;
  border-top: 1px solid var(--soft-line);
}
.detail-message > strong {
  color: var(--ink);
}
.plain-message {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
