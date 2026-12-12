<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ComparedRun, GroupMetrics } from '../api/eval'
import { errorLabels, intents, measureText, strategyLabel } from '../utils/evaluation'
import { numberText, percentText } from '../utils/presentation'

const props = defineProps<{
  rows: { run: ComparedRun; values?: ComparedRun | GroupMetrics }[]
}>()
const emit = defineEmits<{ inspect: [id: number, label: string] }>()
const selected = ref<number>()
const active = computed(() =>
  props.rows.find(({ run }) => run.run_id === selected.value)
  ?? props.rows.find(({ run }) => run.strategy_tag === 'hybrid_rerank_agent')
  ?? props.rows[0],
)
const metrics = [
  ['intent_accuracy', '意图准确率'],
  ['mrr_at_5', 'MRR@5'],
  ['partial_recall_at_5', '部分召回@5'],
  ['citation_precision', '引用精度'],
  ['abstention_accuracy', '盲区拒答准确率'],
  ['assertion_pass_rate', '硬断言通过率'],
  ['hitl_accuracy', '挂起准确率'],
  ['redundant_step_rate', '冗余步骤率'],
  ['p50_latency_ms', 'P50 耗时'],
  ['p95_latency_ms', 'P95 耗时'],
] as const
const nodes = {
  intent_router: '意图路由',
  planner: '规划',
  context_compressor: '上下文压缩',
  synthesizer: '回答合成',
}
const matrix = computed(() => active.value?.values?.intent_confusion_matrix ?? {})
const reasons = computed(() =>
  Object.entries(active.value?.values?.error_taxonomy ?? {}).sort((a, b) => b[1] - a[1]),
)
</script>

