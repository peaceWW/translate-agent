import { runningStates, type DocumentStatus } from './generatedContract'
const labels: Record<DocumentStatus, string> = { uploaded: '待翻译', queued: '排队中', parsing: '准备中', annotating: '准备中', translating: '翻译中', qa: '处理中', composing: '生成译文中', completed: '已完成', failed: '翻译失败' }
export const isRunning = (status: string) => runningStates.includes(status)

// Preserve unknown-status fallback for legacy documents and callers.
export const statusLabel: Readonly<Record<string, string>> = labels
