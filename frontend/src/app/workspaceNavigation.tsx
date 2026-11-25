import { PieChartOutlined, MessageOutlined, SwapOutlined, CompassOutlined, StarOutlined } from '@ant-design/icons'
import { lazy } from 'react'

const Portfolio = lazy(() => import('../pages/Portfolio'))
const Transactions = lazy(() => import('../pages/Transactions'))
const Strategy = lazy(() => import('../pages/Strategy'))
const Watchlist = lazy(() => import('../pages/Watchlist'))
const PortfolioAssistant = lazy(() => import('../pages/PortfolioAssistant'))

export const NAV_ITEMS = [
  {
    path: '/portfolio',
    Component: Portfolio,
    icon: <PieChartOutlined />,
    label: '持仓总览',
    subtitle: '实时净值估算、仓位结构与收益归因',
  },
  {
    path: '/watchlist',
    Component: Watchlist,
    icon: <StarOutlined />,
    label: '自选观察',
    subtitle: '核心标的跟踪、K线量价与净值诊断',
  },
  {
    path: '/strategy',
    Component: Strategy,
    icon: <CompassOutlined />,
    label: '量化选股',
    subtitle: '多因子条件筛选与每日综合评分优选',
  },
  {
    path: '/transactions',
    Component: Transactions,
    icon: <SwapOutlined />,
    label: '交易流水',
    subtitle: '买卖分红台账与持仓成本联动同步',
  },
  {
    path: '/portfolio-assistant',
    Component: PortfolioAssistant,
    icon: <MessageOutlined />,
    label: 'AI小助手',
    subtitle: '用自然语言查询仓位占比、行业分布和行情缺失情况',
  },
]
