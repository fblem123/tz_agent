import { Table } from 'antd'
import type { TableColumnsType } from 'antd'
import type { Holding } from '../../api/types'
import { useWorkspace } from '../../context/WorkspaceContext'
import { AssetIdentity, ChangePill, MoneyText, SignedMoney } from '../Formatters'
import HoldingActions, { type HoldingActionHandlers } from './HoldingActions'
import { PeriodProfit } from './PeriodProfit'

export default function HoldingsTable({ holdings, loading, actions }: {
  holdings: Holding[]
  loading: boolean
  actions: HoldingActionHandlers
}) {
  const { privacyMode } = useWorkspace()

  const columns: TableColumnsType<Holding> = [
    {
      title: '证券 / 基金标的',
      key: 'identity',
      width: 210,
      fixed: 'left',
      render: (_, r) => (
        <AssetIdentity
          name={r.name || r.market?.name}
          code={r.code}
          type={r.type}
          onClick={() => actions.onAnalyze(r)}
        />
      ),
    },
    {
      title: '持仓市值',
      dataIndex: 'current_value',
      align: 'right',
      width: 135,
      sorter: (a, b) => (a.current_value ?? -Infinity) - (b.current_value ?? -Infinity),
      render: (v, r) => (
        <div>
          <div style={{ fontWeight: 600 }}>
            {v == null ? '暂缺估值' : <MoneyText value={v} />}
          </div>
          <div className="num-mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            {r.weight_pct == null ? '仓位 —' : `仓位 ${r.weight_pct.toFixed(1)}%`}
          </div>
        </div>
      ),
    },
    {
      title: '现价 / 估值',
      key: 'price',
      align: 'right',
      width: 125,
      render: (_, r) => {
        if (r.type === 'fund') {
          const nav = r.market?.est_nav || r.market?.nav
          return (
            <div>
              <div className="num-mono" style={{ fontWeight: 600 }}>
                {nav ? Number(nav).toFixed(4) : '--'}
              </div>
              <div className="num-mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                确认 {r.market?.nav ? Number(r.market.nav).toFixed(4) : '--'}
              </div>
            </div>
          )
        }
        return (
          <div>
            <div className="num-mono" style={{ fontWeight: 600 }}>
              {r.market?.price ? Number(r.market.price).toFixed(3) : '--'}
            </div>
            <div className="num-mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              成本 {r.cost_price != null ? Number(r.cost_price).toFixed(3) : '--'}
            </div>
          </div>
        )
      },
    },
    {
      title: '份额 / 股数',
      key: 'shares',
      align: 'right',
      width: 110,
      render: (_, r) =>
        r.type === 'stock' ? (
          <span className="num-mono">
            {privacyMode ? '****' : `${r.shares?.toLocaleString('zh-CN') ?? '--'} 股`}
          </span>
        ) : (
          <span className="text-muted" style={{ fontSize: 12 }}>
            按金额计价
          </span>
        ),
    },
    {
      title: '当日涨跌',
      key: 'day_pct',
      align: 'right',
      width: 105,
      sorter: (a, b) => {
        const va = a.type === 'fund' ? a.market?.est_change_pct || 0 : a.market?.change_pct || 0
        const vb = b.type === 'fund' ? b.market?.est_change_pct || 0 : b.market?.change_pct || 0
        return va - vb
      },
      render: (_, r) => (
        <ChangePill value={r.type === 'fund' ? r.market?.est_change_pct : r.market?.change_pct} />
      ),
    },
    {
      title: '当日 / 净值期盈亏',
      dataIndex: 'day_profit',
      align: 'right',
      width: 125,
      sorter: (a, b) => (a.day_profit || 0) - (b.day_profit || 0),
      render: (v, row) => row.type === 'fund' ? (
        <div>
          <PeriodProfit value={v} strong />
          {row.fund_nav_date && <div className="text-muted">{row.fund_nav_date}</div>}
        </div>
      ) : <PeriodProfit value={v} strong />,
    },
    {
      title: '账本已实现收益',
      dataIndex: 'realized_profit',
      align: 'right',
      width: 130,
      render: (value) => value == null ? <span className="text-muted">未核算</span> : <SignedMoney value={value} />,
    },
    {
      title: '持有总盈亏',
      dataIndex: 'total_profit',
      align: 'right',
      width: 145,
      sorter: (a, b) => (a.total_profit || 0) - (b.total_profit || 0),
      render: (v, r) => (
        <div>
          <div>
            <SignedMoney value={v} strong />
          </div>
          <div className={`num-mono ${(r.profit_rate || 0) >= 0 ? 'text-up' : 'text-down'}`} style={{ fontSize: 11.5 }}>
            {r.profit_rate != null ? `${r.profit_rate >= 0 ? '+' : ''}${r.profit_rate.toFixed(2)}%` : '--'}
          </div>
        </div>
      ),
    },
    {
      title: '建仓日',
      dataIndex: 'buy_date',
      align: 'center',
      width: 108,
      render: (v) => <span className="num-mono text-muted">{v || '--'}</span>,
    },
    {
      title: '操作',
      key: 'actions',
      align: 'right',
      width: 130,
      fixed: 'right',
      render: (_, holding) => <HoldingActions holding={holding} {...actions} />,
    },
  ]

  return (
    <Table
      rowKey="id"
      dataSource={holdings}
      columns={columns}
      loading={loading}
      pagination={false}
      scroll={{ x: 1080 }}
      rowClassName={() => 'clickable-row'}
      onRow={(holding) => ({ onClick: () => actions.onAnalyze(holding) })}
    />
  )
}
