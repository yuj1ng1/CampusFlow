<script setup lang="ts">
import {
  ArrowRight,
  ChatDotRound,
  CircleClose,
  Collection,
  Connection,
  DocumentChecked,
  Expand,
  Files,
  Fold,
  Loading,
  Lock,
  Plus,
  Position,
  Refresh,
  Search,
  Tickets,
  Timer,
  User,
  Warning,
} from '@element-plus/icons-vue'
import { ElDrawer } from 'element-plus'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import type { Citation } from '../api/chat'
import type { DecisionReceipt, Ticket } from '../api/tickets'
import CitationDrawer from '../components/CitationDrawer.vue'
import HitlConfirmCard from '../components/HitlConfirmCard.vue'
import SafeMarkdown from '../components/SafeMarkdown.vue'
import SourceList from '../components/SourceList.vue'
import StatusTag from '../components/StatusTag.vue'
import TraceTimeline from '../components/TraceTimeline.vue'
import { useAuthStore } from '../stores/auth'
import { useChatStore } from '../stores/chat'
import type { ConversationTurn } from '../stores/chat'
import { useTicketStore } from '../stores/ticket'
import type { CitationTarget } from '../utils/citations'
import { referencedChunks } from '../utils/citations'
import { displayTime, numberText, ticketTypes, turnIdFromTicket } from '../utils/presentation'
import { usePolling } from '../utils/usePolling'

const auth = useAuthStore()
const chat = useChatStore()
const tickets = useTicketStore()
const draft = ref('')
const composer = ref<HTMLTextAreaElement>()
const scroll = ref<HTMLElement>()
const follow = ref(true)
const traceOpen = ref(true)
const historyOpen = ref(false)
const myTickets = ref(false)
const citationsOpen = ref(false)
const citationTarget = ref<CitationTarget | null>(null)
const focusedTurn = ref('')

const starters = computed(() => [
  {
    icon: Collection,
    title: '奖学金评定',
    text: '计算机专业评一等奖学金的综测排名和创新学分要求是什么？表格里省级一等奖加几分？',
  },
  {
    icon: Connection,
    title: '补考与评奖',
    text: '大三有一门必修课补考通过，还能评校级优秀学生奖学金吗？',
  },
  {
    icon: DocumentChecked,
    title: '奖学金预审',
    text: auth.isAdmin
      ? '核查学号 20230102 是否符合一等奖学金申报条件，符合就提交预审单。'
      : '核对我是否符合一等奖学金申报条件，符合就提交预审单。',
  },
  { icon: Lock, title: '学业查询权限', text: '我可以查询其他同学的课程成绩吗？' },
  {
    icon: Files,
    title: '公告与旧规对比',
    text: '请读取以下公开教务通知，并与旧版补考规定比较：\n',
  },
])

const currentStatus = computed(() => chat.selectedSession?.status)
const canSend = computed(
  () =>
    !chat.streaming && currentStatus.value !== 'running' && currentStatus.value !== 'waiting_hitl',
)
const placeholder = computed(() => {
  if (currentStatus.value === 'waiting_hitl') return '本会话等待人工审批后可继续提问'
  if (!canSend.value) return '当前有轮次正在处理'
  return '输入教务问题…'
})
const activeTrace = computed(() => (chat.selectedId ? chat.traces[chat.selectedId] : undefined))
const traceError = computed(() => (chat.selectedId ? chat.traceErrors[chat.selectedId] : ''))
const lastTurn = computed(() => chat.turns.at(-1))
const tracedTurn = computed(
  () => chat.turns.find((turn) => turn.id === focusedTurn.value) ?? lastTurn.value,
)
const steps = computed(() => {
  const id = tracedTurn.value?.id
  return id ? (activeTrace.value?.steps.filter((step) => step.turn_id === id) ?? []) : []
})
const traceIsLive = computed(() => chat.streamingHere && tracedTurn.value?.id === chat.activeTurnId)
const stats = computed(() => {
  const live = tracedTurn.value?.stats
  // 人工决议恢复后包含新增节点，回放口径统一采用当前已保存的步骤。
  const resumed = steps.value.some(
    (step) => step.node_name === 'hitl_gate' && step.status === 'success',
  )
  if (live && !resumed) return { ...live, label: '本轮总耗时' }
  if (!steps.value.length) return null
  return {
    label: '节点耗时合计',
    total_latency_ms: steps.value.reduce((sum, step) => sum + step.latency_ms, 0),
    prompt_tokens: steps.value.reduce((sum, step) => sum + step.prompt_tokens, 0),
    completion_tokens: steps.value.reduce((sum, step) => sum + step.completion_tokens, 0),
  }
})

