import { useEffect, useState } from 'react'
import { api, type LLMConfig } from '../api'

const defaultConfig: LLMConfig = {
  provider: 'deepseek',
  model: 'deepseek-flash',
  api_key: '',
  base_url: 'https://api.deepseek.com/v1',
  max_tokens: 16384,
  system_prompt:
    '你是一位专业的学术论文翻译助手。请准确翻译学术内容，严格保留公式、数字、单位、引用编号、图表编号与专有名词。',
  translation_model: 'deepseek-flash',
  translation_base_url: 'https://api.deepseek.com/v1',
  translation_api_key: '',
  body_font: 'yahei',
  vision_model: 'deepseek-flash',
  vision_base_url: 'https://api.deepseek.com/v1',
  vision_api_key: '',
  vision_scale: 2,
}

const presets = [
  { label: 'DeepSeek', provider: 'deepseek', model: 'deepseek-flash', base_url: 'https://api.deepseek.com/v1' },
]

const translationPresets = [
  { label: 'DeepSeek', translation_model: 'deepseek-flash', translation_base_url: 'https://api.deepseek.com/v1' },
]

const visionPresets = [
  { label: 'DeepSeek', vision_model: 'deepseek-flash', vision_base_url: 'https://api.deepseek.com/v1' },
]

export default function ModelsPage() {
  const [config, setConfig] = useState<LLMConfig>(defaultConfig)
  const [deepseek, setDeepseek] = useState<LLMConfig>(defaultConfig)
  const locked = true
  const translationLocked = true
  const visionLocked = true
  const [message, setMessage] = useState('')
  const [ok, setOk] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [checks, setChecks] = useState<Awaited<ReturnType<typeof api.testLLM>>['checks']>([])

  useEffect(() => {
    void api.getDeepseekPreset().then(setDeepseek).catch(() => {})
    void api
      .getLLMConfig()
      .then(saved => { setConfig(saved); setLoaded(true) })
      .catch(() => { setOk(false); setMessage('模型配置加载失败，请刷新后重试') })
  }, [])

  const save = async () => {
    setBusy(true)
    setMessage('')
    try {
      const saved = await api.saveLLMConfig(config)
      setConfig(saved)
      setOk(true)
      setMessage('个人配置已保存，重新登录或服务重启后仍会保留')
    } catch (e) {
      setOk(false)
      setMessage(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const test = async () => {
    setChecks([])
    setBusy(true)
    setMessage('')
    try {
      const res = await api.testLLM(config)
      setChecks(res.checks)
      setOk(res.ok)
      setMessage(res.message)
    } catch (e) {
      setOk(false)
      setMessage(e instanceof Error ? e.message : '测试失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page">
      <label className="form-field">翻译方式
          <select value={config.translation_mode || 'auto'} onChange={e => setConfig({ ...config, translation_mode: e.target.value as 'auto' | 'text' | 'vision' })}>
            <option value="auto">自动判断（兼容原配置）</option><option value="text">仅文本翻译</option><option value="vision">页面图像翻译（需模型支持）</option>
          </select>
        </label>
        <header className="page-header">
        <div>
          <h1>模型配置</h1>
          <p className="muted">所有账户统一使用服务端固定的 DeepSeek 配置，模型与密钥不可修改。</p>
        </div>
      </header>

      <fieldset className="config-card card" disabled={busy || !loaded} style={{ minWidth: 0, width: '100%' }}>
        <div className="strict-note"><strong>学术严谨模式 · 固定启用</strong><p>忠实翻译，不增删论点；保留数字、公式、单位和引用。采样参数由系统固定，任务启动后锁定模型。</p></div>
        <p className="muted">DeepSeek 为默认只读预设，推理、文本和视觉均使用 deepseek-flash。所有账户均固定使用此预设。</p>
        <label>快捷预设</label>
        <div className="preset-row">
          {presets.map((p) => (
            <button
              key={p.label}
              className="btn ghost"
              onClick={() =>
                setConfig((c) => p.provider === 'deepseek' ? { ...deepseek, body_font: c.body_font, vision_scale: c.vision_scale } : ({
                  ...c,
                  api_key: c.provider === p.provider ? c.api_key : '',
                  translation_model: '', translation_base_url: '', translation_api_key: '',
                  vision_model: '', vision_base_url: '', vision_api_key: '',
                  provider: p.provider,
                  model: p.model,
                  base_url: p.base_url,
                }))
              }
            >
              {p.label}
            </button>
          ))}
        </div>

        <div className="form-grid">
          <label>
            Provider
            <input readOnly={locked} value={config.provider} onChange={(e) => setConfig({ ...config, provider: e.target.value })} />
          </label>
          <label>
            Model
            <input readOnly={locked} value={config.model} onChange={(e) => setConfig({ ...config, model: e.target.value })} />
          </label>
          <label className="full">
            API Base URL
            <input readOnly={locked} value={config.base_url} onChange={(e) => setConfig({ ...config, base_url: e.target.value })} />
          </label>
          <label className="full">
            API Key
            <input
              type="password"
              readOnly={locked} value={config.api_key}
              onChange={(e) => setConfig({ ...config, api_key: e.target.value })}
              placeholder="密钥由服务端统一配置"
            />
          </label>
          <label>
            Max Tokens
            <input
              type="number"
              readOnly={locked} value={config.max_tokens}
              onChange={(e) => setConfig({ ...config, max_tokens: Number(e.target.value) })}
            />
          </label>
          <label className="full">
            翻译补充要求（三种翻译路径均生效，不覆盖完整性规则）
            <textarea
              rows={5}
              readOnly={locked} value={config.system_prompt}
              onChange={(e) => setConfig({ ...config, system_prompt: e.target.value })}
            />
          </label>
        </div>

        <div style={{ marginTop: 24, paddingTop: 20, borderTop: '1px solid var(--line)' }}>
          <h3 style={{ margin: '0 0 4px' }}>翻译专用模型</h3>
          <p className="muted small" style={{ margin: '0 0 12px' }}>
            文本翻译固定使用 deepseek-flash。页面修复和文档问答也使用 DeepSeek。
          </p>
          <label>快捷预设</label>
          <div className="preset-row">
            {translationPresets.map((p) => (
              <button
                key={p.label}
                className="btn ghost"
                onClick={() =>
                  setConfig((c) => ({
                    ...c,
                    translation_model: p.translation_model,
                    translation_base_url: p.translation_base_url,
                    translation_api_key: p.translation_model.startsWith('deepseek') ? deepseek.translation_api_key : '',
                  }))
                }
              >
                {p.label}
              </button>
            ))}
          </div>
          <div className="form-grid">
            <label>
              翻译模型名称
              <input
                readOnly={translationLocked} value={config.translation_model}
                onChange={(e) => setConfig({ ...config, translation_model: e.target.value })}
                placeholder="留空则使用推理模型"
              />
            </label>
            <label>
              翻译模型 API Base URL
              <input
                readOnly={translationLocked} value={config.translation_base_url}
                onChange={(e) => setConfig({ ...config, translation_base_url: e.target.value })}
                placeholder="留空则使用推理模型地址"
              />
            </label>
            <label className="full">
              翻译模型 API Key
              <input
                type="password"
                readOnly={translationLocked} value={config.translation_api_key}
                onChange={(e) => setConfig({ ...config, translation_api_key: e.target.value })}
                placeholder="留空则使用推理模型 Key"
              />
            </label>
          </div>
        </div>

        <div style={{ marginTop: 24, paddingTop: 20, borderTop: '1px solid var(--line)' }}>
          <h3 style={{ margin: '0 0 4px' }}>视觉翻译模型</h3>
          <p className="muted small" style={{ margin: '0 0 12px' }}>
            页面图像翻译固定使用 deepseek-flash；可通过上方翻译方式选择文本或页面图像翻译。
          </p>
          <label>快捷预设</label>
          <div className="preset-row">
            {visionPresets.map((p) => (
              <button
                key={p.label}
                className="btn ghost"
                onClick={() =>
                  setConfig((c) => ({
                    ...c,
                    vision_model: p.vision_model,
                    vision_base_url: p.vision_base_url,
                    vision_api_key: p.vision_model.startsWith('deepseek') ? deepseek.vision_api_key : '',
                  }))
                }
              >
                {p.label}
              </button>
            ))}
          </div>
          <div className="form-grid">
            <label>
              视觉模型名称
              <input
                readOnly={visionLocked} value={config.vision_model ?? ''}
                onChange={(e) => setConfig({ ...config, vision_model: e.target.value })}
                placeholder="固定为 deepseek-flash"
              />
            </label>
            <label>
              视觉模型 API Base URL
              <input
                readOnly={visionLocked} value={config.vision_base_url ?? ''}
                onChange={(e) => setConfig({ ...config, vision_base_url: e.target.value })}
                placeholder="留空则使用推理模型地址"
              />
            </label>
            <label className="full">
              视觉模型 API Key
              <input
                type="password"
                readOnly={visionLocked} value={config.vision_api_key ?? ''}
                onChange={(e) => setConfig({ ...config, vision_api_key: e.target.value })}
                placeholder="留空则使用推理模型 Key"
              />
            </label>
            <label>
              页图渲染倍率
              <input
                type="number"
                step={0.5}
                min={1}
                max={3}
                value={config.vision_scale ?? 2}
                onChange={(e) => setConfig({ ...config, vision_scale: Number(e.target.value) })}
              />
            </label>
          </div>
        </div>

        <label>
          正文与目录字体
          <select value={config.body_font ?? 'yahei'} onChange={(e) => setConfig({ ...config, body_font: e.target.value as 'yahei' | 'simsun' })}>
            <option value="yahei">微软雅黑</option>
            <option value="simsun">宋体</option>
          </select>
          <small>标题保留粗体样式。保存后，新翻译或重新排版时生效。</small>
        </label>
        <div className="header-actions">
          <button className="btn primary" disabled={busy} onClick={() => void save()}>
            保存配置
          </button>
          <button className="btn ghost" disabled={busy} onClick={() => void test()}>
            分别测试三个模型
          </button>
        </div>

        {checks.length > 0 && <div aria-live="polite" className="model-checks">{checks.map(check => <div className="notice" key={check.role}><strong>{check.label} · {check.model}{check.inherited ? '（沿用推理配置）' : ''}</strong><p className={check.status === 'skipped' ? 'muted' : check.ok ? 'success' : 'error'}>{check.status === 'skipped' ? '未测试' : check.ok ? '通过' : '失败'}：{check.message}</p></div>)}</div>}
        {message && <p className={ok ? 'success' : 'error'}>{message}</p>}
      </fieldset>
    </div>
  )
}
