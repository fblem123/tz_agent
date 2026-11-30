import type { Amount } from '../../api/types'
import { SignedMoney } from '../Formatters'

export function PeriodProfit({ value, strong }: { value?: Amount; strong?: boolean }) {
  return value == null ? <span className="text-muted">暂缺</span> : <SignedMoney value={value} strong={strong} />
}
