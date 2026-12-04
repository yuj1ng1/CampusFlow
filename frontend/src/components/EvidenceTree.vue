<script setup lang="ts">
import { computed } from 'vue'
import { isRecord } from '../api/http'

const props = defineProps<{ value: unknown }>()
const fields = computed(() => (isRecord(props.value) ? Object.entries(props.value) : []))
const names: Record<string, string> = {
  details: '核验明细',
  agent_checks: 'Agent 逐项核验',
  academic_queries: '实际学业查询',
  policy_sources: '制度证据',
  citations: '引用切块',
  doc_title: '文件',
  section_title: '章节',
  page_no: 'PDF 页码',
  snippet: '摘录',
  columns: '列名',
  row_count: '返回行数',
  sample: '结果样本',
  sql: '只读查询',
}
</script>

<template>
  <ol v-if="Array.isArray(value) && value.length" class="evidence-list">
    <li v-for="(item, index) in value" :key="index"><EvidenceTree :value="item" /></li>
  </ol>
  <dl v-else-if="fields.length" class="evidence-fields">
    <div v-for="[name, item] in fields" :key="name">
      <dt>{{ names[name] ?? name }}</dt>
      <dd><EvidenceTree :value="item" /></dd>
    </div>
  </dl>
  <span v-else class="evidence-value">
    {{
      value == null || typeof value === 'object'
        ? '—'
        : value === true
          ? '是'
          : value === false
            ? '否'
            : value
    }}
  </span>
</template>

<style scoped>
.evidence-list {
  margin: 0;
  padding-inline-start: 21px;
}
.evidence-list > li + li {
  margin-top: 5px;
}
.evidence-fields {
  display: grid;
  gap: 4px;
  margin: 0;
}
.evidence-fields > div {
  padding: 5px 0;
  border-bottom: 1px solid var(--soft-line);
}
.evidence-fields dt {
  color: var(--ink);
  font-size: 12px;
  font-weight: 650;
  overflow-wrap: anywhere;
}
.evidence-fields dd {
  margin: 3px 0 0 7px;
}
.evidence-value {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
