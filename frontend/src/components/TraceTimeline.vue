<script setup lang="ts">
import {
  ArrowDown,
  Aim,
  ChatDotSquare,
  Clock,
  Connection,
  DocumentChecked,
  Finished,
  Loading,
  Timer,
} from '@element-plus/icons-vue'
import type { Component } from 'vue'
import { computed } from 'vue'
import type { TraceStep } from '../api/chat'
import type { ProgressEvent } from '../api/sse'
import { numberText, toolLabel } from '../utils/presentation'
import type { StatusValue } from '../utils/presentation'
import StatusTag from './StatusTag.vue'

const props = withDefaults(
  defineProps<{
    events?: ProgressEvent[]
    steps?: TraceStep[]
    active?: boolean
  }>(),
  { events: () => [], steps: () => [] },
)

const nodes: Record<string, string> = {
  intent_router: '意图识别与问题改写',
  planner: '任务规划',
  tool_executor: '工具执行',
  context_compressor: '压缩工具上下文',
  reflector: '复核与反思',
  hitl_gate: '人工审批',
  synthesizer: '合成回复',
}

interface LiveRow {
  title: string
  icon: Component
  detail?: string
  status?: StatusValue
  latency?: number
  args?: Record<string, unknown>
}

const liveRows = computed<LiveRow[]>(() =>
  props.events.map((event) => {
    switch (event.type) {
      case 'plan':
        if (event.data.steps[0]?.startsWith('意图识别 · ')) {
          return { title: nodes.intent_router, icon: Aim, detail: event.data.steps.join(' → ') }
        }
        return { title: '任务规划', icon: Aim, detail: event.data.steps.join(' → ') }
      case 'tool_start':
        return {
          title: '调用' + toolLabel(event.data.tool),
          icon: Connection,
          args: event.data.args,
        }
      case 'tool_end':
        return {
          title: toolLabel(event.data.tool) + '结束',
          icon: Connection,
          detail: event.data.summary,
          status: event.data.status,
          latency: event.data.latency_ms,
        }
      case 'reflect':
        return { title: '复核与反思', icon: ChatDotSquare, detail: event.data.reason }
      case 'hitl_required':
        return {
          title: '等待人工审批',
          icon: DocumentChecked,
          detail: event.data.ticket_no,
          status: 'pending_hitl',
        }
      case 'done':
        return { title: '本轮事件已结束', icon: Finished, latency: event.data.total_latency_ms }
    }
  }),
)

const groups = computed(() => {
  const result = new Map<string, TraceStep[]>()
  for (const step of props.steps) {
    const group = result.get(step.turn_id) ?? []
    group.push(step)
    result.set(step.turn_id, group)
  }
  return Array.from(result, ([id, steps]) => {
    const elapsed = steps.reduce((total, step) => total + step.latency_ms, 0)
    let cursor = 0
    return {
      id,
      elapsed,
      rows: steps.map((step) => {
        const left = (cursor / (elapsed || 1)) * 100
        cursor += step.latency_ms
        return { step, left, width: (step.latency_ms / (elapsed || 1)) * 100 }
      }),
    }
  })
})
const showLive = computed(() => props.active || (!groups.value.length && liveRows.value.length > 0))
</script>

