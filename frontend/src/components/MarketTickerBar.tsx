import type { MarketIndex } from '../api/types'
import React, { useEffect, useState } from 'react'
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
  const { refreshTick, openAnalysis } = useWorkspace()
  const [indices, setIndices] = useState<MarketIndex[]>(FALLBACK_INDICES)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      try {
        const res = await marketApi.indices()
        if (!cancelled && Array.isArray(res.data) && res.data.length > 0) {
          setIndices(res.data)
        }
      } catch {
        // 静默忽略网络异常，保留占位
      }
    }
    load()
    return () => {
      cancelled = true
    }
  }, [refreshTick])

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
            title="点击查看指数日 K 线走势"
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontWeight: 600, fontSize: 13, color: 'var(--text-primary)' }}>
                  {idx.name}
                </span>
                {idx.amount != null && idx.amount > 0 && (
                  <span className="num-mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    {(idx.amount / 10000).toFixed(0)}亿
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                <span className={`num-mono ${colorCls}`} style={{ fontSize: 15, fontWeight: 700 }}>
                  {idx.price ? Number(idx.price).toFixed(2) : '--'}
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
