import type { TableColumnsType } from 'antd'
import type { Transaction, TransactionAction, TransactionFilters, TransactionReversalAudit } from '../api/types'
import { useState, useEffect, useRef } from 'react'
import { isAxiosError } from 'axios'
import {
  Alert,
  Table,
  Button,
  Modal,
  Input,
  Select,
  Space,
  DatePicker,
  Tag,
  Typography,
  Popconfirm,
  message,
  Empty,
} from 'antd'
import { PlusOutlined, DeleteOutlined, SyncOutlined, SearchOutlined } from '@ant-design/icons'
import { apiErrorMessage, createTransactionRequestId, txApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { MoneyText, AssetIdentity } from '../components/Formatters'

const { Option } = Select
const { RangePicker } = DatePicker

const ACTION_MAP = {
  buy: { color: 'error', text: '买入建仓' },
  sell: { color: 'success', text: '卖出减仓' },
  dividend: { color: 'warning', text: '现金分红' },
}

export default function Transactions() {
  const { refreshTick, triggerRefresh, openAnalysis, openQuickTrade, privacyMode } = useWorkspace()
  const [data, setData] = useState<Transaction[]>([])
  const [loading, setLoading] = useState(false)
  const [filters, setFilters] = useState<TransactionFilters>({})
  const syncAttempts = useRef(new Map<number, string>())
  const syncing = useRef(new Set<number>())
  const [importOpen, setImportOpen] = useState(false)
  const [importText, setImportText] = useState('')
  const [importing, setImporting] = useState(false)
  const importRequest = useRef<{ data: string; id: string }>()
  const importInFlight = useRef(false)

  const [reverseTarget, setReverseTarget] = useState<Transaction>()
  const [reason, setReason] = useState('')
  const [reverseError, setReverseError] = useState('')
  const [reversePending, setReversePending] = useState(false)
  const [reversing, setReversing] = useState(false)
  const [audit, setAudit] = useState<TransactionReversalAudit>()
  const reverseInFlight = useRef(false)
  const reversalAttempts = useRef(new Map<number, { reason: string; key: string }>())

  const openReversal = (trade: Transaction) => {
    const pending = reversalAttempts.current.get(trade.id)
    setReason(pending?.reason ?? '')
    setReverseError('')
    setReversePending(Boolean(pending))
    setReverseTarget(trade)
  }

  const submitReversal = async () => {
    if (!reverseTarget || !reason.trim() || reverseInFlight.current) return
    const id = reverseTarget.id
    const request = reversalAttempts.current.get(id) ?? { reason: reason.trim(), key: createTransactionRequestId() }
    reversalAttempts.current.set(id, request)
    reverseInFlight.current = true
    setReversing(true)
    setReverseError('')
    try {
      const { data: receipt } = await txApi.reverse(id, request.reason, request.key)
      if (!Number.isSafeInteger(receipt?.id) || receipt.transaction_id !== id) throw new Error('缺少撤销回执')
      reversalAttempts.current.delete(id)
      setReverseTarget(undefined)
      message.success('交易已撤销，持仓已重算')
      triggerRefresh()
    } catch (error) {
      const response = isAxiosError<{ code?: string }>(error) ? error.response : undefined
      if (response?.data?.code === 'TRADE_ALREADY_REVERSED') {
        reversalAttempts.current.delete(id)
        setReverseTarget(undefined)
        triggerRefresh()
      } else if ([404, 409, 422].includes(response?.status ?? 0) && apiErrorMessage(error, '')) {
        reversalAttempts.current.delete(id)
        setReversePending(false)
        setReverseError(apiErrorMessage(error))
      } else {
        setReversePending(true)
      }
    } finally {
      reverseInFlight.current = false
      setReversing(false)
    }
  }

  const openAudit = async (id: number) => {
    try {
      const { data } = await txApi.reversalAudit(id)
      setAudit(data)
    } catch (error) {
      message.error(apiErrorMessage(error, '读取撤销记录失败'))
    }
  }

  const submitImport = async () => {
    if (importInFlight.current) return
    let parsed: unknown
    try {
      parsed = JSON.parse(importText)
    } catch {
      message.error('请输入有效的 JSON 交易数组')
      return
    }
    if (!Array.isArray(parsed) || !parsed.length || parsed.length > 100) {
      message.error('请输入包含 1 至 100 笔交易的 JSON 数组')
      return
    }
    const data = JSON.stringify(parsed)
    if (importRequest.current?.data !== data) importRequest.current = { data, id: createTransactionRequestId() }
    importInFlight.current = true
    setImporting(true)
    try {
      const response = await txApi.import(parsed, importRequest.current.id)
      message.success(`已导入 ${response.data.transactions.length} 笔交易`)
      setImportOpen(false)
      setImportText('')
      importRequest.current = undefined
      load()
    } catch (error) {
      message.error(apiErrorMessage(error, '导入失败'))
    } finally {
      importInFlight.current = false
      setImporting(false)
    }
  }

  const load = async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const res = await txApi.list(filters)
      setData(res.data || [])
    } catch {
      message.error('获取交易流水失败')
    } finally {
      if (!silent) setLoading(false)
    }
  }

  useEffect(() => {
    load(refreshTick > 0)
  }, [filters, refreshTick])

  const handleDelete = async (id: number) => {
    try {
      await txApi.remove(id)
      message.success('交易记录已删除')
    } catch (error) {
      message.error(apiErrorMessage(error, '删除失败'))
    } finally {
      void load(true)
    }
  }

  const handleSync = async (id: number) => {
    if (syncing.current.has(id)) return
    syncing.current.add(id)
    try {
      const requestId = syncAttempts.current.get(id) ?? createTransactionRequestId()
      syncAttempts.current.set(id, requestId)
      await txApi.sync(id, requestId)
      message.success('已同步更新至持仓组合')
      load()
    } catch (e) {
      message.error(apiErrorMessage(e, '同步失败'))
    } finally {
      syncing.current.delete(id)
    }
  }

  const active = data.filter((trade) => !trade.reversal)
  const totalBuy = active.filter((d) => d.action === 'buy').reduce((s, d) => s + (d.amount || 0), 0)
  const totalSell = active.filter((d) => d.action === 'sell').reduce((s, d) => s + (d.amount || 0), 0)
  const totalDividend = active.filter((d) => d.action === 'dividend').reduce((s, d) => s + (d.amount || 0), 0)
  const syncedCount = active.filter((d) => d.sync_portfolio).length

  const columns: TableColumnsType<Transaction> = [
    {
      title: '交易日期',
      dataIndex: 'date',
      width: 112,
      render: (v) => <span className="num-mono">{v}</span>,
    },
    {
      title: '交易标的',
      key: 'identity',
      width: 205,
      fixed: 'left',
      render: (_, r) => (
        <AssetIdentity
          name={r.name || r.code}
          code={r.code}
          type={r.type}
          onClick={() => openAnalysis({ type: r.type, code: r.code, name: r.name })}
        />
      ),
    },
    {
      title: '方向',
      dataIndex: 'action',
      width: 95,
      render: (v: TransactionAction) => {
        const m = ACTION_MAP[v]
        return <Tag color={m?.color} style={{ margin: 0 }}>{m?.text || v}</Tag>
      },
    },
    {
      title: '发生金额',
      dataIndex: 'amount',
      align: 'right',
      width: 130,
      render: (v) => (
        <span style={{ fontWeight: 600 }}>
          <MoneyText value={v} />
        </span>
      ),
    },
    {
      title: '成交均价 / 净值',
      dataIndex: 'price',
      align: 'right',
      width: 120,
      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(4) : '--'}</span>,
    },
    {
      title: '成交股数 / 份额',
      dataIndex: 'shares',
      align: 'right',
      width: 125,
      render: (v) => (
        <span className="num-mono">
          {privacyMode ? '****' : v != null ? Number(v).toLocaleString('zh-CN') : '--'}
        </span>
      ),
    },
    {
      title: '佣金税费',
      dataIndex: 'fee',
      align: 'right',
      width: 95,
      render: (v) => <span className="num-mono text-muted">{v ? `¥${Number(v).toFixed(2)}` : '¥0.00'}</span>,
    },
    {
      title: '交易复盘备注',
      dataIndex: 'notes',
      ellipsis: true,
      render: (v) => v || <span className="text-muted">--</span>,
    },
    {
      title: '持仓联动',
      dataIndex: 'sync_portfolio',
      align: 'center',
      width: 95,
      render: (v, row) => row.reversal ? <Tag color="default" style={{ margin: 0 }}>已撤销</Tag>
        : v ? <Tag color="success" style={{ margin: 0 }}>已联动</Tag> : <Tag style={{ margin: 0 }}>仅记账</Tag>,
    },
    {
      title: '操作',
      key: 'actions',
      align: 'right',
      width: 164,
      fixed: 'right',
      render: (_, r) => {
        if (r.reversal) return <Button size="small" type="link" onClick={() => void openAudit(r.id)}>撤销记录</Button>
        if (r.can_reverse) return <Button size="small" type="link" danger onClick={() => openReversal(r)}>撤销交易</Button>
        if (r.sync_portfolio) {
          return <Typography.Text type="secondary" title="缺少可核对的重算基线">已同步至持仓，不可直接编辑或删除</Typography.Text>
        }
        return (
          <Space size={4}>
            <Button size="small" type="link" onClick={() => openQuickTrade({ transaction: r })}>编辑</Button>
            <Button size="small" type="link" icon={<SyncOutlined />} onClick={() => handleSync(r.id)}>同步</Button>
            <Popconfirm title="确认删除此条未同步流水？" onConfirm={() => handleDelete(r.id)}>
              <Button size="small" type="text" danger icon={<DeleteOutlined />} aria-label="删除流水" />
            </Popconfirm>
          </Space>
        )
      },
    },
  ]

  return (
    <div>
      {/* 顶部交易统计卡片 */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">累计买入投入</div>
          <div className="kpi-value num-mono">
            {privacyMode
              ? '¥ ****'
              : `¥${totalBuy.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
          </div>
          <div className="kpi-foot">统计筛选范围内全部买单</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">累计卖出回笼</div>
          <div className="kpi-value num-mono">
            {privacyMode
              ? '¥ ****'
              : `¥${totalSell.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
          </div>
          <div className="kpi-foot">统计筛选范围内全部卖单</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">累计现金分红</div>
          <div className="kpi-value num-mono text-up">
            {privacyMode
              ? '+¥ ****'
              : `+¥${totalDividend.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
          </div>
          <div className="kpi-foot">同步后自动摊薄持仓成本</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">交易笔数统计</div>
          <div className="kpi-value num-mono">{data.length} 笔</div>
          <div className="kpi-foot">其中 {syncedCount} 笔已同步至持仓组合</div>
        </div>
      </div>

      {/* 交易流水主表与多维过滤栏 */}
      <div className="surface-card-flush fin-table">
        <div className="section-header">
          <Space size={10} wrap>
            <span className="section-title">交易台账明细</span>
            <Input
              allowClear
              prefix={<SearchOutlined style={{ color: 'var(--text-muted)' }} />}
              placeholder="代码 / 名称检索"
              style={{ width: 165 }}
              onChange={(e) => setFilters((f) => ({ ...f, keyword: e.target.value || undefined }))}
            />
            <Select
              placeholder="资产类型"
              allowClear
              style={{ width: 110 }}
              onChange={(v) => setFilters((f) => ({ ...f, type: v }))}
            >
              <Option value="stock">股票</Option>
              <Option value="fund">基金</Option>
            </Select>
            <Select
              placeholder="交易方向"
              allowClear
              style={{ width: 115 }}
              onChange={(v) => setFilters((f) => ({ ...f, action: v }))}
            >
              <Option value="buy">买入</Option>
              <Option value="sell">卖出</Option>
              <Option value="dividend">现金分红</Option>
            </Select>
            <RangePicker
              onChange={(dates) => {
                const [start, end] = dates ?? []
                if (start && end) {
                  setFilters((f) => ({
                    ...f,
                    start_date: start.format('YYYY-MM-DD'),
                    end_date: end.format('YYYY-MM-DD'),
                  }))
                } else {
                  setFilters((f) => ({ ...f, start_date: undefined, end_date: undefined }))
                }
              }}
            />
          </Space>

          <Space wrap>
            <Button onClick={() => setImportOpen(true)}>批量导入</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openQuickTrade({ type: 'stock', action: 'buy' })}>
              记一笔交易
            </Button>
          </Space>
        </div>

        <Table
          rowKey="id"
          dataSource={data}
          columns={columns}
          loading={loading}
          scroll={{ x: 1080 }}
          pagination={{ pageSize: 20, showSizeChanger: false }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂无交易流水，点击右上角「记一笔交易」建立投资台账"
              />
            ),
          }}
        />
      </div>
      <Modal title="撤销交易" open={Boolean(reverseTarget)} onOk={submitReversal}
        onCancel={() => { if (!reverseInFlight.current) setReverseTarget(undefined) }}
        okText={reversePending ? '原样重试' : '确认撤销'} confirmLoading={reversing}
        okButtonProps={{ danger: true, disabled: !reason.trim() }}>
        {reverseTarget && <p>流水 #{reverseTarget.id} · {reverseTarget.date} · {reverseTarget.name || reverseTarget.code}。
          确认后将按有效交易重算持仓，原流水和撤销原因会保留。</p>}
        <label htmlFor="reversal-reason">撤销原因</label>
        <Input.TextArea id="reversal-reason" rows={3} maxLength={500} value={reason}
          disabled={reversing || reversePending} onChange={(event) => setReason(event.target.value)} />
        {reverseError && <Alert type="error" showIcon message={reverseError} />}
        {reversePending && <Alert type="warning" showIcon message="尚未确认撤销结果，可原样重试。" />}
      </Modal>
      <Modal title="撤销记录" open={Boolean(audit)} footer={null} onCancel={() => setAudit(undefined)}>
        {audit && (
          <dl>
            <dt>原流水</dt><dd>#{audit.transaction_id}</dd>
            <dt>撤销原因</dt><dd style={{ whiteSpace: 'pre-wrap' }}>{audit.reason}</dd>
            <dt>操作时间</dt><dd>{new Date(audit.created_at).toLocaleString('zh-CN')}</dd>
            <dt>操作人</dt><dd style={{ overflowWrap: 'anywhere' }}>{audit.actor}</dd>
            <dt>请求标识</dt><dd style={{ overflowWrap: 'anywhere' }}>{audit.request_id}</dd>
            <dt>重算范围</dt><dd>{audit.audit.replayed.length} 笔有效交易，{audit.audit.invalidated_yield_evidence.length} 份日收益依据失效</dd>
          </dl>
        )}
      </Modal>
      <Modal title="批量导入交易" open={importOpen} onOk={submitImport}
        onCancel={() => { if (!importInFlight.current) setImportOpen(false) }}
        okText="导入" confirmLoading={importing}>
        <Input.TextArea aria-label="交易 JSON 数组" rows={7} value={importText} disabled={importing}
          onChange={(event) => setImportText(event.target.value)}
          placeholder={'[{"type":"stock","code":"600036","action":"buy","shares":10,"price":10,"date":"2025-01-02"}]'} />
      </Modal>
    </div>
  )
}
