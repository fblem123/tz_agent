import { useEffect, useState } from 'react'
import { Button, Checkbox, DatePicker, Form, InputNumber, Modal, Select, Space, message } from 'antd'
import type { CSSProperties } from 'react'
import type { Dayjs } from 'dayjs'
import { apiErrorMessage, portfolioApi } from '../api/client'
import type { FundPeriodInput, Holding } from '../api/types'

type PeriodForm = Omit<FundPeriodInput, 'nav_date' | 'previous_nav_date' | 'flows'> & {
  flows?: (Omit<FundPeriodInput['flows'][number], 'effective_date'> & { effective_date: Dayjs })[]
}

export default function FundPeriodDialog({ holding, open, onClose, onSaved }: {
  holding: Holding
  open: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const [form] = Form.useForm<PeriodForm>()
  const basis = Form.useWatch('basis', form)
  const [saving, setSaving] = useState(false)
  const start = holding.fund_previous_nav_date
  const end = holding.fund_nav_date
  const canSave = holding.quote_status === 'available' && Boolean(start && end)
  const [viewportHeight, setViewportHeight] = useState<number>()
  useEffect(() => {
    const viewport = window.visualViewport
    if (!open || !viewport) return
    const resize = () => setViewportHeight(viewport.height)
    resize()
    viewport.addEventListener('resize', resize)
    return () => viewport.removeEventListener('resize', resize)
  }, [open])

  async function save() {
    if (saving || !canSave || !start || !end) return
    const values = await form.validateFields().catch(() => null)
    if (!values || !values.confirmed) return
    setSaving(true)
    try {
      const evidence = values.basis === 'shares'
        ? {
            opening_shares: values.opening_shares, closing_shares: values.closing_shares,
            flows: (values.flows ?? []).map((flow) => ({
              ...flow, effective_date: flow.effective_date.format('YYYY-MM-DD'),
            })),
          }
        : { amount: values.amount, flows: [] }
      await portfolioApi.saveFundPeriod(holding.id, {
        ...evidence, basis: values.basis, confirmed: true, nav_date: end, previous_nav_date: start,
      })
      message.success('基金收益依据已保存')
      onSaved()
    } catch (error) {
      message.error(apiErrorMessage(error, '保存基金收益依据失败'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title={`基金收益依据 · ${holding.name || holding.market?.name || holding.code}`}
      open={open} className="fund-period-dialog" destroyOnClose
      style={{ "--fund-dialog-height": viewportHeight ? `${viewportHeight}px` : undefined } as CSSProperties}
      onCancel={() => { if (!saving) onClose() }} onOk={() => void save()} confirmLoading={saving}
      okText="保存收益依据" okButtonProps={{ disabled: !canSave }}>
      <dl className="fund-period-context">
        <div><dt>基金代码</dt><dd>{holding.code}</dd></div>
        <div><dt>依据日期</dt><dd>{start && end ? `${start} 至 ${end}` : '净值期间暂缺'}</dd></div>
        <div><dt>净值来源</dt><dd>{holding.quote_source || '暂缺'}</dd></div>
        <div><dt>确认记录来源</dt><dd>基金平台对账记录</dd></div>
        <div><dt>本期完整性</dt><dd>{!canSave ? '净值缺失或过期，暂无法核算'
          : holding.day_profit == null ? '缺少有效确认依据' : '依据完整，已核算收益'}</dd></div>
      </dl>
      {canSave && <Form form={form} layout="vertical" preserve={false} initialValues={{ basis: 'closing_amount' }}>
        <Form.Item name="basis" label="金额或份额口径">
          <Select options={[
            { value: 'closing_amount', label: '期末金额（期间无资金变动）' },
            { value: 'opening_amount', label: '期初金额（期间无资金变动）' },
            { value: 'shares', label: '确认份额及申赎' },
          ]} />
        </Form.Item>
        {basis === 'shares' ? <>
          <Form.Item name="opening_shares" label="期初份额" rules={[{ required: true }]}>
            <InputNumber min={0} precision={6} />
          </Form.Item>
          <Form.Item name="closing_shares" label="期末份额" rules={[{ required: true }]}>
            <InputNumber min={0} precision={6} />
          </Form.Item>
          <Form.List name="flows">
            {(fields, { add, remove }) => <>
              {fields.map(({ key, name }) => (
                <fieldset key={key}>
                  <legend>申赎 {name + 1}</legend>
                  <Form.Item name={[name, 'action']} label="类型" rules={[{ required: true }]}>
                    <Select options={[
                      { value: 'subscription', label: '申购' }, { value: 'redemption', label: '赎回' },
                    ]} />
                  </Form.Item>
                  <Form.Item name={[name, 'effective_date']} label="确认生效日期" rules={[{ required: true }]}>
                    <DatePicker disabledDate={(day) => {
                      const date = day.format('YYYY-MM-DD')
                      return date <= (start || '') || date > (end || '')
                    }} />
                  </Form.Item>
                  <Space wrap>
                    <Form.Item name={[name, 'shares']} label="确认份额" rules={[{ required: true }]}>
                      <InputNumber min={0.000001} precision={6} />
                    </Form.Item>
                    <Form.Item name={[name, 'amount']} label="申购净额 / 赎回毛额" rules={[{ required: true }]}>
                      <InputNumber min={0.01} precision={2} />
                    </Form.Item>
                    <Form.Item name={[name, 'fee']} label="确认费用" rules={[{ required: true }]}>
                      <InputNumber min={0} precision={2} inputMode="decimal" />
                    </Form.Item>
                  </Space>
                  <Button onClick={() => remove(name)}>移除申赎</Button>
                </fieldset>
              ))}
              <Button onClick={() => add({ fee: 0 })} disabled={fields.length >= 100}>添加确认申赎</Button>
            </>}
          </Form.List>
        </> : (
          <Form.Item name="amount" label={basis === 'opening_amount' ? '期初金额（元）' : '期末金额（元）'}
            rules={[{ required: true }]}>
            <InputNumber min={0} precision={2} inputMode="decimal" />
          </Form.Item>
        )}
        <Form.Item name="confirmed" valuePropName="checked" rules={[{
          validator: (_, value) => value ? Promise.resolve() : Promise.reject(new Error('请先确认期间记录。')),
        }]}>
          <Checkbox>{basis === 'shares'
            ? '确认已录入本期间全部已生效申赎，且无分红或其他资金变动'
            : '确认金额属于所选时点，且本期间无申赎、分红或其他资金变动'}</Checkbox>
        </Form.Item>
      </Form>}
    </Modal>
  )
}
