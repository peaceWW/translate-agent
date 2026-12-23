import { Navigate } from 'react-router-dom'
import ModelsPage from './ModelsPage'
import { useAccount } from './Auth'

/** Single-machine mode has no model settings entry; the YAML holds the connection. */
export default function ModelsRoute() {
  const { authMode } = useAccount()
  return authMode === 'none' ? <Navigate to="/translate" replace /> : <ModelsPage />
}
