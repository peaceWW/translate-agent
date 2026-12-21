import { useEffect, useState } from 'react'
import { modelApi, type LLMConfig } from './modelApi'
import { useAccount } from './Auth'

const emptyConfig: LLMConfig = {
  provider: 'deepseek',
  model: '',
  api_key: '',
  base_url: '',
  max_tokens: 16384,
  system_prompt: '',
  translation_model: '',
  translation_base_url: '',
  translation_api_key: '',
  body_font: 'yahei',
  vision_model: '',
  vision_base_url: '',
  vision_api_key: '',
  vision_scale: 2,
  translation_mode: 'auto',
}

export default function ModelsPage() {
  const { user } = useAccount()
  const admin = user.role === 'admin'
  const [config, setConfig] = useState<LLMConfig>()
  const [draft, setDraft] = useState<LLMConfig>(emptyConfig)
  const [message, setMessage] = useState('')
  const [checks, setChecks] = useState<Awaited<ReturnType<typeof modelApi.testLLM>>['checks']>([])
  const [busy, setBusy] = useState(false)
  const [logs, setLogs] = useState<string[]>([])

  useEffect(() => {
    modelApi.getPublicConfig().then((value) => {
      setConfig(value)
      setDraft(value)
    }).catch(() => setMessage('无法读取全局配置，请刷新重试。'))
    if (admin) {
      modelApi.diagnostics().then((value) => setLogs(value.recent_logs)).catch(() => undefined)
    }
  }, [admin])

  async function test() {
    setBusy(true)
    setChecks([])
    setMessage('')
    try {
      const result = await modelApi.testLLM()
      setChecks(result.checks)
      setMessage(result.message)
    } catch {
      setMessage('连接测试失败，请联系管理员。')
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    setBusy(true)
    setMessage('')
    try {
      const saved = await modelApi.saveConfig(draft)
      setConfig(saved)
      setDraft(saved)
      setMessage('全局配置已保存。已启动的任务继续使用原配置。')
    } catch {
      setMessage('保存失败，请检查模型名称和服务地址。')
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
        {config && !admin && <>
          <h2>{config.model}</h2>
          <p>服务地址　{config.base_url}</p>
          <p>最大输出　{config.max_tokens} tokens</p>
        </>}
        {admin && config && (
          <form className="form-grid" onSubmit={(event) => { event.preventDefault(); void save() }}>
            <label>模型名称<input value={draft.model} onChange={(event) => setDraft({ ...draft, model: event.target.value })} required /></label>
            <label>服务地址<input value={draft.base_url} onChange={(event) => setDraft({ ...draft, base_url: event.target.value })} required /></label>
            <label>最大输出<input type="number" value={draft.max_tokens} onChange={(event) => setDraft({ ...draft, max_tokens: Number(event.target.value) })} /></label>
            <label>API 密钥<input type="password" value={draft.api_key} onChange={(event) => setDraft({ ...draft, api_key: event.target.value })} placeholder="留空或 **** 表示保持原密钥" /></label>
            <label className="full">系统提示<textarea value={draft.system_prompt} onChange={(event) => setDraft({ ...draft, system_prompt: event.target.value })} /></label>
            <div className="full">
              <button className="btn primary" disabled={busy}>{busy ? '保存中…' : '保存配置'}</button>
            </div>
          </form>
        )}
        {config && (
          <button className="btn ghost" disabled={busy} onClick={() => { void test() }}>
            {busy ? '测试中…' : '测试连接'}
          </button>
        )}
        {!config && !message && <p>正在读取配置…</p>}
        <p role="status">{message}</p>
        {checks.map(check => <p key={check.role}>{check.label} · {check.message}</p>)}
      </section>
      {admin && (
        <section className="config-card card">
          <h2>系统诊断</h2>
          <p className="muted">仅管理员可查看最近运行日志。日志已脱敏，不含文档正文。</p>
          {logs.length ? <pre>{logs.join('\n')}</pre> : <p>暂无诊断日志。</p>}
        </section>
      )}
    </div>
  )
}
