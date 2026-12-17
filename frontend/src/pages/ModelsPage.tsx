import { useEffect, useState } from 'react'
import { api, type LLMConfig } from '../api'

export default function ModelsPage() {
  const [config, setConfig] = useState<LLMConfig>()
  const [message, setMessage] = useState('')
  const [checks, setChecks] = useState<Awaited<ReturnType<typeof api.testLLM>>['checks']>([])
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.getPublicConfig().then(setConfig).catch(() => setMessage('无法读取全局配置，请刷新重试。'))
  }, [])

  async function test() {
    setBusy(true)
    setChecks([])
    setMessage('')
    try {
      const result = await api.testLLM()
      setChecks(result.checks)
      setMessage(result.message)
    } catch {
      setMessage('连接测试失败，请联系管理员。')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <header className="page-header">
        <h1>模型配置</h1>
        <p className="muted">所有账户共用同一配置。配置由管理员维护，已启动的任务继续使用原配置。</p>
      </header>
      <section className="config-card card">
        {config ? <>
          <h2>{config.model}</h2>
          <p>服务地址　{config.base_url}</p>
          <p>最大输出　{config.max_tokens} tokens</p>
          <button className="btn ghost" disabled={busy} onClick={test}>
            {busy ? '测试中…' : '测试连接'}
          </button>
        </> : !message && <p>正在读取配置…</p>}
        <p role="status">{message}</p>
        {checks.map(check => <p key={check.role}>{check.label} · {check.message}</p>)}
      </section>
    </div>
  )
}
