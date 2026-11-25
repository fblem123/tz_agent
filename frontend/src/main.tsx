import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import WorkspaceApp from './App'
import { WorkspaceProvider } from './context/WorkspaceContext'
import './app/recoverStaleAssets'
import './styles/theme.css'

const root = document.getElementById('root')
if (!root) throw new Error('Missing application root')

ReactDOM.createRoot(root).render(
  <BrowserRouter>
    <WorkspaceProvider>
      <WorkspaceApp />
    </WorkspaceProvider>
  </BrowserRouter>
)