function ticketFor(turn: ConversationTurn): Ticket | undefined {
  return tickets.items.find(
    (ticket) =>
      ticket.session_id === chat.selectedId &&
      (ticket.id === turn.pending?.ticket_id || turnIdFromTicket(ticket.ticket_no) === turn.id),
  )
}

function select(id: string | null): void {
  chat.selectSession(id)
  draft.value = ''
  focusedTurn.value = ''
  historyOpen.value = false
  follow.value = true
}

function fill(text: string): void {
  draft.value = text
  composer.value?.focus()
}

async function submit(): Promise<void> {
  const text = draft.value.trim()
  if (!text || !canSend.value) return
  draft.value = ''
  focusedTurn.value = ''
  follow.value = true
  await chat.ask(text)
  if (chat.turns.at(-1)?.pending) await tickets.refresh()
}

function composerKey(event: KeyboardEvent): void {
  if (event.isComposing || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return
  event.preventDefault()
  void submit()
}

function openSource(target: CitationTarget): void {
  citationTarget.value = target
  citationsOpen.value = true
}

function openInline(chunkId: number, sources: Citation[]): void {
  const citation = sources.find((item) => item.chunk_id === chunkId)
  openSource(citation ? { citation } : { chunkId })
}

function settle(ticket: Ticket, receipt: DecisionReceipt): void {
  chat.applyReceipt(ticket, receipt)
  follow.value = true
}

function showTurnTrace(turnId: string): void {
  focusedTurn.value = turnId
  traceOpen.value = true
}

async function refreshSelected(): Promise<void> {
  const id = chat.selectedId
  await Promise.all([
    chat.refreshSessions(),
    tickets.refresh(),
    id ? chat.loadTrace(id) : Promise.resolve(),
  ])
}

function showMyTickets(): void {
  myTickets.value = true
  historyOpen.value = false
  void tickets.refresh()
}

function updateFollow(): void {
  const box = scroll.value
  if (box) follow.value = box.scrollHeight - box.clientHeight - box.scrollTop < 90
}

watch(
  () => chat.selectedId,
  () => {
    follow.value = true
  },
)
watch(
  [lastTurn, () => tickets.items],
  async () => {
    if (!follow.value) return
    await nextTick()
    if (scroll.value) scroll.value.scrollTop = scroll.value.scrollHeight
  },
  { flush: 'post' },
)

onMounted(refreshSelected)
usePolling(
  () =>
    !chat.streamingHere &&
    (currentStatus.value === 'running' || currentStatus.value === 'waiting_hitl'),
  refreshSelected,
)
</script>

<template>
  <div class="chat-layout surface" :class="{ 'hide-trace': !traceOpen }">
    <aside class="sessions" :class="{ 'history-open': historyOpen }" aria-label="会话栏">
      <div class="history-head">
        <h2>会话</h2>
        <button
          class="btn icon-btn"
          type="button"
          title="刷新历史"
          aria-label="刷新历史"
          @click="refreshSelected"
        >
          <Refresh class="icon" />
        </button>
      </div>
      <button
        class="btn primary new-chat"
        type="button"
        :disabled="chat.streaming && !chat.selectedId"
        @click="select(null)"
      >
        <Plus class="icon" /> 新建对话
      </button>
      <div class="history-list">
        <h3>历史会话</h3>
        <p v-if="chat.historyError" class="alert" role="alert">
          <Warning class="icon" />{{ chat.historyError }}
        </p>
        <p v-else-if="chat.loadingHistory && !chat.sessions.length" class="quiet" role="status">
          <Loading class="icon spin" /> 正在读取
        </p>
        <p v-else-if="!chat.sessions.length" class="quiet">暂无历史会话</p>
        <button
          v-for="session in chat.sessions"
          :key="session.session_id"
          type="button"
          class="session"
          :class="{ selected: session.session_id === chat.selectedId }"
          :aria-pressed="session.session_id === chat.selectedId"
          @click="select(session.session_id)"
        >
          <ChatDotRound class="icon" />
          <span>
            <strong :title="session.title">{{ session.title }}</strong>
            <small>{{ displayTime(session.updated_at) }}</small>
          </span>
        </button>
      </div>
      <button v-if="!auth.isAdmin" class="btn ticket-shortcut" type="button" @click="showMyTickets">
        <Tickets class="icon" /> 我的申请进度 <ArrowRight class="icon" />
      </button>
    </aside>

    <section class="conversation" aria-label="教务对话">
      <header class="conversation-header">
        <button
          class="btn icon-btn history-toggle"
          type="button"
          aria-label="切换会话列表"
          :aria-expanded="historyOpen"
          @click="historyOpen = !historyOpen"
        >
          <component :is="historyOpen ? Fold : Expand" class="icon" />
        </button>
        <div class="conversation-title">
          <h1 :title="chat.selectedSession?.title">
            {{ chat.selectedSession?.title ?? '教务问答' }}
          </h1>
          <StatusTag v-if="currentStatus && currentStatus !== 'idle'" :value="currentStatus" />
        </div>
        <button
          class="btn ghost trace-toggle"
          type="button"
          :aria-expanded="traceOpen"
          @click="traceOpen = !traceOpen"
        >
          <Timer class="icon" /> 轨迹
        </button>
      </header>

      <div ref="scroll" class="messages" @scroll.passive="updateFollow">
        <div v-if="!chat.turns.length" class="start-panel">
          <span class="start-icon"><ChatDotRound class="icon" /></span>
          <h2>想查询什么教务问题？</h2>
          <p>可查询制度条款、核对学业条件，或跟进预审结果。</p>
          <div class="starters">
            <button
              v-for="starter in starters"
              :key="starter.title"
              type="button"
              @click="fill(starter.text)"
            >
              <span class="starter-icon"><component :is="starter.icon" class="icon" /></span>
              <span>
                <strong>{{ starter.title }}</strong>
                <small>{{ starter.text.trimEnd() }}</small>
              </span>
              <ArrowRight class="starter-arrow icon" />
            </button>
          </div>
        </div>
        <div v-else class="turns">
          <article
            v-for="(turn, index) in chat.turns"
            :key="turn.id"
            class="turn"
            :aria-label="'第 ' + (index + 1) + ' 轮'"
          >
            <div v-if="turn.question" class="question">
              <span class="message-icon"><User class="icon" /></span>
              <div>
                <p class="message-author">我</p>
                <p class="question-text">{{ turn.question }}</p>
              </div>
            </div>
            <div
              v-if="
                turn.answer ||
                turn.pending ||
                turn.notice ||
                ticketFor(turn) ||
                chat.activeTurnId === turn.id
              "
              class="answer"
            >
              <span class="message-icon"><ChatDotRound class="icon" /></span>
              <div class="answer-content">
                <div class="answer-head">
                  <p class="message-author">教务助手</p>
                  <button
                    v-if="turn.id !== 'draft'"
                    class="btn ghost compact"
                    type="button"
                    @click="showTurnTrace(turn.id)"
                  >
                    <Timer class="icon" /> 本轮轨迹
                  </button>
                </div>
                <p v-if="turn.notice" class="alert warning" role="status">
                  <Warning class="icon" />{{ turn.notice }}
                </p>
                <HitlConfirmCard
                  v-if="ticketFor(turn) || turn.pending"
                  :ticket="ticketFor(turn)"
                  :pending="turn.pending"
                  @settled="settle"
                  @source="openSource"
                />
                <div
                  v-if="turn.pending && !ticketFor(turn) && tickets.listError"
                  class="alert"
                  role="alert"
                >
                  <Warning class="icon" /> {{ tickets.listError }}
                  <button class="btn compact" type="button" @click="tickets.refresh()">
                    <Refresh class="icon" /> 重试读取工单
                  </button>
                </div>
                <SafeMarkdown
                  v-if="turn.answer"
                  :source="turn.answer"
                  enable-citations
                  :citation-ids="turn.citations.map((item) => item.chunk_id)"
                  @citation="openInline($event, turn.citations)"
                />
                <p v-if="chat.activeTurnId === turn.id" class="quiet" role="status">
                  <Loading class="icon spin" /> {{ turn.answer ? '正在生成回复' : '正在处理问题' }}
                </p>
                <SourceList
                  :citations="turn.citations"
                  :chunk-ids="referencedChunks(turn.answer)"
                  @open="openSource"
                />
              </div>
            </div>
          </article>
        </div>
      </div>

      <form class="composer-area" aria-label="发送教务问题" @submit.prevent="submit">
        <div class="composer">
          <Search class="composer-icon icon" />
          <textarea
            ref="composer"
            v-model="draft"
            aria-label="教务问题"
            :placeholder="placeholder"
            :disabled="!canSend"
            rows="2"
            maxlength="4000"
            @keydown.enter="composerKey"
          />
          <button v-if="chat.streamingHere" type="button" class="btn compact" @click="chat.stop">
            <CircleClose class="icon" /> 停止接收
          </button>
          <button
            v-else
            type="submit"
            class="btn primary compact"
            :disabled="!canSend || !draft.trim()"
          >
            <Position class="icon" /> 发送
          </button>
        </div>
        <p class="quiet composer-hint">
          Enter 发送，Shift + Enter 换行 <span v-if="draft">{{ draft.length }} / 4000</span>
        </p>
      </form>
    </section>

    <aside v-show="traceOpen" class="trace-sidebar" aria-label="执行轨迹和本轮统计">
      <label v-if="chat.turns.length > 1" class="field trace-choice">
        <span class="quiet">查看轮次</span>
        <select v-model="focusedTurn">
          <option value="">最近一轮</option>
          <option v-for="(turn, index) in chat.turns" :key="turn.id" :value="turn.id">
            第 {{ index + 1 }} 轮
          </option>
        </select>
      </label>
      <TraceTimeline :active="traceIsLive" :events="tracedTurn?.events" :steps="steps" />
      <p v-if="traceError" class="alert" role="alert">
        <Warning class="icon" /> {{ traceError }}
        <button class="btn compact" type="button" aria-label="重试轨迹" @click="refreshSelected">
          <Refresh class="icon" />
        </button>
      </p>
      <dl v-if="stats" class="turn-stats">
        <div>
          <dt>{{ stats.label }}</dt>
          <dd>{{ numberText(stats.total_latency_ms, ' ms') }}</dd>
        </div>
        <div>
          <dt>Prompt Token</dt>
          <dd>{{ numberText(stats.prompt_tokens) }}</dd>
        </div>
        <div>
          <dt>Completion Token</dt>
          <dd>{{ numberText(stats.completion_tokens) }}</dd>
        </div>
      </dl>
    </aside>

    <ElDrawer
      v-model="myTickets"
      class="drawer"
      append-to-body
      size="min(560px, 100vw)"
      title="我的申请进度"
    >
      <div v-if="tickets.listError" class="alert" role="alert">
        <Warning class="icon" /> {{ tickets.listError }}
        <button class="btn compact" type="button" @click="tickets.refresh()">
          <Refresh class="icon" /> 重试
        </button>
      </div>
      <p v-else-if="tickets.loading && !tickets.items.length" class="empty" role="status">
        <Loading class="icon spin" /> 正在读取申请
      </p>
      <p v-else-if="!tickets.items.length" class="empty"><Tickets class="icon" /> 暂无申请工单</p>
      <div v-else class="stack">
        <article v-for="ticket in tickets.items" :key="ticket.id" class="surface panel-pad">
          <div class="section-heading">
            <h3>{{ ticketTypes[ticket.ticket_type] }}</h3>
            <StatusTag :value="ticket.status" />
          </div>
          <p class="mono wrap">{{ ticket.ticket_no }}</p>
          <p class="muted">{{ ticket.agent_conclusion }}</p>
          <p v-if="ticket.review_comment" class="wrap">{{ ticket.review_comment }}</p>
          <p class="quiet">{{ displayTime(ticket.created_at) }}</p>
        </article>
      </div>
    </ElDrawer>
    <CitationDrawer v-model:open="citationsOpen" :target="citationTarget" />
  </div>
</template>

<style scoped>
.chat-layout {
  display: grid;
  grid-template-columns: minmax(186px, 224px) minmax(0, 1fr) minmax(248px, 295px);
  min-height: 565px;
  height: calc(100dvh - var(--topbar-height) - 38px);
  width: min(calc(100% - 38px), 1540px);
  margin: 19px auto;
}
.chat-layout.hide-trace {
  grid-template-columns: minmax(186px, 224px) minmax(0, 1fr);
}
.sessions {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  padding: 15px 12px;
  background: #fafbfe;
  border-right: 1px solid var(--line);
  border-radius: var(--radius) 0 0 var(--radius);
}
.history-head {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: space-between;
  padding-left: 4px;
  margin-bottom: 8px;
}
.history-head h2 {
  font-size: 15px;
}
.new-chat {
  width: 100%;
}
.history-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 16px;
  padding: 2px;
}
.history-list h3 {
  margin: 0 0 8px 3px;
  font-size: 12px;
  color: var(--muted);
}
.history-list > p {
  padding-inline: 4px;
}
.session {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  width: 100%;
  margin-bottom: 3px;
  padding: 8px;
  text-align: left;
  color: var(--muted);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 7px;
}
.session > .icon {
  margin-top: 3px;
}
.session > span {
  min-width: 0;
}
.session strong {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.session small {
  display: block;
  font-size: 11px;
}
.session:hover,
.session.selected {
  border-color: #e1e6fa;
  color: var(--accent);
  background: #eff2fd;
}
.ticket-shortcut {
  margin-top: 10px;
  white-space: nowrap;
  font-size: 12px;
}
.ticket-shortcut .icon:last-child {
  margin-left: auto;
}
.conversation {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  min-width: 0;
  min-height: 0;
}
.conversation-header {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 64px;
  padding: 11px 20px;
  border-bottom: 1px solid var(--line);
}
.conversation-title {
  display: flex;
  align-items: center;
  gap: 9px;
  flex: 1;
  min-width: 0;
}
.conversation-title h1 {
  font-size: 18px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.history-toggle {
  display: none;
}
.trace-toggle {
  flex: 0 0 auto;
}
.messages {
  overflow-y: auto;
  overflow-x: hidden;
  min-width: 0;
  padding: 18px clamp(15px, 3vw, 39px);
}
.start-panel {
  width: min(100%, 650px);
  margin: clamp(23px, 7vh, 78px) auto 24px;
}
.start-icon {
  display: grid;
  place-items: center;
  width: 43px;
  height: 43px;
  margin-bottom: 14px;
  border-radius: 11px;
  background: var(--tint);
  color: var(--accent);
}
.start-icon .icon {
  font-size: 22px;
}
.start-panel h2 {
  font-size: clamp(23px, 2.4vw, 31px);
  letter-spacing: -0.035em;
}
.start-panel > p {
  margin-top: 5px;
  color: var(--muted);
}
.starters {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
  margin-top: 20px;
}
.starters button {
  display: grid;
  grid-template-columns: 29px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: start;
  min-height: 66px;
  padding: 9px;
  background: white;
  border: 1px solid var(--line);
  border-radius: 9px;
  color: var(--ink);
  text-align: left;
  transition:
    background-color 180ms,
    border-color 180ms;
}
.starters button:hover {
  background: #f7f8ff;
  border-color: #bfcaf3;
}
.starters strong {
  display: block;
  font-size: 13px;
}
.starters small {
  display: block;
  color: var(--muted);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.starter-icon {
  display: grid;
  place-items: center;
  border-radius: 7px;
  width: 27px;
  height: 27px;
  color: var(--accent);
  background: var(--tint);
}
.starter-arrow {
  margin-top: 5px;
  color: var(--muted);
  font-size: 11px;
}
.turns {
  max-width: 820px;
  margin-inline: auto;
}
.turn {
  display: grid;
  gap: 14px;
  padding: 4px 0 20px;
}
.turn + .turn {
  padding-top: 16px;
  border-top: 1px solid var(--soft-line);
}
.question,
.answer {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 9px;
  min-width: 0;
}
.message-icon {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: #ecf0fe;
  color: var(--accent);
}
.question .message-icon {
  color: var(--muted);
  background: #f0f3f9;
}
.message-author {
  color: var(--ink);
  font-size: 13px;
  font-weight: 650;
}
.question-text {
  display: inline-block;
  padding: 7px 10px;
  background: var(--canvas);
  border-radius: 8px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.answer-content {
  display: grid;
  gap: 8px;
  min-width: 0;
}
.answer-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.composer-area {
  width: min(100%, 895px);
  margin-inline: auto;
  padding: 10px 20px 13px;
}
.composer {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 8px;
  align-items: end;
  border: 1px solid #ccd6ed;
  border-radius: 10px;
  padding: 9px;
  box-shadow: 0 2px 7px #25385a0c;
}
.composer:focus-within {
  border-color: #8393e3;
}
.composer-icon {
  align-self: start;
  margin: 7px 3px;
  color: var(--muted);
}
.composer textarea {
  width: 100%;
  min-height: 38px;
  max-height: 145px;
  padding: 3px;
  border: 0;
  color: var(--ink);
  background: transparent;
  outline: none;
  resize: vertical;
}
.composer-hint {
  display: flex;
  justify-content: space-between;
  gap: 6px;
  padding: 5px 1px 0;
}
.trace-sidebar {
  overflow-y: auto;
  min-height: 0;
  padding: 9px 14px;
  border-left: 1px solid var(--line);
  background: #fafbfe;
  border-radius: 0 var(--radius) var(--radius) 0;
}
.trace-choice {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  padding-block: 7px;
}
.trace-choice select {
  min-height: 32px;
  padding: 3px 7px;
}
.turn-stats {
  margin: 5px 0;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: white;
}
.turn-stats div {
  display: flex;
  justify-content: space-between;
  gap: 7px;
  font-size: 12px;
}
.turn-stats dt {
  color: var(--muted);
}
.turn-stats dd {
  margin: 0;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
}
@media (max-width: 1150px) {
  .chat-layout,
  .chat-layout.hide-trace {
    grid-template-columns: minmax(185px, 210px) minmax(0, 1fr);
    height: auto;
    min-height: 0;
  }
  .conversation {
    min-height: min(690px, 85dvh);
    grid-template-rows: auto minmax(400px, auto) auto;
  }
  .messages {
    max-height: 70dvh;
  }
  .trace-sidebar {
    grid-column: 1 / -1;
    border-left: 0;
    border-top: 1px solid var(--line);
    border-radius: 0 0 var(--radius) var(--radius);
    max-height: 66dvh;
  }
}
@media (max-width: 760px) {
  .chat-layout,
  .chat-layout.hide-trace {
    grid-template-columns: minmax(0, 1fr);
    width: calc(100% - 24px);
    margin: 12px auto;
  }
  .sessions {
    display: none;
    border-right: 0;
    border-radius: var(--radius) var(--radius) 0 0;
    border-bottom: 1px solid var(--line);
  }
  .sessions.history-open {
    display: flex;
  }
  .history-list {
    max-height: 185px;
  }
  .history-toggle {
    display: inline-flex;
  }
  .conversation-header {
    min-height: 51px;
    padding: 7px 8px;
  }
  .start-panel {
    margin-top: 14px;
  }
  .starters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .composer-area {
    padding: 9px 9px 10px;
  }
  .messages {
    padding: 12px;
  }
  .turn-stats {
    max-width: 450px;
  }
}
@media (max-width: 480px) {
  .starters {
    grid-template-columns: 1fr;
    gap: 7px;
  }
  .starters button {
    min-height: 53px;
  }
}
</style>
