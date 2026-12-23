import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { request } from './http'

type User = { id: string; username: string; display_name: string; role?: 'admin' | 'user' }
type AuthMode = 'sso' | 'local' | 'none'
type AuthConfig = { mode: AuthMode; login_url: string; oss_enabled?: boolean }
const Context = createContext<{ user: User; logout: () => void; authMode: AuthMode; ossEnabled: boolean }>({
  user: { id: '', username: '', display_name: '' }, logout: () => {}, authMode: 'local', ossEnabled: false,
})
export const useAccount = () => useContext(Context)

export default function Auth({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [config, setConfig] = useState<AuthConfig | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const loggingOut = useRef(false)
  const logoutAttempted = useRef(false)
  function enter() {
    const target = location.pathname + location.search + location.hash
    location.assign('/api/auth/oidc/login?returnTo=' + encodeURIComponent(target))
  }
  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const c = await request<AuthConfig>('/api/auth/config')
      setConfig(c)
      const response = await fetch('/api/auth/me', { credentials: 'same-origin', cache: 'no-store' })
      if (response.ok) {
        setUser(await response.json() as User)
      } else if (response.status === 401) {
        setUser(null)
        if (c.mode === 'sso') {
          if (logoutAttempted.current) {
            setError('退出结果尚未确认，请重试统一退出或联系管理员。')
          } else if (new URLSearchParams(location.search).has('auth_error')) {
            setError('统一登录未完成，请重试或联系管理员。')
          } else {
            enter()
          }
        }
      } else {
        throw new Error('账户服务暂时不可用，请稍后重试。')
      }
    } catch {
      setError('无法连接账户服务，请检查网络后重试。')
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void load()
    const expired = () => { setUser(null); void load() }
    window.addEventListener('session-expired', expired)
    return () => window.removeEventListener('session-expired', expired)
  }, [load])
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      setUser(await request<User>('/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }) }))
      setPassword('')
    } catch {
      setError('登录失败，请检查账号或联系管理员。')
    } finally { setBusy(false) }
  }
  async function logout() {
    if (loggingOut.current) return
    loggingOut.current = true
    logoutAttempted.current = true
    setBusy(true)
    try {
      const result = await request<{ logout_url?: string }>('/api/auth/logout', { method: 'POST' })
      setUser(null)
      location.assign(result.logout_url || '/')
    } catch {
      setError('退出结果尚未确认，请重试或联系管理员。')
    } finally { loggingOut.current = false; setBusy(false) }
  }
  if (loading) return <main className="page" role="status">正在验证登录状态…</main>
  if (!user && config?.mode === 'none') return <main className="auth-page"><section className="auth-card">
    <div className="brand-mark" aria-hidden="true">AT</div><h1>学术论文翻译</h1>
    {error && <p className="error notice" role="alert">{error}</p>}
    <p>单机模式无需登录，当前未能读取本机用户，请确认后端服务正常后重试。</p>
    <button className="btn primary" onClick={() => void load()} disabled={busy}>重试</button>
  </section></main>
  if (!user) return <main className="auth-page"><section className="auth-card">
    <div className="brand-mark" aria-hidden="true">AT</div><h1>学术论文翻译</h1>
    {error && <p className="error notice" role="alert">{error}</p>}
    {config?.mode === 'local' ? <form className="auth-form" onSubmit={submit}>
      <p>本地开发登录</p>
      <label htmlFor="auth-username">用户名<input id="auth-username" autoComplete="username" required value={username} onChange={e => setUsername(e.target.value)} /></label>
      <label htmlFor="auth-password">密码<input id="auth-password" type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} /></label>
      <button className="btn primary" disabled={busy}>登录</button>
    </form> : <>
      <p>通过企业统一身份进入个人翻译空间。</p>
      <button className="btn primary" onClick={logoutAttempted.current ? () => location.assign('/api/auth/oidc/logged-out') : config ? enter : () => { void load() }} disabled={busy}>{logoutAttempted.current ? '处理统一退出' : '重新登录'}</button>
    </>}
  </section></main>
  return <Context.Provider value={{ user, logout: () => { void logout() }, authMode: config?.mode || 'local', ossEnabled: !!config?.oss_enabled }}>
    {busy && <div role="status" aria-live="polite" className="notice">正在退出统一登录…</div>}
    {error && <div role="alert" className="error notice">{error}</div>}{children}
  </Context.Provider>
}
