import type { Dayjs } from 'dayjs'
import type { EChartsOption } from 'echarts'
import type { Holding, HoldingInput } from '../api/types'
import { lazy, Suspense, useState, useMemo } from 'react'
import {
  Grid,
  Button,
  Modal,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  message,
  Upload,
  DatePicker,
  Segmented,
} from 'antd'
import dayjs from 'dayjs'
const ReactECharts = lazy(() => import('echarts-for-react'))
import {
  PlusOutlined,
  DownloadOutlined,
  UploadOutlined,
  EyeOutlined,
  EyeInvisibleOutlined,
  ThunderboltOutlined,
  FileAddOutlined,
} from '@ant-design/icons'
import { apiErrorMessage, portfolioApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import { ChangePill, SignedMoney, MoneyText } from '../components/Formatters'
import AssetAutoComplete from '../components/AssetAutoComplete'
import FundPeriodDialog from '../components/FundPeriodDialog'
import FundCards from '../components/portfolio/FundCards'
import HoldingsTable from '../components/portfolio/HoldingsTable'
import StockDayDialog from '../components/portfolio/StockDayDialog'
import { usePortfolioData } from '../components/portfolio/usePortfolioData'

const { Option } = Select

const PALETTE = ['#2563eb', '#0ea5e9', '#8b5cf6', '#f59e0b', '#10b981', '#ec4899', '#64748b']

export default function Portfolio() {
  const { openAnalysis, isDark, privacyMode, togglePrivacy } = useWorkspace()
  const { data, loading, load } = usePortfolioData()
  const [seeding, setSeeding] = useState(false)
  const [tabFilter, setTabFilter] = useState('all')
  const [modalOpen, setModalOpen] = useState(false)
  const [stockDay, setStockDay] = useState<Holding | null>(null)
  const [fundPeriod, setFundPeriod] = useState<{ holding: Holding; open: boolean }>()
  const closeFundPeriod = () => setFundPeriod((current) => current && { ...current, open: false })
  const openFundPeriod = (holding: Holding) => setFundPeriod({ holding, open: true })
  const [editItem, setEditItem] = useState<Holding | null>(null)
  const [form] = Form.useForm<Omit<HoldingInput, 'buy_date'> & { buy_date?: Dayjs }>()

  const openAdd = () => {
    setEditItem(null)
    form.resetFields()
    form.setFieldsValue({ type: 'stock', buy_date: dayjs() })
    setModalOpen(true)
  }

  const openEdit = (item: Holding) => {
    setEditItem(item)
    form.setFieldsValue({
      type: item.type,
      code: item.code,
      name: item.name,
      holding_amount: item.holding_amount,
      yield_rate: item.yield_rate,
      shares: item.shares,
      cost_price: item.cost_price,
      buy_date: item.buy_date ? dayjs(item.buy_date) : dayjs(),
    })
    setModalOpen(true)
  }

  const handleSeedDemo = async () => {
    setSeeding(true)
    try {
      const res = await portfolioApi.seedDemo()
      message.success(`已载入 ${res.data?.added || 0} 只示例持仓标的，实时行情与归因图表已激活`)
      load()
    } catch (e) {
      message.error('载入示例组合失败：' + (apiErrorMessage(e)))
    } finally {
      setSeeding(false)
    }
  }

  const handleSubmit = async () => {
    try {
      const raw = await form.validateFields()
      const values = {
        ...raw,
        buy_date: raw.buy_date ? raw.buy_date.format('YYYY-MM-DD') : undefined,
      }
      if (editItem) {
        await portfolioApi.update(editItem.id, values)
        message.success('持仓已更新')
      } else {
        await portfolioApi.create(values)
        message.success('持仓已添加')
      }
      setModalOpen(false)
      load()
    } catch (e) {
      if (typeof e === 'object' && e !== null && 'errorFields' in e) return
      message.error(apiErrorMessage(e, '保存失败'))
    }
  }

  const handleDelete = async (id: number) => {
    try {
      await portfolioApi.remove(id)
      message.success('持仓已删除')
      load()
    } catch (e) {
      message.error(apiErrorMessage(e, '删除持仓失败'))
    }
  }

  const handleExport = async () => {
    try {
      const { data } = await portfolioApi.exportCsv()
      const url = URL.createObjectURL(data)
      const link = document.createElement('a')
      link.href = url
      link.download = 'holdings.csv'
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (error) {
      message.error(apiErrorMessage(error, '导出 CSV 失败'))
    }
  }

  const handleImport = async (file: File) => {
    try {
      const res = await portfolioApi.import(file)
      const { imported = 0, updated = 0 } = res.data
      message.success(`CSV 导入完成：新增 ${imported} 条，更新 ${updated} 条`)
      load()
    } catch (e) {
      message.error('导入失败：' + (apiErrorMessage(e)))
    }
  }

  const holdings = data.holdings || []
  const summary = data.summary || {}
  const stocks = useMemo(() => holdings.filter((h) => h.type === 'stock'), [holdings])
  const stocksWithDayQuote = stocks.filter((holding) => holding.stock_day_date)
  const funds = useMemo(() => holdings.filter((h) => h.type === 'fund'), [holdings])

  const filteredHoldings = useMemo(() => {
    if (tabFilter === 'stock') return stocks
    if (tabFilter === 'fund') return funds
    return holdings
  }, [holdings, stocks, funds, tabFilter])

  const screens = Grid.useBreakpoint()
  const compact = screens.md === undefined ? window.matchMedia('(max-width: 767px)').matches : !screens.md
  const tableHoldings = compact ? filteredHoldings.filter((holding) => holding.type !== 'fund') : filteredHoldings
  const fundCards = compact && tabFilter !== 'stock' ? funds : []

  const totalAssets = summary.total_assets || 0
  const stockRatio = totalAssets > 0 ? Math.round(((summary.stock_assets || 0) / totalAssets) * 100) : 0
  const fundRatio = totalAssets > 0 ? 100 - stockRatio : 0

  // 资产配置环形图
  const allocationOption = useMemo<EChartsOption | null>(() => {
    if (!holdings.length || totalAssets <= 0) return null
    const sorted = [...holdings]
      .filter((h) => (h.current_value || 0) > 0)
      .sort((a, b) => (b.current_value || 0) - (a.current_value || 0))
    const top = sorted.slice(0, 6)
    const restVal = sorted.slice(6).reduce((acc, cur) => acc + (cur.current_value || 0), 0)
    const seriesData = top.map((h) => ({
      name: h.name || h.market?.name || h.code,
      value: Number((h.current_value || 0).toFixed(2)),
    }))
    if (restVal > 0) {
      seriesData.push({ name: '其他持仓', value: Number(restVal.toFixed(2)) })
    }

    return {
      color: PALETTE,
      tooltip: {
        trigger: 'item',
        formatter: (params) => {
          const p = Array.isArray(params) ? params[0] : params
          if (!p) return ''
          return privacyMode ? `${p.name}<br/>仓位占比：${p.percent}%` : `${p.name}<br/>市值：¥${p.value} (${p.percent}%)`
        },
        backgroundColor: isDark ? '#1e293b' : '#ffffff',
        borderColor: isDark ? '#334155' : '#e2e8f0',
        textStyle: { color: isDark ? '#f1f5f9' : '#0f172a', fontSize: 12 },
      },
      legend: {
        orient: 'vertical',
        right: 6,
        top: 'middle',
        itemWidth: 10,
        itemHeight: 10,
        textStyle: { color: isDark ? '#94a3b8' : '#475569', fontSize: 12 },
      },
      series: [
        {
          name: '仓位占比',
          type: 'pie',
          radius: ['54%', '78%'],
          center: ['32%', '50%'],
          avoidLabelOverlap: true,
          itemStyle: {
            borderRadius: 5,
            borderColor: isDark ? '#111827' : '#ffffff',
            borderWidth: 2,
          },
          label: { show: false },
          data: seriesData,
        },
      ],
    }
  }, [holdings, totalAssets, isDark, privacyMode])

  // 个股/基金盈亏贡献分布条形图
  const pnlBarOption = useMemo<EChartsOption | null>(() => {
    if (!holdings.length) return null
    const sorted = [...holdings]
      .filter((h) => h.total_profit != null)
      .sort((a, b) => (a.total_profit || 0) - (b.total_profit || 0))
      .slice(-8)
    if (!sorted.length) return null
    const axisColor = isDark ? '#334155' : '#e2e8f0'
    const labelColor = isDark ? '#94a3b8' : '#475569'
    const upColor = isDark ? '#fb7185' : '#e11d48'
    const downColor = isDark ? '#34d399' : '#059669'

    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (params) => {
          const p = Array.isArray(params) ? params[0] : params
          if (!p) return ''
          if (privacyMode) return `${p.name}<br/>累计盈亏：¥****`
          const sign = Number(p.value) >= 0 ? '+' : ''
          return `${p.name}<br/>累计盈亏：${sign}¥${Number(p.value).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}`
        },
        backgroundColor: isDark ? '#1e293b' : '#ffffff',
        borderColor: axisColor,
        textStyle: { color: isDark ? '#f1f5f9' : '#0f172a', fontSize: 12 },
      },
      grid: { left: 96, right: 24, top: 12, bottom: 22 },
      xAxis: {
        type: 'value',
        axisLabel: {
          color: labelColor,
          fontSize: 11,
          formatter: (v) => (privacyMode ? '**' : String(v)),
        },
        splitLine: { lineStyle: { color: axisColor, type: 'dashed' } },
      },
      yAxis: {
        type: 'category',
        data: sorted.map((h) => (h.name || h.market?.name || h.code).slice(0, 6)),
        axisLine: { lineStyle: { color: axisColor } },
        axisTick: { show: false },
        axisLabel: { color: labelColor, fontSize: 12 },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 16,
          data: sorted.map((h) => {
            const v = Number((h.total_profit || 0).toFixed(2))
            return {
              value: v,
              itemStyle: {
                color: v >= 0 ? upColor : downColor,
                borderRadius: v >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4],
              },
            }
          }),
        },
      ],
    }
  }, [holdings, isDark, privacyMode])

  const holdingActions = {
    onAnalyze: (holding: Holding) => openAnalysis({ type: holding.type, code: holding.code,
      name: holding.name || holding.market?.name }),
    onEdit: openEdit,
    onFundPeriod: openFundPeriod,
    onDelete: handleDelete,
  }

  const watchType = Form.useWatch('type', form)

  return (
    <div>
      {/* 顶部专业四维资产总览条 */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              {summary.unvalued_count ? '已估值资产小计' : '组合净资产总值'}
              <span
                style={{ cursor: 'pointer', color: 'var(--text-muted)' }}
                onClick={togglePrivacy}
                title={privacyMode ? '显示金额' : '隐藏金额'}
              >
                {privacyMode ? <EyeInvisibleOutlined /> : <EyeOutlined />}
              </span>
            </span>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              {summary.unvalued_count ? `${summary.unvalued_count} 项暂缺估值` : '实时估值汇总'}
            </span>
          </div>
          <div className="kpi-value num-mono">
            {summary.total_assets == null && holdings.length ? '暂缺估值' : privacyMode
              ? '¥ ****'
              : `¥${(summary.total_assets || 0).toLocaleString('zh-CN', {
                  minimumFractionDigits: 2,
                  maximumFractionDigits: 2,
                })}`}
          </div>
          <div className="kpi-foot">
            <span>
              投入本金 <MoneyText value={summary.total_cost} />
            </span>
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>{summary.unvalued_profit_count ? '已知累计盈亏小计' : '持有累计盈亏'}</span>
            <ChangePill value={summary.total_profit_rate} />
          </div>
          <div className={`kpi-value num-mono ${(summary.total_profit || 0) >= 0 ? 'text-up' : 'text-down'}`}>
            {summary.total_profit == null && holdings.length ? '暂缺数据' : privacyMode
              ? `${(summary.total_profit || 0) >= 0 ? '+' : '-'}¥ ****`
              : `${(summary.total_profit || 0) >= 0 ? '+' : '-'}¥${Math.abs(
                  summary.total_profit || 0
                ).toLocaleString('zh-CN', {
                  minimumFractionDigits: 2,
                  maximumFractionDigits: 2,
                })}`}
          </div>
          <div className="kpi-foot">
            <span>
              股票 <SignedMoney value={summary.stock_total} />
            </span>
            <span>
              基金 <SignedMoney value={summary.fund_total} />
            </span>
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>{summary.unvalued_today_count ? '已知股票今日盈亏小计' : '股票今日盈亏'}</span>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>盘中动态计算</span>
          </div>
          <div className={`kpi-value num-mono ${(summary.today_profit || 0) >= 0 ? 'text-up' : 'text-down'}`}>
            {summary.today_profit == null ? '暂缺数据' : privacyMode
              ? `${(summary.today_profit || 0) >= 0 ? '+' : '-'}¥ ****`
              : `${(summary.today_profit || 0) >= 0 ? '+' : '-'}¥${Math.abs(
                  summary.today_profit || 0
                ).toLocaleString('zh-CN', {
                  minimumFractionDigits: 2,
                  maximumFractionDigits: 2,
                })}`}
          </div>
          {stocksWithDayQuote.length > 0 && (
            <div className="kpi-foot">
              <Button size="small" onClick={() => setStockDay(stocksWithDayQuote[0])}>
                收益依据
              </Button>
            </div>
          )}
          {!!summary.unvalued_today_count && (
            <div className="kpi-foot"><span>{summary.unvalued_today_count} 只股票日收益暂缺</span></div>
          )}
          {funds.length > 0 && (
            <div className="kpi-foot">
              <span>基金按净值日核算，{summary.fund_daily_missing_count ?? funds.length} 只暂缺</span>
            </div>
          )}
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>大类资产配比</span>
            <span className="num-mono" style={{ fontSize: 12 }}>
              {stocks.length} 股 · {funds.length} 基
            </span>
          </div>
          <div style={{ margin: '12px 0 8px' }}>
            <div
              style={{
                display: 'flex',
                height: 10,
                borderRadius: 999,
                overflow: 'hidden',
                background: 'var(--bg-elevated)',
              }}
            >
              <div style={{ width: `${stockRatio}%`, background: '#f59e0b', transition: 'width 0.3s' }} />
              <div style={{ width: `${fundRatio}%`, background: '#2563eb', transition: 'width 0.3s' }} />
            </div>
          </div>
          <div className="kpi-foot" style={{ justifyContent: 'space-between' }}>
            <span>
              <span style={{ color: '#f59e0b', marginRight: 4 }}>●</span>股票 {totalAssets > 0 && summary.stock_assets != null ? `${stockRatio}%` : '—'}
            </span>
            <span>
              <span style={{ color: '#2563eb', marginRight: 4 }}>●</span>基金 {totalAssets > 0 && summary.fund_assets != null ? `${fundRatio}%` : '—'}
            </span>
          </div>
        </div>
      </div>

      {/* 可视化资产结构与收益归因看板 */}
      {holdings.length > 0 && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 420px), 1fr))',
            gap: 14,
            marginBottom: 16,
          }}
        >
          <div className="surface-card" style={{ padding: '14px 18px 8px' }}>
            <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>重仓与仓位结构分布</div>
            {allocationOption && (
              <Suspense fallback={<div style={{ height: 210 }} />}>
                <ReactECharts option={allocationOption} style={{ height: 210 }} notMerge />
              </Suspense>
            )}
          </div>

          <div className="surface-card" style={{ padding: '14px 18px 8px' }}>
            <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>持仓累计盈亏贡献排行（元）</div>
            {pnlBarOption && (
              <Suspense fallback={<div style={{ height: 210 }} />}>
                <ReactECharts option={pnlBarOption} style={{ height: 210 }} notMerge />
              </Suspense>
            )}
          </div>
        </div>
      )}

      {/* 空仓冷启动引导卡 vs 持仓明细主表 */}
      {!loading && holdings.length === 0 ? (
        <div className="surface-card onboarding-panel">
          <div>
            <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--text-primary)' }}>
              开始构建你的专属投研资产组合
            </div>
            <div style={{ fontSize: 13.5, color: 'var(--text-secondary)', marginTop: 6 }}>
              添加股票或公募基金后，将自动开启实时净值估算、重仓结构环图、盈亏排行与前复权 K 线联动诊断
            </div>
          </div>

          <div className="onboarding-cards">
            <div className="onboarding-card" onClick={openAdd}>
              <FileAddOutlined style={{ fontSize: 20, color: 'var(--brand-primary)' }} />
              <div style={{ fontWeight: 600, fontSize: 14 }}>搜索手动建仓</div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                输入简称或 6 位代码联想检索，自动带出实时股价与净值
              </div>
            </div>

            <Upload
              accept=".csv"
              beforeUpload={(f) => {
                handleImport(f)
                return false
              }}
              showUploadList={false}
            >
              <div className="onboarding-card" style={{ height: '100%' }}>
                <UploadOutlined style={{ fontSize: 20, color: '#10b981' }} />
                <div style={{ fontWeight: 600, fontSize: 14 }}>导入 CSV 持仓单</div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  自动兼容 Excel 保存的 GBK 与 UTF-8 编码表格批量导入
                </div>
              </div>
            </Upload>

            <div className="onboarding-card" onClick={seeding ? undefined : handleSeedDemo}>
              <ThunderboltOutlined style={{ fontSize: 20, color: '#f59e0b' }} />
              <div style={{ fontWeight: 600, fontSize: 14 }}>
                {seeding ? '正在载入组合...' : '一键载入示例组合'}
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                立即填入 6 只经典股基标的，直观预览全部图表与看盘体验
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="surface-card-flush fin-table">
          <div className="section-header">
            <Space size={14} wrap>
              <span className="section-title">持仓资产明细</span>
              <Segmented
                value={tabFilter}
                onChange={setTabFilter}
                options={[
                  { label: `全部 (${holdings.length})`, value: 'all' },
                  { label: `A股 (${stocks.length})`, value: 'stock' },
                  { label: `基金 (${funds.length})`, value: 'fund' },
                ]}
              />
            </Space>

            <Space wrap>
              <Upload
                accept=".csv"
                beforeUpload={(f) => {
                  handleImport(f)
                  return false
                }}
                showUploadList={false}
              >
                <Button icon={<UploadOutlined />}>导入 CSV</Button>
              </Upload>
              <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
                导出 CSV
              </Button>
              <Button type="primary" icon={<PlusOutlined />} onClick={openAdd}>
                新增持仓
              </Button>
            </Space>
          </div>

          {fundCards.length > 0 && <FundCards holdings={fundCards} actions={holdingActions} />}
          {(tableHoldings.length > 0 || !fundCards.length) &&
            <HoldingsTable holdings={tableHoldings} loading={loading} actions={holdingActions} />}
        </div>
      )}

      {funds.length > 0 && (
        <section className="kpi-card" aria-label="基金净值日收益">
          <h3>基金净值日收益</h3>
          {!summary.fund_daily_by_date?.length && <p>基金净值或收益依据暂缺</p>}
          {summary.fund_daily_by_date?.map((group) => (
            <div key={group.nav_date}>
              {group.nav_date}：{group.profit == null ? '暂缺' : <SignedMoney value={group.profit} />}
              {group.incomplete && ` · 不完整，${group.missing_count} 只缺失或净值日期不同`}
            </div>
          ))}
        </section>
      )}
      {stockDay && <StockDayDialog holding={stockDay} stocks={stocksWithDayQuote}
        onSelect={setStockDay} onClose={() => setStockDay(null)}
        onSaved={() => { setStockDay(null); void load() }} />}
      {fundPeriod && <FundPeriodDialog key={fundPeriod.holding.id} holding={fundPeriod.holding}
        open={fundPeriod.open} onClose={closeFundPeriod}
        onSaved={() => { closeFundPeriod(); void load() }} />}

      {/* 新增 / 编辑持仓弹窗 */}
      <Modal
        title={editItem ? '编辑持仓记录' : '新增持仓标的'}
        open={modalOpen}
        onOk={handleSubmit}
        onCancel={() => setModalOpen(false)}
        destroyOnClose
        width={490}
      >
        <Form form={form} layout="vertical" style={{ marginTop: 16 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '135px 1fr', gap: 12 }}>
            <Form.Item name="type" label="资产类型" rules={[{ required: true }]}>
              <Select disabled={!!editItem}>
                <Option value="stock">A股 / ETF</Option>
                <Option value="fund">场外基金</Option>
              </Select>
            </Form.Item>
            <Form.Item name="code" label="代码 / 简称联想检索" rules={[{ required: true, message: '请输入代码' }]}>
              <AssetAutoComplete
                disabled={!!editItem}
                assetType={watchType || 'stock'}
                onSelectAsset={({ code, name, price }) => {
                  form.setFieldsValue({
                    code,
                    name: name || form.getFieldValue('name'),
                    cost_price:
                      !editItem && watchType === 'stock' && price && !form.getFieldValue('cost_price')
                        ? price
                        : form.getFieldValue('cost_price'),
                  })
                }}
              />
            </Form.Item>
          </div>

          <Form.Item name="name" label="标的名称">
            <Input placeholder="选中联想项或保存后自动补全" />
          </Form.Item>

          {watchType === 'fund' && (
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              <Form.Item name="holding_amount" label="登记金额（元）" tooltip="台账快照，日收益需另行确认净值期间与金额时点" rules={[{ required: true }]}>
                <InputNumber style={{ width: '100%' }} min={0} precision={2} placeholder="如 10000.00" />
              </Form.Item>
              <Form.Item name="yield_rate" label="当前持有收益率（%）" rules={[{ required: true }]}>
                <InputNumber style={{ width: '100%' }} precision={2} placeholder="盈利填正，亏损填负" />
              </Form.Item>
            </div>
          )}

          {watchType === 'stock' && (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                <Form.Item name="shares" label="持有股数" rules={[{ required: true }]}>
                  <InputNumber style={{ width: '100%' }} min={0} precision={0} placeholder="如 1000" />
                </Form.Item>
                <Form.Item name="cost_price" label="持仓成本价（元）" rules={[{ required: true }]}>
                  <InputNumber style={{ width: '100%' }} min={0} precision={3} placeholder="如 32.500" />
                </Form.Item>
              </div>
              <Form.Item
                name="buy_date"
                label="建仓日期（仅作持仓记录）"
                rules={[{ required: true, message: '请选择买入日期' }]}
              >
                <DatePicker style={{ width: '100%' }} disabledDate={(d) => d && d.isAfter(dayjs())} />
              </Form.Item>
            </>
          )}
        </Form>
      </Modal>
    </div>
  )
}
