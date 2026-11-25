import ReactDOM from 'react-dom/client'
import { lazy, Suspense } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { WorkspaceProvider } from './context/WorkspaceContext'
import Cover from './pages/Cover'
import './styles/theme.css'

const WorkspaceApp = lazy(() => import('./App'))

window.addEventListener('vite:preloadError', (event) => {
  const key = 'tz_chunk_recovery'
  if (!navigator.onLine) return
  try {
    if (Date.now() - Number(sessionStorage.getItem(key)) < 60_000) return
    sessionStorage.setItem(key, String(Date.now()))
  } catch {
    return
  }
  event.preventDefault()
  window.location.reload()
})

const root = document.getElementById('root')
if (!root) throw new Error('Missing application root')

ReactDOM.createRoot(root).render(
  <BrowserRouter>
    <Routes>
      <Route path="/" element={<Cover />} />
      <Route path="*" element={
        <WorkspaceProvider>
          <Suspense fallback={<p role="status">正在加载工作台…</p>}>
            <WorkspaceApp />
          </Suspense>
        </WorkspaceProvider>
      } />
    </Routes>
  </BrowserRouter>
)
