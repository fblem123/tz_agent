import { useState } from 'react'
import { Checkbox, Form, InputNumber, Modal, Select, message } from 'antd'
import { apiErrorMessage, portfolioApi } from '../../api/client'
import type { Holding } from '../../api/types'
import { MoneyText } from '../Formatters'

export default function StockDayDialog({ holding, stocks, onSelect, onClose, onSaved }: {
  holding: Holding
  stocks: Holding[]
  onSelect: (holding: Holding) => void
  onClose: () => void
  onSaved: () => void
}) {
  const [saving, setSaving] = useState(false)
  const [stockForm] = Form.useForm<{ opening_shares: number; confirmed: boolean; include_cash_dividends: boolean }>()

  async function saveStockDay() {
    if (saving || !holding.stock_day_date) return
    const data = await stockForm.validateFields().catch(() => null)
    if (!data?.confirmed) return
    setSaving(true)
    try {
      await portfolioApi.saveStockDay(holding.id, {
        trade_date: holding.stock_day_date, opening_shares: data.opening_shares, confirmed: true,
        include_cash_dividends: Boolean(data.include_cash_dividends),
      })
      onSaved()
    } catch (error) {
      message.error(apiErrorMessage(error, '保存股票收益依据失败。'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="股票日收益依据" open onCancel={onClose} onOk={() => void saveStockDay()}
      confirmLoading={saving} okText="保存收益依据">
      {stocks.length > 1 && (
        <Select aria-label="选择股票" value={holding.id}
          options={stocks.map((holding) => ({ value: holding.id, label: holding.name || holding.code }))}
          onChange={(id) => {
            const selected = stocks.find((holding) => holding.id === id)
            if (selected) {
              stockForm.resetFields()
              onSelect(selected)
            }
          }} />
      )}
      <p>{holding.name || holding.code} · {holding.stock_day_date}</p>
      <p>行情时间 {holding.quote_time?.slice(0, 19).replace('T', ' ')}（北京时间）
        · 现价 <MoneyText value={holding.market?.price} /> · 昨收 <MoneyText value={holding.market?.prev_close} /></p>
      <Form form={stockForm} layout="vertical">
        <Form.Item name="opening_shares" label="开盘前持有股数" rules={[{ required: true }]}>
          <InputNumber min={0} precision={4} />
        </Form.Item>
        <Form.Item name="confirmed" valuePropName="checked" rules={[{
          validator: (_, checked) => checked ? Promise.resolve() : Promise.reject(new Error('请先核对成交记录。')),
        }]}>
          <Checkbox>确认期初股数及截至所示行情时间的已生效成交完整，流水按成交顺序同步，且期间无转仓、拆股等特殊事件</Checkbox>
        </Form.Item>
        <Form.Item name="include_cash_dividends" valuePropName="checked">
          <Checkbox>纳入当日现金分红，已确认行情昨收未包含这笔分红调整</Checkbox>
        </Form.Item>
      </Form>
    </Modal>
  )
}
