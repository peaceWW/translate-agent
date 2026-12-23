import type { DocumentMeta } from './api'
import { isRunning } from './documentStatus'

export type StatusFilter = 'all' | 'pending' | 'running' | 'completed' | 'failed'

export const statusFilterOptions: ReadonlyArray<{ value: StatusFilter; label: string }> = [
  { value: 'all', label: '全部状态' },
  { value: 'pending', label: '待翻译' },
  { value: 'running', label: '进行中' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
]

export const PAGE_SIZE = 10

export function matchesStatus(status: string, filter: StatusFilter): boolean {
  if (filter === 'all') return true
  if (filter === 'running') return isRunning(status)
  return status === filter
}

export function filterDocuments(
  documents: DocumentMeta[],
  query: string,
  status: StatusFilter,
): DocumentMeta[] {
  const needle = query.trim().toLowerCase()
  return documents.filter((doc) =>
    matchesStatus(doc.status, status) &&
    (!needle || doc.filename.toLowerCase().includes(needle)))
}

export function pageCount(total: number): number {
  return Math.max(1, Math.ceil(total / PAGE_SIZE))
}

export function pageSlice<T>(items: T[], page: number): T[] {
  return items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
}
