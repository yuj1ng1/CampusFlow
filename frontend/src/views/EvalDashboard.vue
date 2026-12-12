<script setup lang="ts">
import {
  ChatDotSquare,
  CircleCheck,
  DataAnalysis,
  Document,
  Files,
  Loading,
  Plus,
  Refresh,
  Timer,
  User,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ElDialog, ElDrawer, ElOption, ElSelect } from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/select/style/css'
import type { EChartsOption } from 'echarts'
import { computed, onMounted, ref, watch } from 'vue'
import { compareRuns, launchRun, listRuns, readMetrics, readRun } from '../api/eval'
import type { Category, DatasetId, Strategy } from '../api/eval'
import { errorText } from '../api/http'
import EvalInsights from '../components/EvalInsights.vue'
import EvalRunDetail from '../components/EvalRunDetail.vue'
import MetricChart from '../components/MetricChart.vue'
import StatusTag from '../components/StatusTag.vue'
import { useAuthStore } from '../stores/auth'
import {
  categories,
  comparisonReason,
  datasets,
  measureText,
  qualityMeasures,
  strategies,
  strategyLabel,
} from '../utils/evaluation'
import { displayTime, numberText, percentText } from '../utils/presentation'
import { usePolling } from '../utils/usePolling'
import { useQuery } from '../utils/useQuery'

const auth = useAuthStore()
const {
  data: metrics,
  error: metricsError,
  busy: metricsBusy,
  refresh: refreshMetrics,
} = useQuery((_: undefined, signal) => readMetrics(signal))
const {
  data: runs,
  error: runsError,
  busy: runsBusy,
  refresh: refreshRuns,
} = useQuery((_: undefined, signal) => listRuns(signal))
const {
  data: comparison,
  error: compareError,
  busy: compareBusy,
  refresh: refreshComparison,
} = useQuery((ids: number[], signal) => compareRuns(ids, signal, compareDataset.value))
const {
  data: detail,
  error: detailError,
  busy: detailBusy,
  refresh: refreshDetail,
  clear: clearDetail,
} = useQuery(readRun)

const compareDataset = ref<DatasetId>()
const comparisons = ref<number[]>([])
const launchVisible = ref(false)
const dataset = ref<DatasetId>('sim_40')
const maxCases = computed(() => dataset.value === 'real_50' ? 50 : 40)
const initialTag = ref('')
const initialCategory = ref<Category | 'all'>('all')
const category = ref<Category | 'all'>('all')
const detailId = ref<number | null>(null)
const strategy = ref<Strategy>('naive_vector')
const runName = ref('')
const limit = ref<number | ''>(40)
const concurrency = ref<number | ''>(2)
const launching = ref(false)
const launchError = ref('')
const acceptedId = ref<number | null>(null)
const announcedRun = ref<number | null>(null)

function inspect(id: number, tag = ''): void {
  initialTag.value = tag
  initialCategory.value = tag ? category.value : 'all'
  detailId.value = id
}

const running = computed(
  () => acceptedId.value !== null || (runs.value ?? []).some((run) => run.status === 'running'),
)
const shownMetrics = computed(() =>
  (comparison.value?.runs ?? []).map((run) => ({
    run,
    values: category.value === 'all' ? run : run.by_category[category.value],
  })),
)
const kpis = computed(() => {
  const total = metrics.value?.totals
  return [
    { icon: User, title: '近 7 日会话', value: numberText(total?.session_count) },
    { icon: ChatDotSquare, title: '问答轮数', value: numberText(total?.call_count) },
    {
      icon: Timer,
      title: '平均节点耗时',
      value: numberText(total?.avg_latency_ms, ' ms'),
      note: metrics.value?.latency_basis,
    },
    {
      icon: Document,
      title: 'Token 总消耗',
      value: numberText(total ? total.prompt_tokens + total.completion_tokens : null),
    },
    {
      icon: CircleCheck,
      title: '工具调用成功率',
      value: percentText(total?.tool_success_rate),
      note: total
        ? numberText(total.tool_successes) + ' / ' + numberText(total.tool_calls) + ' 次成功'
        : undefined,
    },
  ]
})

const palette = ['#4158bc', '#2a8a7c', '#984f7f', '#a57531', '#5c69a1']
const axisStyle = { color: '#5e6d84', fontSize: 11 }
const axisLines = { lineStyle: { color: '#e4e9f3' } }

