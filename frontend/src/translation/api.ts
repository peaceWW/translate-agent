import { request } from '../system/http'

export type BlockType = "title" | "abstract" | "section" | "paragraph" | "caption" | "table_text" | "footnote" | "formula" | "figure" | "table" | "header" | "footer" | "page_number" | "reference" | "unknown"

export type DocumentMeta = {
  oss_upload_status: string
  oss_upload_message: string
  oss_object_key: string | null
  selected_pages: Array<number> | null
  protected_terms: Array<string>
  doc_id: string
  filename: string
  page_count: number
  status: string
  progress: number
  source_lang: string
  target_lang: string
  created_at: string
  message: string
  translation_model: string | null
  translation_provider: string | null
  output_ready: boolean
  translation_run_id: string | null
  completed_pages: Array<number>
  translated_pages: Array<number>
  current_page: number | null
}

export type QASummary = {
  numeric_fidelity: boolean
  unit_fidelity: boolean
  formula_fidelity: boolean
  citation_fidelity: boolean
  missing_paragraphs: number
  overall_pass: boolean
  details: Array<string>
}

export type TranslatedBlock = {
  source_id: string
  page: number
  type: BlockType
  source_text: string
  translated_text: string
  translate: boolean
  protected_hits: Array<string>
  qa: Record<string, unknown>
}

export type TranslateResult = {
  translation_run_id: string | null
  doc_id: string
  status: string
  progress: number
  blocks: Array<TranslatedBlock>
  qa: QASummary
  layout_report: LayoutReport
  output_pdf: string | null
  message: string
}

export type LayoutReport = { version?: number; status?: string; translated_blocks?: number; protected_regions_checked?: number; layout_condensations?: number; page_failures?: {page: number; reason: string}[]; retained_blocks?: {page: number; source_id: string; reason: string}[]; details?: string[]; coverage_counts?: Record<string, number>; block_outcomes?: {source_id: string; page: number; translation_status: string; layout_status: string; reason?: string; source_preview?: string}[] }

export const api = {
  upload: async (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<DocumentMeta>('/api/documents/upload', { method: 'POST', body: form })
  },

  listDocs: () => request<DocumentMeta[]>('/api/documents', { timeoutMs: 8000 }),

  deleteDoc: (docId: string) =>
    request<{ ok: boolean; doc_id: string }>(`/api/documents/${docId}`, { method: 'DELETE' }),

  getDoc: (docId: string) =>
    request<{ meta: DocumentMeta; result: TranslateResult | null }>(`/api/documents/${docId}`),

  uploadTranslated: (docId: string) => request<DocumentMeta>(`/api/documents/${docId}/upload-translated`, { method: 'POST' }),
  getProgress: (docId: string) =>
    request<{ meta: DocumentMeta; revision: string }>(`/api/documents/${docId}/progress`),

  translate: (docId: string, body?: { source_lang?: string; target_lang?: string; repair_only?: boolean; pages?: number[] }) =>
    request<DocumentMeta>(`/api/documents/${docId}/translate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body ?? { source_lang: 'en', target_lang: 'zh' }),
    }),

  cancelTranslate: (docId: string) =>
    request<{ ok: boolean; message: string }>(`/api/documents/${docId}/cancel`, { method: 'POST' }),

  rebuildLayout: (docId: string) => request<TranslateResult>(`/api/documents/${docId}/rebuild-layout`, { method: 'POST' }),

  getResult: (docId: string) => request<TranslateResult | { status: string; progress: number; message: string }>(`/api/documents/${docId}/result`),

  retranslate: (docId: string, sourceId: string, body: { manual_text?: string }) =>
    request<TranslatedBlock>(`/api/documents/${docId}/blocks/${sourceId}/retranslate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),

  chat: (docId: string, question: string, page?: number) =>
    request<{ answer: string; citations: string[] }>('/api/documents/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ doc_id: docId, question, page }),
    }),
}
