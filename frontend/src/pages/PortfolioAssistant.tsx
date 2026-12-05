import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Form, Input, Segmented, Space, Table, Typography } from 'antd'
import { ArrowUpOutlined, CommentOutlined, HistoryOutlined, PlusOutlined, StopOutlined } from '@ant-design/icons'
import type { TableColumnsType } from 'antd'
import { useWorkspace } from '../context/WorkspaceContext'
import { createUuid, workspaceHeaders } from '../api/client'
import type { KnowledgeCitation } from '../api/types'
import McpAccess from '../components/McpAccess'

const AssistantKnowledge = lazy(() => import('../components/AssistantKnowledge'))

const suggestions = ['我当前占比最高的五个持仓是什么？', '哪些持仓没有最新行情？', '按行业汇总我的仓位。']
const fieldLabels = { asset_type: '资产类型', price: '价格', nav: '净值', quote_time: '行情时间', value: '估值', fund_period_evidence: '基金收益依据', stock_day_evidence: '股票收益依据', industry: '行业' }
const quoteLabels = { available: '可用', missing: '缺失', stale: '过旧' }

type MissingField = keyof typeof fieldLabels
type QuoteStatus = keyof typeof quoteLabels
type AssistantMode = 'portfolio' | 'knowledge'
type Operation = 'top_weights' | 'missing_quotes' | 'industry_summary'
type Pending = '' | 'status' | 'login' | 'query' | 'history'

interface AssistantConfig {
  model_configured: boolean
  session_configured: boolean
  authenticated: boolean
  mcp_enabled?: boolean
  configuration_error?: string
}

interface HoldingRow {
  id: number
  name: string
  code: string
  quote_source: string | null
  quote_time: string | null
  quote_status: QuoteStatus
  missing_fields: MissingField[]
  value: number | null
  weight_pct?: number | null
}

interface IndustryRow {
  industry: string | null
  holdings: number
  unvalued_count: number
  value: number | null
  weight_pct: number | null
}

type ResultRow = HoldingRow | IndustryRow

interface QueryResult {
  message: string
  citations?: KnowledgeCitation[]
  turn_id?: number
  explanation?: string
  operation?: Operation
  rows: ResultRow[]
  matched_count?: number
  as_of?: string
  valuation_basis?: string
  missing_field_counts?: Partial<Record<MissingField, number>>
  quote_coverage?: { source: string; oldest: string | null; newest: string | null }[]
}

interface Conversation {
  id: string
  title: string
  updated_at: string
}

interface Turn {
  id: number
  question: string
  result: QueryResult
}

class AssistantHttpError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

async function request(path: string, options: RequestInit) {
  const headers = new Headers(options.headers)
  for (const [name, value] of Object.entries(workspaceHeaders() ?? {})) headers.set(name, value)
  const response = await fetch('/api/assistant/' + path, { ...options, headers })
  if (!response.ok) {
    const body: { detail?: unknown } = await response.json().catch(() => ({}))
    const message = typeof body.detail === 'string' ? body.detail : '助手请求失败。'
    throw new AssistantHttpError(message, response.status)
  }
  return response
}

function post(data: { access_token: string } | { question: string; conversation_id: string; mode: AssistantMode }, signal: AbortSignal): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data), signal }
}