function trendBase(labels: string[]): EChartsOption {
  return {
    animation: false,
    color: palette,
    grid: { left: 44, right: 51, top: 44, bottom: 27 },
    legend: { top: 6, textStyle: axisStyle },
    tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: labels,
      axisLabel: { ...axisStyle, hideOverlap: true },
      axisTick: { show: false },
      axisLine: axisLines,
    },
  }
}

const trafficChart = computed<EChartsOption>(() => {
  const days = metrics.value?.days ?? []
  return {
    ...trendBase(days.map((day) => day.date.slice(5))),
    yAxis: [
      { type: 'value', min: 0, minInterval: 1, axisLabel: axisStyle, splitLine: axisLines },
      {
        type: 'value',
        min: 0,
        axisLabel: { ...axisStyle, formatter: '{value} ms' },
        splitLine: { show: false },
      },
    ],
    series: [
      { type: 'line', name: '问答轮数', data: days.map((day) => day.call_count), symbolSize: 6 },
      {
        type: 'line',
        name: '平均耗时',
        yAxisIndex: 1,
        data: days.map((day) => day.avg_latency_ms),
        symbolSize: 6,
      },
    ],
  }
})
const tokensChart = computed<EChartsOption>(() => {
  const days = metrics.value?.days ?? []
  return {
    ...trendBase(days.map((day) => day.date.slice(5))),
    yAxis: { type: 'value', min: 0, minInterval: 1, axisLabel: axisStyle, splitLine: axisLines },
    series: [
      {
        type: 'line',
        name: 'Prompt Token',
        data: days.map((day) => day.prompt_tokens),
        symbolSize: 6,
      },
      {
        type: 'line',
        name: 'Completion Token',
        data: days.map((day) => day.completion_tokens),
        symbolSize: 6,
      },
    ],
  }
})

const comparisonChart = computed<EChartsOption>(() => ({
  animation: false,
  color: palette,
  grid: { left: 43, right: 17, top: 45, bottom: 36 },
  legend: { top: 4, type: 'scroll', textStyle: axisStyle },
  tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
  xAxis: {
    type: 'category',
    data: qualityMeasures.map((metric) => metric.short),
    axisLabel: { ...axisStyle, hideOverlap: true },
    axisTick: { show: false },
    axisLine: axisLines,
  },
  yAxis: { type: 'value', min: 0, max: 100, axisLabel: axisStyle, splitLine: axisLines },
  series: shownMetrics.value.map(({ run, values }) => ({
    type: 'bar',
    name: strategyLabel(run.strategy_tag) + ' #' + run.run_id,
    barMaxWidth: 36,
    data: qualityMeasures.map(({ key, unit }) => {
      const value = values?.[key]
      return value == null ? null : Number((unit === '%' ? value * 100 : value).toFixed(1))
    }),
  })),
}))

async function refreshAll(): Promise<void> {
  await Promise.all([
    refreshMetrics(undefined),
    refreshRuns(undefined),
    refreshComparison(comparisons.value),
  ])
}

async function refreshProgress(): Promise<void> {
  await Promise.all([
    refreshRuns(undefined),
    refreshComparison(comparisons.value),
    detailId.value !== null ? refreshDetail(detailId.value) : Promise.resolve(),
  ])
  if (runs.value?.some((run) => run.run_id === acceptedId.value)) acceptedId.value = null
}

async function submit(): Promise<void> {
  if (!auth.isAdmin || launching.value) return
  const name = runName.value.trim()
  const count = limit.value
  const workers = concurrency.value
  launchError.value = ''
  if (
    !name ||
    name.length > 128 ||
    typeof count !== 'number' ||
    !Number.isInteger(count) ||
    count < 1 ||
    count > maxCases.value ||
    typeof workers !== 'number' ||
    !Number.isInteger(workers) ||
    workers < 1 ||
    workers > 6
  ) {
    launchError.value = '请输入批次名称、1–' + maxCases.value + ' 道题和 1–6 的整数并发度'
    return
  }

  launching.value = true
  try {
    const receipt = await launchRun({
      strategy_tag: strategy.value,
      dataset_id: dataset.value,
      run_name: name,
      limit: count,
      concurrency: workers,
    })
    launchVisible.value = false
    announcedRun.value = receipt.run_id
    acceptedId.value = receipt.run_id
    runName.value = ''
    await refreshProgress()
  } catch (failure) {
    launchError.value = errorText(failure)
  } finally {
    launching.value = false
  }
}

