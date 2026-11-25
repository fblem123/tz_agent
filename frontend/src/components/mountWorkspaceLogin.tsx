import { createRoot } from 'react-dom/client'
import WorkspaceLogin, { type LoginMode } from './WorkspaceLogin'

export function mountWorkspaceLogin(
  container: Element,
  mode: LoginMode,
  onClose: () => void,
  onSuccess: () => void,
) {
  const root = createRoot(container)
  root.render(<WorkspaceLogin initialMode={mode} onClose={onClose} onSuccess={onSuccess} />)
  return () => root.unmount()
}
