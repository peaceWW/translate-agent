import { useEffect, useRef, useState } from 'react'
import { api, type DocumentMeta } from '../api'

type UploadRow = {
  key: string
  name: string
  size: number
  status: 'queued' | 'uploading' | 'done' | 'error'
  message?: string
}

type Props = {
  open: boolean
  onClose: () => void
  onUploaded: (documents: DocumentMeta[]) => void | Promise<void>
}

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

export default function CreateTaskDialog({ open, onClose, onUploaded }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [batch, setBatch] = useState(true)
  const [rows, setRows] = useState<UploadRow[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    const element = dialog.current
    if (!element) return
    if (open && !element.open) element.showModal()
    if (!open && element.open) element.close()
  }, [open])

  useEffect(() => {
    if (open) return
    setRows([])
    setError('')
    setBusy(false)
    if (input.current) input.current.value = ''
  }, [open])

  const upload = async (list: FileList | null) => {
    if (busy) return
    const chosen = Array.from(list || [])
    if (!chosen.length) return
    if (!batch && chosen.length > 1) {
      setError('单文件模式一次只能选择一个文件，或切换到批量上传。')
      return
    }
    if (chosen.some((file) => !file.name.toLowerCase().endsWith('.pdf') || file.size > 100 * 1024 * 1024)) {
      setError('请选择 PDF 文件，每个文件不超过 100MB。')
      return
    }
    setError('')
    setBusy(true)
    const initial: UploadRow[] = chosen.map((file, index) => ({
      key: `${file.name}-${index}`, name: file.name, size: file.size, status: 'queued',
    }))
    setRows(initial)
    const uploaded: DocumentMeta[] = []
    const failures: string[] = []
    for (const [index, file] of chosen.entries()) {
      setRows((current) => current.map((row, position) =>
        position === index ? { ...row, status: 'uploading' } : row))
      try {
        uploaded.push(await api.upload(file))
        setRows((current) => current.map((row, position) =>
          position === index ? { ...row, status: 'done' } : row))
      } catch (exception) {
        const message = exception instanceof Error ? exception.message : '上传失败'
        failures.push(`${file.name}：${message}`)
        setRows((current) => current.map((row, position) =>
          position === index ? { ...row, status: 'error', message } : row))
      }
    }
    setBusy(false)
    if (input.current) input.current.value = ''
    if (uploaded.length) await onUploaded(uploaded)
    if (failures.length) {
      setError(failures.join('\n'))
      return
    }
    window.setTimeout(onClose, 450)
  }

  return (
    <dialog
      ref={dialog}
      className="modal"
      aria-labelledby="create-task-title"
      onCancel={(event) => { if (busy) event.preventDefault() }}
      onClose={() => { if (open) onClose() }}
    >
      <header className="modal-head">
        <div>
          <h2 id="create-task-title">创建翻译任务</h2>
          <p className="muted small">上传 PDF 后会自动关闭窗口，再选择翻译页码。</p>
        </div>
        <button type="button" className="icon-button" aria-label="关闭" disabled={busy} onClick={onClose}>×</button>
      </header>
      <div className="modal-body">
        <div className="segmented modal-segmented">
          <button type="button" disabled={busy} className={!batch ? 'active' : ''} onClick={() => setBatch(false)}>单个文件</button>
          <button type="button" disabled={busy} className={batch ? 'active' : ''} onClick={() => setBatch(true)}>批量上传</button>
        </div>
        <div
          className={dragging ? 'dropzone drag' : 'dropzone'}
          onDragOver={(event) => { event.preventDefault(); if (!busy) setDragging(true) }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            if (!busy) void upload(event.dataTransfer.files)
          }}
        >
          <p className="dropzone-title">把 PDF 拖到这里</p>
          <p className="muted small">单个文件最大 100MB · 仅支持含可选择文本的 PDF</p>
          <button type="button" className="btn primary" disabled={busy} onClick={() => input.current?.click()}>
            {busy ? '正在上传…' : '选择文件'}
          </button>
          <input
            ref={input}
            type="file"
            accept="application/pdf,.pdf"
            multiple={batch}
            hidden
            disabled={busy}
            onChange={(event) => void upload(event.target.files)}
          />
        </div>
        {rows.length > 0 && (
          <ul className="upload-list">
            {rows.map((row) => (
              <li key={row.key} className={`upload-row ${row.status}`}>
                <span className="upload-name" title={row.name}>{row.name}</span>
                <span className="upload-size">{formatSize(row.size)}</span>
                <span className="upload-state" role="status">
                  {row.status === 'queued' && '等待中'}
                  {row.status === 'uploading' && '上传中…'}
                  {row.status === 'done' && '已完成'}
                  {row.status === 'error' && (row.message || '失败')}
                </span>
              </li>
            ))}
          </ul>
        )}
        {error && <p className="error notice" role="alert">{error}</p>}
      </div>
      <footer className="modal-foot">
        <button type="button" className="btn ghost" disabled={busy} onClick={onClose}>取消</button>
      </footer>
    </dialog>
  )
}
