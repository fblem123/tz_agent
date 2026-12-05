import { useEffect, useState } from 'react'
import { setWorkspaceSession } from '../api/client'
import { readWorkspaceAccess } from './workspaceAccess'

export function useWorkspaceAccess() {
  const [access, setAccess] = useState<'loading' | 'guest' | 'member' | 'error'>('loading')
  const [tradeRetryScope, setTradeRetryScope] = useState('local')

  useEffect(() => {
    const controller = new AbortController()
    void readWorkspaceAccess(controller.signal).then((result) => {
      if (controller.signal.aborted) return
      if (result.status !== 'error') setWorkspaceSession(result.status === 'member' ? result.session : undefined)
      if (result.status === 'member') {
        setTradeRetryScope(result.tradeRetryScope ?? result.session ?? 'local')
      }
      setAccess(result.status)
    })
    return () => controller.abort()
  }, [])

  return { access, tradeRetryScope }
}
