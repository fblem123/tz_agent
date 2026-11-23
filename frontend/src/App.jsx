import React, { useMemo } from 'react'
import { Routes, Route, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { ConfigProvider, theme as antdTheme, Button, Space, Switch, Tooltip } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import {
  PieChartOutlined,
  SwapOutlined,
  CompassOutlined,
  StarOutlined,
  ReloadOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  EyeOutlined,
  EyeInvisibleOutlined,
} from '@ant-design/icons'
import { useWorkspace } from './context/WorkspaceContext'
import MarketTickerBar from './components/MarketTickerBar'
import AnalysisDrawer from './components/AnalysisDrawer'
import QuickTradeModal from './components/QuickTradeModal'
import Portfolio from './pages/Portfolio'
import Transactions from './pages/Transactions'
import Strategy from './pages/Strategy'
import Watchlist from './pages/Watchlist'

const NAV_ITEMS = [
  {
    path: '/portfolio',
    icon: <PieChartOutlined />,
    label: '持仓总览',
    subtitle: '实时净值估算、仓位结构与收益归因',
  },
  {
    path: '/watchlist',
    icon: <StarOutlined />,
    label: '自选观察',
    subtitle: '核心标的跟踪、K线量价与净值诊断',
  },
  {
    path: '/strategy',
    icon: <CompassOutlined />,
    label: '量化选股',
    subtitle: '多因子条件筛选与每日综合评分优选',
  },
  {
    path: '/transactions',
    icon: <SwapOutlined />,
    label: '交易流水',
    subtitle: '买卖分红台账与持仓成本联动同步',
  },
]

function getMarketStatus() {
  const now = new Date()
  const day = now.getDay()
  if (day === 0 || day === 6) return { open: false, text: '周末休市' }
  const minutes = now.getHours() * 60 + now.getMinutes()
  const morning = minutes >= 9 * 60 + 30 && minutes <= 11 * 60 + 30
  const afternoon = minutes >= 13 * 60 && minutes <= 15 * 60
  if (morning || afternoon) return { open: true, text: 'A股交易时段' }
  if (minutes >= 9 * 60 + 15 && minutes < 9 * 60 + 30) return { open: true, text: '集合竞价中' }
  return { open: false, text: '盘后休市' }
}

function ThemeIcon({ isDark }) {
  if (isDark) {
    return (
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <circle cx="12" cy="12" r="5" />
        <path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42" />
      </svg>
    )
  }
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
    </svg>
  )
}

