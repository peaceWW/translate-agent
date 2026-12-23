import { useState } from 'react'
import { NavLink } from 'react-router-dom'

export type TreeItem = {
  to: string
  label: string
  end?: boolean
  count?: number
}

export type TreeGroup = {
  id: string
  label: string
  items: TreeItem[]
}

function Chevron({ open }: { open: boolean }) {
  return (
    <svg className={open ? 'tree-chev open' : 'tree-chev'} width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
      <path d="M2 3.5 5 6.5 8 3.5" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

export default function NavTree({ groups }: { groups: TreeGroup[] }) {
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const visible = groups.filter((group) => group.items.length > 0)
  return (
    <nav className="tree" aria-label="主导航">
      {visible.map((group) => {
        const open = !collapsed[group.id]
        return (
          <section className="tree-group" key={group.id}>
            <button
              type="button"
              className="tree-toggle"
              aria-expanded={open}
              aria-controls={`tree-${group.id}`}
              onClick={() => setCollapsed((current) => ({ ...current, [group.id]: open }))}
            >
              <span>{group.label}</span>
              <Chevron open={open} />
            </button>
            {open && (
              <div className="tree-items" id={`tree-${group.id}`}>
                {group.items.map((item) => (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    className={({ isActive }) => (isActive ? 'tree-link active' : 'tree-link')}
                  >
                    <span className="tree-label">{item.label}</span>
                    {item.count !== undefined && <span className="tree-count">{item.count}</span>}
                  </NavLink>
                ))}
              </div>
            )}
          </section>
        )
      })}
    </nav>
  )
}
