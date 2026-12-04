<script setup lang="ts">
import {
  Close,
  Collection,
  Delete,
  Document,
  Files,
  Link,
  Loading,
  Refresh,
  Upload,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ElDialog, ElMessage, ElMessageBox } from 'element-plus'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/message-box/style/css'
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { errorText } from '../api/http'
import {
  deleteDocument,
  importDocument,
  listDocuments,
  reindexDocument,
  uploadDocument,
} from '../api/kb'
import type { KbDocument, SourceType, Visibility } from '../api/kb'
import CitationDrawer from '../components/CitationDrawer.vue'
import StatusTag from '../components/StatusTag.vue'
import { useAuthStore } from '../stores/auth'
import type { CitationTarget } from '../utils/citations'
import { displayTime } from '../utils/presentation'
import { usePolling } from '../utils/usePolling'

const auth = useAuthStore()
const documents = ref<KbDocument[]>([])
const loading = ref(false)
const listError = ref('')
const formError = ref('')
const mode = ref<'upload' | 'url' | null>(null)
const file = ref<File | null>(null)
const url = ref('')
const visibility = ref<Visibility>('admin_only')
const submitting = ref(false)
const changes = reactive(new Set<number>())
const previewOpen = ref(false)
const previewTarget = ref<CitationTarget | null>(null)
let request: AbortController | undefined

const formats: Record<SourceType, string> = {
  pdf: 'PDF',
  docx: 'DOCX',
  markdown: 'Markdown',
  web_url: '网页公告',
}
const ready = computed(
  () => documents.value.filter((document) => document.status === 'ready').length,
)
const indexing = computed(() => documents.value.filter(isProcessing).length)
const failed = computed(
  () => documents.value.filter((document) => document.status === 'failed').length,
)

function isProcessing(document: KbDocument): boolean {
  return document.status === 'pending' || document.status === 'indexing'
}

