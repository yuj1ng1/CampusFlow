<script setup lang="ts">
import {
  Collection,
  Document,
  Grid,
  Loading,
  Location,
  Refresh,
  Warning,
} from '@element-plus/icons-vue'
import { ElDrawer } from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import { computed, nextTick, ref, watch } from 'vue'
import { errorText } from '../api/http'
import { loadPreview } from '../utils/citations'
import type { ChunkPreview, CitationTarget } from '../utils/citations'
import SafeMarkdown from './SafeMarkdown.vue'

const props = defineProps<{ open: boolean; target: CitationTarget | null }>()
const emit = defineEmits<{ 'update:open': [value: boolean] }>()
const preview = ref<ChunkPreview | null>(null)
const loading = ref(false)
const error = ref('')
const reload = ref(0)
const list = ref<HTMLElement>()

const focusId = computed(() => {
  const target = props.target
  if (!target) return null
  if ('citation' in target) return target.citation.chunk_id
  return 'chunkId' in target ? target.chunkId : null
})
const resolvedAnchor = computed(() =>
  preview.value?.chunks.find((chunk) => chunk.chunk_id === focusId.value),
)
const drawerTitle = computed(() => {
  const title = focusId.value === null ? '切块原文' : '引用原文'
  return preview.value ? title + ' · ' + preview.value.title : title
})

/** 在抽屉内容进入 DOM 后定位实际切块，供键盘用户接着阅读。 */
async function locate(): Promise<void> {
  if (!props.open || !resolvedAnchor.value) return
  await nextTick()
  const anchor = list.value?.querySelector<HTMLElement>('[data-chunk-id="' + focusId.value + '"]')
  anchor?.scrollIntoView({ block: 'start' })
  anchor?.focus({ preventScroll: true })
}

watch(
  [() => props.open, () => props.target, reload],
  async ([open, target], _, onCleanup) => {
    preview.value = null
    error.value = ''
    loading.value = false
    if (!open || !target) return

    const request = new AbortController()
    onCleanup(() => request.abort())
    loading.value = true
    try {
      const result = await loadPreview(target, request.signal)
      if (request.signal.aborted) return
      preview.value = result
    } catch (failure) {
      if (!request.signal.aborted) error.value = errorText(failure)
    } finally {
      if (!request.signal.aborted) loading.value = false
    }
    if (!request.signal.aborted) await locate()
  },
  { immediate: true },
)
</script>

<template>
  <ElDrawer
    class="drawer source-drawer"
    :model-value="open"
    append-to-body
    size="min(680px, 100vw)"
    :title="drawerTitle"
    @update:model-value="emit('update:open', $event)"
    @opened="locate"
  >
    <div v-if="loading" class="empty" role="status"><Loading class="icon spin" />正在读取原文</div>
    <div v-else-if="error" class="alert" role="alert">
      <Warning class="icon" />{{ error }}
      <button class="btn compact" type="button" @click="reload++">
        <Refresh class="icon" />重试
      </button>
    </div>
    <template v-else-if="preview">
      <div class="preview-heading">
        <Collection class="icon" />
        <div>
          <p v-if="resolvedAnchor" class="quiet">
            {{ resolvedAnchor.section_title || '正文' }}
            <span v-if="resolvedAnchor.page_no !== null">
              · PDF 第 {{ resolvedAnchor.page_no }} 页</span
            >
          </p>
          <p v-else class="quiet">{{ preview.chunks.length }} 个切块</p>
        </div>
      </div>

      <p v-if="focusId !== null && !resolvedAnchor" class="alert warning">
        <Warning class="icon" />当前文档没有这个切块，索引可能已更新。
      </p>
      <p v-if="!preview.chunks.length" class="empty"><Document class="icon" />暂无可预览的切块</p>
      <div ref="list" class="preview-list">
        <article
          v-for="chunk in preview.chunks"
          :key="chunk.chunk_id"
          :data-chunk-id="chunk.chunk_id"
          class="surface chunk"
          :class="{ 'chunk-highlight': chunk.chunk_id === focusId }"
          tabindex="-1"
        >
          <header class="chunk-head">
            <h3 class="wrap">{{ chunk.section_title || '正文' }}</h3>
            <span v-if="chunk.chunk_id === focusId" class="chunk-hit">
              <Location class="icon" />引用位置
            </span>
          </header>
          <p class="chunk-meta">
            <span
              ><component :is="chunk.block_type === 'table' ? Grid : Document" class="icon" />
              {{ chunk.block_type === 'table' ? '表格' : '正文' }}
            </span>
            <span>切块 {{ chunk.chunk_index }}</span>
            <span v-if="chunk.page_no !== null">PDF 第 {{ chunk.page_no }} 页</span>
          </p>
          <SafeMarkdown :source="chunk.content" />
        </article>
      </div>
    </template>
  </ElDrawer>
</template>

<style scoped>
.preview-heading {
  display: flex;
  gap: 11px;
  align-items: flex-start;
  margin-bottom: 20px;
}
.preview-heading > .icon {
  margin-top: 4px;
  color: var(--accent);
}
.preview-heading p {
  margin-top: 4px;
}
.preview-list {
  display: grid;
  gap: 12px;
  min-width: 0;
  margin-top: 12px;
}
.chunk {
  min-width: 0;
  padding: 14px;
  scroll-margin-block: 12px;
}
.chunk-head,
.chunk-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.chunk-head {
  justify-content: space-between;
}
.chunk-meta {
  font-size: 12px;
  margin: 6px 0 13px;
  color: var(--muted);
}
.chunk-highlight {
  border-color: #7d8ee5;
  background: #f3f5ff;
  box-shadow: inset 3px 0 #5368cb;
}
.chunk-highlight:focus {
  outline: 2px solid #7d8ee5;
  outline-offset: 2px;
}
.chunk-hit {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
}
</style>
