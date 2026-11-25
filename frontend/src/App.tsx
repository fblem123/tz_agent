import { Routes, Route, Navigate, NavLink, useMatch } from 'react-router-dom'
import { lazy, Suspense, useEffect, useState } from 'react'
import { Alert, ConfigProvider, theme as antdTheme, Button, Space, Spin, Switch, Tooltip } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import {
  ReloadOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  EyeOutlined,
  EyeInvisibleOutlined,
} from '@ant-design/icons'
import { useWorkspace } from './context/WorkspaceContext'
import { setWorkspaceSession, workspaceHeaders } from './api/client'
import WorkspaceLogin, { type LoginMode } from './components/WorkspaceLogin'
import MarketTickerBar from './components/MarketTickerBar'
import { NAV_ITEMS } from './app/workspaceNavigation'

const AnalysisDrawer = lazy(() => import('./components/AnalysisDrawer'))
const QuickTradeModal = lazy(() => import('./components/QuickTradeModal'))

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

function ThemeIcon({ isDark }: { isDark: boolean }) {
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
  const [access, setAccess] = useState<'loading' | 'guest' | 'member' | 'error'>('loading')
  const [loginMode, setLoginMode] = useState<LoginMode | null>(null)
  const [logoutError, setLogoutError] = useState('')

  async function signOut() {
    try {
      const response = await fetch('/api/logout', { method: 'POST', headers: workspaceHeaders() })
      if ([204, 401, 403].includes(response.status)) {
        window.location.replace('/')
        return
      }
    } catch {
      // Keep the current session until the server confirms logout.
    }
    setLogoutError('暂时无法退出，请重试。')
  }
  useEffect(() => {
    const controller = new AbortController()
    async function checkAccess() {
      try {
        const response = await fetch('/api/access', { signal: controller.signal, cache: 'no-store' })
        if (response.status === 401 || response.status === 403) {
          setAccess('guest')
        } else if (response.ok) {
          const status = await response.json()
          if (status.authenticated !== true) {
            setAccess('error')
            return
          }
          setWorkspaceSession(status.workspace_session)
          setAccess('member')
        } else {
          setAccess('error')
        }
      } catch {
        if (!controller.signal.aborted) setAccess('error')
      }
    }
    void checkAccess()
    return () => controller.abort()
  }, [])
  const route = useMatch('/:page')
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
    drawerTarget,
    quickTradeTarget,
  } = useWorkspace()

  const activeNav = NAV_ITEMS.find((item) => item.path === route?.pathnameBase.toLowerCase()) || NAV_ITEMS[0]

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

          <nav className="nav-list" id="workspace-navigation" aria-label="工作台导航">
            {!siderCollapsed && <div className="nav-section-label">投研工作区</div>}
            {NAV_ITEMS.map(({ path, icon, label }) => (
              <Tooltip key={path} placement="right" title={siderCollapsed ? label : undefined}>
                <NavLink to={path} end
                  className={({ isActive }) => `nav-item${isActive ? ' active' : ''}`}>
                  <span className="nav-item-icon" aria-hidden="true">{icon}</span>
                  <span className="nav-item-label">{label}</span>
                </NavLink>
              </Tooltip>
            ))}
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
                  aria-label={siderCollapsed ? '展开侧边栏' : '收起侧边栏'}
                  aria-expanded={!siderCollapsed}
                  aria-controls="workspace-navigation"
                  onClick={toggleSider}
                />
              </Tooltip>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 12 }}>
                <h1 style={{ fontSize: 17, fontWeight: 700, margin: 0, color: 'var(--text-primary)' }}>
                  {activeNav.label}
                </h1>
                <span className="app-page-subtitle">{activeNav.subtitle}</span>
              </div>
            </div>

            <Space size={10} className="app-topbar-actions">
              {access === 'member' && <Button onClick={() => void signOut()}>退出登录</Button>}
              {access === 'member' && <>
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
                    <span className="app-control-label">15s 轮询</span>
                    <Switch aria-label="每 15 秒刷新行情" size="small" checked={autoRefresh} onChange={setAutoRefresh} />
                  </div>
                </Tooltip>

                <Button aria-label="刷新行情" icon={<ReloadOutlined />} onClick={triggerRefresh}>
                  <span className="app-control-label">刷新行情</span>
                </Button>
              </>}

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
          {access === 'member' && <MarketTickerBar />}

          <main className="app-content">
            {access === 'member' && logoutError && <Alert type="error" message={logoutError} />}
            {access === 'loading' && <Spin aria-label="正在检查访问权限" />}
            {access === 'guest' && (
              <Alert
                showIcon
                type="info"
                message="登录后使用工作台"
                description="持仓、交易、自选和 AI小助手需要登录后使用。"
                action={<Space>
                  <Button type="primary" onClick={() => setLoginMode('account')}>登录工作台</Button>
                  <Button onClick={() => setLoginMode('register')}>注册</Button>
                </Space>}
              />
            )}
            {access === 'error' && <Alert showIcon type="error" message="暂时无法检查访问权限，请刷新重试。" />}
            {access === 'member' && (
              <Suspense fallback={<Spin aria-label="正在加载页面" />}>
                <Routes>
                  <Route path="/" element={<Navigate to="/portfolio" replace />} />
                  {NAV_ITEMS.map(({ path, Component }) => <Route key={path} path={path} element={<Component />} />)}
                  <Route path="*" element={<Navigate to="/portfolio" replace />} />
                </Routes>
              </Suspense>
            )}
          </main>
          {loginMode && <WorkspaceLogin initialMode={loginMode} onClose={() => setLoginMode(null)} />}
        </div>

        <Suspense fallback={null}>
          {drawerTarget && <AnalysisDrawer />}
          {quickTradeTarget && <QuickTradeModal />}
        </Suspense>
      </div>
    </ConfigProvider>
  )
}
