import type { TableColumnsType } from 'antd'
import type { AssetInput, WatchItem } from '../api/types'
import { useState, useEffect, useMemo, useRef } from 'react'
import {
  Table,
  Button,
  Modal,
  Form,
  Input,
  Select,
  Space,
  Popconfirm,
  message,
  Segmented,
  Empty,
  Tooltip,
} from 'antd'
import {
  PlusOutlined,
  DeleteOutlined,
  LineChartOutlined,
  SearchOutlined,
  PlusCircleOutlined,
} from '@ant-design/icons'
import { apiErrorMessage, watchApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { ChangePill, AssetIdentity, DayRangeBar } from '../components/Formatters'
import AssetAutoComplete from '../components/AssetAutoComplete'

const { Option } = Select

export default function Watchlist() {
  const { quoteRefreshTick, openAnalysis, openQuickTrade, markQuoteRefreshed } = useWorkspace()
  const [data, setData] = useState<WatchItem[]>([])
  const [loading, setLoading] = useState(false)
  const [typeFilter, setTypeFilter] = useState('all')
  const [keyword, setKeyword] = useState('')
  const [modalOpen, setModalOpen] = useState(false)
  const [form] = Form.useForm<AssetInput>()

  const pending = useRef(false)
  const latestRequest = useRef(0)
  const load = async (silent = false) => {
    if (silent && pending.current) return
    pending.current = true
    const request = ++latestRequest.current
    if (!silent) setLoading(true)
    try {
      const res = await watchApi.list()
      if (request === latestRequest.current) {
        setData(res.data || [])
        markQuoteRefreshed()
      }
    } catch {
      message.error('获取自选列表失败')
    } finally {
      if (request === latestRequest.current) {
        pending.current = false
        setLoading(false)
      }
    }
  }

  useEffect(() => {
    load(latestRequest.current > 0)
  }, [quoteRefreshTick])

  const handleAdd = async () => {
    try {
      const values = await form.validateFields()
      await watchApi.add(values)
      message.success('已加入自选观察池')
      setModalOpen(false)
      load()
    } catch (e) {
      if (typeof e === 'object' && e !== null && 'errorFields' in e) return
      message.error(apiErrorMessage(e, '添加失败'))
    }
  }

  const handleDelete = async (id: number) => {
    try {
      await watchApi.remove(id)
      message.success('已移出自选')
      load()
    } catch (e) {
      message.error(apiErrorMessage(e, '移除自选失败'))
    }
  }

  const filteredData = useMemo(() => {
    return data.filter((item) => {
      if (typeFilter !== 'all' && item.type !== typeFilter) return false
      if (keyword.trim()) {
        const kw = keyword.trim().toLowerCase()
        const n = (item.name || item.market?.name || '').toLowerCase()
        const c = (item.code || '').toLowerCase()
        if (!n.includes(kw) && !c.includes(kw)) return false
      }
      return true
    })
  }, [data, typeFilter, keyword])

  const columns: TableColumnsType<WatchItem> = [
    {
      title: '观察标的',
      key: 'identity',
      width: 210,
      fixed: 'left',
      render: (_, r) => (
        <AssetIdentity
          name={r.name || r.market?.name}
          code={r.code}
          type={r.type}
          onClick={() => openAnalysis({ type: r.type, code: r.code, name: r.name || r.market?.name })}
        />
      ),
    },
    {
      title: '最新价 / 估值',
      key: 'price',
      align: 'right',
      width: 125,
      render: (_, r) => {
        const m = r.market || {}
        const val = r.type === 'fund' ? (m.nav ?? m.est_nav) : m.price
        const pct = r.type === 'fund' ? m.est_change_pct : m.change_pct
        const cls = (pct || 0) > 0 ? 'text-up' : (pct || 0) < 0 ? 'text-down' : ''
        return (
          <span className={`num-mono ${cls}`} style={{ fontWeight: 700, fontSize: 14.5 }}>
            {val != null ? Number(val).toFixed(r.type === 'fund' ? 4 : 2) : '--'}
          </span>
        )
      },
    },
    {
      title: '涨跌幅',
      key: 'pct',
      align: 'right',
      width: 110,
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
      title: '涨跌额',
      key: 'change',
      align: 'right',
      width: 95,
      render: (_, r) => {
        if (r.type === 'fund') return <span className="text-muted num-mono">--</span>
        const v = r.market?.change
        if (v == null) return <span className="text-muted num-mono">--</span>
        return (
          <span className={`num-mono ${v > 0 ? 'text-up' : v < 0 ? 'text-down' : ''}`} style={{ fontWeight: 500 }}>
            {v > 0 ? '+' : ''}
            {Number(v).toFixed(2)}
          </span>
        )
      },
    },
    {
      title: '日内高低游标 / 确认日',
      key: 'range',
      align: 'right',
      width: 175,
      render: (_, r) => {
        const m = r.market || {}
        if (r.type === 'fund') {
          return <span className="num-mono text-muted">确认日 {m.nav_date || '--'}</span>
        }
        return <DayRangeBar low={m.low} high={m.high} current={m.price} prevClose={m.prev_close} />
      },
    },
    {
      title: '换手 / 市值',
      key: 'meta',
      align: 'right',
      width: 140,
      render: (_, r) => {
        const m = r.market || {}
        if (r.type === 'fund') {
          return <span className="num-mono text-muted">单位净值 {m.nav != null ? Number(m.nav).toFixed(4) : '--'}</span>
        }
        return (
          <div>
            <div className="num-mono">{m.turnover != null ? `${Number(m.turnover).toFixed(2)}%` : '--'}</div>
            <div className="num-mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              {m.market_cap ? `${Number(m.market_cap).toFixed(0)}亿` : '--'}
            </div>
          </div>
        )
      },
    },
    {
      title: '投研与交易',
      key: 'actions',
      align: 'right',
      width: 185,
      fixed: 'right',
      render: (_, r) => {
        const m = r.market || {}
        const curPrice = r.type === 'fund' ? m.est_nav || m.nav : m.price
        return (
          <Space size={4} onClick={(e) => e.stopPropagation()}>
            <Button
              size="small"
              type="primary"
              ghost
              icon={<LineChartOutlined />}
              onClick={() => openAnalysis({ type: r.type, code: r.code, name: r.name || m.name })}
            >
              诊断
            </Button>
            <Tooltip title="快捷记一笔买入并同步持仓">
              <Button
                size="small"
                icon={<PlusCircleOutlined />}
                onClick={() =>
                  openQuickTrade({
                    type: r.type,
                    code: r.code,
                    name: r.name || m.name,
                    price: curPrice,
                    action: 'buy',
                  })
                }
              >
                买入
              </Button>
            </Tooltip>
            <Popconfirm title="确认从自选移除？" onConfirm={() => handleDelete(r.id)}>
              <Button size="small" type="text" danger icon={<DeleteOutlined />} />
            </Popconfirm>
          </Space>
        )
      },
    },
  ]

  const watchType = Form.useWatch('type', form)

  return (
    <div>
      <div className="surface-card-flush fin-table">
        <div className="section-header">
          <Space size={14} wrap>
            <span className="section-title">自选观察池</span>
            <Segmented
              value={typeFilter}
              onChange={setTypeFilter}
              options={[
                { label: `全部 (${data.length})`, value: 'all' },
                { label: `股票 (${data.filter((d) => d.type === 'stock').length})`, value: 'stock' },
                { label: `基金 (${data.filter((d) => d.type === 'fund').length})`, value: 'fund' },
              ]}
            />
            <Input
              allowClear
              prefix={<SearchOutlined style={{ color: 'var(--text-muted)' }} />}
              placeholder="过滤代码或名称..."
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              style={{ width: 200 }}
            />
          </Space>

          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => {
              form.resetFields()
              form.setFieldsValue({ type: 'stock' })
              setModalOpen(true)
            }}
          >
            添加观察标的
          </Button>
        </div>

        <Table
          rowKey="id"
          dataSource={filteredData}
          columns={columns}
          loading={loading}
          scroll={{ x: 1020 }}
          pagination={{ pageSize: 20, showSizeChanger: false }}
          rowClassName={() => 'clickable-row'}
          onRow={(record) => ({
            onClick: () =>
              openAnalysis({
                type: record.type,
                code: record.code,
                name: record.name || record.market?.name,
              }),
          })}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="自选池为空，点击右上角「添加观察标的」跟踪心仪股票或基金"
              />
            ),
          }}
        />
      </div>

      <Modal
        title="添加自选观察标的"
        open={modalOpen}
        onOk={handleAdd}
        onCancel={() => setModalOpen(false)}
        destroyOnClose
        width={460}
      >
        <Form form={form} layout="vertical" style={{ marginTop: 16 }} initialValues={{ type: 'stock' }}>
          <Form.Item name="type" label="标的类型" rules={[{ required: true }]}>
            <Select>
              <Option value="stock">A股 / 场内ETF</Option>
              <Option value="fund">公募场外基金</Option>
            </Select>
          </Form.Item>

          <Form.Item name="code" label="在线联想检索（输入简称、拼音或代码）" rules={[{ required: true }]}>
            <AssetAutoComplete
              assetType={watchType || 'stock'}
              onSelectAsset={({ code, name }) => {
                form.setFieldsValue({ code, name })
              }}
            />
          </Form.Item>

          <Form.Item name="name" label="标的名称（自动补全，也可自定义备注名）">
            <Input placeholder="选中候选后自动带出" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
