type Props = {
  page: number
  count: number
  total: number
  onChange: (page: number) => void
  unit?: string
}

function pageNumbers(page: number, count: number): Array<number | 'gap'> {
  if (count <= 7) return Array.from({ length: count }, (_, index) => index + 1)
  const pages = new Set<number>([1, count, page, page - 1, page + 1])
  const ordered = [...pages].filter((value) => value >= 1 && value <= count).sort((a, b) => a - b)
  const result: Array<number | 'gap'> = []
  ordered.forEach((value, index) => {
    if (index > 0 && value - (ordered[index - 1] as number) > 1) result.push('gap')
    result.push(value)
  })
  return result
}

export default function Pagination({ page, count, total, onChange, unit = '条' }: Props) {
  return (
    <div className="pagination">
      <span className="muted">共 {total} {unit}</span>
      <div className="page-buttons">
        <button type="button" className="btn small" disabled={page <= 1} onClick={() => onChange(page - 1)}>上一页</button>
        {pageNumbers(page, count).map((value, index) => value === 'gap'
          ? <span key={`gap-${index}`} className="page-gap">…</span>
          : <button
              key={value}
              type="button"
              className={value === page ? 'page-number active' : 'page-number'}
              aria-current={value === page ? 'page' : undefined}
              onClick={() => onChange(value)}
            >{value}</button>)}
        <button type="button" className="btn small" disabled={page >= count} onClick={() => onChange(page + 1)}>下一页</button>
      </div>
    </div>
  )
}
