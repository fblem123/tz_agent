import axios from 'axios'
import type {
  AssetInput, AssetSearchResult, AssetType, DailyRecommendations, FundAnalysis, FundPeriodInput, HoldingInput, HoldingRecord,
  KnowledgeDocument, KnowledgeDocumentInput, KnowledgeDocumentSummary, MarketIndex, Portfolio, Quote, ScreenQuery, ScreenResult, StockAnalysis, StrategyAlgorithms, StrategyPreset,
  Transaction, TransactionFilters, TransactionInput, TransactionReversal, TransactionReversalAudit, WatchItem, WatchRecord,
} from './types'

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
})

let workspaceSession: string | undefined

export function setWorkspaceSession(value?: string) {
  workspaceSession = value
}

export function workspaceHeaders() {
  return workspaceSession ? { 'X-Workspace-Session': workspaceSession } : undefined
}

export function createMcpToken() {
  return api.post<{ token: string; expires_at: number }>('/mcp/token')
}

api.interceptors.request.use((config) => {
  if (workspaceSession) config.headers.set('X-Workspace-Session', workspaceSession)
  return config
})

// 实时行情与大盘指数查询
export const marketApi = {
  indices: () => api.get<MarketIndex[]>('/market/indices'),
  stock: (code: string) => api.get<Quote>(`/market/stock/${encodeURIComponent(code)}`),
  fund: (code: string) => api.get<Quote>(`/market/fund/${encodeURIComponent(code)}`),
}

// 持仓管理
export const portfolioApi = {
  list: () => api.get<Portfolio>('/portfolio'),
  create: (data: HoldingInput) => api.post<HoldingRecord>('/portfolio', data),
  update: (id: number, data: Partial<Omit<HoldingInput, 'type' | 'code'>>) => api.put<HoldingRecord>(`/portfolio/${id}`, data),
  remove: (id: number) => api.delete<{ ok: boolean }>(`/portfolio/${id}`),
  saveStockDay: (id: number, data: { trade_date: string; opening_shares: number; confirmed: true;
    include_cash_dividends: boolean }) => api.put<{ ok: boolean }>(`/portfolio/${id}/stock-day`, data),
  saveFundPeriod: (id: number, data: FundPeriodInput) => api.put<{ ok: boolean }>(`/portfolio/${id}/fund-period`, data),
  seedDemo: () => api.post<{ added: number }>('/portfolio/demo'),
  exportCsv: () => api.get<Blob>('/portfolio/export/csv', { responseType: 'blob' }),
  import: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return api.post<{ imported: number; updated: number }>('/portfolio/import', form)
  },
}

export function createUuid(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export const createTransactionRequestId = createUuid

function idempotencyConfig(requestId: string) {
  return { headers: { 'Idempotency-Key': requestId } }
}

// 交易流水
export const txApi = {
  list: (params: TransactionFilters) => api.get<Transaction[]>('/transactions', { params }),
  create: (data: TransactionInput, requestId: string) =>
    api.post<Transaction>('/transactions', data, idempotencyConfig(requestId)),
  edit: (id: number, data: TransactionInput, requestId: string) =>
    api.put<Transaction>(`/transactions/${id}`, data, idempotencyConfig(requestId)),
  import: (transactions: unknown[], requestId: string) =>
    api.post<{ transactions: Transaction[] }>('/transactions/import', { transactions },
      idempotencyConfig(requestId)),
  remove: (id: number) => api.delete<{ ok: boolean }>(`/transactions/${id}`),
  reverse: (id: number, reason: string, requestId: string) =>
    api.post<TransactionReversal>(`/transactions/${id}/reversal`, { reason }, idempotencyConfig(requestId)),
  reversalAudit: (id: number) => api.get<TransactionReversalAudit>(`/transactions/${id}/reversal`),
  sync: (id: number, requestId: string) =>
    api.post<{ ok: boolean }>(`/transactions/${id}/sync`, undefined, idempotencyConfig(requestId)),
}

// 选股策略与自定义预设
export const strategyApi = {
  algorithms: (signal?: AbortSignal) => api.get<StrategyAlgorithms>('/strategy/algorithms', { signal }),
  screen: (params: ScreenQuery, signal?: AbortSignal) => api.get<ScreenResult>('/strategy/screen', { params, signal }),
  daily: (algorithm?: string, signal?: AbortSignal) =>
    api.get<DailyRecommendations>('/strategy/daily', { params: { algorithm }, signal }),
  listPresets: () => api.get<StrategyPreset[]>('/strategy/presets'),
  createPreset: (data: Omit<StrategyPreset, 'id'>) => api.post<StrategyPreset>('/strategy/presets', data),
  deletePreset: (id: number) => api.delete<{ ok: boolean }>(`/strategy/presets/${id}`),
}

// 自选观察与深度分析
export const watchApi = {
  list: () => api.get<WatchItem[]>('/watchlist'),
  add: (data: AssetInput) => api.post<WatchRecord>('/watchlist', data),
  remove: (id: number) => api.delete<{ ok: boolean }>(`/watchlist/${id}`),
  fundAnalysis: (code: string) => api.get<FundAnalysis>(`/watchlist/fund/${encodeURIComponent(code)}/analysis`),
  stockAnalysis: (code: string, days = 60) =>
    api.get<StockAnalysis>(`/watchlist/stock/${encodeURIComponent(code)}/analysis`, { params: { days } }),
  search: (keyword: string, type: AssetType) => api.get<AssetSearchResult[]>('/watchlist/search', { params: { keyword, type } }),
}

function responseFailure(error: unknown) {
  if (!axios.isAxiosError<{ detail?: unknown; code?: string }>(error) || !error.response) return
  const { status, data } = error.response
  const detail = data?.detail
  if (typeof detail === 'string' && detail) return { status, code: data.code, detail }
  if (Array.isArray(detail)) {
    const issue: { loc?: unknown; msg?: unknown } | undefined = detail[0]
    if (typeof issue?.msg === 'string') {
      const location = Array.isArray(issue.loc) ? issue.loc : []
      const row = location[1] === 'transactions' && typeof location[2] === 'number' ? location[2] + 1 : null
      const field = location.at(-1)
      const description = field === 'action' ? '交易方向仅支持买入、卖出和现金分红。' : issue.msg.replace(/^Value error, /, '')
      return { status, code: data.code, detail: row ? `第 ${row} 笔交易：${description}` : description }
    }
  }
  return { status, code: data?.code, detail: undefined }
}

export function transactionRejection(error: unknown) {
  const failure = responseFailure(error)
  return failure && [404, 409, 422].includes(failure.status) ? failure : undefined
}

export function apiErrorMessage(error: unknown, fallback?: string): string {
  return responseFailure(error)?.detail ?? fallback ?? (error instanceof Error ? error.message : '请求失败')
}

const documentsPath = '/assistant/documents'

export const knowledgeApi = {
  list: (signal?: AbortSignal) => api.get<KnowledgeDocumentSummary[]>(documentsPath, { signal }),
  get: (id: string, signal?: AbortSignal) => api.get<KnowledgeDocument>(`${documentsPath}/${id}`, { signal }),
  create: (data: KnowledgeDocumentInput) => api.post<KnowledgeDocumentSummary>(documentsPath, data),
  update: (id: string, data: KnowledgeDocumentInput) => api.put<KnowledgeDocumentSummary>(`${documentsPath}/${id}`, data),
  remove: (id: string) => api.delete(`${documentsPath}/${id}`),
}
