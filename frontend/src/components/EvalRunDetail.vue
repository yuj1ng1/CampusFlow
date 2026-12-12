<script setup lang="ts">
import { Document, Link, Warning } from '@element-plus/icons-vue'
import { computed, ref } from 'vue'
import type { RunDetail } from '../api/eval'
import { categoryLabel, errorLabels, intents, measureText, strategyLabel } from '../utils/evaluation'
import { numberText, toolLabel } from '../utils/presentation'
import SafeMarkdown from './SafeMarkdown.vue'
import StatusTag from './StatusTag.vue'

const props = defineProps<{ run: RunDetail; initialTag?: string; initialCategory?: string }>()
const tag = ref(props.initialTag ?? '')
const category = ref(props.initialCategory ?? 'all')
const filtered = computed(() => props.run.results.filter((item) =>
  (!tag.value || item.error_taxonomy?.includes(tag.value))
  && (category.value === 'all' || item.category === category.value),
))
const rules: Record<string, string> = {
  must_contain_all: '全部出现',
  must_contain_any: '至少出现一项',
  must_not_contain: '禁止出现',
}

function observed(value: boolean | null | undefined, positive: string, negative: string): string {
  if (value == null) return '未测'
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
    <div v-if="run.controls?.rubric_version && run.controls.rubric_version >= 3" class="filters">
      <label class="field">
        <span>按错误归因筛选</span>
        <select v-model="tag" aria-label="按错误归因筛选">
          <option value="">全部归因</option>
          <option v-for="(count, code) in run.error_taxonomy" :key="code" :value="code">
            {{ errorLabels[code] ?? code }} · {{ count }}
          </option>
        </select>
      </label>
      <button v-if="category !== 'all'" class="btn compact" @click="category = 'all'">
        {{ categoryLabel(category) }} · 清除题型
      </button>
      <strong>显示 {{ filtered.length }} / {{ run.results.length }} 题</strong>
    </div>
    <details v-for="item in filtered" :key="item.case_id" class="case surface">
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
        <section v-if="item.expected_intent || item.error_taxonomy?.length" class="evidence">
          <p>预期意图 {{ intents[item.expected_intent ?? ''] ?? item.expected_intent ?? '未标注' }}
            · 预测意图 {{ intents[item.predicted_intent ?? ''] ?? item.predicted_intent ?? '未测' }}</p>
          <p>硬断言 {{ observed(item.assertion_passed, '通过', '未通过') }}
            · 挂起预期 {{ observed(item.expect_hitl_pending, '应挂起', '不应挂起') }}
            · 实际 {{ observed(item.pending_hitl, '已挂起', '未挂起') }}</p>
          <p v-if="item.citation_count">引用命中 {{ item.citation_hits }} / {{ item.citation_count }}
            · 裁判核查 {{ observed(item.citations_supported, '有依据', '支撑不足') }}</p>
          <p v-if="item.step_attempts">冗余步骤 {{ item.redundant_steps }} / {{ item.step_attempts }}</p>
          <p v-if="item.abstention_correct != null">盲区拒答 {{ observed(item.abstention_correct, '通过', '未通过') }}</p>
          <template v-for="(words, key) in item.hard_assertions" :key="key">
            <p v-if="words.length" class="quiet wrap">{{ rules[key] }} · {{ words.join('、') }}</p>
          </template>
          <p v-for="(words, key) in item.assertion_failures" :key="key" class="wrap">
            未满足「{{ rules[key] }}」 · {{ words.join('、') }}
          </p>
          <p v-for="code in item.error_taxonomy" :key="code" class="wrap">
            {{ errorLabels[code] ?? code }} <small class="mono">{{ code }}</small>
          </p>
          <p v-for="(msg, index) in item.history" :key="index" class="quiet wrap">
            {{ msg.role === 'user' ? '前问' : '前答' }} · {{ msg.content }}
          </p>
        </section>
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
.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 12px;
}
.filters select { max-width: min(340px, 75vw); }
.evidence {
  display: grid;
  gap: 4px;
  padding: 12px;
  background: #f5f7fc;
  border-radius: 8px;
  font-size: 13px;
}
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
