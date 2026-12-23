import { NavLink } from 'react-router-dom'

export type NavItem = {
  to: string
  label: string
  end?: boolean
  icon?: 'list' | 'document' | 'terms' | 'models'
  count?: number
}

const paths: Record<NonNullable<NavItem['icon']>, string> = {
  list: 'M3 4.5h10M3 8h10M3 11.5h6',
  document: 'M4 2.5h5l3 3v8H4zM9 2.5v3h3',
  terms: 'M3 3.5h4.5v9H3zM8.5 3.5H13v9H8.5M5.2 6h1.1M9.9 6h1.1',
  models: 'M2.5 5h11M2.5 11h11M6 3.2v3.6M10 9.2v3.6',
}

function NavIcon({ name }: { name?: NavItem['icon'] }) {
  if (!name) return null
  return (
    <svg className="rail-icon" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function Link({ item }: { item: NavItem }) {
  return (
    <NavLink to={item.to} end={item.end} title={item.label} className={({ isActive }) => (isActive ? 'rail-link active' : 'rail-link')}>
      <NavIcon name={item.icon} />
      <span className="rail-label">{item.label}</span>
      {item.count !== undefined && <span className="rail-count">{item.count}</span>}
    </NavLink>
  )
}

export default function NavList({ items, secondary = [] }: { items: NavItem[]; secondary?: NavItem[] }) {
  return (
    <nav className="rail-nav" aria-label="主导航">
      {items.map((item) => <Link key={item.to} item={item} />)}
      {secondary.length > 0 && <div className="rail-divider" role="separator" />}
      {secondary.map((item) => <Link key={item.to} item={item} />)}
    </nav>
  )
}
