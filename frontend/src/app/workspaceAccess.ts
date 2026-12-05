type WorkspaceAccess =
  | { status: 'member'; session?: string; tradeRetryScope?: string }
  | { status: 'guest' | 'error' }

export async function readWorkspaceAccess(signal: AbortSignal): Promise<WorkspaceAccess> {
  try {
    const response = await fetch('/api/access', { signal, cache: 'no-store' })
    if (response.status === 401 || response.status === 403) return { status: 'guest' }
    if (response.ok) {
      const status = await response.json()
      if (status.authenticated === true) {
        return { status: 'member', session: status.workspace_session, tradeRetryScope: status.trade_retry_scope }
      }
    }
  } catch {
    return { status: 'error' }
  }
  return { status: 'error' }
}
