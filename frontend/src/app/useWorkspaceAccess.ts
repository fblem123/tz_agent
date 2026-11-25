import { useEffect, useState } from 'react'
import { setWorkspaceSession } from '../api/client'

export function useWorkspaceAccess() {
  const [access, setAccess] = useState<'loading' | 'guest' | 'member' | 'error'>('loading')

  useEffect(() => {
    const controller = new AbortController()

    async function checkAccess() {
      try {
        const response = await fetch('/api/access', { signal: controller.signal, cache: 'no-store' })
        if (response.status === 401 || response.status === 403) {
          setWorkspaceSession()
          setAccess('guest')
          return
        }
        if (response.ok) {
          const status = await response.json()
          if (status.authenticated === true) {
            setWorkspaceSession(status.workspace_session)
            setAccess('member')
            return
          }
        }
        setAccess('error')
      } catch {
        if (!controller.signal.aborted) setAccess('error')
      }
    }

    void checkAccess()
    return () => controller.abort()
  }, [])

  return access
}
