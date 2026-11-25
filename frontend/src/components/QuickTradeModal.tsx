import type { Dayjs } from 'dayjs'
import type { TransactionInput } from '../api/types'
import React, { useEffect, useRef, useState } from 'react'
import { Modal, Form, Select, Input, InputNumber, DatePicker, Switch, message } from 'antd'
import dayjs from 'dayjs'
import { apiErrorMessage, createTransactionRequestId, txApi } from '../api/client'
import { useWorkspace } from '../context/WorkspaceContext'
import AssetAutoComplete from './AssetAutoComplete'

const { Option } = Select

function marketDate() {
  return new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString().slice(0, 10)
}

export default function QuickTradeModal() {
  const { quickTradeTarget, closeQuickTrade, triggerRefresh } = useWorkspace()
  const [submitting, setSubmitting] = useState(false)
  const inFlight = useRef(false)
  const attempt = useRef<{ payload: TransactionInput; id: string }>()
  const [form] = Form.useForm<Omit<TransactionInput, 'date'> & { date: Dayjs }>()

  const watchType = Form.useWatch('type', form)
  const action = Form.useWatch('action', form)
  const selling = action === 'sell'
  const dividend = action === 'dividend'
  const stockTrade = !dividend && watchType === 'stock'
  const amountRequired = dividend || watchType === 'fund'

  useEffect(() => {
    if (!quickTradeTarget) return
    attempt.current = undefined
    form.resetFields()
    const existing = quickTradeTarget.transaction
    if (existing) {
      const { action, date, type, code, name, price, shares, amount, notes, fee } = existing
      form.setFieldsValue({
        action: ['buy', 'sell', 'dividend'].includes(action) ? action : undefined,
        date: dayjs(date), type, code, name, price, shares, amount, notes, fee, sync_portfolio: false,
      })
      return
    }
    form.setFieldsValue({
      type: quickTradeTarget.type || 'stock',
      action: quickTradeTarget.action || 'buy',
      code: quickTradeTarget.code || '',
      name: quickTradeTarget.name || '',
      price: quickTradeTarget.price || undefined,
      shares: quickTradeTarget.type === 'stock' ? 100 : undefined,
      amount:
        quickTradeTarget.type === 'stock' && quickTradeTarget.price
          ? Number((quickTradeTarget.price * 100).toFixed(2))
          : undefined,
      fee: 0,
      date: dayjs(marketDate()),
      sync_portfolio: true,
    })
  }, [quickTradeTarget, form])

  const recalcAmount = () => {
    const p = form.getFieldValue('price')
    const s = form.getFieldValue('shares')
    if (p != null && s != null && p > 0 && s > 0) {
      form.setFieldValue('amount', Number((p * s).toFixed(2)))
    }
  }

  const handleOk = async () => {
    if (inFlight.current) return
    inFlight.current = true
    try {
      // Keep the submitted values stable across retry, including async quote enrichment.
      let submission = attempt.current
      if (!submission) {
        const values = await form.validateFields()
        const payload = {
          ...values,
          ...(values.action === 'dividend' ? { price: undefined, shares: undefined } : {}),
          date: (values.date || dayjs(marketDate())).format('YYYY-MM-DD'),
          fee: values.fee ?? 0,
          sync_portfolio: !!values.sync_portfolio,
        }
        if (values.action === 'sell' && payload.sync_portfolio && payload.date !== marketDate()) {
          message.error('卖出同步仅支持北京时间当日交易。历史卖出可关闭同步后仅记录流水。')
          return
        }
        submission = { payload, id: createTransactionRequestId() }
        attempt.current = submission
      }
      setSubmitting(true)
      const existing = quickTradeTarget?.transaction
      const { data: transaction } = existing
        ? await txApi.edit(existing.id, submission.payload, submission.id)
        : await txApi.create(submission.payload, submission.id)
      attempt.current = undefined
      message.success(transaction.sync_portfolio ? '交易已入账并自动同步至持仓组合' : existing ? '交易流水已更新' : '交易流水已记录')
      closeQuickTrade()
      triggerRefresh()
    } catch (e) {
      if (typeof e === 'object' && e !== null && 'errorFields' in e) return
      message.error(apiErrorMessage(e, '操作失败'))
    } finally {
      inFlight.current = false
      setSubmitting(false)
    }
  }

  return (
    <Modal
      title={quickTradeTarget?.transaction ? "编辑交易流水" : "快捷交易 / 建仓入账"}
      open={!!quickTradeTarget}
      onOk={handleOk}
      confirmLoading={submitting}
      onCancel={() => { if (!inFlight.current) closeQuickTrade() }}
      destroyOnClose
      width={520}
    >
      <Form form={form} layout="vertical" disabled={submitting}
        onValuesChange={() => { if (!inFlight.current) attempt.current = undefined }}
        style={{ marginTop: 14 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <Form.Item name="type" label="资产类型" rules={[{ required: true }]}>
            <Select>
              <Option value="stock">A股 / ETF</Option>
              <Option value="fund">公募基金</Option>
            </Select>
          </Form.Item>
          <Form.Item name="action" label="交易方向" rules={[{ required: true }]}>
            <Select>
              <Option value="buy">买入建仓 / 加仓</Option>
              <Option value="sell">卖出减仓</Option>
              <Option value="dividend">现金分红</Option>
            </Select>
          </Form.Item>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: 12 }}>
          <Form.Item name="code" label="证券 / 基金代码（支持简称联想）" rules={[{ required: true }]}>
            <AssetAutoComplete
              assetType={watchType || 'stock'}
              onSelectAsset={({ code, name, price }) => {
                form.setFieldsValue({
                  code,
                  name: name || form.getFieldValue('name'),
                  price: price || form.getFieldValue('price'),
                })
                setTimeout(recalcAmount, 0)
              }}
            />
          </Form.Item>
          <Form.Item name="name" label="标的名称">
            <Input placeholder="自动匹配名称" />
          </Form.Item>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <Form.Item name="price" label="成交单价 / 净值" hidden={dividend}
            rules={stockTrade ? [{ required: true, type: 'number', min: 0.0001, message: '成交单价必须大于 0' }] : []}>
            <InputNumber style={{ width: '100%' }} min={0.0001} precision={4} onChange={recalcAmount} />
          </Form.Item>
          <Form.Item name="shares" label="成交股数 / 份额" hidden={dividend}
            rules={stockTrade ? [{ required: true, type: 'number', min: 0.0001,
              message: selling ? '卖出股数必须大于 0' : '买入股数必须大于 0' }] : []}>
            <InputNumber style={{ width: '100%' }} min={0.0001} precision={4} onChange={recalcAmount} />
          </Form.Item>
          <Form.Item name="amount" label={dividend ? '分红金额（元）' : '成交金额（元）'}
            rules={[{ required: amountRequired, type: 'number', min: 0.01 }]}>
            <InputNumber style={{ width: '100%' }} min={0.01} precision={2} />
          </Form.Item>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <Form.Item name="fee" label="佣金税费（元）">
            <InputNumber style={{ width: '100%' }} min={0} precision={2} />
          </Form.Item>
          <Form.Item name="date" label="交易日期" rules={[{ required: true }]}>
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
        </div>

        <Form.Item name="notes" label="复盘备注">
          <Input placeholder="可选：记录建仓理由或止盈止损位" />
        </Form.Item>

        <Form.Item
          name="sync_portfolio"
          label="同步更新到「持仓总览」（自动创建或加权更新成本）"
          valuePropName="checked"
          extra={selling ? '同步前会核对实时账本余额。历史卖出可仅记录流水。' : undefined}
          style={{ marginBottom: 0 }}
        >
          <Switch />
        </Form.Item>
      </Form>
    </Modal>
  )
}
