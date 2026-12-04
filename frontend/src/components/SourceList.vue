<script setup lang="ts">
import { Link } from '@element-plus/icons-vue'
import { computed } from 'vue'
import type { Citation } from '../api/chat'
import type { CitationTarget } from '../utils/citations'

const props = defineProps<{ citations?: Citation[]; chunkIds?: number[] }>()
const emit = defineEmits<{ open: [target: CitationTarget] }>()

const sources = computed(() => {
  const citations = new Map(
    (props.citations ?? []).map((citation) => [citation.chunk_id, citation]),
  )
  const ids = new Set([...(props.chunkIds ?? []), ...citations.keys()])
  return Array.from(ids, (id) => ({ id, citation: citations.get(id) }))
})
</script>

<template>
  <div v-if="sources.length" class="sources" role="group" aria-label="来源">
    <button
      v-for="{ id, citation } in sources"
      :key="id"
      class="source"
      type="button"
      @click="emit('open', citation ? { citation } : { chunkId: id })"
    >
      <Link class="icon" />
      <span>{{ citation?.doc_title ?? '原文引用 ' + id }}</span>
      <span v-if="citation?.page_no != null" class="source-page">第 {{ citation.page_no }} 页</span>
    </button>
  </div>
</template>

<style scoped>
.sources {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.source {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 4px 8px;
  border: 1px solid #dfe5f5;
  border-radius: 7px;
  color: var(--accent);
  background: #f8f9ff;
  font-size: 12px;
  text-align: left;
  overflow-wrap: anywhere;
}
.source:hover {
  background: var(--tint);
  border-color: #bfcaf5;
}
.source-page {
  white-space: nowrap;
  color: var(--muted);
}
</style>
