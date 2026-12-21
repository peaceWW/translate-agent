import { request } from './http'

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

export const modelApi = {
  getPublicConfig: () => request<LLMConfig>('/api/llm/config'),
  saveConfig: (body: LLMConfig) => request<LLMConfig>('/api/llm/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }),
  diagnostics: () => request<{
    auth_mode: string
    storage_backend: string
    model: string
    base_url: string
    log_path: string
    recent_logs: string[]
  }>('/api/admin/diagnostics'),

  modelHealth: (force = false) =>
    request<ModelHealth>(`/api/llm/health${force ? '?force=1' : ''}`),
  testLLM: () => request<{ ok: boolean; message: string; checks: { role: string; label: string; message: string }[] }>('/api/llm/test', { method: 'POST' }),
}
