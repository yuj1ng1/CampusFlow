import type { Citation } from '../api/chat'
import { ApiError } from '../api/http'
import { listDocuments, readChunks } from '../api/kb'
import type { Chunk, KbDocument } from '../api/kb'

export type CitationTarget = { citation: Citation } | { document: KbDocument } | { chunkId: number }

export interface ChunkPreview {
  title: string
  chunks: Chunk[]
}

export function referencedChunks(answer: string): number[] {
  return [
    ...new Set(Array.from(answer.matchAll(/\[chunk_(\d{1,16})\]/g), ([, id]) => Number(id))),
  ].filter((id) => Number.isSafeInteger(id) && id > 0)
}

/** 旧会话仅持久化正文时，通过当前身份可见且就绪的文档解析原文锚点。 */
export async function loadPreview(
  target: CitationTarget,
  signal: AbortSignal,
): Promise<ChunkPreview> {
  if ('document' in target) {
    return { title: target.document.title, chunks: await readChunks(target.document.id, signal) }
  }
  if ('citation' in target) {
    return {
      title: target.citation.doc_title,
      chunks: await readChunks(target.citation.doc_id, signal),
    }
  }

  const visible = (await listDocuments(signal)).filter((document) => document.status === 'ready')
  let failure: unknown
  for (let offset = 0; offset < visible.length; offset += 4) {
    signal.throwIfAborted()
    const group = visible.slice(offset, offset + 4)
    const results = await Promise.allSettled(
      group.map(async (document) => ({
        title: document.title,
        chunks: await readChunks(document.id, signal),
      })),
    )
    for (const result of results) {
      if (
        result.status === 'fulfilled' &&
        result.value.chunks.some((chunk) => chunk.chunk_id === target.chunkId)
      ) {
        return result.value
      }
      if (result.status === 'rejected') {
        const error: unknown = result.reason
        if (!(error instanceof ApiError) || ![404, 409].includes(error.status)) failure ??= error
      }
    }
  }
  signal.throwIfAborted()
  if (failure) throw failure
  throw new ApiError(404, 'CHUNK_NOT_FOUND', '当前可见的就绪文档中找不到该引用')
}
