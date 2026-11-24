import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
})

// 实时行情与大盘指数查询
export const marketApi = {
  indices: () => api.get('/market/indices'),
  stock: (code) => api.get(`/market/stock/${encodeURIComponent(code)}`),
  fund: (code) => api.get(`/market/fund/${encodeURIComponent(code)}`),
}

// 持仓管理
export const portfolioApi = {
  list: () => api.get('/portfolio'),
  create: (data) => api.post('/portfolio', data),
  update: (id, data) => api.put(`/portfolio/${id}`, data),
  remove: (id) => api.delete(`/portfolio/${id}`),
  seedDemo: () => api.post('/portfolio/demo'),
  exportCsv: () => `${api.defaults.baseURL}/portfolio/export/csv`,
  import: (file) => {
    const form = new FormData()
    form.append('file', file)
    return api.post('/portfolio/import', form)
  },
}

export function createTransactionRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

// 交易流水
export const txApi = {
  list: (params) => api.get('/transactions', { params }),
  create: (data, requestId) =>
    api.post('/transactions', data, { headers: { 'Idempotency-Key': requestId } }),
  remove: (id) => api.delete(`/transactions/${id}`),
  sync: (id, requestId) =>
    api.post(`/transactions/${id}/sync`, undefined, { headers: { 'Idempotency-Key': requestId } }),
}

// 选股策略与自定义预设
export const strategyApi = {
  screen: (params) => api.get('/strategy/screen', { params }),
  daily: () => api.get('/strategy/daily'),
  listPresets: () => api.get('/strategy/presets'),
  createPreset: (data) => api.post('/strategy/presets', data),
  deletePreset: (id) => api.delete(`/strategy/presets/${id}`),
}

// 自选观察与深度分析
export const watchApi = {
  list: () => api.get('/watchlist'),
  add: (data) => api.post('/watchlist', data),
  remove: (id) => api.delete(`/watchlist/${id}`),
  fundAnalysis: (code) => api.get(`/watchlist/fund/${encodeURIComponent(code)}/analysis`),
  stockAnalysis: (code, days = 60) =>
    api.get(`/watchlist/stock/${encodeURIComponent(code)}/analysis`, { params: { days } }),
  search: (keyword, type) => api.get('/watchlist/search', { params: { keyword, type } }),
}

export default api
