import { http } from './http'

export type Visibility = 'public' | 'admin_only'
export type DocumentStatus = 'pending' | 'indexing' | 'ready' | 'failed'
export type SourceType = 'pdf' | 'docx' | 'markdown' | 'web_url'

export interface KbDocument {
  id: number
  title: string
  source_type: SourceType
  visibility: Visibility
  status: DocumentStatus
  chunk_count: number
  error_message: string | null
  created_at: string
  updated_at: string
}

export interface Chunk {
  chunk_id: number
  doc_id: number
  chunk_index: number
  section_title: string | null
  page_no: number | null
  block_type: 'text' | 'table'
  content: string
}

export async function listDocuments(signal?: AbortSignal): Promise<KbDocument[]> {
  return (await http.get<KbDocument[]>('/kb/documents', { signal })).data
}

export async function readChunks(docId: number, signal?: AbortSignal): Promise<Chunk[]> {
  return (await http.get<Chunk[]>('/kb/documents/' + docId + '/chunks', { signal })).data
}

export async function uploadDocument(file: File, visibility: Visibility): Promise<KbDocument> {
  const data = new FormData()
  data.append('file', file)
  data.append('visibility', visibility)
  return (await http.post<KbDocument>('/kb/upload', data, { timeout: 90_000 })).data
}

export async function importDocument(url: string, visibility: Visibility): Promise<KbDocument> {
  return (await http.post<KbDocument>('/kb/import-url', { url, visibility })).data
}

export async function reindexDocument(docId: number): Promise<KbDocument> {
  return (await http.post<KbDocument>('/kb/documents/' + docId + '/reindex')).data
}

export async function deleteDocument(docId: number): Promise<void> {
  await http.delete('/kb/documents/' + docId)
}
