export async function request<T>(url: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const { timeoutMs, signal, ...rest } = init || {}
  const controller = timeoutMs ? new AbortController() : undefined
  const timer = timeoutMs ? window.setTimeout(() => controller?.abort(), timeoutMs) : undefined
  const onAbort = () => controller?.abort()
  if (controller && signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', onAbort, { once: true })
  }
  try {
    const res = await fetch(url, { ...rest, signal: controller?.signal ?? signal })
    if (res.status === 401 && !url.startsWith("/api/auth")) window.dispatchEvent(new Event("session-expired"))
    if (!res.ok) {
      const text = await res.text()
      throw new Error(text || res.statusText)
    }
    return res.json() as Promise<T>
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('请求超时，请稍后重试')
    throw error
  } finally {
    if (timer) window.clearTimeout(timer)
    signal?.removeEventListener('abort', onAbort)
  }
}