<template>
  <section v-if="active" class="insights" aria-label="高阶 Agent 指标">
    <header class="section-heading">
      <div>
        <h3>高阶 Agent 指标</h3>
        <p class="quiet">n 为实际分母。引用按角标计数，冗余按工具尝试计数，其他指标按题计数。</p>
      </div>
    </header>
    <div class="table-wrap" tabindex="0" aria-label="高阶指标与实际分母">
      <table class="data-table">
        <thead>
          <tr>
            <th>批次</th>
            <th v-for="[key, title] in metrics" :key="key" class="nowrap">{{ title }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="{ run, values } in rows" :key="run.run_id">
            <th scope="row" class="nowrap">#{{ run.run_id }}</th>
            <td v-for="[key] in metrics" :key="key" class="nowrap">
              {{ measureText(key, values?.[key]) }}
              <p v-if="values?.denominators[key] != null" class="quiet">
                n={{ values.denominators[key] }}
              </p>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="section-heading controls">
      <label class="field">
        <span>诊断批次</span>
        <select :value="active.run.run_id" @change="selected = Number(($event.target as HTMLSelectElement).value)" aria-label="诊断批次">
          <option v-for="{ run } in rows" :key="run.run_id" :value="run.run_id">
            #{{ run.run_id }} {{ strategyLabel(run.strategy_tag) }}
          </option>
        </select>
      </label>
      <div class="quiet wrap">
        <p>问答 {{ active.run.controls?.chat_model ?? active.run.model_name }}</p>
        <p>裁判 {{ active.run.controls?.judge_model ?? '历史未记录' }}
          <strong v-if="active.run.controls?.same_model_judge != null">
            · {{ active.run.controls.same_model_judge ? '同模型裁判' : '跨模型裁判' }}
          </strong>
          · 规则 v{{ active.run.controls?.rubric_version ?? '—' }}
        </p>
      </div>
    </div>
    <div class="diagnostics">
      <div>
        <h3>意图混淆矩阵</h3>
        <p class="quiet">行是预期意图，列是实际预测。对角线为正确分类。</p>
        <div v-if="Object.keys(matrix).length" class="table-wrap">
          <table class="matrix" aria-label="意图混淆矩阵">
            <thead>
              <tr>
                <th>预期</th>
                <th v-for="(name, key) in intents" :key="key" :title="key">{{ name }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(label, key) in intents" :key="key">
                <th scope="row">{{ label }}</th>
                <td
                  v-for="(name, col) in intents"
                  :key="col"
                  :title="label + ' → ' + name"
                  :class="{ hit: matrix[key]?.[col] && key === col, miss: matrix[key]?.[col] && key !== col }"
                >{{ matrix[key]?.[col] ?? 0 }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="quiet gap">当前批次或题型没有可比的意图预测。</p>
      </div>
      <div>
        <h3>错误归因分布</h3>
        <p class="quiet">一题可有多个标签。选择归因查看对应题目。</p>
        <div v-if="reasons.length" class="bars" aria-label="错误归因分布">
          <button
            v-for="[tag, count] in reasons"
            :key="tag"
            class="bar inspect"
            type="button"
            :title="tag"
            @click="emit('inspect', active.run.run_id, tag)"
          >
            <span>{{ errorLabels[tag] ?? tag }}</span>
            <span class="track"><i :style="{ width: (100 * count / reasons[0]![1]) + '%' }" /></span>
            <strong>{{ count }} 题</strong>
          </button>
        </div>
        <p v-else class="quiet gap">当前范围无归因记录。</p>
      </div>
    </div>
    <h3>各节点 Token 占比</h3>
    <div v-if="active.values?.denominators.token_share_by_node" class="bars tokens">
      <div v-for="(name, key) in nodes" :key="key" class="bar">
        <span>{{ name }}</span>
        <span class="track">
          <i :style="{ width: ((active.values.token_share_by_node?.[key] ?? 0) * 100) + '%' }" />
        </span>
        <strong>
          {{ numberText(active.values.tokens_by_node?.[key]) }}
          · {{ percentText(active.values.token_share_by_node?.[key]) }}
        </strong>
      </div>
    </div>
    <p v-else class="quiet gap">无可计量的节点用量。</p>
  </section>
</template>

<style scoped>
.insights {
  margin-top: 22px;
  padding-top: 18px;
  border-top: 1px solid var(--line);
}
.insights h3 { margin-bottom: 4px; }
.controls { margin: 18px 0; align-items: end; flex-wrap: wrap; }
.controls select { width: min(290px, 70vw); }
.diagnostics {
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  gap: 24px;
  margin-bottom: 20px;
}
.diagnostics > div { min-width: 0; }
.matrix {
  width: 100%;
  font-size: 12px;
  margin-top: 9px;
  border-spacing: 3px;
  table-layout: fixed;
  min-width: 340px;
}
.matrix th, .matrix td { padding: 6px 0; text-align: center; border-radius: 4px; }
.matrix th { color: var(--muted); }
.matrix td { color: #718096; background: #f4f6fa; font-variant-numeric: tabular-nums; }
.matrix .hit { color: #126352; background: #d3eee8; font-weight: 700; }
.matrix .miss { color: #933813; background: #fce2ce; font-weight: 700; }
.bars { margin-top: 12px; display: grid; gap: 3px; }
.bar {
  display: grid;
  grid-template-columns: minmax(86px, 38%) minmax(30px, 1fr) 48px;
  gap: 8px;
  align-items: center;
  padding: 5px;
  min-width: 0;
  border: none;
  background: none;
  color: var(--ink);
  text-align: left;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.bar strong { text-align: right; font-variant-numeric: tabular-nums; }
.track { display: block; border-radius: 4px; overflow: hidden; background: #edf0f6; }
.track i { display: block; height: 9px; border-radius: 4px; background: #546cc3; }
.tokens .bar { grid-template-columns: 74px 1fr minmax(96px, auto); }
.tokens i { background: #278477; }
.inspect:hover, .inspect:focus-visible { background: #f0f4fc; cursor: pointer; }
.gap { margin: 20px 0; }
@media (max-width: 940px) {
  .diagnostics { grid-template-columns: minmax(0, 1fr); }
}
</style>
