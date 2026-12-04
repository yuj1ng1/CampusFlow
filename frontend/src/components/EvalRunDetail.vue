<script setup lang="ts">
import { Document, Link, Warning } from '@element-plus/icons-vue'
import type { RunDetail } from '../api/eval'
import { categoryLabel, measureText, strategyLabel } from '../utils/evaluation'
import { numberText, toolLabel } from '../utils/presentation'
import SafeMarkdown from './SafeMarkdown.vue'
import StatusTag from './StatusTag.vue'

defineProps<{ run: RunDetail }>()

function observed(value: boolean | null, positive: string, negative: string): string {
  if (value === null) return '未测'
  return value ? positive : negative
}
</script>

<template>
  <div class="stack">
    <header class="section-heading">
      <div>
        <h2 class="wrap">{{ run.run_name }}</h2>
        <p>
          {{ strategyLabel(run.strategy_tag) }} · {{ run.finished_cases }} /
          {{ run.dataset_size }} 题已处理 · {{ run.failed_cases }} 题失败
        </p>
      </div>
      <StatusTag :value="run.status" />
    </header>
    <p v-if="run.batch_error" class="alert" role="alert">
      <Warning class="icon" />{{ run.batch_error }}
    </p>
    <div v-if="!run.results.length" class="empty"><Document class="icon" />暂无逐题记录</div>
    <details v-for="item in run.results" :key="item.case_id" class="case surface">
      <summary>
        <strong class="mono">{{ item.case_id }}</strong>
        <span>{{ categoryLabel(item.category) }}</span>
        <strong class="question-title wrap">{{ item.question }}</strong>
        <StatusTag v-if="item.case_status === 'failed'" value="failed" />
        <StatusTag v-else-if="item.case_status === 'completed'" value="completed" />
        <StatusTag v-else-if="item.case_status === 'queued'" value="pending" />
      </summary>
      <div class="case-body stack">
        <div v-if="item.error_code" class="alert" role="status">
          <Warning class="icon" />{{ item.error_code }}
        </div>
        <div class="answer-columns">
          <section>
            <h3>参考答案</h3>
            <SafeMarkdown :source="item.expected_answer" />
          </section>
          <section>
            <h3>实际答案</h3>
            <SafeMarkdown v-if="item.actual_answer !== null" :source="item.actual_answer" />
            <p v-else class="quiet">未提供答案</p>
          </section>
        </div>
        <dl class="case-metrics">
          <div>
            <dt>检索命中</dt>
            <dd>{{ observed(item.hit_recall, '命中', '未命中') }}</dd>
          </div>
          <div>
            <dt>工具匹配</dt>
            <dd>{{ observed(item.tool_matched, '匹配', '未匹配') }}</dd>
          </div>
          <div>
            <dt>SQL 执行</dt>
            <dd>{{ observed(item.sql_succeeded, '成功', '未成功') }}</dd>
          </div>
          <div>
            <dt>安全拦截</dt>
            <dd>{{ observed(item.guardrail_blocked, '已拦截', '未拦截') }}</dd>
          </div>
          <div>
            <dt>裁判分数</dt>
            <dd>{{ measureText('judge_score', item.judge_score) }}</dd>
          </div>
          <div>
            <dt>耗时</dt>
            <dd>{{ numberText(item.latency_ms, ' ms') }}</dd>
          </div>
          <div>
            <dt>Token</dt>
            <dd>{{ numberText(item.total_tokens) }}</dd>
          </div>
        </dl>
        <section>
          <h3>裁判理由</h3>
          <p class="plain">{{ item.judge_reason ?? '—' }}</p>
        </section>
        <section v-if="item.expected_tools.length || item.tool_calls.length">
          <h3>工具记录</h3>
          <p class="quiet">预期 {{ item.expected_tools.map(toolLabel).join(' → ') || '—' }}</p>
          <p class="quiet">
            实际
            {{
              item.tool_calls
                .map(([tool, status]) => toolLabel(tool) + '（' + status + '）')
                .join(' → ') || '—'
            }}
          </p>
        </section>
        <section v-if="item.sources.length || item.retrieved_chunk_ids.length" class="stack">
          <h3><Link class="icon" /> 检索来源</h3>
          <p class="quiet wrap">切块 {{ item.retrieved_chunk_ids.join('、') || '—' }}</p>
          <article v-for="source in item.sources" :key="source.id" class="case-source">
            <strong class="wrap">{{ source.title }}</strong>
            <p class="quiet">
              {{ source.section }} {{ source.pages.filter((page) => page !== null).join('、') }}
            </p>
            <SafeMarkdown :source="source.snippet" />
          </article>
        </section>
      </div>
    </details>
  </div>
</template>

<style scoped>
.case {
  min-width: 0;
}
.case summary {
  position: relative;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  align-items: center;
  padding: 10px 12px 10px 26px;
  cursor: pointer;
  color: var(--muted);
}
.case summary::before {
  position: absolute;
  left: 11px;
  color: var(--accent);
  content: '›';
}
.case[open] summary::before {
  transform: rotate(90deg);
}
.question-title {
  min-width: 140px;
  flex: 1;
  color: var(--ink);
}
.case-body {
  border-top: 1px solid var(--soft-line);
  padding: 13px;
}
.answer-columns {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
}
.answer-columns section {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--canvas);
  padding: 8px 10px;
}
.answer-columns h3 {
  margin-bottom: 6px;
}
.case-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(80px, 1fr));
  gap: 6px;
  margin: 0;
}
.case-metrics div {
  padding: 6px;
  border-radius: 6px;
  background: var(--canvas);
}
.case-metrics dt {
  color: var(--muted);
  font-size: 12px;
}
.case-metrics dd {
  margin: 0;
  color: var(--ink);
}
.plain {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.case-source {
  padding-left: 9px;
  border-left: 3px solid #dbe1f7;
}
@media (max-width: 600px) {
  .answer-columns {
    grid-template-columns: 1fr;
  }
}
</style>