async function readEvents(response: Response, onResult: (result: QueryResult) => void) {
  if (!response.headers.get('Content-Type')?.includes('text/event-stream') || !response.body) {
    throw new Error('服务未返回查询事件流。')
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) throw new Error('查询连接提前结束。')
      buffer += decoder.decode(value, { stream: true })
      let boundary = buffer.indexOf('\n\n')
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        const [event, data] = frame.split('\n')
        const kind = event.slice(7)
        if (kind === 'done') return
        if (kind === 'error') {
          const payload: { message: string } = JSON.parse(data.slice(6))
          throw new Error(payload.message)
        }
        if (kind === 'result') {
          const result: QueryResult = JSON.parse(data.slice(6))
          onResult(result)
        }
        boundary = buffer.indexOf('\n\n')
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export default function PortfolioAssistant() {
  const { privacyMode } = useWorkspace()
  const [config, setConfig] = useState<AssistantConfig | null>(null)
  const [question, setQuestion] = useState('')
  const [mode, setMode] = useState<AssistantMode>('portfolio')
  const [documentsOpen, setDocumentsOpen] = useState(false)
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState<Pending>('')
  const [historyPending, setHistoryPending] = useState(false)
  const [historyError, setHistoryError] = useState(false)
  const historyRequest = useRef<AbortController | null>(null)
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [turns, setTurns] = useState<Turn[]>([])
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [historyOpen, setHistoryOpen] = useState(() => window.matchMedia('(min-width: 1000px)').matches)
  const scroll = useRef<HTMLDivElement>(null)
  const input = useRef<React.ElementRef<typeof Input.TextArea>>(null)
  const active = useRef<AbortController | null>(null)

  const run = useCallback(async (task: (signal: AbortSignal) => Promise<void>, label: Exclude<Pending, ''>) => {
    const controller = new AbortController()
    active.current?.abort()
    active.current = controller
    setError('')
    setPending(label)
    try {
      await task(controller.signal)
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : '助手请求失败。')
        if (label === 'query' && err instanceof AssistantHttpError && err.status === 401) {
          setConfig((current) => (current && { ...current, authenticated: false }))
        }
      }
    } finally {
      if (active.current === controller) {
        active.current = null
        setPending('')
      }
    }
  }, [])

  const refreshHistory = useCallback(async () => {
    historyRequest.current?.abort()
    const controller = new AbortController()
    historyRequest.current = controller
    setHistoryPending(true)
    setHistoryError(false)
    try {
      const history: Conversation[] = await (await request('conversations', {
        signal: controller.signal, cache: 'no-store',
      })).json()
      if (!controller.signal.aborted) setConversations(history)
    } catch {
      if (!controller.signal.aborted) setHistoryError(true)
    } finally {
      if (!controller.signal.aborted) setHistoryPending(false)
    }
  }, [])

  const load = useCallback(async (signal: AbortSignal) => {
    const current: AssistantConfig = await (await request('status', { signal })).json()
    if (!signal.aborted) setConfig(current)
  }, [])

  useEffect(() => {
    void run(load, 'status')
    return () => active.current?.abort()
  }, [load, run])

  useEffect(() => {
    if (!config?.authenticated) return
    void refreshHistory()
    return () => historyRequest.current?.abort()
  }, [config?.authenticated, refreshHistory])

  function login() {
    const accessToken = token
    setToken('')
    run(async (signal) => {
      await request('session', post({ access_token: accessToken }, signal))
      const current: AssistantConfig = await (await request('status', { signal })).json()
      setConfig(current)
      if (!current.authenticated) throw new Error('浏览器未保存会话，请检查 HTTPS 和 Cookie 设置。')
    }, 'login')
  }

  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [turns, pendingQuestion])

  function newConversation() {
    active.current?.abort()
    setConversationId(null)
    setTurns([])
    setQuestion('')
    setPendingQuestion('')
    setError('')
    if (window.matchMedia('(max-width: 999px)').matches) setHistoryOpen(false)
    input.current?.focus()
  }

  function openConversation(id: string) {
    if (window.matchMedia('(max-width: 999px)').matches) setHistoryOpen(false)
    if (conversationId === id) return
    setConversationId(id)
    setTurns([])
    setQuestion('')
    setPendingQuestion('')
    void run(async (signal) => {
      const saved: Turn[] = await (await request('conversations/' + id, { signal, cache: 'no-store' })).json()
      if (!signal.aborted) setTurns(saved)
    }, 'history')
  }

  function query(text: string) {
    const submitted = text.trim()
    if (!submitted || active.current) return
    const id = conversationId ?? createUuid()
    setConversationId(id)
    setQuestion('')
    setPendingQuestion(submitted)
    void run(async (signal) => {
      try {
        await readEvents(await request('query', post({ question: submitted, conversation_id: id, mode }, signal)), (result) => {
          if (signal.aborted) return
          setTurns((previous) => [...previous, { id: result.turn_id ?? -(previous.length + 1), question: submitted, result }])
          setPendingQuestion('')
        })
        if (!signal.aborted) void refreshHistory()
      } finally {
        if (!signal.aborted) setPendingQuestion('')
      }
    }, 'query')
  }

  const holdingsColumns: TableColumnsType<ResultRow> = [{
    title: '持仓', render: (_, row) => 'id' in row
      ? <>{row.name} <Typography.Text type="secondary">{row.code}</Typography.Text></>
      : null,
  }, { title: '行情来源', dataIndex: 'quote_source', render: (value) => value ?? '—' },
  { title: '行情时间', dataIndex: 'quote_time', render: (value) => value ?? '—' }]
  const valueColumns: TableColumnsType<ResultRow> = [
    { title: '金额（元）', dataIndex: 'value', render: (value: number | null | undefined) => value == null ? '—' : privacyMode ? '****' : value.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) },
    { title: '占比', dataIndex: 'weight_pct', render: (value: number | null | undefined) => value == null ? '—' : `${value}%` },
  ]
  const columns: Record<Operation, TableColumnsType<ResultRow>> = {
    top_weights: [...holdingsColumns, ...valueColumns],
    missing_quotes: [...holdingsColumns,
      { title: '行情状态', dataIndex: 'quote_status', render: (value: QuoteStatus) => quoteLabels[value] },
      { title: '缺失字段', dataIndex: 'missing_fields', render: (fields: MissingField[]) => fields.map((field) => fieldLabels[field]).join('、') || '—' }],
    industry_summary: [
      { title: '行业', dataIndex: 'industry', render: (value) => value ?? '未分类' },
      { title: '持仓数', dataIndex: 'holdings' },
      { title: '无法估值', dataIndex: 'unvalued_count' },
      ...valueColumns,
    ],
  }

  const renderAnswer = (result: QueryResult) => (
    <Space direction="vertical" size={8} style={{ width: '100%' }}>
      <Typography.Text className="assistant-answer-text">{result.message}</Typography.Text>
      {!!result.citations?.length && (
        <section className="assistant-citations" aria-label="资料引用">
          <strong>资料引用</strong>
          {result.citations.map((source) => (
            <details key={source.id}>
              <summary>[{source.id}] {source.title}{source.heading && ` · ${source.heading}`} · 第 {source.start_line}
                {source.end_line !== source.start_line ? `–${source.end_line}` : ''} 行</summary>
              <small>{source.filename}</small>
              <p>{source.quote && source.excerpt.includes(source.quote) ? (
                <>
                  {source.excerpt.slice(0, source.excerpt.indexOf(source.quote))}
                  <mark>{source.quote}</mark>
                  {source.excerpt.slice(source.excerpt.indexOf(source.quote) + source.quote.length)}
                </>
              ) : source.excerpt}</p>
            </details>
          ))}
        </section>
      )}
      {result.explanation && <Typography.Text>{result.explanation}</Typography.Text>}
      {result.valuation_basis && <Typography.Text type="secondary">{result.valuation_basis}</Typography.Text>}
      {result.as_of && (
        <Typography.Text type="secondary">
          查询于 {new Date(result.as_of).toLocaleString('zh-CN')}。
          {(Object.keys(fieldLabels) as MissingField[])
            .filter((field) => result.missing_field_counts?.[field] != null)
            .map((field) => `${fieldLabels[field]}缺失 ${result.missing_field_counts?.[field]} 项`).join('，')}
        </Typography.Text>
      )}
      {result.quote_coverage?.map(({ source, oldest, newest }) => (
        <Typography.Text type="secondary" key={source}>
          {source} · {oldest ? (oldest === newest ? newest : `${oldest} 至 ${newest}`) : '无可用时间'}
        </Typography.Text>
      ))}
      {result.operation && (
        <Table size="small" pagination={false} scroll={{ x: 'max-content' }}
          rowKey={(row) => 'id' in row ? row.id : JSON.stringify(row.industry)}
          columns={columns[result.operation]} dataSource={result.rows} />
      )}
      {result.matched_count != null && result.matched_count > result.rows.length && (
        <Typography.Text type="secondary">共 {result.matched_count} 项，已显示 {result.rows.length} 项。</Typography.Text>
      )}
    </Space>
  )

  const ready = config?.model_configured && config.authenticated
  const title = conversations.find(({ id }) => id === conversationId)?.title ?? turns[0]?.question ?? '新对话'

  return (
    <section className="assistant-chat" data-history-open={historyOpen} aria-label="AI小助手">
      {config?.authenticated && <>
        {historyOpen && <button type="button" className="assistant-history-scrim" aria-label="关闭对话历史"
          onClick={() => setHistoryOpen(false)} />}
        <aside className="assistant-history" id="assistant-history" aria-label="对话历史">
          <Button block icon={<PlusOutlined />} onClick={newConversation}>新对话</Button>
          <div className="assistant-history-heading">历史对话</div>
          <nav className="assistant-history-list" aria-label="历史会话">
            {historyError && <Button type="link" onClick={() => void refreshHistory()}>重试加载历史</Button>}
            {conversations.length === 0 && !historyError && <p>{historyPending ? '正在加载历史…' : '暂无历史对话'}</p>}
            {conversations.map(({ id, title }) => (
              <button key={id} type="button" title={title}
                aria-current={id === conversationId ? 'true' : undefined} onClick={() => openConversation(id)}>
                <CommentOutlined /><span>{title}</span>
              </button>
            ))}
          </nav>
        </aside>
      </>}
      <div className="assistant-thread">
        <header className="assistant-thread-header">
          {config?.authenticated && <Button type="text" icon={<HistoryOutlined />} aria-label="切换对话历史"
            aria-expanded={historyOpen} aria-controls="assistant-history" onClick={() => setHistoryOpen(!historyOpen)} />}
          <h2>{title}</h2>
          {config?.authenticated && <Button onClick={() => setDocumentsOpen(true)}>资料库</Button>}
          {config?.mcp_enabled && <McpAccess />}
        </header>
        <div className="assistant-scroll" ref={scroll}>
          <div className="assistant-stream">
            {pending === 'status' && <Typography.Text>正在检查配置…</Typography.Text>}
            {config && (!config.model_configured || !config.session_configured) &&
              <Alert type="warning" showIcon message="助手尚未配置，请联系管理员。" description={config.configuration_error} />}
            {config?.model_configured && config.session_configured && !config.authenticated && (
              <Form onFinish={login}>
                <Space.Compact style={{ width: '100%' }}>
                  <Input.Password aria-label="账本所有者访问令牌" placeholder="账本所有者访问令牌" value={token}
                    autoComplete="off" maxLength={256} onChange={(event) => setToken(event.target.value)} />
                  <Button htmlType="submit" type="primary" disabled={token.length < 32} loading={pending === 'login'}>登录</Button>
                </Space.Compact>
              </Form>
            )}
            {ready && turns.length === 0 && !pendingQuestion && pending !== 'history' && !error && (
              <div className="assistant-welcome">
                <div className="assistant-mark" aria-hidden="true"><CommentOutlined /></div>
                {mode === 'portfolio' ? <>
                  <h3>今天想了解哪个持仓问题？</h3>
                  <p>查询仓位占比、行业分布和行情缺失情况。</p>
                  <div className="assistant-suggestions">
                    {suggestions.map((text) => <Button key={text} disabled={!!pending} onClick={() => query(text)}>{text}</Button>)}
                  </div>
                </> : <>
                  <h3>你的资料，可以直接问</h3>
                  <p>上传策略说明或投研笔记，按问题查找依据与出处。</p>
                  <Button onClick={() => setDocumentsOpen(true)}>管理资料</Button>
                </>}
              </div>
            )}
            {pending === 'history' && <Typography.Text>正在加载历史对话…</Typography.Text>}
            <div role="log" aria-label="对话消息" className="assistant-messages">
              {turns.map((turn) => <article key={turn.id} className="assistant-turn">
                <div className="assistant-question">{turn.question}</div>
                <div className="assistant-reply">{renderAnswer(turn.result)}</div>
              </article>)}
              {pendingQuestion && <article className="assistant-turn">
                <div className="assistant-question">{pendingQuestion}</div>
                {pending === 'query' && <div className="assistant-reply">{mode === 'portfolio' ? '正在查询持仓…' : '正在检索资料…'}</div>}
              </article>}
            </div>
            {error && <Alert type="error" showIcon message={error}
              action={!config && <Button onClick={() => void run(load, 'status')}>重试</Button>} />}
          </div>
        </div>
        {ready && <Form className="assistant-composer" onFinish={() => query(question)}>
          <div className="assistant-input">
            <Input.TextArea ref={input} aria-label={mode === 'portfolio' ? '持仓问题' : '资料问题'}
              placeholder={mode === 'portfolio' ? '输入持仓问题' : '提问关于资料库的内容'} value={question}
              maxLength={1000} autoSize={{ minRows: 2, maxRows: 5 }} variant="borderless"
              onChange={(event) => setQuestion(event.target.value)}
              onPressEnter={(event) => {
                if (event.shiftKey || event.nativeEvent.isComposing) return
                event.preventDefault()
                query(question)
              }} />
            {pending === 'query'
              ? <Button icon={<StopOutlined />} aria-label="取消查询" onClick={() => {
                active.current?.abort()
                setPendingQuestion('')
              }} />
              : <Button htmlType="submit" type="primary" icon={<ArrowUpOutlined />} aria-label="发送问题"
                disabled={!!pending || !question.trim()} />}
          </div>
          <div className="assistant-composer-footer">
            <Segmented<AssistantMode> aria-label="助手模式" value={mode} onChange={setMode} disabled={!!pending}
              options={[{ value: 'portfolio', label: '持仓查询' }, { value: 'knowledge', label: '资料问答' }]} />
            <span>Enter 发送 · Shift + Enter 换行</span>
          </div>
        </Form>}
      </div>
      {documentsOpen && config?.authenticated && (
        <Suspense fallback={<div className="assistant-knowledge-loading" role="status">正在打开资料库…</div>}>
          <AssistantKnowledge onClose={() => setDocumentsOpen(false)} />
        </Suspense>
      )}
    </section>
  )
}
