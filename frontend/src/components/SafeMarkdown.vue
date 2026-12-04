<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { renderMarkdown } from '../utils/markdown'

const props = defineProps<{
  source: string
  citationIds?: number[]
  enableCitations?: boolean
}>()
const emit = defineEmits<{ citation: [chunkId: number] }>()
const container = ref<HTMLElement>()
const citationKey = computed(() => props.citationIds?.join(',') ?? '')

watch(
  [container, () => props.source, citationKey, () => props.enableCitations],
  ([element, source]) =>
    element?.replaceChildren(renderMarkdown(source, props.citationIds, props.enableCitations)),
  { flush: 'post' },
)

function openCitation(event: MouseEvent): void {
  if (!(event.target instanceof Element)) return
  const button = event.target.closest('button[data-citation-id]')
  const chunkId = Number(button?.getAttribute('data-citation-id'))
  if (Number.isSafeInteger(chunkId) && chunkId > 0) emit('citation', chunkId)
}
</script>

<template>
  <div ref="container" class="markdown" @click="openCitation" />
</template>

<style scoped>
.markdown {
  min-width: 0;
  max-width: 100%;
  overflow-x: auto;
  overflow-wrap: anywhere;
  color: var(--body);
}
.markdown :deep(p),
.markdown :deep(ul),
.markdown :deep(ol),
.markdown :deep(pre),
.markdown :deep(blockquote) {
  margin: 0.65em 0;
}
.markdown :deep(> :first-child) {
  margin-top: 0;
}
.markdown :deep(> :last-child) {
  margin-bottom: 0;
}
.markdown :deep(ul),
.markdown :deep(ol) {
  padding-inline-start: 24px;
}
.markdown :deep(h1),
.markdown :deep(h2),
.markdown :deep(h3),
.markdown :deep(h4) {
  margin: 0.85em 0 0.35em;
  font-size: 1.12em;
}
.markdown :deep(a) {
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}
.markdown :deep(blockquote) {
  border-left: 3px solid #cfd7ef;
  padding-inline: 12px;
  color: var(--muted);
}
.markdown :deep(code) {
  background: #edf1f7;
  padding: 0.06em 0.3em;
  border-radius: 4px;
}
.markdown :deep(pre) {
  overflow-x: auto;
  background: var(--canvas);
  padding: 10px;
  border: 1px solid var(--line);
}
.markdown :deep(pre code) {
  background: transparent;
  padding: 0;
}
.markdown :deep(table) {
  width: max-content;
  min-width: min(100%, 360px);
  border-collapse: collapse;
  font-size: 0.95em;
}
.markdown :deep(th),
.markdown :deep(td) {
  min-width: 74px;
  max-width: 310px;
  padding: 7px 10px;
  text-align: left;
  vertical-align: top;
  border: 1px solid #dce3ef;
}
.markdown :deep(th) {
  color: var(--ink);
  background: #f0f3fa;
}
.markdown :deep(.citation-anchor) {
  margin-inline: 2px;
  padding: 0 4px;
  border: 1px solid #d5ddfd;
  border-radius: 4px;
  color: var(--accent);
  background: var(--tint);
  font-size: 0.87em;
  line-height: 1.5;
  vertical-align: 0.1em;
}
.markdown :deep(.citation-anchor:hover) {
  border-color: var(--accent);
}
</style>
