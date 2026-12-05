import { Button, Popconfirm, Space, Tooltip } from 'antd'
import { DeleteOutlined, EditOutlined, LineChartOutlined } from '@ant-design/icons'
import type { Holding } from '../../api/types'

export interface HoldingActionHandlers {
  onAnalyze: (holding: Holding) => void
  onEdit: (holding: Holding) => void
  onFundPeriod: (holding: Holding) => void
  onDelete: (id: number) => void
}

export default function HoldingActions({ holding, card = false, onAnalyze, onEdit, onFundPeriod, onDelete }:
  HoldingActionHandlers & { holding: Holding; card?: boolean }) {
  return (
    <Space size={4} wrap onClick={(event) => event.stopPropagation()}>
      <Tooltip title="K线 / 净值诊断">
        <Button type="text" size="small" aria-label="净值诊断" icon={<LineChartOutlined />}
          onClick={() => onAnalyze(holding)} />
      </Tooltip>
      <Tooltip title="编辑持仓">
        <Button type="text" size="small" aria-label="编辑持仓" icon={<EditOutlined />} onClick={() => onEdit(holding)} />
      </Tooltip>
      {!card && holding.type === 'fund' && holding.quote_status === 'available'
        && holding.fund_nav_date && holding.fund_previous_nav_date && (
          <Button type="link" size="small" onClick={() => onFundPeriod(holding)}>收益依据</Button>
      )}
      <Popconfirm title="确认删除该条持仓？" onConfirm={() => onDelete(holding.id)}>
        <Button type="text" size="small" danger aria-label="删除持仓" icon={<DeleteOutlined />} />
      </Popconfirm>
    </Space>
  )
}
