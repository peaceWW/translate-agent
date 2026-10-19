import type { DocumentMeta, TranslatedBlock, TranslateResult as WireTranslateResult } from './generatedContract'
export type { DocumentMeta, QASummary, TranslatedBlock } from './generatedContract'

export type LayoutReport = { version?: number; status?: string; translated_blocks?: number; protected_regions_checked?: number; layout_condensations?: number; page_failures?: {page: number; reason: string}[]; retained_blocks?: {page: number; source_id: string; reason: string}[]; details?: string[]; coverage_counts?: Record<string, number>; block_outcomes?: {source_id: string; page: number; translation_status: string; layout_status: string; reason?: string; source_preview?: string}[] }
export type TranslateResult = WireTranslateResult<LayoutReport>

export type LLMConfig = {
  translation_mode?: 'auto' | 'text' | 'vision'
  provider: string
  model: string
  api_key: string
  base_url: string
  max_tokens: number
  system_prompt: string
  translation_model: string
  translation_base_url: string
  translation_api_key: string
  body_font: 'yahei' | 'simsun'
  vision_model: string
  vision_base_url: string
  vision_api_key: string
  vision_scale: number
}

export type ModelHealth = {
  ok: boolean
  status: 'up' | 'down'
  model: string
  message: string
  checked_at: number
  circuit: { open: boolean; consecutive_failures: number; retry_after_seconds: number }
}

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (res.status === 401 && !url.startsWith("/api/auth")) window.dispatchEvent(new Event("session-expired"))
  if (!res.ok) {
    const text = await res.text()
    throw new Error(text || res.statusText)
  }
  return res.json() as Promise<T>
}

export const api = {
  health: () => request<{ status: string }>('/api/health'),

  upload: async (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<DocumentMeta>('/api/documents/upload', { method: 'POST', body: form })
  },

  listDocs: () => request<DocumentMeta[]>('/api/documents'),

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

  getPublicConfig: () => request<LLMConfig>('/api/llm/config'),

  modelHealth: (force = false) =>
    request<ModelHealth>(`/api/llm/health${force ? '?force=1' : ''}`),
  getDeepseekPreset: () => request<LLMConfig>('/api/llm/preset/deepseek'),
  getLLMConfig: () => request<LLMConfig>('/api/llm/config/raw'),

  saveLLMConfig: (config: LLMConfig) =>
    request<LLMConfig>('/api/llm/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }),

  testLLM: (config: LLMConfig) =>
    request<{ ok: boolean; message: string; checks: { role: string; label: string; model: string; inherited: boolean; ok: boolean; status: string; message: string }[] }>('/api/llm/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }),
}
