import { useCallback, useEffect, useRef, useState } from 'react'
import { message } from 'antd'
import { apiErrorMessage, portfolioApi } from '../../api/client'
import type { Portfolio } from '../../api/types'
import { useWorkspace } from '../../context/WorkspaceContext'

export function usePortfolioData() {
  const { quoteRefreshTick, markQuoteRefreshed } = useWorkspace()
  const [data, setData] = useState<Portfolio>({ holdings: [], summary: {} })
  const [loading, setLoading] = useState(false)
  const pending = useRef(false)
  const latestRequest = useRef(0)
  const load = useCallback(async (silent = false) => {
    if (silent && pending.current) return
    pending.current = true
    const request = ++latestRequest.current
    if (!silent) setLoading(true)
    try {
      const res = await portfolioApi.list()
      if (request === latestRequest.current) {
        setData(res.data)
        markQuoteRefreshed()
      }
    } catch (e) {
      message.error('获取持仓失败: ' + (apiErrorMessage(e)))
    } finally {
      if (request === latestRequest.current) {
        pending.current = false
        setLoading(false)
      }
    }
  }, [markQuoteRefreshed])

  useEffect(() => {
    void load(latestRequest.current > 0)
  }, [load, quoteRefreshTick])

  return { data, loading, load }
}