export default function App() {
  const location = useLocation()
  const navigate = useNavigate()
  const {
    isDark,
    toggleTheme,
    privacyMode,
    togglePrivacy,
    siderCollapsed,
    toggleSider,
    lastRefresh,
    autoRefresh,
    setAutoRefresh,
    triggerRefresh,
  } = useWorkspace()

  const activeNav = useMemo(() => {
    return NAV_ITEMS.find((item) => location.pathname.startsWith(item.path)) || NAV_ITEMS[0]
  }, [location.pathname])

  const market = getMarketStatus()

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: isDark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
        token: {
          colorPrimary: isDark ? '#3b82f6' : '#2563eb',
          borderRadius: 8,
          fontFamily:
            "'Inter', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif",
          colorBgContainer: isDark ? '#111827' : '#ffffff',
          colorBgElevated: isDark ? '#182234' : '#ffffff',
          colorBorderSecondary: isDark ? '#1f2a3d' : '#e5e9f0',
        },
      }}
    >
      <div className="app-shell">
        {/* 左侧可折叠现代工作台导航栏 */}
        <aside className={`app-sider ${siderCollapsed ? 'collapsed' : ''}`}>
          <div className="brand-header">
            <div className="brand-logo">α</div>
            {!siderCollapsed && (
              <div>
                <div className="brand-title">智仓 Pro</div>
                <div className="brand-sub">ALPHA RESEARCH DESK</div>
              </div>
            )}
          </div>

          <nav className="nav-list">
            {!siderCollapsed && <div className="nav-section-label">投研工作区</div>}
            {NAV_ITEMS.map((item) => {
              const active = activeNav.path === item.path
              const node = (
                <div
                  key={item.path}
                  className={`nav-item ${active ? 'active' : ''}`}
                  onClick={() => navigate(item.path)}
                >
                  <span style={{ fontSize: 17, display: 'inline-flex' }}>{item.icon}</span>
                  {!siderCollapsed && <span>{item.label}</span>}
                </div>
              )
              return siderCollapsed ? (
                <Tooltip key={item.path} placement="right" title={item.label}>
                  {node}
                </Tooltip>
              ) : (
                node
              )
            })}
          </nav>

          <div className="sider-footer">
            <Tooltip
              placement="right"
              title={siderCollapsed ? `${market.text} · 更新于 ${lastRefresh.toLocaleTimeString('zh-CN', { hour12: false })}` : ''}
            >
              <div className="market-badge">
                <span className={`status-dot ${market.open ? 'open' : 'closed'}`} />
                {!siderCollapsed && (
                  <div style={{ display: 'flex', flexDirection: 'column' }}>
                    <span style={{ fontWeight: 600, color: 'var(--text-primary)', fontSize: 12.5 }}>
                      {market.text}
                    </span>
                    <span className="num-mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      更新于 {lastRefresh.toLocaleTimeString('zh-CN', { hour12: false })}
                    </span>
                  </div>
                )}
              </div>
            </Tooltip>
          </div>
        </aside>

        {/* 右侧主体内容区 */}
        <div className={`app-main ${siderCollapsed ? 'collapsed' : ''}`}>
          <header className="app-topbar">
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <Tooltip title={siderCollapsed ? '展开侧边导航' : '收起侧边栏（适合分屏盯盘）'}>
                <Button
                  type="text"
                  icon={siderCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                  onClick={toggleSider}
                />
              </Tooltip>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 12 }}>
                <h1 style={{ fontSize: 17, fontWeight: 700, margin: 0, color: 'var(--text-primary)' }}>
                  {activeNav.label}
                </h1>
                <span style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>{activeNav.subtitle}</span>
              </div>
            </div>

            <Space size={10}>
              <Tooltip title={privacyMode ? '显示真实资产金额' : '隐私模式：隐藏金额（保留涨跌幅）'}>
                <Button
                  icon={privacyMode ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                  onClick={togglePrivacy}
                />
              </Tooltip>

              <Tooltip title="开启后每 15 秒静默刷新大盘与持仓行情，不重置滚动位置">
                <div
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    fontSize: 12.5,
                    color: 'var(--text-secondary)',
                    padding: '4px 10px',
                    borderRadius: 8,
                    background: 'var(--bg-elevated)',
                    border: '1px solid var(--border-subtle)',
                  }}
                >
                  <span>15s 轮询</span>
                  <Switch size="small" checked={autoRefresh} onChange={setAutoRefresh} />
                </div>
              </Tooltip>

              <Button icon={<ReloadOutlined />} onClick={triggerRefresh}>
                刷新行情
              </Button>

              <Tooltip title={isDark ? '切换为浅色投研模式' : '切换为暗黑终端模式'}>
                <Button
                  onClick={toggleTheme}
                  style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 34, padding: 0 }}
                >
                  <ThemeIcon isDark={isDark} />
                </Button>
              </Tooltip>
            </Space>
          </header>

          {/* 沪深四大核心指数实时脉搏条 */}
          <MarketTickerBar />

          <main className="app-content">
            <Routes>
              <Route path="/" element={<Navigate to="/portfolio" replace />} />
              <Route path="/portfolio" element={<Portfolio />} />
              <Route path="/watchlist" element={<Watchlist />} />
              <Route path="/strategy" element={<Strategy />} />
              <Route path="/transactions" element={<Transactions />} />
              <Route path="*" element={<Navigate to="/portfolio" replace />} />
            </Routes>
          </main>
        </div>

        {/* 全局复用的个股 K 线 / 基金净值深度诊断抽屉 */}
        <AnalysisDrawer />
        {/* 全局快捷建仓 / 记交易弹窗 */}
        <QuickTradeModal />
      </div>
    </ConfigProvider>
  )
}
