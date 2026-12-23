import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import App from './shell/App'
import Auth from './system/Auth'
import TermsPage from './translation/pages/TermsPage'
import './index.css'
import HistoryPage from './translation/pages/HistoryPage'
import HomePage from './translation/pages/HomePage'
import ModelsRoute from './system/ModelsRoute'
import TranslatePage from './translation/pages/TranslatePage'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Auth><BrowserRouter>
      <Routes>
        <Route path="/" element={<App />}>
          <Route index element={<HomePage />} />
          <Route path="translate" element={<TranslatePage />} />
          <Route path="translate/:docId" element={<TranslatePage />} />
          <Route path="terms" element={<TermsPage />} />
          <Route path="models" element={<ModelsRoute />} />
          <Route path="history" element={<HistoryPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter></Auth>
  </StrictMode>,
)
