import React, { createContext, useContext, useState, useEffect, useCallback } from 'react'

import type { AssetInput, Transaction, TransactionAction } from '../api/types'

type AnalysisTarget = Pick<AssetInput, 'code' | 'name'> & Partial<Pick<AssetInput, 'type'>>
type TradeTarget = Partial<AssetInput> & { price?: number | null; action?: TransactionAction; transaction?: Transaction }

const WorkspaceContext = createContext<ReturnType<typeof useWorkspaceState> | null>(null)

function useWorkspaceState() {
  const [themeMode, setThemeMode] = useState(() => {
    return localStorage.getItem('tz_theme_mode') || 'light'
  })
  const [privacyMode, setPrivacyMode] = useState(() => {
    return localStorage.getItem('tz_privacy_mode') === '1'
  })
  const [siderCollapsed, setSiderCollapsed] = useState(() => {
    if (typeof window !== 'undefined' && window.innerWidth < 1024) return true
    return localStorage.getItem('tz_sider_collapsed') === '1'
  })

  const [refreshTick, setRefreshTick] = useState(0)
  const [quoteRefreshTick, setQuoteRefreshTick] = useState(0)
  const [lastRefresh, setLastRefresh] = useState(() => new Date())
  const [autoRefresh, setAutoRefresh] = useState(() => localStorage.getItem('tz_auto_refresh') !== '0')

  // 全局共用行情深度分析抽屉状态
  const [drawerTarget, setDrawerTarget] = useState<AssetInput | null>(null)
  // 全局快捷交易建仓弹窗状态
  const [quickTradeTarget, setQuickTradeTarget] = useState<TradeTarget | null>(null)

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', themeMode)
    localStorage.setItem('tz_theme_mode', themeMode)
  }, [themeMode])

  const toggleTheme = useCallback(() => {
    setThemeMode((prev) => (prev === 'light' ? 'dark' : 'light'))
  }, [])

  const togglePrivacy = useCallback(() => {
    setPrivacyMode((prev) => {
      const next = !prev
      localStorage.setItem('tz_privacy_mode', next ? '1' : '0')
      return next
    })
  }, [])

  const toggleSider = useCallback(() => {
    setSiderCollapsed((prev) => {
      const next = !prev
      localStorage.setItem('tz_sider_collapsed', next ? '1' : '0')
      return next
    })
  }, [])

  const markQuoteRefreshed = useCallback(() => {
    setLastRefresh(new Date())
  }, [])

  const refreshQuotes = useCallback(() => {
    setQuoteRefreshTick((tick) => tick + 1)
  }, [])

  const triggerRefresh = useCallback(() => {
    refreshQuotes()
    setRefreshTick((tick) => tick + 1)
  }, [refreshQuotes])

  useEffect(() => {
    localStorage.setItem('tz_auto_refresh', autoRefresh ? '1' : '0')
    if (!autoRefresh) return
    const refreshIfVisible = () => {
      if (!document.hidden) refreshQuotes()
    }
    const timer = window.setInterval(refreshIfVisible, 5000)
    document.addEventListener('visibilitychange', refreshIfVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refreshIfVisible)
    }
  }, [autoRefresh, refreshQuotes])

  const openAnalysis = useCallback((target: AnalysisTarget) => {
    if (!target?.code) return
    setDrawerTarget({
      type: target.type || 'stock',
      code: target.code,
      name: target.name || '',
    })
  }, [])

  const closeAnalysis = useCallback(() => {
    setDrawerTarget(null)
  }, [])

  const openQuickTrade = useCallback((target?: TradeTarget) => {
    setQuickTradeTarget({
      type: target?.type || 'stock',
      code: target?.code || '',
      name: target?.name || '',
      price: target?.price || undefined,
      action: target?.action || 'buy',
      transaction: target?.transaction,
    })
  }, [])

  const closeQuickTrade = useCallback(() => {
    setQuickTradeTarget(null)
  }, [])

  return {
    themeMode,
    isDark: themeMode === 'dark',
    toggleTheme,
    privacyMode,
    togglePrivacy,
    siderCollapsed,
    toggleSider,
    refreshTick,
    quoteRefreshTick,
    lastRefresh,
    markQuoteRefreshed,
    autoRefresh,
    setAutoRefresh,
    triggerRefresh,
    drawerTarget,
    openAnalysis,
    closeAnalysis,
    quickTradeTarget,
    openQuickTrade,
    closeQuickTrade,
  }
}

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const workspace = useWorkspaceState()
  return <WorkspaceContext.Provider value={workspace}>{children}</WorkspaceContext.Provider>
}

export function useWorkspace() {
  const ctx = useContext(WorkspaceContext)
  if (!ctx) throw new Error('useWorkspace must be used inside WorkspaceProvider')
  return ctx
}
