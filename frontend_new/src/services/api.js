import axios from 'axios'

// API base URL. Defaults to '/api' (works in dev via the Vite proxy in
// vite.config.js, and in production if you front the backend with a rewrite).
// To point the built frontend at a different API host, set VITE_API_URL at
// build time, e.g. VITE_API_URL=https://vidhanai.onrender.com/api
// (See frontend/.env.example)
const API_BASE_URL = import.meta.env.VITE_API_URL || '/api'

const api = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
})

api.interceptors.request.use((config) => {
  try {
    const raw = localStorage.getItem('vidhanai-user')
    const parsed = raw ? JSON.parse(raw) : null
    if (parsed?.token) {
      config.headers = config.headers || {}
      config.headers.Authorization = `Bearer ${parsed.token}`
    }
  } catch {
    /* ignore storage errors */
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status
    const url = String(error?.config?.url || '')
    const hadAuth = Boolean(error?.config?.headers?.Authorization)
    if (status === 401 && hadAuth && !url.includes('/users/login') && !url.includes('/users/register')) {
      try {
        localStorage.removeItem('vidhanai-user')
        window.dispatchEvent(new CustomEvent('vidhanai:session-expired'))
      } catch {
        /* ignore browser storage errors */
      }
    }
    return Promise.reject(error)
  }
)

// ============================================================================
// HEALTH & SYSTEM
// ============================================================================

export const checkHealth = async () => {
  const response = await api.get('/health')
  return response.data
}

// ============================================================================
// SEARCH & BILLS
// ============================================================================

export const searchBills = async (keyword, userId = null) => {
  const params = { query: keyword }
  if (userId) params.user_id = userId
  const response = await api.get('/semantic-search', { params })
  return response.data
}

export const getBillById = async (billId, userId = null, trackReading = false) => {
  const params = {}
  if (userId) params.user_id = userId
  if (trackReading) params.track_reading = true
  const response = await api.get(`/bills/${billId}`, { params })
  return response.data
}

export const getAllBills = async (page = 1, perPage = 20) => {
  const response = await api.get('/bills', {
    params: { page, per_page: perPage }
  })
  return response.data
}

export const fetchAllBills = async (perPage = 100) => {
  const first = await getAllBills(1, perPage)
  if (!first?.success) return first
  let collected = Array.isArray(first.bills) ? [...first.bills] : []
  const totalPages = first.pages || 1
  if (totalPages > 1) {
    const rest = await Promise.all(
      Array.from({ length: totalPages - 1 }, (_, i) => getAllBills(i + 2, perPage))
    )
    for (const pageRes of rest) {
      if (Array.isArray(pageRes?.bills)) {
        collected = collected.concat(pageRes.bills)
      }
    }
  }
  return {
    ...first,
    bills: collected,
    page: 1,
    per_page: collected.length,
  }
}

export const getBillSummary = async (billId) => {
  const response = await api.get(`/bills/${billId}/summary`)
  return response.data
}

// ============================================================================
// USER MANAGEMENT
// ============================================================================

export const registerUser = async (userData) => {
  const response = await api.post('/users/register', userData)
  return response.data
}

export const loginUser = async ({ email, password }) => {
  const response = await api.post('/users/login', { email, password })
  return response.data
}

export const getUserById = async (userId) => {
  const response = await api.get(`/users/${userId}`)
  return response.data
}

export const updateUserProfile = async (userId, payload) => {
  const response = await api.put(`/users/${userId}`, payload)
  return response.data
}

export const getUserSearchHistory = async (userId, limit = 30) => {
  const response = await api.get(`/users/${userId}/searches`, { params: { limit } })
  return response.data
}

export const getUserAnalytics = async (userId) => {
  const response = await api.get(`/users/${userId}/analytics`)
  return response.data
}

// ============================================================================
// FAVORITES
// ============================================================================

export const getUserFavorites = async (userId) => {
  const response = await api.get(`/users/${userId}/favorites`)
  return response.data
}

export const addFavorite = async (userId, billId, notes = null) => {
  const body = { bill_id: billId }
  if (notes) body.notes = notes
  const response = await api.post(`/users/${userId}/favorites`, body)
  return response.data
}

export const removeFavorite = async (favoriteId) => {
  const response = await api.delete(`/favorites/${favoriteId}`)
  return response.data
}

// ============================================================================
// READING HISTORY
// ============================================================================

export const getUserHistory = async (userId) => {
  const response = await api.get(`/users/${userId}/history`)
  return response.data
}

// ============================================================================
// ANALYTICS (BIG DATA)
// ============================================================================

export const getTrendingSearches = async (limit = 10) => {
  const response = await api.get('/analytics/trending', {
    params: { limit }
  })
  return response.data
}

export const getMinistryAnalytics = async () => {
  const response = await api.get('/analytics/ministry')
  return response.data
}

export const getReadingHeatmap = async (days = 30) => {
  const response = await api.get('/analytics/heatmap', { params: { days } })
  return response.data
}

export const getSystemStats = async () => {
  const response = await api.get('/analytics/stats')
  return response.data
}

export const getArchitecture = async () => {
  const response = await api.get('/architecture')
  return response.data
}

export const summarizeArticle = async ({ text = '', url = '', title = '', file = null }) => {
  if (file) {
    const form = new FormData()
    form.append('file', file)
    if (title?.trim()) form.append('title', title.trim())
    const response = await api.post('/summarize', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return response.data
  }
  const response = await api.post('/summarize', {
    text: text || undefined,
    url: url || undefined,
    title: title || undefined,
  })
  return response.data
}

// ============================================================================
// MULTI-AGENT ORCHESTRATION (Phase 3)
// ============================================================================

// /agent/research is the slowest endpoint: the first call lazily imports the
// agent stack (~60s) and the Flask dev server can restart mid-request, which
// the Vite proxy surfaces as a 502 even though the backend is healthy. Retry
// transient failures (no response, or HTTP >= 500) with a short backoff so the
// well-known "retry succeeds" case never reaches the user as a dead-end error.
const researchRetry = async (request) => {
  const MAX_ATTEMPTS = 3
  let lastErr = null
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    try {
      const response = await request()
      return response.data
    } catch (err) {
      const status = err?.response?.status
      lastErr = err
      // Retry only network/proxy failures and 5xx — never 4xx (e.g. 413/400).
      if ((status && status < 500) || attempt === MAX_ATTEMPTS) break
      await new Promise((resolve) => setTimeout(resolve, 400 * attempt))
    }
  }
  throw lastErr
}

export const runAgentResearch = async (question, maxSteps = 6, useLlmPlanner = false) =>
  researchRetry(() =>
    api.post('/agent/research', {
      question,
      max_steps: maxSteps,
      use_llm_planner: useLlmPlanner,
    }),
  )

// ============================================================================
// AMENDMENT DIFF (Phase 3 — delta-aware summarization)
// ============================================================================

export const diffAmendments = async (billIdV1, billIdV2, textV1 = null, textV2 = null) => {
  const body = { bill_id_v1: billIdV1, bill_id_v2: billIdV2 }
  if (textV1) body.text_v1 = textV1
  if (textV2) body.text_v2 = textV2
  const response = await api.post('/amendment/diff', body)
  return response.data
}

export const getBillVersions = async (billId, limit = 20) => {
  const response = await api.get(`/bills/${billId}/versions`, { params: { limit } })
  return response.data
}

export const compareBillVersions = async (billId, version1 = null, version2 = null, useLlm = false) => {
  const body = { use_llm: useLlm }
  if (version1 != null) body.version_1 = Number(version1)
  if (version2 != null) body.version_2 = Number(version2)
  const response = await api.post(`/bills/${billId}/versions/compare`, body)
  return response.data
}

export const getBillAmendments = async (billId) => {
  const response = await api.get(`/bills/${billId}/amendments`)
  return response.data
}

// ============================================================================
// ADMIN INGESTION (requires authenticated admin token)
// ============================================================================

export const getIngestionStatus = async () => {
  const response = await api.get('/admin/ingestion/status')
  return response.data
}

export const getIngestionHistory = async (limit = 15) => {
  const response = await api.get('/admin/ingestion/history', { params: { limit } })
  return response.data
}

export const triggerIngestion = async (payload = { source: 'sansad', limit: 25 }) => {
  const response = await api.post('/admin/ingest', payload)
  return response.data
}

export const getMatchReviews = async (status = 'pending') => {
  const response = await api.get('/admin/match-reviews', { params: { status } })
  return response.data
}

export const resolveMatchReview = async (reviewId, status) => {
  const response = await api.post(`/admin/match-reviews/${reviewId}/resolve`, { status })
  return response.data
}

// ============================================================================
// ALERTS (subscription + n8n email pipeline)
// ============================================================================

export const subscribeToAlerts = async ({
  email,
  specificBills = [],
  removeBills = [],
  keywords,
  ministries,
  frequency = 'instant',
  replaceBills = false,
  replaceTopics = false,
  retryPending = false,
}) => {
  const payload = {
    email,
    specific_bills: specificBills,
    remove_bills: removeBills,
    email_frequency: frequency,
    replace_bills: replaceBills,
    replace_topics: replaceTopics,
    retry_pending: retryPending,
  }
  if (Array.isArray(keywords)) payload.keywords = keywords
  if (Array.isArray(ministries)) payload.ministries = ministries
  const response = await api.post('/subscribe', payload)
  return response.data
}

export const markNotificationSent = async (notificationId, notificationIds = null) => {
  const body = { delivery_confirmed: true }
  if (Array.isArray(notificationIds) && notificationIds.length > 0) {
    body.notification_ids = notificationIds
  }
  const response = await api.post(`/notifications/${notificationId}/sent`, body)
  return response.data
}

export const markNotificationFailed = async (notificationId, errorMessage = 'Delivery failed', notificationIds = null) => {
  const body = { error: errorMessage }
  if (Array.isArray(notificationIds) && notificationIds.length > 0) {
    body.notification_ids = notificationIds
  }
  const response = await api.post(`/notifications/${notificationId}/failed`, body)
  return response.data
}

export const retryNotification = async (notificationId) => {
  const response = await api.post(`/notifications/${notificationId}/retry`, {})
  return response.data
}

export const getMySubscriptions = async () => {
  const response = await api.get('/subscriptions')
  return response.data
}

export const unsubscribeFromAlerts = async (email, billId = null) => {
  const payload = email ? { email } : {}
  if (billId != null) payload.bill_id = billId
  const response = await api.post('/unsubscribe', payload)
  return response.data
}

export const getBillNews = async (billId, limit = 5) => {
  const response = await api.get(`/bills/${billId}/news`, { params: { limit } })
  return response.data
}

export default api