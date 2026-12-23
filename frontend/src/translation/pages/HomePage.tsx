import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { modelApi } from '../../system/modelApi'
import { api, type DocumentMeta } from '../api'
import { isRunning, statusLabel } from '../documentStatus'
import { filterDocuments, pageCount, pageSlice, statusFilterOptions, type StatusFilter } from '../documentFilters'
import CreateTaskDialog from '../components/CreateTaskDialog'
import Pagination from '../components/Pagination'

export default function HomePage() {
  const [docs, setDocs] = useState<DocumentMeta[]>([])
  const [loaded, setLoaded] = useState(false)
  const [model, setModel] = useState('加载中…')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [page, setPage] = useState(1)
  const [creating, setCreating] = useState(false)
  const refreshNow = useRef<() => void>(() => undefined)

  useEffect(() => {
    let active = true
    let timer: number | undefined
    let fetching = false
    void modelApi.getPublicConfig().then((cfg) => {
      if (active) setModel(`${cfg.provider} / ${cfg.model}`)
    }).catch(() => { if (active) setModel('未能加载模型') })
    const refresh = async () => {
      if (fetching || !active) return
      window.clearTimeout(timer)
      fetching = true
      let delay = 15000
      try {
        const items = await api.listDocs()
        if (active) {
          setDocs(items)
          setLoaded(true)
          setError('')
        }
        if (items.some((item) => isRunning(item.status))) delay = 3000
      } catch (exception) {
        if (active) setError(exception instanceof Error ? exception.message : '加载失败')
        delay = 3000
      } finally {
        fetching = false
        if (active) timer = window.setTimeout(() => void refresh(), delay)
      }
    }
    refreshNow.current = () => { void refresh() }
    void refresh()
    return () => { active = false; window.clearTimeout(timer) }
  }, [])

  const filtered = useMemo(() => filterDocuments(docs, query, status), [docs, query, status])
  const count = pageCount(filtered.length)
  const current = Math.min(page, count)
  const visible = pageSlice(filtered, current)
  const waiting = !loaded && !docs.length && !error
  const filtering = query.trim().length > 0 || status !== 'all'

  const deleteDoc = async (docId: string, filename: string) => {
    if (!window.confirm(`确定删除「${filename}」？\n原文和译文将被永久删除，无法恢复。`)) return
    try {
      await api.deleteDoc(docId)
      setDocs((previous) => previous.filter((doc) => doc.doc_id !== docId))
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : '删除失败')
    }
  }

  const refreshAfterUpload = async () => {
    setBusy(true)
    try {
      setDocs(await api.listDocs())
      setLoaded(true)
      setError('')
      setPage(1)
    } catch {
      setError('任务列表刷新失败，请刷新页面查看。')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page list-page">
      <header className="list-head">
        <div>
          <h1>翻译列表</h1>
          <p className="muted small">
            {loaded ? `共 ${docs.length} 篇文档` : '正在加载文档…'}
            {docs.some((doc) => isRunning(doc.status)) ? ' · 有任务正在翻译，状态每 3 秒刷新' : ' · 任务状态自动更新'}
          </p>
        </div>
        <button type="button" className="btn primary create-button" disabled={busy} onClick={() => setCreating(true)}>
          <span aria-hidden="true">＋</span> 创建翻译任务
        </button>
      </header>

      <div className="list-tools" role="search">
        <label className="search-field">
          <span className="sr-only">按文件名搜索</span>
          <svg className="search-icon" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="m10.6 10.6 3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
          <input
            type="search"
            value={query}
            placeholder="搜索文档名称，例如 PON、QRC_GUI"
            onChange={(event) => { setQuery(event.target.value); setPage(1) }}
          />
        </label>
        <label className="filter-field">
          <span className="sr-only">按翻译状态筛选</span>
          <select value={status} onChange={(event) => { setStatus(event.target.value as StatusFilter); setPage(1) }}>
            {statusFilterOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
        </label>
        <span className="result-count">
          {filtering ? `筛选出 ${filtered.length} 篇` : `当前模型 ${model}`}
        </span>
        {filtering && (
          <button type="button" className="btn ghost small" onClick={() => { setQuery(''); setStatus('all'); setPage(1) }}>
            清除筛选
          </button>
        )}
      </div>

      {error && (
        <p className="error notice" role="alert">
          {error} <button type="button" className="btn small" onClick={() => refreshNow.current()}>重新加载列表</button>
        </p>
      )}

      <div className="table-card" aria-busy={waiting}>
        <table className="task-table">
          <thead>
            <tr>
              <th>文档名称</th><th>创建时间</th><th>页数</th><th>翻译模型</th><th>状态</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((doc) => (
              <tr key={doc.doc_id}>
                <td><Link className="document-name" to={`/translate/${doc.doc_id}`}>{doc.filename}</Link></td>
                <td className="muted small">{new Date(doc.created_at).toLocaleString('zh-CN')}</td>
                <td>{doc.page_count}</td>
                <td>
                  <span className="model-name">{doc.translation_model || '未记录'}</span>
                  <div className="muted small">{doc.translation_provider || (doc.status === 'uploaded' ? '启动时使用当前模型' : '历史任务')}</div>
                </td>
                <td>
                  <span className={`status ${doc.status}`}>{statusLabel[doc.status] || doc.status}</span>
                  {isRunning(doc.status) && (
                    <div className="task-progress">
                      <progress max={100} value={doc.progress} />
                      <span>{Math.round(doc.progress)}% · {doc.completed_pages?.length || 0}/{doc.page_count} 页</span>
                    </div>
                  )}
                  <div className="small muted task-message">{doc.message}</div>
                </td>
                <td>
                  <div className="ops">
                    <Link className="btn small" to={`/translate/${doc.doc_id}`}>
                      {doc.status === 'uploaded' || doc.status === 'failed' ? '选择页码 / 翻译' : '查看'}
                    </Link>
                    {doc.status === 'completed' && doc.output_ready && (
                      <a className="btn small" href={`/api/documents/${doc.doc_id}/translated.pdf`} download>下载译文</a>
                    )}
                    <button type="button" className="btn small danger" disabled={isRunning(doc.status)} onClick={() => void deleteDoc(doc.doc_id, doc.filename)}>删除</button>
                  </div>
                </td>
              </tr>
            ))}
            {waiting && <tr><td colSpan={6} className="empty-state">正在加载翻译任务…</td></tr>}
            {loaded && !docs.length && (
              <tr><td colSpan={6} className="empty-state">
                <h2>还没有翻译任务</h2>
                <p className="muted">上传一篇 PDF，选择页码后开始翻译。</p>
                <button type="button" className="btn primary" onClick={() => setCreating(true)}>创建翻译任务</button>
              </td></tr>
            )}
            {loaded && !!docs.length && !filtered.length && (
              <tr><td colSpan={6} className="empty-state">
                <h2>没有匹配的文档</h2>
                <p className="muted">换个关键词，或把状态改回“全部状态”。</p>
                <button type="button" className="btn" onClick={() => { setQuery(''); setStatus('all'); setPage(1) }}>清除筛选</button>
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      <Pagination page={current} count={count} total={filtered.length} onChange={setPage} />

      <CreateTaskDialog open={creating} onClose={() => setCreating(false)} onUploaded={refreshAfterUpload} />
    </div>
  )
}