<template>
  <details class="trace" open>
    <summary>
      <div class="trace-title"><Timer class="icon" /><strong>执行轨迹</strong></div>
      <ArrowDown class="icon fold-icon" />
    </summary>

    <div v-if="showLive && (liveRows.length || active)" class="trace-content">
      <p v-if="active" class="live-state" role="status">
        <Loading class="icon spin" />正在接收步骤
      </p>
      <ol v-if="liveRows.length" class="timeline">
        <li v-for="(row, index) in liveRows" :key="index">
          <span class="trace-node"><component :is="row.icon" class="icon" /></span>
          <div class="trace-line">
            <strong>{{ row.title }}</strong>
            <div v-if="row.status || row.latency !== undefined" class="trace-meta">
              <StatusTag v-if="row.status" :value="row.status" />
              <span v-if="row.latency !== undefined" class="mono quiet">{{
                numberText(row.latency, ' ms')
              }}</span>
            </div>
            <p v-if="row.detail" class="quiet wrap">{{ row.detail }}</p>
            <details v-if="row.args && Object.keys(row.args).length" class="trace-details">
              <summary>查看入参摘要</summary>
              <pre>{{ JSON.stringify(row.args, null, 2) }}</pre>
            </details>
          </div>
        </li>
      </ol>
    </div>

    <div v-else-if="groups.length" class="trace-content">
      <section v-for="(group, index) in groups" :key="group.id" class="trace-group">
        <p class="trace-total quiet">
          <Clock class="icon" />
          <span v-if="groups.length > 1">第 {{ index + 1 }} 轮 · </span>
          节点耗时合计 {{ numberText(group.elapsed, ' ms') }}
        </p>
        <ol class="timeline">
          <li v-for="{ step, left, width } in group.rows" :key="step.step_index">
            <span class="trace-node"
              ><component :is="step.tool_name ? Connection : Aim" class="icon"
            /></span>
            <div class="trace-line">
              <strong>{{
                step.tool_name
                  ? toolLabel(step.tool_name)
                  : (nodes[step.node_name] ?? step.node_name)
              }}</strong>
              <div class="trace-meta">
                <StatusTag :value="step.status" />
                <span class="mono quiet">{{ numberText(step.latency_ms, ' ms') }}</span>
              </div>
              <div class="latency-track" aria-hidden="true">
                <span :style="{ left: left + '%', width: width + '%' }" />
              </div>
              <p v-if="step.error_detail" class="quiet wrap">{{ step.error_detail }}</p>
              <p
                v-if="step.node_name === 'intent_router' && step.output_summary"
                class="quiet wrap"
              >
                {{ step.output_summary.intent }} · {{ step.output_summary.rewritten_query }}
              </p>
              <details class="trace-details">
                <summary>节点摘要与 Token</summary>
                <p class="quiet">
                  输入 {{ step.prompt_tokens }} · 输出 {{ step.completion_tokens }}
                </p>
                <pre v-if="step.input_summary && Object.keys(step.input_summary).length">
入参
{{ JSON.stringify(step.input_summary, null, 2) }}</pre
                >
                <pre v-if="step.output_summary && Object.keys(step.output_summary).length">
出参
{{ JSON.stringify(step.output_summary, null, 2) }}</pre
                >
              </details>
            </div>
          </li>
        </ol>
      </section>
    </div>

    <div v-else class="trace-empty quiet">
      <Clock class="icon" /> 暂无轨迹。发起问答或选择历史轮次后可查看步骤。
    </div>
  </details>
</template>

<style scoped>
.trace {
  min-width: 0;
}
.trace > summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 45px;
  gap: 12px;
  color: var(--ink);
  cursor: pointer;
  list-style: none;
}
.trace > summary::-webkit-details-marker {
  display: none;
}
.trace-title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.trace-title .icon {
  color: var(--accent);
}
.fold-icon {
  color: var(--muted);
  transition: transform 180ms;
}
.trace[open] > summary .fold-icon {
  transform: rotate(180deg);
}
.trace-content,
.trace-empty {
  border-top: 1px solid var(--line);
  padding-block: 12px;
}
.trace-empty {
  display: flex;
  gap: 7px;
  align-items: flex-start;
}
.trace-empty .icon {
  margin-top: 2px;
  color: var(--accent);
}
.timeline {
  list-style: none;
  margin: 5px 0 0;
  padding: 0;
}
.timeline li {
  position: relative;
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 9px;
  padding-bottom: 14px;
}
.timeline li:not(:last-child)::before {
  position: absolute;
  top: 23px;
  bottom: 0;
  left: 11px;
  border-left: 1px solid var(--line);
  content: '';
}
.trace-node {
  display: grid;
  width: 24px;
  height: 24px;
  place-items: center;
  border: 1px solid #e0e6fb;
  border-radius: 7px;
  color: var(--accent);
  background: #f0f3ff;
  font-size: 11px;
}
.trace-line {
  padding-top: 2px;
  min-width: 0;
}
.trace-line strong {
  color: var(--ink);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.trace-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px 8px;
  margin: 4px 0;
}
.live-state {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--accent);
}
.trace-total {
  margin-bottom: 10px;
}
.trace-group + .trace-group {
  padding-top: 10px;
  border-top: 1px solid var(--line);
}
.latency-track {
  position: relative;
  height: 5px;
  overflow: hidden;
  margin-block: 5px;
  border-radius: 4px;
  background: #edf0f8;
}
.latency-track span {
  position: absolute;
  inset-block: 0;
  min-width: 2px;
  border-radius: 4px;
  background: #6e80d4;
}
.trace-details {
  margin-top: 5px;
  font-size: 12px;
  color: var(--muted);
}
.trace-details summary {
  cursor: pointer;
}
.trace-details pre {
  margin: 4px 0 0;
  padding: 6px;
  background: var(--canvas);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
