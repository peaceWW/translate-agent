import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, matchPath } from 'react-router-dom'
import { modelApi, type ModelHealth } from '../system/modelApi'
import { api } from '../translation/api'
import './App.css'
import { useAccount } from '../system/Auth'

const navItems = [
  { to: '/translate', label: '翻译列表' },
  { to: '/history', label: '历史记录' },
  { to: '/terms', label: '我的术语库' },
]

function useModelHealth() {
  const [health, setHealth] = useState<ModelHealth | null>(null)
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout>
    // Poll slowly while healthy; re-check sooner while down so recovery
    // is picked up without the user refreshing.
    const tick = async () => {
      try {
        const next = await modelApi.modelHealth()
        if (active) setHealth(next)
        timer = setTimeout(tick, next.ok ? 60_000 : 15_000)
      } catch {
        if (active) timer = setTimeout(tick, 30_000)
      }
    }
    void tick()
    return () => { active = false; clearTimeout(timer) }
  }, [])
  return health
}

export default function App() {
  const {user,logout,authMode} = useAccount()
  const location = useLocation()
  const docId = matchPath('/translate/:docId', location.pathname)?.params.docId
  const [documentTab, setDocumentTab] = useState<{ to: string; label: string } | null>(null)
  const [bannerDismissed, setBannerDismissed] = useState(false)
  const health = useModelHealth()
  // Re-arm the banner after the endpoint recovers, so a new outage is noticed.
  useEffect(() => { if (health?.ok) setBannerDismissed(false) }, [health?.ok])

  useEffect(() => {
    if (!docId) return
    let active = true
    const to = `/translate/${docId}`
    setDocumentTab({ to, label: '文档详情' })
    void api.getDoc(docId).then(({ meta }) => {
      if (active) setDocumentTab({ to, label: meta.filename })
    }).catch(() => undefined)
    return () => { active = false }
  }, [docId])

  return (
    <div className="app-shell">
      <header className="sidebar app-header">
        <Link className="brand" to="/translate" aria-label="AcademicTranslate，返回翻译列表">
          <div className="brand-mark">AT</div>
          <div>
            <div className="brand-title">AcademicTranslate</div>
            <div className="brand-sub">专业学术论文翻译智能体</div>
          </div>
        </Link>
        <nav className="nav" aria-label="页面标签导航">
          {navItems.map((item) => (
            <NavLink end key={item.to} to={item.to} className={({ isActive }) => ((isActive || (item.to === '/translate' && location.pathname === '/')) ? 'nav-item active' : 'nav-item')}>
              {item.label}
            </NavLink>
          ))}
          {/* Single-machine mode ships its model connection in YAML, so no in-app settings entry. */}
          {authMode !== 'none' && user.role === 'admin' && (
            <NavLink end to="/models" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
              模型配置
            </NavLink>
          )}
          {documentTab && <NavLink to={documentTab.to} end title={documentTab.label}
            className={({ isActive }) => `nav-item document-tab${isActive ? ' active' : ''}`}>
            <span className="document-tab-label">文档详情 · {documentTab.label}</span>
          </NavLink>}
        </nav>
        <div className="account-menu"><span className="account-avatar" aria-hidden="true">{(user.display_name || user.username).slice(0,1)}</span><span className="account-name" title={user.display_name}>{user.display_name}</span>{authMode !== 'none' && <button className="btn ghost" onClick={logout}>退出登录</button>}</div>
      </header>
      <main className="main">
        {health && !health.ok && !bannerDismissed && (
          <div className="model-health-banner" role="alert">
            <div>
              <strong>大模型当前不可用</strong>
              <span>{health.message}。正在翻译的任务会快速失败，不影响浏览与历史记录。</span>
            </div>
            <button className="btn ghost" onClick={() => setBannerDismissed(true)}>知道了</button>
          </div>
        )}
        <Outlet />
      </main>
    </div>
  )
}
