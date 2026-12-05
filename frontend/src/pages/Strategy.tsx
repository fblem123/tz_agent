import type { TableColumnsType } from 'antd'
import type { DailyRecommendations, ScreenQuery, ScreenSettings, ScreenStock, StrategyAlgorithms, StrategyPreset } from '../api/types'
import React, { useState, useEffect, useRef, useCallback } from 'react'
import {
  Table,
  Button,
  Form,
  Input,
  InputNumber,
  Space,
  Segmented,
  Select,
  Tag,
  Modal,
  message,
  Tooltip,
  Empty,
} from 'antd'
import {
  SearchOutlined,
  StarOutlined,
  LineChartOutlined,
  SaveOutlined,
  ReloadOutlined,
  CloseOutlined,
  PlusCircleOutlined,
} from '@ant-design/icons'
import { apiErrorMessage, strategyApi, watchApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { ChangePill, AssetIdentity } from '../components/Formatters'

const BUILTIN_PRESETS = [
  {
    key: 'value_bluechip',
    label: '低估蓝筹价值',
    desc: 'PE ≤ 15 · PB ≤ 2 · ROE ≥ 10% · 市值 ≥ 200亿',
    values: { pe_max: 15, pb_max: 2, roe_min: 10, cap_min: 200 },
  },
  {
    key: 'high_roe',
    label: '高 ROE 绩优核心',
    desc: 'PE ≤ 35 · ROE ≥ 15% · 市值 ≥ 100亿',
    values: { pe_max: 35, roe_min: 15, cap_min: 100 },
  },
  {
    key: 'momentum_break',
    label: '温和放量走强',
    desc: '涨幅 1%~5% · 换手率 1.5%~8% · 量比 ≥ 1.2 · PE ≤ 45',
    values: { change_min: 1, change_max: 5, turnover_min: 1.5, turnover_max: 8, vol_ratio_min: 1.2, pe_max: 45 },
  },
  {
    key: 'mid_cap_growth',
    label: '中盘成长弹性',
    desc: '市值 50~400亿 · ROE ≥ 8% · 换手率 ≥ 1.5%',
    values: { cap_min: 50, cap_max: 400, roe_min: 8, turnover_min: 1.5 },
  },
]

export default function Strategy() {
  const { refreshTick, openAnalysis, openQuickTrade } = useWorkspace()
  const [mode, setMode] = useState('daily')
  const [algorithms, setAlgorithms] = useState<StrategyAlgorithms | null>(null)
  const [algorithm, setAlgorithm] = useState<string>()
  const dailyRequest = useRef<AbortController>()
  const screenRequest = useRef<AbortController>()
  const lastScreen = useRef<ScreenSettings>()
  const [dailyData, setDailyData] = useState<DailyRecommendations | null>(null)
  const [dailyLoading, setDailyLoading] = useState(false)

  const [screenResult, setScreenResult] = useState<ScreenStock[]>([])
  const [screenSource, setScreenSource] = useState('')
  const [screenUniverseSize, setScreenUniverseSize] = useState<number | undefined>(undefined)
  const [screening, setScreening] = useState(false)
  const [activePreset, setActivePreset] = useState('')

  const [customPresets, setCustomPresets] = useState<StrategyPreset[]>([])
  const [saveModalOpen, setSaveModalOpen] = useState(false)
  const [presetName, setPresetName] = useState('')
  const [form] = Form.useForm<ScreenSettings>()

  const loadDaily = useCallback(async (selected?: string, silent = false) => {
    dailyRequest.current?.abort()
    const request = new AbortController()
    dailyRequest.current = request
    if (!silent) setDailyLoading(true)
    try {
      const res = await strategyApi.daily(selected, request.signal)
      if (!request.signal.aborted) setDailyData(res.data)
    } catch {
      if (!request.signal.aborted) message.error('获取每日量化优选失败')
    } finally {
      if (!request.signal.aborted) setDailyLoading(false)
    }
  }, [])

  const loadPresets = async () => {
    try {
      const res = await strategyApi.listPresets()
      setCustomPresets(res.data || [])
    } catch {
      // ignore
    }
  }

  const displayedAlgorithm = algorithm ?? algorithms?.default

  const runScreenWithValues = useCallback(async (values: ScreenSettings, selected = algorithm, silent = false) => {
    lastScreen.current = values
    screenRequest.current?.abort()
    const request = new AbortController()
    screenRequest.current = request
    const params: ScreenQuery = { algorithm: selected }
    if (values.pe_max != null) params.pe_max = values.pe_max
    if (values.pb_max != null) params.pb_max = values.pb_max
    if (values.roe_min != null) params.roe_min = values.roe_min
    if (values.change_min != null) params.change_min = values.change_min
    if (values.change_max != null) params.change_max = values.change_max
    if (values.cap_min != null) params.market_cap_min = values.cap_min
    if (values.cap_max != null) params.market_cap_max = values.cap_max
    if (values.turnover_min != null) params.turnover_min = values.turnover_min
    if (values.turnover_max != null) params.turnover_max = values.turnover_max
    if (values.vol_ratio_min != null) params.vol_ratio_min = values.vol_ratio_min

    if (!silent) setScreening(true)
    try {
      const res = await strategyApi.screen(params, request.signal)
      if (request.signal.aborted) return
      setScreenResult(res.data.stocks || [])
      setScreenSource(res.data.source || '')
      setScreenUniverseSize(res.data.universe_size)
      if (!silent) message.success(`筛选完成，命中 ${res.data.total} 只标的`)
    } catch (e) {
      if (!request.signal.aborted) {
        if (!silent) {
          setScreenResult([])
          setScreenSource('')
          setScreenUniverseSize(undefined)
        }
        message.error('筛选失败: ' + apiErrorMessage(e))
      }
    } finally {
      if (!request.signal.aborted && !silent) setScreening(false)
    }
  }, [algorithm])

  useEffect(() => {
    void loadDaily(algorithm, refreshTick > 0)
    if (refreshTick > 0 && lastScreen.current) {
      void runScreenWithValues(lastScreen.current, algorithm, true)
    }
  }, [algorithm, loadDaily, refreshTick, runScreenWithValues])

  useEffect(() => {
    const request = new AbortController()
    strategyApi.algorithms(request.signal)
      .then(({ data }) => {
        if (!request.signal.aborted) setAlgorithms(data)
      })
      .catch(() => {
        if (!request.signal.aborted) message.error('获取排序算法失败')
      })
    return () => {
      request.abort()
      dailyRequest.current?.abort()
      screenRequest.current?.abort()
    }
  }, [])

  useEffect(() => {
    loadPresets()
  }, [])

  const changeAlgorithm = (selected: string) => {
    if (selected === displayedAlgorithm) return
    dailyRequest.current?.abort()
    setAlgorithm(selected)
    setDailyLoading(true)
    setDailyData(null)
    setScreenResult([])
    setScreenSource('')
    setScreenUniverseSize(undefined)
    if (lastScreen.current) void runScreenWithValues(lastScreen.current, selected)
  }

  const handleScreen = () => {
    runScreenWithValues(form.getFieldsValue())
  }

  const applyPreset = (key: string, values: ScreenSettings) => {
    setActivePreset(key)
    form.resetFields()
    form.setFieldsValue(values)
    runScreenWithValues(values)
  }

  const handleSavePreset = async () => {
    if (!presetName.trim()) {
      message.warning('请输入策略名称')
      return
    }
    try {
      await strategyApi.createPreset({
        name: presetName.trim(),
        settings: form.getFieldsValue(),
      })
      message.success('自定义策略已保存')
      setPresetName('')
      setSaveModalOpen(false)
      loadPresets()
    } catch (e) {
      message.error(apiErrorMessage(e, '保存失败'))
    }
  }

  const handleDeletePreset = async (e: React.MouseEvent, id: number) => {
    e.stopPropagation()
    try {
      await strategyApi.deletePreset(id)
      message.success('已删除预设')
      loadPresets()
    } catch (err) {
      message.error(apiErrorMessage(err, '删除预设失败'))
    }
  }

  const handleAddWatch = async (e: React.MouseEvent, record: ScreenStock) => {
    e.stopPropagation()
    try {
      await watchApi.add({ type: 'stock', code: record.code, name: record.name })
      message.success(`已将 ${record.name} 加入自选`)
    } catch (err) {
      message.info(apiErrorMessage(err, '已在自选列表中'))
    }
  }

  const columns: TableColumnsType<ScreenStock> = [
    {
      title: '股票标的',
      key: 'identity',
      width: 185,
      fixed: 'left',
      render: (_, r) => (
        <AssetIdentity
          name={r.name}
          code={r.code}
          onClick={() => openAnalysis({ type: 'stock', code: r.code, name: r.name })}
        />
      ),
    },
    {
      title: '最新价',
      dataIndex: 'price',
      align: 'right',
      width: 95,
      render: (v, r) => (
        <span
          className={`num-mono ${(r.change_pct || 0) >= 0 ? 'text-up' : 'text-down'}`}
          style={{ fontWeight: 600 }}
        >
          {v != null ? Number(v).toFixed(2) : '--'}
        </span>
      ),
    },
    {
      title: '涨跌幅',
      dataIndex: 'change_pct',
      align: 'right',
      width: 105,
      sorter: (a, b) => (a.change_pct || 0) - (b.change_pct || 0),
      render: (v) => <ChangePill value={v} />,
    },
    {
      title: 'PE(动)',
      dataIndex: 'pe',
      align: 'right',
      width: 85,
      sorter: (a, b) => (a.pe || 9999) - (b.pe || 9999),
      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(1) : '--'}</span>,
    },
    {
      title: 'PB',
      dataIndex: 'pb',
      align: 'right',
      width: 80,
      sorter: (a, b) => (a.pb || 9999) - (b.pb || 9999),
      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(2) : '--'}</span>,
    },
    {
      title: 'ROE(%)',
      dataIndex: 'roe',
      align: 'right',
      width: 90,
      sorter: (a, b) => (a.roe || -999) - (b.roe || -999),
      render: (v) => (
        <span className="num-mono" style={{ fontWeight: v >= 15 ? 600 : 400 }}>
          {v != null ? `${Number(v).toFixed(1)}%` : '--'}
        </span>
      ),
    },
    {
      title: '总市值(亿)',
      dataIndex: 'market_cap',
      align: 'right',
      width: 105,
      sorter: (a, b) => (a.market_cap || 0) - (b.market_cap || 0),
      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(0) : '--'}</span>,
    },
    {
      title: '换手率',
      dataIndex: 'turnover',
      align: 'right',
      width: 90,
      sorter: (a, b) => (a.turnover || 0) - (b.turnover || 0),
      render: (v) => <span className="num-mono">{v != null ? `${Number(v).toFixed(2)}%` : '--'}</span>,
    },
    {
      title: '量比',
      dataIndex: 'vol_ratio',
      align: 'right',
      width: 80,
      render: (v) => <span className="num-mono">{v != null ? Number(v).toFixed(2) : '--'}</span>,
    },
    {
      title: '主力净流入',
      dataIndex: 'net_inflow',
      align: 'right',
      width: 110,
      sorter: (a, b) => (a.net_inflow || 0) - (b.net_inflow || 0),
      render: (v) =>
        v != null ? (
          <span className={`num-mono ${v >= 0 ? 'text-up' : 'text-down'}`} style={{ fontWeight: 500 }}>
            {v >= 0 ? '+' : ''}
            {Number(v).toFixed(2)}亿
          </span>
        ) : (
          <span className="text-muted num-mono">--</span>
        ),
    },
    {
      title: '量化评分',
      dataIndex: 'quality_score',
      align: 'right',
      width: 120,
      sorter: (a, b) => (a.quality_score || 0) - (b.quality_score || 0),
      defaultSortOrder: 'descend',
      render: (v) => (
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          <div
            style={{
              width: 42,
              height: 6,
              borderRadius: 999,
              background: 'var(--border-subtle)',
              overflow: 'hidden',
            }}
          >
            <div
              style={{
                width: `${Math.min(100, v || 0)}%`,
                height: '100%',
                background: (v || 0) >= 75 ? 'var(--up-color)' : 'var(--brand-primary)',
              }}
            />
          </div>
          <span className="num-mono" style={{ fontWeight: 700, color: 'var(--brand-primary)' }}>
            {v != null ? Number(v).toFixed(1) : '--'}
          </span>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      align: 'right',
      width: 175,
      fixed: 'right',
      render: (_, r) => (
        <Space size={4} onClick={(e) => e.stopPropagation()}>
          <Tooltip title="查看 K 线与诊断">
            <Button
              size="small"
              type="text"
              icon={<LineChartOutlined />}
              onClick={() => openAnalysis({ type: 'stock', code: r.code, name: r.name })}
            />
          </Tooltip>
          <Button size="small" icon={<StarOutlined />} onClick={(e) => handleAddWatch(e, r)}>
            自选
          </Button>
          <Tooltip title="快捷记买入并建仓">
            <Button
              size="small"
              type="primary"
              ghost
              icon={<PlusCircleOutlined />}
              onClick={() =>
                openQuickTrade({
                  type: 'stock',
                  code: r.code,
                  name: r.name,
                  price: r.price,
                  action: 'buy',
                })
              }
            >
              建仓
            </Button>
          </Tooltip>
        </Space>
      ),
    },
  ]

  const sourceBadge = (src?: string, universeSize?: number) => {
    if (!src) return null
    const scope = universeSize ? ` · 候选池 ${universeSize} 只` : ''
    return src === 'eastmoney' ? (
      <Tag color="processing" style={{ margin: 0 }}>
        东财市值前列因子（含 ROE / 主力资金{scope}）
      </Tag>
    ) : (
      <Tag color="default" style={{ margin: 0 }}>
        核心股票池行情兜底（不含 ROE{scope}）
      </Tag>
    )
  }

  return (
    <div>
      {/* 顶部模式切换栏 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          marginBottom: 16,
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <Segmented
          size="large"
          value={mode}
          onChange={setMode}
          options={[
            { label: '每日量化优选 Top 12', value: 'daily' },
            { label: '多因子条件选股器', value: 'screen' },
          ]}
        />
        {algorithms && (
          <Select
            aria-label="排序算法"
            value={displayedAlgorithm}
            onChange={changeAlgorithm}
            options={algorithms.algorithms.map(({ id, label, description }) => ({
              value: id, label, title: description,
            }))}
            style={{ minWidth: 140 }}
          />
        )}
        {mode === 'daily' && sourceBadge(dailyData?.source, dailyData?.universe_size)}
        {mode === 'screen' && sourceBadge(screenSource, screenUniverseSize)}
      </div>

      {/* 每日优选视图 */}
      {mode === 'daily' && (
        <div className="surface-card-flush fin-table">
          <div className="section-header">
            <Space size={10}>
              <span className="section-title">每日量化优选池</span>
              {dailyData?.date && <span className="code-chip">{dailyData.date}</span>}
              <span style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>
                {algorithms?.algorithms.find(({ id }) => id === displayedAlgorithm)?.description}
              </span>
            </Space>
            <Button size="small" icon={<ReloadOutlined />} onClick={() => loadDaily(algorithm)} loading={dailyLoading}>
              重新计算
            </Button>
          </div>

          <Table
            rowKey="code"
            dataSource={dailyData?.recommendations || []}
            columns={columns}
            loading={dailyLoading}
            pagination={false}
            scroll={{ x: 1280 }}
            rowClassName={() => 'clickable-row'}
            onRow={(record) => ({
              onClick: () => openAnalysis({ type: 'stock', code: record.code, name: record.name }),
            })}
          />
        </div>
      )}

      {/* 多因子选股视图 */}
      {mode === 'screen' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div className="surface-card">
            {/* 快捷策略胶囊条 */}
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                flexWrap: 'wrap',
                marginBottom: 16,
                paddingBottom: 14,
                borderBottom: '1px solid var(--border-subtle)',
              }}
            >
              <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--text-secondary)', marginRight: 4 }}>
                经典大师预设：
              </span>
              {BUILTIN_PRESETS.map((p) => (
                <Tooltip key={p.key} title={p.desc}>
                  <span
                    className={`preset-chip ${activePreset === p.key ? 'active' : ''}`}
                    onClick={() => applyPreset(p.key, p.values)}
                  >
                    {p.label}
                  </span>
                </Tooltip>
              ))}
              {customPresets.map((cp) => (
                <span
                  key={`c_${cp.id}`}
                  className={`preset-chip ${activePreset === `c_${cp.id}` ? 'active' : ''}`}
                  onClick={() => applyPreset(`c_${cp.id}`, cp.settings || {})}
                >
                  <span>{cp.name}</span>
                  <CloseOutlined
                    style={{ fontSize: 10, opacity: 0.65 }}
                    onClick={(e) => handleDeletePreset(e, cp.id)}
                  />
                </span>
              ))}
            </div>

            {/* 规整的多因子网格表单 */}
            <Form form={form} layout="vertical">
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))',
                  gap: '10px 16px',
                }}
              >
                <Form.Item name="pe_max" label="市盈率 PE 上限" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≤ 25" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="pb_max" label="市净率 PB 上限" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≤ 3" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="roe_min" label="净资产收益率 ROE 下限(%)" style={{ marginBottom: 6 }}>
                  <InputNumber placeholder="如 ≥ 12" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="cap_min" label="总市值下限(亿元)" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≥ 100" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="cap_max" label="总市值上限(亿元)" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≤ 2000" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="turnover_min" label="换手率下限(%)" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≥ 1" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="turnover_max" label="换手率上限(%)" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} placeholder="如 ≤ 10" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="change_min" label="当日涨跌幅下限(%)" style={{ marginBottom: 6 }}>
                  <InputNumber placeholder="如 -2" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="change_max" label="当日涨跌幅上限(%)" style={{ marginBottom: 6 }}>
                  <InputNumber placeholder="如 6" style={{ width: '100%' }} />
                </Form.Item>
                <Form.Item name="vol_ratio_min" label="量比下限" style={{ marginBottom: 6 }}>
                  <InputNumber min={0} step={0.1} placeholder="如 ≥ 1.2" style={{ width: '100%' }} />
                </Form.Item>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 12 }}>
                <Button
                  onClick={() => {
                    setActivePreset('')
                    lastScreen.current = undefined
                    form.resetFields()
                    setScreenResult([])
                    setScreenSource('')
                    setScreenUniverseSize(undefined)
                  }}
                >
                  重置条件
                </Button>
                <Button icon={<SaveOutlined />} onClick={() => setSaveModalOpen(true)}>
                  保存为预设
                </Button>
                <Button type="primary" icon={<SearchOutlined />} loading={screening} onClick={handleScreen}>
                  执行多因子筛选
                </Button>
              </div>
            </Form>
          </div>

          <div className="surface-card-flush fin-table">
            <div className="section-header">
              <span className="section-title">筛选命中标的（{screenResult.length} 只）</span>
              <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                支持点击查看 K 线诊断，或直接点「建仓」入账同步
              </span>
            </div>
            <Table
              rowKey="code"
              dataSource={screenResult}
              columns={columns}
              loading={screening}
              scroll={{ x: 1280 }}
              pagination={{ pageSize: 20, showSizeChanger: false }}
              rowClassName={() => 'clickable-row'}
              onRow={(record) => ({
                onClick: () => openAnalysis({ type: 'stock', code: record.code, name: record.name }),
              })}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description="可点击上方「经典大师预设」一键选股，或自定义因子后点击执行筛选"
                  />
                ),
              }}
            />
          </div>
        </div>
      )}

      <Modal
        title="保存当前选股预设"
        open={saveModalOpen}
        onOk={handleSavePreset}
        onCancel={() => setSaveModalOpen(false)}
        width={400}
      >
        <Input
          placeholder="输入预设名称，如：低估值高股息"
          value={presetName}
          onChange={(e) => setPresetName(e.target.value)}
          style={{ marginTop: 12 }}
        />
      </Modal>
    </div>
  )
}
