import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, matchPath } from 'react-router-dom'
import { api } from './api'
import './App.css'
import { useAccount } from './Auth'

const navItems = [
  { to: '/translate', label: '翻译列表' },
  { to: '/history', label: '历史记录' },
  { to: '/terms', label: '我的术语库' },
  { to: '/models', label: '模型配置' },
]

export default function App() {
  const {user,logout} = useAccount()
  const location = useLocation()
  const docId = matchPath('/translate/:docId', location.pathname)?.params.docId
  const [documentTab, setDocumentTab] = useState<{ to: string; label: string } | null>(null)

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
          {documentTab && <NavLink to={documentTab.to} end title={documentTab.label}
            className={({ isActive }) => `nav-item document-tab${isActive ? ' active' : ''}`}>
            <span className="document-tab-label">文档详情 · {documentTab.label}</span>
          </NavLink>}
        </nav>
        <div className="account-menu"><span className="account-avatar" aria-hidden="true">{(user.display_name || user.username).slice(0,1)}</span><span className="account-name" title={user.display_name}>{user.display_name}</span><button className="btn ghost" onClick={logout}>退出登录</button></div>
      </header>
      <main className="main">
        <Outlet />
      </main>
    </div>
  )
}
