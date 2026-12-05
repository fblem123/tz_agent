import type { EChartsOption } from 'echarts'
import type { FundAnalysis, StockAnalysis } from '../api/types'

type Analysis = (
  | (FundAnalysis & { _type: 'fund'; price?: never })
  | (StockAnalysis & { _type: 'stock'; fund?: never })
) & { _name?: string | null }
import { lazy, Suspense, useEffect, useState, useMemo, useRef } from 'react'
import { Alert, Drawer, Spin, Tag, Table, Empty, message, Button, Space, Segmented } from 'antd'
import { StarOutlined, PlusCircleOutlined } from '@ant-design/icons'
const ReactECharts = lazy(() => import('echarts-for-react'))
import { apiErrorMessage, watchApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { ChangePill, DayRangeBar } from './Formatters'

const SIGNAL_DOT: Record<string, string> = {
  red: 'var(--up-color)',
  green: 'var(--down-color)',
  blue: '#3b82f6',
  orange: '#f59e0b',
  gray: '#94a3b8',
}

export default function AnalysisDrawer() {
  const { drawerTarget, closeAnalysis, openQuickTrade, isDark, refreshTick } = useWorkspace()
  const [loading, setLoading] = useState(false)
  const [analysis, setAnalysis] = useState<Analysis | null>(null)
  const [klineDays, setKlineDays] = useState(60)
  const [addingWatch, setAddingWatch] = useState(false)
  const lastLoadedKey = useRef('')

  useEffect(() => {
    if (!drawerTarget) {
      setAnalysis(null)
      lastLoadedKey.current = ''
      return
    }
    let cancelled = false
    const targetKey = `${drawerTarget.type}:${drawerTarget.code}:${klineDays}`
    const silent = lastLoadedKey.current === targetKey
    const run = async () => {
      if (!silent) setLoading(true)
      try {
        if (drawerTarget.type === 'fund') {
          const res = await watchApi.fundAnalysis(drawerTarget.code)
          if (!cancelled) {
            lastLoadedKey.current = targetKey
            setAnalysis({ ...res.data, _type: 'fund', _name: drawerTarget.name })
          }
        } else {
          const res = await watchApi.stockAnalysis(drawerTarget.code, klineDays)
          if (!cancelled) {
            lastLoadedKey.current = targetKey
            setAnalysis({ ...res.data, _type: 'stock', _name: drawerTarget.name })
          }
        }
      } catch (e) {
        if (!cancelled && !silent) {
          message.error(apiErrorMessage(e, '获取深度分析数据失败'))
        }
      } finally {
        if (!cancelled && !silent) setLoading(false)
      }
    }
    run()
    return () => {
      cancelled = true
    }
  }, [drawerTarget, klineDays, refreshTick])

  const handleQuickWatch = async () => {
    if (!drawerTarget) return
    setAddingWatch(true)
    try {
      await watchApi.add({
        type: drawerTarget.type,
        code: analysis?.code || drawerTarget.code,
        name: analysis?.name || analysis?.fund?.name || drawerTarget.name,
      })
      message.success('已加入自选观察')
    } catch (e) {
      message.info(apiErrorMessage(e, '已在自选列表中'))
    } finally {
      setAddingWatch(false)
    }
  }

  const handleQuickBuy = () => {
    if (!drawerTarget) return
    const isFund = drawerTarget.type === 'fund'
    const curPrice = isFund
      ? analysis?.fund?.est_nav || analysis?.fund?.nav
      : analysis?.price
    openQuickTrade({
      type: drawerTarget.type,
      code: analysis?.code || drawerTarget.code,
      name: analysis?.name || analysis?.fund?.name || drawerTarget.name,
      price: curPrice,
      action: 'buy',
    })
  }

  // 真实蜡烛 K 线 + MA5/MA10/MA20 + 底部成交量柱状联动图（带定制化金融面单 Tooltip）
  const klineOption = useMemo<EChartsOption | null>(() => {
    if (analysis?._type !== 'stock' || !analysis?.kline?.length) return null
    const bars = analysis.kline
    const dates = bars.map((b) => b.date.slice(5))
    const ohlc = bars.map((b) => [b.open, b.close, b.low, b.high])
    const ma5 = analysis.ma5 || []
    const ma10 = analysis.ma10 || []
    const ma20 = analysis.ma20 || []

    const axisColor = isDark ? '#334155' : '#e2e8f0'
    const labelColor = isDark ? '#94a3b8' : '#64748b'
    const upColor = isDark ? '#fb7185' : '#e11d48'
    const downColor = isDark ? '#34d399' : '#059669'

    const volumes = bars.map((b) => ({
      value: Math.round(b.volume),
      itemStyle: {
        color:
          b.close >= b.open
            ? isDark
              ? 'rgba(251, 113, 133, 0.72)'
              : 'rgba(225, 29, 72, 0.72)'
            : isDark
              ? 'rgba(52, 211, 153, 0.72)'
              : 'rgba(5, 150, 105, 0.72)',
      },
    }))

    return {
      animation: false,
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        backgroundColor: isDark ? 'rgba(15, 23, 42, 0.96)' : 'rgba(255, 255, 255, 0.97)',
        borderColor: axisColor,
        padding: [10, 12],
        textStyle: { color: isDark ? '#f1f5f9' : '#0f172a', fontSize: 12 },
        formatter: (params) => {
          if (!Array.isArray(params) || !params.length) return ''
          const idx = params[0].dataIndex
          const bar = bars[idx]
          if (!bar) return ''
          const prevClose = idx > 0 ? bars[idx - 1].close : bar.open
          const chgPct = prevClose ? (((bar.close - prevClose) / prevClose) * 100).toFixed(2) : '0.00'
          const tone = bar.close >= prevClose ? upColor : downColor
          const sign = Number(chgPct) > 0 ? '+' : ''
          const volStr =
            bar.volume >= 10000
              ? `${(bar.volume / 10000).toFixed(2)} 万手`
              : `${Math.round(bar.volume).toLocaleString()} 手`

          return `
            <div style="font-family:'JetBrains Mono',monospace;min-width:176px;line-height:1.65;">
              <div style="display:flex;justify-content:space-between;font-weight:700;margin-bottom:4px;border-bottom:1px solid ${axisColor};padding-bottom:3px;">
                <span>${bar.date}</span>
                <span style="color:${tone}">${sign}${chgPct}%</span>
              </div>
              <div style="display:flex;justify-content:space-between;"><span style="color:${labelColor}">开盘</span><span>${bar.open.toFixed(2)}</span></div>
              <div style="display:flex;justify-content:space-between;"><span style="color:${labelColor}">收盘</span><span style="color:${tone};font-weight:600;">${bar.close.toFixed(2)}</span></div>
              <div style="display:flex;justify-content:space-between;"><span style="color:${labelColor}">最高 / 最低</span><span>${bar.high.toFixed(2)} / ${bar.low.toFixed(2)}</span></div>
              <div style="display:flex;justify-content:space-between;"><span style="color:${labelColor}">成交量</span><span>${volStr}</span></div>
              <div style="margin-top:4px;padding-top:3px;border-top:1px dashed ${axisColor};font-size:11px;display:flex;gap:8px;">
                <span style="color:#f59e0b">MA5:${ma5[idx] ?? '--'}</span>
                <span style="color:#3b82f6">MA10:${ma10[idx] ?? '--'}</span>
                <span style="color:#8b5cf6">MA20:${ma20[idx] ?? '--'}</span>
              </div>
            </div>
          `
        },
      },
      axisPointer: {
        link: [{ xAxisIndex: 'all' }],
      },
      legend: {
        data: ['日K', 'MA5', 'MA10', 'MA20'],
        top: 2,
        right: 8,
        itemWidth: 12,
        itemHeight: 8,
        textStyle: { color: labelColor, fontSize: 11 },
      },
      grid: [
        { left: 52, right: 16, top: 32, height: '58%' },
        { left: 52, right: 16, top: '74%', height: '18%' },
      ],
      xAxis: [
        {
          type: 'category',
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: axisColor } },
          axisLabel: { show: false },
          axisTick: { show: false },
        },
        {
          type: 'category',
          gridIndex: 1,
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: axisColor } },
          axisLabel: { color: labelColor, fontSize: 10 },
          axisTick: { show: false },
        },
      ],
      yAxis: [
        {
          scale: true,
          splitNumber: 4,
          axisLabel: { color: labelColor, fontSize: 11 },
          splitLine: { lineStyle: { color: axisColor, type: 'dashed' } },
        },
        {
          scale: true,
          gridIndex: 1,
          splitNumber: 2,
          axisLabel: { show: false },
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: { show: false },
        },
      ],
      dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], start: 0, end: 100 }],
      series: [
        {
          name: '日K',
          type: 'candlestick',
          data: ohlc,
          itemStyle: {
            color: upColor,
            color0: downColor,
            borderColor: upColor,
            borderColor0: downColor,
          },
        },
        {
          name: 'MA5',
          type: 'line',
          data: ma5,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.5, color: '#f59e0b' },
        },
        {
          name: 'MA10',
          type: 'line',
          data: ma10,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.5, color: '#3b82f6' },
        },
        {
          name: 'MA20',
          type: 'line',
          data: ma20,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 1.5, color: '#8b5cf6' },
        },
        {
          name: '成交量(手)',
          type: 'bar',
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: volumes,
        },
      ],
    }
  }, [analysis, isDark])

  // 基金近 20 日净值走势图
  const fundChartOption = useMemo<EChartsOption | null>(() => {
    if (analysis?._type !== 'fund' || !analysis?.history?.length) return null
    const list = [...analysis.history].reverse()
    const axisColor = isDark ? '#334155' : '#e2e8f0'
    const labelColor = isDark ? '#94a3b8' : '#64748b'

    return {
      tooltip: {
        trigger: 'axis',
        backgroundColor: isDark ? '#1e293b' : 'rgba(255,255,255,0.96)',
        borderColor: axisColor,
        textStyle: { color: isDark ? '#f1f5f9' : '#0f172a', fontSize: 12 },
      },
      grid: { left: 52, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: 'category',
        data: list.map((h) => (h.date || '').slice(5)),
        axisLine: { lineStyle: { color: axisColor } },
        axisLabel: { color: labelColor, fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: labelColor, fontSize: 11, formatter: (v) => v.toFixed(3) },
        splitLine: { lineStyle: { color: axisColor, type: 'dashed' } },
      },
      series: [
        {
          name: '单位净值',
          type: 'line',
          data: list.map((h) => h.nav),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: '#3b82f6', width: 2.2 },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: 'rgba(59, 130, 246, 0.25)' },
                { offset: 1, color: 'rgba(59, 130, 246, 0.01)' },
              ],
            },
          },
          markLine: analysis.avg_nav_5d
            ? {
                symbol: 'none',
                label: { formatter: 'MA5: {c}', color: '#f59e0b', fontSize: 11 },
                data: [{ yAxis: analysis.avg_nav_5d, lineStyle: { color: '#f59e0b', type: 'dashed' } }],
              }
            : undefined,
        },
      ],
    }
  }, [analysis, isDark])

  const isIndex = (analysis?.code || drawerTarget?.code || '').match(/^(sh000|sz399)/)
  const displayTitle =
    analysis?.name ||
    analysis?.fund?.name ||
    drawerTarget?.name ||
    drawerTarget?.code ||
    '深度投研诊断'

  return (
    <Drawer
      open={!!drawerTarget}
      onClose={closeAnalysis}
      width={680}
      destroyOnClose
      title={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', paddingRight: 8 }}>
          <Space size={8} wrap>
            <span style={{ fontWeight: 700, fontSize: 16 }}>{displayTitle}</span>
            <span className="code-chip">{analysis?.code || drawerTarget?.code}</span>
            <Tag color={drawerTarget?.type === 'fund' ? 'blue' : isIndex ? 'purple' : 'gold'} style={{ margin: 0 }}>
              {drawerTarget?.type === 'fund' ? '公募基金' : isIndex ? '核心指数' : 'A股标的'}
            </Tag>
          </Space>
          {!isIndex && (
            <Space size={8}>
              <Button size="small" icon={<StarOutlined />} loading={addingWatch} onClick={handleQuickWatch}>
                加自选
              </Button>
              <Button size="small" type="primary" icon={<PlusCircleOutlined />} onClick={handleQuickBuy}>
                记一笔买入
              </Button>
            </Space>
          )}
        </div>
      }
    >
      <Spin spinning={loading}>
        {!loading && !analysis && <Empty description="暂无该标的分析数据" />}

        {/* ==================== 股票 / 指数深度分析视图 ==================== */}
        {analysis?._type === 'stock' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            {/* 顶部行情快照头 + 日内高低点游标 */}
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 12,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 12 }}>
                <span
                  className={`num-mono ${Number(analysis.change_pct) >= 0 ? 'text-up' : 'text-down'}`}
                  style={{ fontSize: 32, fontWeight: 700, lineHeight: 1 }}
                >
                  {analysis.price?.toFixed(2)}
                </span>
                <span
                  className={`num-mono ${Number(analysis.change_pct) >= 0 ? 'text-up' : 'text-down'}`}
                  style={{ fontSize: 14, fontWeight: 600 }}
                >
                  {Number(analysis.change) >= 0 ? '+' : ''}
                  {analysis.change?.toFixed(2)}
                </span>
                <ChangePill value={analysis.change_pct} />
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
                <div>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 2 }}>日内价格位置</div>
                  <DayRangeBar
                    low={analysis.low}
                    high={analysis.high}
                    current={analysis.price}
                    prevClose={analysis.prev_close}
                  />
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>成交总额</div>
                  <div className="num-mono" style={{ fontWeight: 600, fontSize: 13.5 }}>
                    {analysis.amount ? `${(analysis.amount / 10000).toFixed(2)}亿` : '--'}
                  </div>
                </div>
              </div>
            </div>

            {/* 终端级 8 宫格核心盘口参数 */}
            <div className="quote-spec-grid">
              <div className="quote-spec-item">
                <span className="quote-spec-label">今开 / 昨收</span>
                <span className="quote-spec-val num-mono">
                  {analysis.open?.toFixed(2) || '--'} / {analysis.prev_close?.toFixed(2) || '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">最高 / 最低</span>
                <span className="quote-spec-val num-mono">
                  {analysis.high?.toFixed(2) || '--'} / {analysis.low?.toFixed(2) || '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">换手 / 量比</span>
                <span className="quote-spec-val num-mono">
                  {analysis.turnover?.toFixed(2) ?? '--'}% / {analysis.vol_ratio?.toFixed(2) ?? '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">总市值</span>
                <span className="quote-spec-val num-mono">
                  {analysis.market_cap ? `${analysis.market_cap.toFixed(1)}亿` : '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">动态市盈率 (PE)</span>
                <span className="quote-spec-val num-mono">{analysis.pe ? `${analysis.pe.toFixed(2)}x` : '--'}</span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">市净率 (PB)</span>
                <span className="quote-spec-val num-mono">{analysis.pb ? `${analysis.pb.toFixed(2)}x` : '--'}</span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">今日主力估算</span>
                <span className={`quote-spec-val num-mono ${analysis.today_flow != null ? (Number(analysis.today_flow) >= 0 ? 'text-up' : 'text-down') : ''}`}>
                  {analysis.today_flow != null ? `${Number(analysis.today_flow) >= 0 ? '+' : ''}${analysis.today_flow.toFixed(2)}亿` : '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">5日主力估算</span>
                <span className={`quote-spec-val num-mono ${analysis.five_day_flow != null ? (Number(analysis.five_day_flow) >= 0 ? 'text-up' : 'text-down') : ''}`}>
                  {analysis.five_day_flow != null ? `${Number(analysis.five_day_flow) >= 0 ? '+' : ''}${analysis.five_day_flow.toFixed(2)}亿` : '--'}
                </span>
              </div>
            </div>

            {/* 蜡烛 K 线 + 多周期切换 + 均线 + 成交量联动图 */}
            {klineOption ? (
              <div
                style={{
                  border: '1px solid var(--border-subtle)',
                  borderRadius: 10,
                  padding: '10px 10px 6px',
                  background: 'var(--bg-surface)',
                }}
              >
                <div
                  style={{
                    padding: '0 6px 6px',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                  }}
                >
                  <span style={{ fontSize: 13, fontWeight: 600 }}>
                    {analysis.kline_adjust === 'raw' ? '未复权日 K 线与量能结构（前复权暂缺）' : '前复权日 K 线与量能结构'}
                  </span>
                  <Segmented
                    size="small"
                    value={klineDays}
                    onChange={setKlineDays}
                    options={[
                      { label: '近30日', value: 30 },
                      { label: '近60日', value: 60 },
                      { label: '近120日', value: 120 },
                    ]}
                  />
                </div>
                <Suspense fallback={<div style={{ height: 320 }} />}>
                  <ReactECharts option={klineOption} style={{ height: 320 }} notMerge />
                </Suspense>
              </div>
            ) : (
              <Alert
                type="warning"
                showIcon
                message="历史 K 线数据暂缺"
                description="未能获取该标的的历史日 K 线数据，均线图、趋势评分及仓位建议暂不可用。"
              />
            )}

            {/* 量化评分与仓位模型横条 */}
            {!isIndex && (
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                <div
                  style={{
                    padding: '14px 16px',
                    borderRadius: 10,
                    border: '1px solid var(--border-subtle)',
                    background: 'var(--bg-elevated)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>多因子综合评分</span>
                    <span className="num-mono" style={{ fontSize: 20, fontWeight: 700, color: 'var(--brand-primary)' }}>
                      {analysis.score != null ? (
                        <>
                          {analysis.score}{' '}
                          <span style={{ fontSize: 12, fontWeight: 400, color: 'var(--text-muted)' }}>/ 100</span>
                        </>
                      ) : '--'}
                    </span>
                  </div>
                  <div
                    style={{
                      height: 7,
                      borderRadius: 999,
                      background: 'var(--border-subtle)',
                      marginTop: 10,
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${analysis.score ?? 0}%`,
                        height: '100%',
                        borderRadius: 999,
                        background:
                          Number(analysis.score) >= 70 ? '#e11d48' : Number(analysis.score) >= 50 ? '#3b82f6' : '#64748b',
                      }}
                    />
                  </div>
                </div>

                <div
                  style={{
                    padding: '14px 16px',
                    borderRadius: 10,
                    border: '1px solid var(--border-subtle)',
                    background: 'var(--bg-elevated)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>模型建议仓位上限</span>
                    <span className="num-mono" style={{ fontSize: 20, fontWeight: 700 }}>
                      {analysis.position != null ? `${analysis.position}%` : '--'}
                    </span>
                  </div>
                  <div
                    style={{
                      height: 7,
                      borderRadius: 999,
                      background: 'var(--border-subtle)',
                      marginTop: 10,
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${analysis.position ?? 0}%`,
                        height: '100%',
                        borderRadius: 999,
                        background: '#10b981',
                      }}
                    />
                  </div>
                </div>
              </div>
            )}

            {/* 投研操作建议卡片 */}
            <div
              style={{
                padding: '13px 16px',
                borderRadius: 10,
                background: 'var(--brand-soft)',
                borderLeft: '3px solid var(--brand-primary)',
                fontSize: 13.5,
                lineHeight: 1.6,
              }}
            >
              <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--brand-primary)', marginBottom: 4 }}>
                策略诊断结论
              </div>
              <div>{analysis.suggestion}</div>
            </div>

            {/* 多维信号矩阵 */}
            {!!analysis.signals?.length && (
              <div
                style={{
                  border: '1px solid var(--border-subtle)',
                  borderRadius: 10,
                  padding: '12px 16px',
                }}
              >
                <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 10 }}>量价与估值信号拆解</div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 9 }}>
                  {analysis.signals.map((sig, idx) => (
                    <div
                      key={idx}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        fontSize: 13,
                      }}
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--text-secondary)' }}>
                        <span
                          style={{
                            width: 7,
                            height: 7,
                            borderRadius: '50%',
                            background: SIGNAL_DOT[sig.color] || '#94a3b8',
                          }}
                        />
                        {sig.label}
                      </span>
                      <span
                        className="num-mono"
                        style={{ fontWeight: 600, color: SIGNAL_DOT[sig.color] || 'var(--text-primary)' }}
                      >
                        {sig.value}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {/* ==================== 基金深度分析视图 ==================== */}
        {analysis?._type === 'fund' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            {analysis.data_status === 'unavailable' && (
              <Alert
                type="warning"
                showIcon
                message="基金净值与历史数据暂缺"
                description={analysis.suggestion || '暂无法获取该基金的行情与历史净值数据。'}
              />
            )}
            <div
              style={{
                display: 'flex',
                alignItems: 'baseline',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 12,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 12 }}>
                <span
                  className={`num-mono ${analysis.fund?.est_change_pct != null ? (analysis.fund.est_change_pct >= 0 ? 'text-up' : 'text-down') : ''}`}
                  style={{ fontSize: 30, fontWeight: 700, lineHeight: 1 }}
                >
                  {analysis.fund?.nav != null
                    ? Number(analysis.fund.nav).toFixed(4)
                    : analysis.fund?.est_nav != null
                      ? Number(analysis.fund.est_nav).toFixed(4)
                      : '--'}
                </span>
                <ChangePill value={analysis.fund?.est_change_pct} />
              </div>
              <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                净值日期：{analysis.fund?.nav_date || analysis.fund?.est_time || '--'}
              </span>
            </div>

            <div className="quote-spec-grid">
              <div className="quote-spec-item">
                <span className="quote-spec-label">最新确认净值</span>
                <span className="quote-spec-val num-mono">
                  {analysis.fund?.nav != null ? Number(analysis.fund.nav).toFixed(4) : '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">净值日期</span>
                <span className="quote-spec-val num-mono">{analysis.fund?.nav_date || '--'}</span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">5 日均价</span>
                <span className="quote-spec-val num-mono">
                  {analysis.avg_nav_5d != null ? Number(analysis.avg_nav_5d).toFixed(4) : '--'}
                </span>
              </div>
              <div className="quote-spec-item">
                <span className="quote-spec-label">综合评级分</span>
                <span className="quote-spec-val num-mono" style={{ color: 'var(--brand-primary)' }}>
                  {analysis.score != null ? `${analysis.score} / 10` : '--'}
                </span>
              </div>
            </div>

            {analysis.data_status !== 'unavailable' && (
              <div
                style={{
                  padding: '13px 16px',
                  borderRadius: 10,
                  background: 'var(--brand-soft)',
                  borderLeft: '3px solid var(--brand-primary)',
                  fontSize: 13.5,
                }}
              >
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--brand-primary)', marginBottom: 4 }}>
                  定投与波段建议
                </div>
                <div>{analysis.suggestion}</div>
              </div>
            )}

            {fundChartOption && (
              <div
                style={{
                  border: '1px solid var(--border-subtle)',
                  borderRadius: 10,
                  padding: '12px 10px 6px',
                  background: 'var(--bg-surface)',
                }}
              >
                <div style={{ padding: '0 8px 4px', fontSize: 13, fontWeight: 600 }}>
                  单位净值走势与 5 日均线（近 20 期）
                </div>
                <Suspense fallback={<div style={{ height: 230 }} />}>
                  <ReactECharts option={fundChartOption} style={{ height: 230 }} notMerge />
                </Suspense>
              </div>
            )}

            {!!analysis.history?.length && (
              <div className="fin-table surface-card-flush">
                <div className="section-header" style={{ padding: '10px 14px' }}>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>近期历史净值明细</span>
                </div>
                <Table
                  dataSource={analysis.history.slice(0, 10)}
                  rowKey="date"
                  size="small"
                  pagination={false}
                  columns={[
                    { title: '净值日期', dataIndex: 'date', render: (v) => <span className="num-mono">{v}</span> },
                    {
                      title: '单位净值',
                      dataIndex: 'nav',
                      align: 'right',
                      render: (v) => <span className="num-mono">{Number(v).toFixed(4)}</span>,
                    },
                    {
                      title: '累计净值',
                      dataIndex: 'acc_nav',
                      align: 'right',
                      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(4) : '--'}</span>,
                    },
                    {
                      title: '日涨跌幅',
                      dataIndex: 'change_pct',
                      align: 'right',
                      render: (v) => <ChangePill value={v != null ? Number(v) : null} />,
                    },
                  ]}
                />
              </div>
            )}
          </div>
        )}
      </Spin>
    </Drawer>
  )
}
