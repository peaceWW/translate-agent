import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type DocumentMeta, type TranslateResult } from '../api'
import HomePage from './HomePage'
import { isRunning, statusLabel } from '../documentStatus'
import { useAccount } from '../../system/Auth'

export default function TranslatePage() {
  const { docId } = useParams()
  return docId ? <DocumentReader key={docId} docId={docId} /> : <HomePage />
}

function PDFPage({ docId, page, kind, revision, zoom, runId }: { docId: string; page: number; kind: 'source' | 'target'; revision: number; zoom: number; runId?: string | null }) {
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  return <div className="pdf-sheet">
    {failed ? <div className="empty-state"><p>页面加载失败</p><button type="button" className="btn" onClick={() => { setFailed(false); setAttempt(attempt + 1) }}>重新加载</button></div> : <img loading={page === 1 ? 'eager' : 'lazy'} decoding="async" alt={`${kind === 'source' ? '原文' : '译文'} PDF 第 ${page} 页`} src={`/api/documents/${docId}/pages/${page}.png?kind=${kind}&scale=${zoom > 120 ? 2.4 : 1.6}&v=${revision}&run_id=${kind === 'target' ? runId || '' : ''}&retry=${attempt}`} onError={() => setFailed(true)} />}
  </div>
}

function DocumentReader({ docId }: { docId: string }) {
  const { ossEnabled } = useAccount()
  const [meta, setMeta] = useState<DocumentMeta | null>(null)
  const [result, setResult] = useState<TranslateResult | null>(null)
  const [page, setPage] = useState(1)
  const [view, setView] = useState<'source' | 'target' | 'bilingual'>('bilingual')
  const [zoom, setZoom] = useState(100)
  const [busy, setBusy] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [selection, setSelection] = useState('')
  const selectionInitialized = useRef(false)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const viewer = useRef<HTMLDivElement>(null)
  const mutationEpoch = useRef(0)
  const [pollEpoch, setPollEpoch] = useState(0)
  useEffect(() => {
    let active = true
    let previousOutput = ''
    let serverRevision = ''
    let timer: number | undefined
    let fetching = false
    const tick = async () => {
      if (fetching || !active) return
      window.clearTimeout(timer)
      fetching = true
      const epoch = mutationEpoch.current
      let keepPolling = true
      try {
        const progress = await api.getProgress(docId)
        if (!active || epoch !== mutationEpoch.current) return
        setMeta(progress.meta)
        if (!selectionInitialized.current) {
          setSelection(progress.meta.selected_pages?.join(',') || '')
          selectionInitialized.current = true
        }
        keepPolling = isRunning(progress.meta.status)
        if (progress.revision !== serverRevision) {
          const data = await api.getDoc(docId)
          if (!active || epoch !== mutationEpoch.current) return
          setMeta(data.meta)
          setResult(data.result)
          keepPolling = isRunning(data.meta.status)
          serverRevision = progress.revision
          const output = `${data.meta.translation_run_id || 'legacy'}:${data.result?.output_pdf || ''}:${data.result?.layout_report?.version || ''}:${data.meta.status === 'completed' ? data.meta.message : ''}:${data.meta.completed_pages?.join(',')}`
          if (output !== previousOutput) { setRevision(r => r + 1); previousOutput = output }
        }
        setError('')
      } catch (exception) { if (active) setError(exception instanceof Error ? exception.message : '加载失败') }
      finally {
        fetching = false
        if (active && keepPolling) timer = window.setTimeout(() => void tick(), 2000)
      }
    }
    const refresh = () => { void tick() }
    void tick()
    window.addEventListener('focus', refresh)
    return () => { active = false; window.clearTimeout(timer); window.removeEventListener('focus', refresh) }
  }, [docId, pollEpoch])
  const running = !!meta && isRunning(meta.status)
  const selectedPages = meta?.selected_pages?.length ? meta.selected_pages : Array.from({ length: meta?.page_count || 0 }, (_, i) => i + 1)
  const completedPages = (meta?.completed_pages || []).filter(p => selectedPages.includes(p))
  const canUploadToOss = ossEnabled && !!result?.output_pdf && !!meta?.output_ready && !running && !busy
  const start = async () => {
    setBusy(true); setError('')
    try { const chosen = parsePages(selection, meta?.page_count || 0); const next = await api.translate(docId, {pages:chosen, source_lang: meta?.source_lang || 'en', target_lang: meta?.target_lang || 'zh'}); mutationEpoch.current += 1; setMeta(next); setResult(null); setPollEpoch(value => value + 1) }
    catch (exception) { setError(exception instanceof Error ? exception.message : '启动失败') }
    finally { setBusy(false) }
  }
  const stop = async () => {
    if (!window.confirm('停止翻译？已完成页面的译文会保留，剩余页面可随时重译。')) return
    setStopping(true); setError('')
    try { await api.cancelTranslate(docId) } catch (exception) { setError(exception instanceof Error ? exception.message : '停止失败') } finally { setStopping(false) }
  }
  const goPage = (value: number) => {
    setPage(value)
    const row = viewer.current?.querySelector<HTMLElement>(`[data-page="${value}"]`)
    if (row && viewer.current) viewer.current.scrollTo({ top: row.offsetTop - viewer.current.offsetTop, behavior: 'smooth' })
  }
  const pages = Array.from({ length: meta?.page_count || 0 }, (_, i) => i + 1)
  const layout = result?.layout_report
  const progressPercent = Math.round(meta?.progress || 0)
  return <div className="page pdf-workspace reader-shell">
    <div className="reader-layout">
      <section className="reader-canvas">
        <header className="reader-top">
          <Link className="back-link" to="/translate">← 翻译列表</Link>
          <h1>{meta?.filename || '加载文档…'}</h1>
          <p className="reader-sub" role="status">
            <span className={`status ${meta?.status || ''}`}>{statusLabel[meta?.status || ''] || '加载中'}</span>
            <span className="muted small"> · {progressPercent}%{meta?.page_count ? ` · 共 ${meta.page_count} 页` : ''}</span>
          </p>
        </header>

        <div className="reader-toolbar pdf-toolbar">
          <div className="segmented">{(['source', 'target', 'bilingual'] as const).map(v => <button type="button" key={v} className={view === v ? 'active' : ''} onClick={() => setView(v)}>{v === 'source' ? '原文' : v === 'target' ? '译文' : '双语对照'}</button>)}</div>
          <div className="pdf-controls">
            <button type="button" className="btn small" disabled={page <= 1} onClick={() => goPage(page-1)}>上一页</button>
            <label>页码 <select value={page} onChange={e => goPage(Number(e.target.value))}>{pages.map(p => <option key={p} value={p}>{p} / {meta?.page_count}</option>)}</select></label>
            <button type="button" className="btn small" disabled={page >= pages.length} onClick={() => goPage(page+1)}>下一页</button>
            <label>缩放 <select value={zoom} onChange={e => setZoom(Number(e.target.value))}><option value={100}>适合宽度</option><option value={125}>125%</option><option value={150}>150%</option><option value={200}>200%</option></select></label>
          </div>
        </div>

        <div className={`pdf-column-titles ${view === 'bilingual' ? 'dual' : ''}`}>{view !== 'target' && <span>原文 / ORIGINAL</span>}{view !== 'source' && <span>译文 / TRANSLATED</span>}</div>
        <div className="pdf-scroll-view" ref={viewer} onScroll={() => { const container=viewer.current; if (!container) return; const rows=Array.from(container.querySelectorAll<HTMLElement>('[data-page]')); const current=rows.find(row => row.offsetTop + row.offsetHeight > container.scrollTop + container.offsetTop + 60); if(current) setPage(Number(current.dataset.page)) }}>
          <div className="pdf-pages" style={{ width: `${zoom}%` }}>{pages.map(p => <section key={p} className={`pdf-page-pair ${view === 'bilingual' ? 'dual' : ''}`} data-page={p}>
            {view !== 'target' && <div><div className="pdf-page-number">原文 · 第 {p} 页</div><PDFPage docId={docId} page={p} kind="source" revision={revision} zoom={zoom} /></div>}
            {view !== 'source' && <div><div className="pdf-page-number">{meta?.translated_pages?.includes(p) ? '译文' : '原文（尚未翻译）'} · 第 {p} 页{running && meta?.selected_pages?.includes(p) && !meta.completed_pages?.includes(p) && <span className="chip">{meta.current_page === p ? '正在翻译' : '等待翻译'}</span>}</div><PDFPage key={`${meta?.translation_run_id}-${revision}-${meta?.translated_pages?.includes(p)}`} docId={docId} page={p} kind={meta?.translated_pages?.includes(p) ? 'target' : 'source'} revision={revision} zoom={zoom} runId={meta?.translation_run_id} /></div>}
          </section>)}</div>
        </div>
        <div className="pdf-viewer-foot"><span>左右同页同步阅读</span><span>共 {meta?.page_count || 0} 页</span></div>

        {(error || meta?.status === 'failed' || layout?.status === 'failed' || !!layout?.retained_blocks?.length || !!layout?.block_outcomes?.length || !!layout?.page_failures?.length) && <details className="reader-processing-details">
          <summary>处理结果{error || meta?.status === 'failed' || layout?.status === 'failed' ? ' · 处理遇到问题' : layout?.page_failures?.length ? ` · ${layout.page_failures.length} 页排版失败` : layout?.retained_blocks?.length ? ` · ${layout.retained_blocks.length} 处保留原文` : ''}</summary>
          {error && <p className="error" role="alert">{error}</p>}
          {meta?.status === 'failed' && <p className="error">{meta.message}</p>}
          {layout?.status === 'failed' && <p className="error">译文文件生成失败。{layout.details?.join('；')}</p>}
          {!!layout?.block_outcomes?.length && <p className="muted small">已完成 {layout.block_outcomes.filter(b => b.layout_status === 'inserted').length} 处翻译，{layout.block_outcomes.filter(b => b.layout_status === 'original_retained').length} 处保留原文{!!layout?.layout_condensations && `，${layout.layout_condensations} 处为适配版面已无损精简`}。</p>}
          {layout?.page_failures?.map((f,i) => <p key={`pf-${i}`} className="error"><button type="button" className="text-button" onClick={() => goPage(f.page)}>第 {f.page} 页</button> · {f.reason}（整页排版失败，该页保留原文或既有译文）</p>)}
          {layout?.retained_blocks?.map((b,i) => <p key={i}><button type="button" className="text-button" onClick={() => goPage(b.page)}>第 {b.page} 页</button> · {b.reason}</p>)}
        </details>}
      </section>

      <aside className="reader-side" aria-label="任务操作">
        <section className="side-card">
          <h2>任务进度</h2>
          <div className="side-status">
            <span className={`status ${meta?.status || ''}`}>{statusLabel[meta?.status || ''] || '加载中'}</span>
            <span className="muted small">{progressPercent}%</span>
          </div>
          <progress max={100} value={meta?.progress || 0} />
          <p className="muted small">
            已译 {meta?.translated_pages?.length || 0} / {meta?.page_count || 0} 页
            {meta?.selected_pages && ` · 本次选择 ${formatPages(meta.selected_pages)}`}
          </p>
          {(running || (meta?.status === 'failed' && !!meta.completed_pages?.length)) && <div className="page-progress"><span>本次已完成 {completedPages.length} / {selectedPages.length} 页</span>{meta?.status === 'failed' && <span>任务中断，已完成页面仍可阅读</span>}</div>}
        </section>

        <section className="side-card">
          <h2>选页与操作</h2>
          <label className="side-label" htmlFor="page-selection">翻译页码</label>
          <input id="page-selection" value={selection} onChange={e => setSelection(e.target.value)} placeholder="留空为全部，例如 1-3,5,8-10" disabled={running} />
          <p className="muted small">只翻译所选页；未选页保留已有译文，没有译文时显示原文。</p>
          <div className="side-actions">
            {running
              ? <button type="button" className="btn danger" disabled={stopping} onClick={() => void stop()}>{stopping ? '正在停止…' : '停止翻译'}</button>
              : <button type="button" className="btn primary" disabled={busy || !meta} onClick={() => void start()}>{busy ? '正在启动…' : result ? '重译所选页' : '开始选页翻译'}</button>}
            {!running && <button type="button" className="btn danger ghost" disabled={busy} onClick={() => { if (window.confirm('删除此文件及全部译文？')) void api.deleteDoc(docId).then(() => window.location.assign('/translate')).catch(e => setError(String(e))) }}>删除文件及译文</button>}
          </div>
        </section>

        <section className="side-card">
          <h2>已翻译页码</h2>
          <p className="small">{meta?.translated_pages?.length ? formatPages(meta.translated_pages) : '暂无'}</p>
          <p className="muted small">累计 {meta?.translated_pages?.length || 0} / {meta?.page_count || 0} 页{meta?.selected_pages && ` · ${running ? '本次' : '上次'}选择 ${formatPages(meta.selected_pages)}`}</p>
        </section>

        {canUploadToOss && <section className="side-card">
          <h2>译文存储</h2>
          <p className="muted small">{meta?.oss_upload_message || '译文已保存在本地'}</p>
          <button type="button" className="btn" disabled={busy} onClick={async () => { setBusy(true); setError(''); try { setMeta(await api.uploadTranslated(docId)) } catch (e) { setError(e instanceof Error ? e.message : '上传失败') } finally { setBusy(false) } }}>{meta?.oss_upload_status === 'uploaded' ? '校验 OSS 文件' : meta?.oss_upload_status === 'failed' ? '重试上传 OSS' : '上传译文到 OSS'}</button>
        </section>}
      </aside>
    </div>
  </div>
}

export function parsePages(value:string,total:number):number[]|undefined {
 if(!value.trim())return undefined
 const pages=new Set<number>()
 for(const part of value.replace(/，/g,',').split(',')){
  const match=part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/)
  if(!match)throw new Error('页码格式错误，例如 1-3,5,8-10')
  const a=Number(match[1]),b=Number(match[2]||match[1])
  if(a<1||b<a||b>total)throw new Error('页码超出范围或范围顺序错误')
  for(let p=a;p<=b;p++)pages.add(p)
 }
 return [...pages].sort((a,b)=>a-b)
}

function formatPages(pages: number[]): string {
  const sorted = [...new Set(pages)].sort((a, b) => a - b)
  const ranges: string[] = []
  for (let i = 0; i < sorted.length; i++) {
    const first = sorted[i]
    while (i + 1 < sorted.length && sorted[i + 1] === sorted[i] + 1) i++
    ranges.push(first === sorted[i] ? `${first}` : `${first}-${sorted[i]}`)
  }
  return ranges.join(', ')
}
