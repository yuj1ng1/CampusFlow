<script setup lang="ts">
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import type { EChartsType } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{ option: EChartsOption; label: string }>()
const root = ref<HTMLElement>()
let chart: EChartsType | undefined
let observer: ResizeObserver | undefined

use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

onMounted(() => {
  const element = root.value
  if (!element) return
  chart = init(element)
  chart.setOption(props.option)
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(element)
})

watch(
  () => props.option,
  (option) => chart?.setOption(option, { notMerge: true }),
)
onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <div ref="root" class="metric-chart" role="img" :aria-label="label" />
</template>

<style scoped>
.metric-chart {
  width: 100%;
  min-width: 0;
  height: 244px;
}
@media (max-width: 480px) {
  .metric-chart {
    height: 225px;
  }
}
</style>
