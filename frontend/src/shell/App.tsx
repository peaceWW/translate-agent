import { useEffect, useState } from 'react'
import { Outlet, matchPath, useLocation } from 'react-router-dom'
import { modelApi, type ModelHealth } from '../system/modelApi'
import { api } from '../translation/api'
import './App.css'
import { useAccount } from '../system/Auth'
import NavTree, { type TreeGroup } from './NavTree'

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
  const { user, logout, authMode } = useAccount()
  const location = useLocation()
  const docId = matchPath('/translate/:docId', location.pathname)?.params.docId
  const [documentTab, setDocumentTab] = useState<{ to: string; label: string } | null>(null)
  const [bannerDismissed, setBannerDismissed] = useState(false)
  const health = useModelHealth()
  // Re-arm the banner after the endpoint recovers, so a new outage is noticed.
  useEffect(() => { if (health?.ok) setBannerDismissed(false) }, [health?.ok])

  useEffect(() => {
    if (!docId) {
      setDocumentTab(null)
      return
    }
    let active = true
    const to = `/translate/${docId}`
    setDocumentTab({ to, label: '文档详情' })
    void api.getDoc(docId).then(({ meta }) => {
      if (active) setDocumentTab({ to, label: meta.filename })
    }).catch(() => undefined)
    return () => { active = false }
  }, [docId])

  const groups: TreeGroup[] = [
    {
      id: 'workspace',
      label: '翻译工作台',
      items: [
        { to: '/translate', label: '翻译列表', end: true },
        ...(documentTab ? [{ to: documentTab.to, label: documentTab.label, end: true }] : []),
        { to: '/history', label: '历史记录' },
        { to: '/terms', label: '我的术语库' },
      ],
    },
    {
      id: 'system',
      label: '系统',
      items: authMode !== 'none' && user.role === 'admin'
        ? [{ to: '/models', label: '模型配置', end: true }]
        : [],
    },
  ]

  return (
    <div className="app-shell">
      <aside className="rail">
        <div className="rail-brand">
          <div className="brand-mark" aria-hidden="true">AT</div>
          <div className="rail-brand-text">
            <div className="brand-title">AcademicTranslate</div>
            <div className="brand-sub">专业学术论文翻译智能体</div>
          </div>
        </div>
        <NavTree groups={groups} />
        <div className="rail-foot">
          <div className="rail-user">
            <span className="account-avatar" aria-hidden="true">{(user.display_name || user.username || '·').slice(0, 1)}</span>
            <span className="account-name" title={user.display_name || user.username}>{user.display_name || user.username}</span>
          </div>
          {authMode !== 'none' && <button type="button" className="btn ghost rail-logout" onClick={logout}>退出登录</button>}
        </div>
      </aside>
      <main className="main">
        {health && !health.ok && !bannerDismissed && (
          <div className="model-health-banner" role="alert">
            <div>
              <strong>大模型当前不可用</strong>
              <span>{health.message}。正在翻译的任务会快速失败，不影响浏览与历史记录。</span>
            </div>
            <button type="button" className="btn ghost" onClick={() => setBannerDismissed(true)}>知道了</button>
          </div>
        )}
        <Outlet />
      </main>
    </div>
  )
}
