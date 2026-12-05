import { Button } from 'antd'
import type { Holding } from '../../api/types'
import { MoneyText, SignedMoney } from '../Formatters'
import HoldingActions, { type HoldingActionHandlers } from './HoldingActions'
import { PeriodProfit } from './PeriodProfit'

export default function FundCards({ holdings, actions }: { holdings: Holding[]; actions: HoldingActionHandlers }) {
  return (
    <div className="portfolio-fund-cards">
      {holdings.map((holding) => (
        <article className="portfolio-fund-card" key={holding.id} data-testid={`fund-card-${holding.code}`}
          aria-labelledby={`fund-card-title-${holding.id}`}>
          <h3 id={`fund-card-title-${holding.id}`}>{holding.name || holding.market?.name || holding.code}</h3>
          <span className="code-chip">{holding.code}</span>
          <dl className="portfolio-fund-metrics">
            <div><dt>持仓金额</dt><dd><MoneyText value={holding.holding_amount} /></dd></div>
            <div><dt>净值期收益</dt><dd><PeriodProfit value={holding.day_profit} /></dd></div>
            <div><dt>累计盈亏</dt><dd><SignedMoney value={holding.total_profit} /></dd></div>
            <div><dt>净值日期</dt><dd>{holding.fund_nav_date ?? '暂缺'}</dd></div>
          </dl>
          <div className="portfolio-fund-actions">
            <Button onClick={() => actions.onFundPeriod(holding)}>收益依据</Button>
            <HoldingActions holding={holding} card {...actions} />
          </div>
        </article>
      ))}
    </div>
  )
}
