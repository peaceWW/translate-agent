import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type DocumentMeta } from '../api'
import { isRunning, statusLabel } from '../documentStatus'
import { filterDocuments, pageCount, pageSlice, statusFilterOptions, type StatusFilter } from '../documentFilters'
import Pagination from '../components/Pagination'

export default function HistoryPage() {
  const [docs, setDocs] = useState<DocumentMeta[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [page, setPage] = useState(1)
  const navigate = useNavigate()

  const load = () => {
    void api.listDocs().then((items) => {
      setDocs(items)
      setLoaded(true)
      setError('')
    }).catch((exception) => setError(exception instanceof Error ? exception.message : '加载失败'))
  }

  useEffect(() => { load() }, [])

  const filtered = useMemo(() => filterDocuments(docs, query, status), [docs, query, status])
  const count = pageCount(filtered.length)
  const current = Math.min(page, count)
  const visible = pageSlice(filtered, current)
  const filtering = query.trim().length > 0 || status !== 'all'

  return (
    <div className="page list-page">
      <header className="list-head">
        <div>
          <h1>历史记录</h1>
          <p className="muted small">{loaded ? `共 ${docs.length} 条历史任务` : '正在加载历史记录…'}</p>
        </div>
        <button type="button" className="btn" onClick={load}>刷新</button>
      </header>

      <div className="list-tools" role="search">
        <label className="search-field">
          <span className="sr-only">按文件名搜索历史记录</span>
          <svg className="search-icon" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="m10.6 10.6 3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
          <input
            type="search"
            value={query}
            placeholder="搜索文件名"
            onChange={(event) => { setQuery(event.target.value); setPage(1) }}
          />
        </label>
        <label className="filter-field">
          <span className="sr-only">按状态筛选历史记录</span>
          <select value={status} onChange={(event) => { setStatus(event.target.value as StatusFilter); setPage(1) }}>
            {statusFilterOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
        </label>
        <span className="result-count">{filtering ? `筛选出 ${filtered.length} 条` : '按创建时间倒序'}</span>
        {filtering && (
          <button type="button" className="btn ghost small" onClick={() => { setQuery(''); setStatus('all'); setPage(1) }}>
            清除筛选
          </button>
        )}
      </div>

      {error && <p className="error notice" role="alert">{error} <button type="button" className="btn small" onClick={load}>重新加载</button></p>}

      <div className="table-card" aria-busy={!loaded && !docs.length}>
        <table>
          <thead>
            <tr><th>文件</th><th>页数</th><th>状态</th><th>创建时间</th><th>操作</th></tr>
          </thead>
          <tbody>
            {visible.map((doc) => (
              <tr key={doc.doc_id}>
                <td><span className="document-name">{doc.filename}</span></td>
                <td>{doc.page_count}</td>
                <td>
                  <span className={`status ${doc.status}`}>{statusLabel[doc.status] || doc.status}</span>
                  {isRunning(doc.status) && <span className="muted small"> · {Math.round(doc.progress)}%</span>}
                </td>
                <td className="muted small">{new Date(doc.created_at).toLocaleString('zh-CN')}</td>
                <td>
                  <button type="button" className="btn ghost" onClick={() => navigate(`/translate/${doc.doc_id}`)}>打开</button>
                </td>
              </tr>
            ))}
            {!loaded && !docs.length && !error && <tr><td colSpan={5} className="empty-state">正在加载历史记录…</td></tr>}
            {loaded && !docs.length && <tr><td colSpan={5} className="empty-state">暂无历史</td></tr>}
            {loaded && !!docs.length && !filtered.length && (
              <tr><td colSpan={5} className="empty-state">没有匹配的历史记录</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <Pagination page={current} count={count} total={filtered.length} onChange={setPage} />
    </div>
  )
}