watch(dataset, () => { limit.value = maxCases.value })
watch(compareDataset, () => {
  comparisons.value = []
  category.value = 'all'
})
watch(comparisons, (ids) => {
  void refreshComparison(ids, true)
})
watch(detailId, (id) => {
  if (id === null) clearDetail()
  else void refreshDetail(id, true)
})
onMounted(refreshAll)
usePolling(() => running.value, refreshProgress)
</script>

<template>
  <div class="page">
    <header class="page-heading">
      <div>
        <h1>评测看板</h1>
        <p>查看执行统计，并核对不同检索与 Agent 策略的评测结果。</p>
      </div>
      <div class="actions">
        <button class="btn" type="button" :disabled="metricsBusy && runsBusy" @click="refreshAll">
          <Refresh class="icon" /> 刷新数据
        </button>
        <button class="btn primary" type="button" @click="launchVisible = true">
          <Plus class="icon" /> 发起评测
        </button>
      </div>
    </header>

    <section class="section" aria-labelledby="weekly-title">
      <div class="section-heading">
        <h2 id="weekly-title">近 7 日执行统计</h2>
        <span v-if="metrics" class="quiet">{{ metrics.from }} 至 {{ metrics.to }} · 北京时间</span>
      </div>
      <p v-if="metricsError" class="alert section" role="alert">
        <Warning class="icon" />{{ metricsError }}
      </p>
      <div class="kpis">
        <article v-for="item in kpis" :key="item.title" class="kpi surface">
          <div>
            <component :is="item.icon" class="icon" /> <span>{{ item.title }}</span>
          </div>
          <strong>{{ item.value }}</strong>
          <small v-if="item.note" class="quiet wrap">{{ item.note }}</small>
        </article>
      </div>
      <p v-if="!metrics && metricsBusy" class="empty" role="status">
        <Loading class="icon spin" />正在读取七日统计
      </p>
      <div v-if="metrics" class="trends">
        <article class="surface panel-pad">
          <h3>问答量与耗时趋势</h3>
          <MetricChart :option="trafficChart" label="近七日问答轮数和节点耗时折线图" />
          <p v-if="metrics.totals.call_count === 0" class="quiet">近 7 日暂无问答记录。</p>
        </article>
        <article class="surface panel-pad">
          <h3>Token 消耗趋势</h3>
          <MetricChart :option="tokensChart" label="近七日 Prompt 和 Completion Token 折线图" />
          <p
            v-if="metrics.totals.prompt_tokens + metrics.totals.completion_tokens === 0"
            class="quiet"
          >
            近 7 日暂无 Token 消耗。
          </p>
        </article>
      </div>
    </section>

    <section class="surface panel-pad section" aria-labelledby="compare-title">
      <header class="section-heading compare-heading">
        <div>
          <h2 id="compare-title">策略对比</h2>
          <p>默认展示最近题集各策略已完成的批次。自选批次可跨题集查阅。</p>
        </div>
        <div class="actions selectors">
          <label class="field">
            <span class="quiet">对比题集</span>
            <select v-model="compareDataset" aria-label="对比题集">
              <option :value="undefined">最近完成的题集</option>
              <option value="real_50">真实校规 · 50 题</option>
              <option value="sim_40">仿真制度 · 40 题</option>
            </select>
          </label>
          <label class="field">
            <span class="quiet">对比批次</span>
            <ElSelect
              v-model="comparisons"
              class="run-select"
              multiple
              clearable
              collapse-tags
              aria-label="自选对比批次"
              placeholder="各策略最新已完成"
              no-data-text="暂无批次"
            >
              <ElOption
                v-for="run in runs ?? []"
                :key="run.run_id"
                :value="run.run_id"
                :label="'#' + run.run_id + ' ' + strategyLabel(run.strategy_tag) + ' · ' + run.run_name"
              />
            </ElSelect>
          </label>
          <label class="field">
            <span class="quiet">题型</span>
            <select v-model="category">
              <option value="all">全部题型</option>
              <option v-for="(label, key) in categories" :key="key" :value="key">
                {{ label }}
              </option>
            </select>
          </label>
        </div>
      </header>
      <p v-if="compareError" class="alert" role="alert">
        <Warning class="icon" />{{ compareError }}
      </p>
      <p v-else-if="!comparison && compareBusy" class="empty" role="status">
        <Loading class="icon spin" />正在读取对比数据
      </p>
      <div v-if="comparison && !comparison.runs.length" class="comparison-empty empty">
        <DataAnalysis class="icon" /><strong>暂无可对照的评测结果</strong>
        <p>{{ comparisonReason(comparison) }}</p>
      </div>
      <template v-else-if="comparison">
        <p v-if="!comparison.comparable" class="alert warning" role="status">
          <Warning class="icon" /> {{ comparisonReason(comparison) }}
        </p>
        <div v-else>
          <MetricChart :option="comparisonChart" label="五项质量指标策略对比柱状图" />
          <p class="quiet score-caption">
            比例指标按百分比显示，裁判评分满分 100。空值表示暂无可计量样本。
          </p>
        </div>
        <div class="table-wrap compare-table" tabindex="0" aria-label="批次指标与分母">
          <table class="data-table">
            <thead>
              <tr>
                <th scope="col">批次</th>
                <th v-for="metric in qualityMeasures" :key="metric.key" scope="col">
                  {{ metric.title }}
                </th>
                <th scope="col">平均耗时</th>
                <th scope="col">平均 Token</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ run, values } in shownMetrics" :key="run.run_id">
                <td class="compare-run">
                  <strong class="wrap">#{{ run.run_id }} {{ run.run_name }}</strong>
                  <p class="quiet">{{ strategyLabel(run.strategy_tag) }}</p>
                  <p class="quiet">{{ datasets[run.dataset_id ?? 'sim_40'] }}</p>
                  <StatusTag :value="run.status" />
                </td>
                <td v-for="metric in qualityMeasures" :key="metric.key" class="nowrap">
                  {{ measureText(metric.key, values?.[metric.key]) }}
                  <p v-if="values?.denominators[metric.key] !== undefined" class="quiet">
                    n={{ values.denominators[metric.key] }}
                  </p>
                </td>
                <td class="nowrap">{{ measureText('avg_latency_ms', values?.avg_latency_ms) }}</td>
                <td class="nowrap">{{ measureText('avg_tokens', values?.avg_tokens) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <EvalInsights :rows="shownMetrics" @inspect="inspect" />
      </template>
    </section>

    <ElDialog
      v-model="launchVisible"
      title="发起评测"
      width="min(600px, 94vw)"
      :close-on-click-modal="false"
      append-to-body
    >
      <p>按题号顺序选取前 N 题。请使用与当前知识库匹配的题集。</p>
      <form class="run-form" @submit.prevent="submit">
        <label class="field">
          <span>数据集</span>
          <select v-model="dataset" aria-label="数据集">
            <option value="sim_40">仿真制度 · 40 题（sim_40）</option>
            <option value="real_50">真实校规 · 50 题（real_50）</option>
          </select>
        </label>
        <label class="field"
          ><span>批次名称</span>
          <input
            v-model="runName"
            type="text"
            maxlength="128"
            placeholder="输入批次名称"
            required
          />
        </label>
        <label class="field"
          ><span>评测策略</span>
          <select v-model="strategy">
            <option v-for="item in strategies" :key="item.tag" :value="item.tag">
              {{ item.label }}
            </option>
          </select>
        </label>
        <label class="field"
          ><span>题数</span
          ><input v-model.number="limit" type="number" min="1" :max="maxCases" step="1" required
        /></label>
        <label class="field"
          ><span>并发</span
          ><input v-model.number="concurrency" type="number" min="1" max="6" step="1" required
        /></label>
        <button class="btn primary" type="submit" :disabled="launching">
          <component :is="launching ? Loading : Plus" class="icon" :class="{ spin: launching }" />
          {{ launching ? '正在提交' : '启动评测' }}
        </button>
      </form>
      <p v-if="launchError" class="alert launch-status" role="alert">
        <Warning class="icon" />{{ launchError }}
      </p>
    </ElDialog>
    <p v-if="announcedRun !== null" class="alert info launch-status" role="status">
      <CircleCheck class="icon" /> 已受理批次 #{{ announcedRun }}，可在下方查看实际进度。
    </p>

    <section class="surface panel-pad" aria-labelledby="history-title">
      <header class="section-heading">
        <h2 id="history-title">历史批次</h2>
        <span v-if="running" class="quiet" role="status"
          ><Loading class="icon spin" /> 正在刷新运行状态</span
        >
      </header>
      <p v-if="runsError" class="alert" role="alert"><Warning class="icon" />{{ runsError }}</p>
      <div v-if="runs?.length" class="table-wrap" tabindex="0" aria-label="评测批次">
        <table class="data-table history-table">
          <thead>
            <tr>
              <th scope="col">批次</th>
              <th scope="col">题集</th>
              <th scope="col">策略</th>
              <th scope="col">模型</th>
              <th scope="col">题数</th>
              <th scope="col">状态</th>
              <th scope="col">创建时间</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="run in runs" :key="run.run_id">
              <td>
                <button class="text-link wrap" type="button" @click="inspect(run.run_id)">
                  #{{ run.run_id }} {{ run.run_name }}
                </button>
              </td>
              <td class="nowrap">{{ datasets[run.dataset_id ?? 'sim_40'] }}</td>
              <td class="nowrap">{{ strategyLabel(run.strategy_tag) }}</td>
              <td class="wrap">{{ run.model_name }}</td>
              <td>{{ run.dataset_size }}</td>
              <td><StatusTag :value="run.status" /></td>
              <td class="nowrap">{{ displayTime(run.created_at) }}</td>
              <td>
                <button
                  class="btn ghost compact nowrap"
                  type="button"
                  @click="inspect(run.run_id)"
                >
                  <View class="icon" /> 逐题明细
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else-if="runsBusy" class="empty" role="status">
        <Loading class="icon spin" />正在读取历史批次
      </p>
      <p v-else-if="!runsError" class="empty"><Files class="icon" />暂无历史批次</p>
    </section>

    <ElDrawer
      class="drawer"
      append-to-body
      size="min(900px, 100vw)"
      title="逐题明细"
      :model-value="detailId !== null"
      @update:model-value="!$event && (detailId = null)"
    >
      <p v-if="detailError" class="alert" role="alert">
        <Warning class="icon" /> {{ detailError }}
        <button
          v-if="detailId !== null"
          class="btn compact"
          type="button"
          @click="refreshDetail(detailId)"
        >
          <Refresh class="icon" /> 重试
        </button>
      </p>
      <p v-if="detailBusy && !detail" class="empty" role="status">
        <Loading class="icon spin" />正在读取逐题明细
      </p>
      <EvalRunDetail
        v-if="detail"
        :key="detail.run_id"
        :run="detail"
        :initial-tag="initialTag"
        :initial-category="initialCategory"
      />
    </ElDrawer>
  </div>
</template>

<style scoped>
.kpis {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
.kpi {
  display: grid;
  align-content: start;
  gap: 5px;
  min-height: 105px;
  padding: 14px;
  min-width: 0;
}
.kpi > div {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--muted);
  font-size: 12px;
}
.kpi > div > .icon {
  color: var(--accent);
}
.kpi strong {
  color: var(--ink);
  font-size: 24px;
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
}
.trends {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-top: 13px;
}
.trends article {
  min-width: 0;
}
.compare-heading {
  flex-wrap: wrap;
  align-items: flex-end;
}
.selectors {
  flex-wrap: wrap;
  align-items: flex-end;
}
.selectors select {
  min-height: 33px;
  padding: 5px 7px;
}
.run-select {
  width: min(260px, 62vw);
}
.comparison-empty {
  min-height: 115px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  background: #fafbff;
}
.compare-table {
  margin-top: 11px;
}
.compare-table table {
  min-width: 830px;
}
.compare-run {
  min-width: 155px;
  max-width: 225px;
}
.score-caption {
  margin-top: -4px;
}
.run-form {
  display: grid;
  margin-top: 18px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  align-items: end;
}
.run-form .btn {
  min-height: 42px;
  white-space: nowrap;
}
.launch-status {
  margin-top: 10px;
}
.history-table {
  min-width: 670px;
}
@media (max-width: 920px) {
  .kpis {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .run-form {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 660px) {
  .kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .run-form, .trends {
    grid-template-columns: 1fr;
  }
}
</style>
