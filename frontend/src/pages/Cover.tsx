import { lazy, Suspense, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useWorkspaceAccess } from '../app/useWorkspaceAccess'
import type { LoginMode } from '../components/WorkspaceLogin'
import '../styles/cover.css'

const WorkspaceLogin = lazy(() => import('../components/WorkspaceLogin'))

const features = [
  { title: '持仓与交易', description: '集中管理持仓与交易流水，支持 CSV 导入和导出。' },
  { title: '行情与选股', description: '追踪自选行情，使用量化条件筛选标的。' },
  { title: 'AI 小助手与 MCP', description: '查询仓位排行、行业分布和缺失行情。' },
]

function PortfolioPreview() {
  return (
    <figure className="cover-preview" aria-label="持仓总览界面示意">
      <div className="cover-preview-window">
        <div className="cover-preview-toolbar">
          <span className="cover-preview-dot" />
          <span>持仓总览</span>
          <span className="cover-preview-label">界面示意</span>
        </div>
        <div className="cover-preview-content">
          <div className="cover-preview-summary">
            <span>组合资产</span>
            <strong>¥ ······</strong>
          </div>
          <div className="cover-preview-chart" aria-hidden="true">
            {[34, 52, 43, 62, 55, 70, 81, 74, 90].map((height) => <i key={height} style={{ height: `${height}%` }} />)}
          </div>
          <div className="cover-preview-row"><span>仓位结构</span><span className="cover-preview-bar" /></div>
          <div className="cover-preview-row"><span>持有品类</span><span>股票 · 基金</span></div>
        </div>
      </div>
    </figure>
  )
}

export default function Cover() {
  const access = useWorkspaceAccess()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const requested = params.get('next') ?? ''
  const destination = /^\/(portfolio|watchlist|strategy|transactions|portfolio-assistant)$/.test(requested)
    ? requested : '/portfolio'
  const [mode, setMode] = useState<LoginMode | null>(() => {
    const action = params.get('action')
    return action === 'login' ? 'account' : action === 'register' ? 'register' : null
  })

  function actions() {
    if (access === 'member') {
      return <Link className="cover-button cover-button-primary" to={destination}>进入工作台 <span aria-hidden="true">→</span></Link>
    }
    return <>
      <button className="cover-button cover-button-primary" onClick={() => setMode('account')}>登录工作台 <span aria-hidden="true">→</span></button>
      <button className="cover-button cover-button-secondary" onClick={() => setMode('register')}>注册账号</button>
    </>
  }

  return (
    <div className="cover-page">
      <header className="cover-header cover-width">
        <Link to="/" className="cover-brand" aria-label="智仓 Pro 首页">
          <span aria-hidden="true">α</span> 智仓 Pro
        </Link>
        <nav className="cover-header-nav" aria-label="首页导航">
          <a href="#features">功能</a>
          {access === 'member'
            ? <Link className="cover-header-entry" to={destination}>工作台</Link>
            : <button className="cover-header-entry" onClick={() => setMode('account')}>登录</button>}
        </nav>
      </header>
      <main className="cover-width">
        <section className="cover-hero" aria-labelledby="cover-title">
          <div className="cover-hero-copy">
            <p className="cover-eyebrow">个人投资工作台</p>
            <h1 id="cover-title">让投资账本<br /><em>一目了然</em></h1>
            <p className="cover-description">在一个私有工作台管理持仓、交易和自选，查看行情与仓位变化。</p>
            <div className="cover-actions">{actions()}</div>
          </div>
          <PortfolioPreview />
        </section>
        <section id="features" className="cover-features" aria-label="工作台功能">
          {features.map(({ title, description }) => (
            <article key={title}>
              <h2>{title}</h2>
              <p>{description}</p>
            </article>
          ))}
        </section>
      </main>
      {mode && access !== 'member' && (
        <Suspense fallback={<p className="cover-form-loading" role="status">正在加载表单…</p>}>
          <WorkspaceLogin initialMode={mode} onClose={() => setMode(null)}
            onSuccess={() => navigate(destination, { replace: true })} />
        </Suspense>
      )}
    </div>
  )
}
