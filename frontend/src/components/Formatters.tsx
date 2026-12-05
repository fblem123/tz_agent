import type { Amount, AssetType } from '../api/types'
import React from 'react'
import { useWorkspace } from '../context/WorkspaceContext'

type NumericValue = number | string | null | undefined
interface NumberFormatProps { value: NumericValue; digits?: number }

export function ChangePill({ value, digits = 2, suffix = '%' }: NumberFormatProps & { suffix?: string }) {
  if (value == null || Number.isNaN(Number(value))) {
    return <span className="text-muted num-mono">--</span>
  }
  const num = Number(value)
  const cls = num > 0 ? 'up' : num < 0 ? 'down' : 'flat'
  const sign = num > 0 ? '+' : ''
  return (
    <span className={`quote-pill ${cls}`}>
      {sign}
      {num.toFixed(digits)}
      {suffix}
    </span>
  )
}

export function SignedMoney({ value, digits = 2, prefix = '¥', strong = false }: NumberFormatProps & { prefix?: string; strong?: boolean }) {
  const { privacyMode } = useWorkspace()
  if (value == null || Number.isNaN(Number(value))) {
    return <span className="text-muted num-mono">--</span>
  }
  const num = Number(value)
  const cls = num > 0 ? 'text-up' : num < 0 ? 'text-down' : ''
  if (privacyMode) {
    return (
      <span className={`num-mono ${cls}`} style={{ fontWeight: strong ? 600 : 500 }}>
        {num > 0 ? '+' : num < 0 ? '-' : ''}
        {prefix}****
      </span>
    )
  }
  const sign = num > 0 ? '+' : num < 0 ? '-' : ''
  const formatted = Math.abs(num).toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
  return (
    <span className={`num-mono ${cls}`} style={{ fontWeight: strong ? 600 : 500 }}>
      {sign}
      {prefix}
      {formatted}
    </span>
  )
}

export function MoneyText({ value, digits = 2, prefix = '¥' }: NumberFormatProps & { prefix?: string }) {
  const { privacyMode } = useWorkspace()
  if (value == null || Number.isNaN(Number(value))) {
    return <span className="text-muted num-mono">--</span>
  }
  if (privacyMode) {
    return <span className="num-mono">{prefix}****</span>
  }
  const num = Number(value)
  return (
    <span className="num-mono">
      {prefix}
      {num.toLocaleString('zh-CN', {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      })}
    </span>
  )
}

export function DayRangeBar({ low, high, current, prevClose }: { low?: Amount; high?: Amount; current?: Amount; prevClose?: Amount }) {
  if (!low || !high || !current || high < low) {
    return <span className="num-mono text-muted">--</span>
  }
  const span = high - low
  const pct = span > 0 ? Math.max(0, Math.min(100, ((current - low) / span) * 100)) : 50
  const isUp = prevClose ? current >= prevClose : true
  const tone = isUp ? 'var(--up-color)' : 'var(--down-color)'

  return (
    <div className="day-range-wrap">
      <div className="day-range-nums num-mono">
        <span>{Number(low).toFixed(2)}</span>
        <span>{Number(high).toFixed(2)}</span>
      </div>
      <div className="day-range-track">
        <div className="day-range-fill" style={{ width: `${pct}%`, background: tone }} />
        <div className="day-range-dot" style={{ left: `${pct}%`, background: tone }} />
      </div>
    </div>
  )
}

export function AssetIdentity({ name, code, type, onClick }: { name?: string | null; code: string; type?: AssetType; onClick?: React.MouseEventHandler<HTMLDivElement> }) {
  return (
    <div
      onClick={onClick}
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 3,
        cursor: onClick ? 'pointer' : 'default',
      }}
    >
      <span
        style={{
          fontWeight: 600,
          color: 'var(--text-primary)',
          lineHeight: 1.3,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {name || '--'}
      </span>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span className="code-chip">{code}</span>
        {type && (
          <span
            style={{
              fontSize: 11,
              padding: '0 5px',
              borderRadius: 4,
              color: type === 'fund' ? '#2563eb' : '#d97706',
              background: type === 'fund' ? 'rgba(37,99,235,0.09)' : 'rgba(217,119,6,0.1)',
              fontWeight: 500,
            }}
          >
            {type === 'fund' ? '基金' : type === 'stock' ? '股票' : '类型无效'}
          </span>
        )}
      </div>
    </div>
  )
}
