import type { MarketIndex } from '../api/types'
import { useEffect, useRef, useState } from 'react'
import { marketApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { ChangePill } from './Formatters'

const FALLBACK_INDICES = [
  { code: 'sh000001', name: '上证指数' },
  { code: 'sz399001', name: '深证成指' },
  { code: 'sz399006', name: '创业板指' },
  { code: 'sh000300', name: '沪深300' },
]

export default function MarketTickerBar() {
  const { quoteRefreshTick, openAnalysis, markQuoteRefreshed } = useWorkspace()
  const [indices, setIndices] = useState<MarketIndex[]>(FALLBACK_INDICES)
  const [staleError, setStaleError] = useState(false)

  const pending = useRef(false)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    const load = async () => {
      if (pending.current) return
      pending.current = true
      try {
        const res = await marketApi.indices()
        if (mounted.current && Array.isArray(res.data) && res.data.length > 0) {
          setIndices(res.data)
          setStaleError(false)
          markQuoteRefreshed()
        }
      } catch {
        if (mounted.current) setStaleError(true)
      } finally {
        pending.current = false
      }
    }
    load()
  }, [quoteRefreshTick, markQuoteRefreshed])

  return (
    <div className="market-ticker-bar">
      {indices.map((idx) => {
        const up = (idx.change_pct || 0) > 0
        const down = (idx.change_pct || 0) < 0
        const colorCls = up ? 'text-up' : down ? 'text-down' : ''
        return (
          <div
            key={idx.code}
            className="ticker-card"
            onClick={() => openAnalysis({ type: 'stock', code: idx.code, name: idx.name })}
            title={staleError ? '指数行情刷新失败，当前显示上次缓存' : '点击查看指数日 K 线走势'}
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontWeight: 600, fontSize: 13, color: 'var(--text-primary)' }}>
                  {idx.name}
                </span>
                {staleError ? (
                  <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>更新异常</span>
                ) : idx.amount != null && idx.amount > 0 && (
                  <span className="num-mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    {(idx.amount / 10000).toFixed(0)}亿
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                <span className={`num-mono ${colorCls}`} style={{ fontSize: 15, fontWeight: 700 }}>
                  {idx.price != null ? Number(idx.price).toFixed(2) : '--'}
                </span>
                {idx.change != null && (
                  <span className={`num-mono ${colorCls}`} style={{ fontSize: 11.5 }}>
                    {idx.change > 0 ? '+' : ''}
                    {Number(idx.change).toFixed(2)}
                  </span>
                )}
              </div>
            </div>

            <ChangePill value={idx.change_pct} />
          </div>
        )
      })}
    </div>
  )
}