async function refresh(): Promise<void> {
  request?.abort()
  const current = new AbortController()
  request = current
  loading.value = true
  listError.value = ''
  try {
    const result = await listDocuments(current.signal)
    if (!current.signal.aborted) documents.value = result
  } catch (error) {
    if (!current.signal.aborted) listError.value = errorText(error)
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}

function openForm(kind: 'upload' | 'url'): void {
  if (!auth.isAdmin) return
  file.value = null
  url.value = ''
  visibility.value = 'admin_only'
  formError.value = ''
  mode.value = kind
}

async function submit(): Promise<void> {
  if (!auth.isAdmin || submitting.value || !mode.value) return
  formError.value = ''
  const selected = file.value
  const link = url.value.trim()
  if (mode.value === 'upload' && (!selected || !/\.(pdf|docx|md|markdown)$/i.test(selected.name))) {
    formError.value = '请选择 PDF、DOCX 或 Markdown 文件'
    return
  }
  if (mode.value === 'url' && !/^https?:\/\//i.test(link)) {
    formError.value = '请输入公开教务公告的 HTTP 或 HTTPS 链接'
    return
  }

  submitting.value = true
  try {
    const document =
      mode.value === 'upload' && selected
        ? await uploadDocument(selected, visibility.value)
        : await importDocument(link, visibility.value)
    documents.value = [document, ...documents.value.filter((row) => row.id !== document.id)]
    mode.value = null
    ElMessage.success('已提交文档，正在等待索引')
    await refresh()
  } catch (error) {
    formError.value = errorText(error)
  } finally {
    submitting.value = false
  }
}

async function reindex(document: KbDocument): Promise<void> {
  if (!auth.isAdmin || isProcessing(document) || changes.has(document.id)) return
  changes.add(document.id)
  try {
    const queued = await reindexDocument(document.id)
    documents.value = documents.value.map((row) => (row.id === document.id ? queued : row))
    ElMessage.success('已提交索引重建')
    await refresh()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    changes.delete(document.id)
  }
}

async function remove(document: KbDocument): Promise<void> {
  if (!auth.isAdmin || changes.has(document.id)) return
  changes.add(document.id)
  try {
    await ElMessageBox.confirm('确认删除《' + document.title + '》及其切块和索引？', '删除文档', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
    await deleteDocument(document.id)
    documents.value = documents.value.filter((row) => row.id !== document.id)
    ElMessage.success('文档已删除')
    await refresh()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(errorText(error))
  } finally {
    changes.delete(document.id)
  }
}

function preview(document: KbDocument): void {
  if (document.status !== 'ready') return
  previewTarget.value = { document }
  previewOpen.value = true
}

onMounted(refresh)
onUnmounted(() => request?.abort())
usePolling(() => indexing.value > 0, refresh)
</script>

<template>
  <div class="page">
    <header class="page-heading">
      <div>
        <h1>知识库</h1>
        <p>
          {{
            auth.isAdmin ? '管理教务制度、公开公告及其检索索引。' : '查阅公开教务制度与切块原文。'
          }}
        </p>
      </div>
      <div class="actions">
        <button class="btn" type="button" :disabled="loading" @click="refresh">
          <component :is="loading ? Loading : Refresh" class="icon" :class="{ spin: loading }" />
          刷新
        </button>
        <template v-if="auth.isAdmin">
          <button class="btn" type="button" @click="openForm('url')">
            <Link class="icon" /> 导入公告
          </button>
          <button class="btn primary" type="button" @click="openForm('upload')">
            <Upload class="icon" /> 上传文档
          </button>
        </template>
      </div>
    </header>

    <section class="kb-counts section" aria-label="知识库概况">
      <div class="surface panel-pad">
        <Collection class="icon" /><span
          ><small>可见文档</small><strong>{{ documents.length }}</strong></span
        >
      </div>
      <div class="surface panel-pad">
        <Document class="icon" /><span
          ><small>就绪文档</small><strong>{{ ready }}</strong></span
        >
      </div>
      <div v-if="auth.isAdmin" class="surface panel-pad">
        <Loading class="icon" /><span
          ><small>正在处理</small><strong>{{ indexing }}</strong></span
        >
      </div>
      <div v-if="auth.isAdmin" class="surface panel-pad">
        <Warning class="icon" /><span
          ><small>索引失败</small><strong>{{ failed }}</strong></span
        >
      </div>
    </section>

    <section class="surface" aria-labelledby="documents-title">
      <div class="section-heading panel-pad kb-table-header">
        <h2 id="documents-title">文档列表</h2>
        <p v-if="indexing" class="quiet" role="status">
          <Loading class="icon spin" /> 有 {{ indexing }} 份文档正在处理
        </p>
      </div>
      <p v-if="listError" class="alert table-error" role="alert">
        <Warning class="icon" />{{ listError }}
      </p>
      <div v-if="documents.length" class="table-wrap" tabindex="0" aria-label="文档元数据">
        <table class="data-table documents-table">
          <thead>
            <tr>
              <th scope="col">文档</th>
              <th scope="col">可见性</th>
              <th scope="col">状态</th>
              <th scope="col">切块</th>
              <th scope="col">最近更新</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="document in documents" :key="document.id">
              <td class="document-name">
                <div class="doc-name">
                  <span class="doc-icon"
                    ><component
                      :is="document.source_type === 'web_url' ? Link : Document"
                      class="icon"
                  /></span>
                  <div>
                    <button
                      v-if="document.status === 'ready'"
                      class="text-link wrap"
                      type="button"
                      @click="preview(document)"
                    >
                      {{ document.title }}
                    </button>
                    <strong v-else class="wrap">{{ document.title }}</strong>
                    <p class="quiet">{{ formats[document.source_type] }}</p>
                    <p v-if="document.error_message" class="doc-error wrap">
                      {{ document.error_message }}
                    </p>
                  </div>
                </div>
              </td>
              <td><StatusTag :value="document.visibility" /></td>
              <td><StatusTag :value="document.status" /></td>
              <td class="mono">{{ document.chunk_count }}</td>
              <td class="nowrap">{{ displayTime(document.updated_at) }}</td>
              <td>
                <div class="actions doc-actions">
                  <button
                    class="btn compact ghost"
                    type="button"
                    :disabled="document.status !== 'ready'"
                    :aria-label="'预览 ' + document.title"
                    @click="preview(document)"
                  >
                    <View class="icon" /> 预览
                  </button>
                  <template v-if="auth.isAdmin">
                    <button
                      class="btn compact ghost"
                      type="button"
                      :disabled="isProcessing(document) || changes.has(document.id)"
                      @click="reindex(document)"
                    >
                      <Refresh class="icon" /> 重建索引
                    </button>
                    <button
                      class="btn compact danger ghost"
                      type="button"
                      :disabled="changes.has(document.id)"
                      @click="remove(document)"
                    >
                      <Delete class="icon" /> 删除
                    </button>
                  </template>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else-if="loading" class="empty" role="status">
        <Loading class="icon spin" />正在读取文档
      </div>
      <div v-else-if="!listError" class="empty">
        <Files class="icon" /><strong>暂无可见文档</strong>
        <p v-if="auth.isAdmin">上传制度文件或导入公告后，可在这里查看索引进度。</p>
      </div>
    </section>

    <ElDialog
      v-if="auth.isAdmin"
      :model-value="mode !== null"
      :title="mode === 'upload' ? '上传文档' : '导入教务公告'"
      width="460px"
      :show-close="!submitting"
      :close-on-click-modal="!submitting"
      :close-on-press-escape="!submitting"
      @update:model-value="!$event && (mode = null)"
    >
      <form class="stack" @submit.prevent="submit">
        <div v-if="formError" class="alert" role="alert">
          <Warning class="icon" />{{ formError }}
        </div>
        <div v-if="mode === 'upload'" class="field">
          <label for="upload-document">文件</label>
          <input
            id="upload-document"
            type="file"
            accept=".pdf,.docx,.md,.markdown"
            required
            :disabled="submitting"
            @change="file = ($event.target as HTMLInputElement).files?.[0] ?? null"
          />
          <span class="quiet">支持 PDF、DOCX 和 Markdown。</span>
        </div>
        <div v-else class="field">
          <label for="notice-url">公告地址</label>
          <input
            id="notice-url"
            v-model="url"
            type="url"
            maxlength="512"
            placeholder="https://"
            required
            :disabled="submitting"
          />
        </div>
        <div class="field">
          <label for="visibility">可见范围</label>
          <select id="visibility" v-model="visibility" :disabled="submitting">
            <option value="admin_only">仅管理员</option>
            <option value="public">公开（学生可见）</option>
          </select>
        </div>
        <div class="actions form-actions">
          <button class="btn" type="button" :disabled="submitting" @click="mode = null">
            <Close class="icon" /> 取消
          </button>
          <button class="btn primary" type="submit" :disabled="submitting">
            <component
              :is="submitting ? Loading : mode === 'upload' ? Upload : Link"
              class="icon"
              :class="{ spin: submitting }"
            />
            {{ submitting ? '正在提交' : mode === 'upload' ? '提交上传' : '提交导入' }}
          </button>
        </div>
      </form>
    </ElDialog>
    <CitationDrawer v-model:open="previewOpen" :target="previewTarget" />
  </div>
</template>

<style scoped>
.kb-counts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 185px), 1fr));
  gap: 12px;
}
.kb-counts > div {
  display: flex;
  gap: 13px;
  align-items: center;
}
.kb-counts > div > .icon {
  width: 33px;
  height: 33px;
  padding: 6px;
  border-radius: 8px;
  color: var(--accent);
  background: var(--tint);
}
.kb-counts small,
.kb-counts strong {
  display: block;
}
.kb-counts small {
  color: var(--muted);
}
.kb-counts strong {
  color: var(--ink);
  font-size: 22px;
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
}
.kb-table-header {
  margin: 0;
}
.documents-table {
  min-width: 720px;
}
.document-name {
  min-width: 230px;
  width: 40%;
}
.doc-name {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.doc-name strong {
  color: var(--ink);
}
.doc-icon {
  width: 29px;
  height: 29px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: var(--tint);
  color: var(--accent);
}
.doc-error {
  color: var(--danger);
  font-size: 12px;
}
.doc-actions {
  gap: 4px;
}
.doc-actions > button {
  white-space: nowrap;
}
.table-error {
  margin: 0 14px 12px;
}
.form-actions {
  justify-content: flex-end;
}
</style>
