// Dynamic filter & search helpers for ExplorePage.
// Derives normalized ministry and status options directly from loaded DB bills
// so uppercase variants ('FINANCE' vs 'Finance') and optional 'Ministry of '
// prefixes match uniformly without hardcoded stale dropdowns.

const LOWERCASE_WORDS = new Set(['and', 'of', 'for', 'the', 'in', 'on'])
const KEEP_UPPER = new Set(['IT', 'MSME'])

const SEARCH_SYNONYMS = {
  gst: ['goods', 'services', 'tax'],
  cgst: ['central', 'goods', 'services', 'tax'],
  igst: ['integrated', 'goods', 'services', 'tax'],
  utgst: ['union', 'territory', 'goods', 'services', 'tax'],
  dpdp: ['digital', 'personal', 'data', 'protection'],
  bns: ['bharatiya', 'nyaya', 'sanhita'],
  bnss: ['bharatiya', 'nagarik', 'suraksha', 'sanhita'],
  bsa: ['bharatiya', 'sakshya'],
  capf: ['central', 'armed', 'police', 'forces'],
  msme: ['micro', 'small', 'medium', 'enterprises'],
  isi: ['indian', 'statistical', 'institute'],
}

export function normalizeMinistryKey(raw) {
  return String(raw || '')
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/^ministry\s+of\s+/i, '')
    .toLowerCase()
}

export function formatMinistryLabel(raw) {
  const stripped = String(raw || '')
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/^ministry\s+of\s+/i, '')
  if (!stripped) return ''
  return stripped
    .split(' ')
    .map((word, idx) => {
      const bare = word.replace(/[^a-zA-Z]/g, '').toUpperCase()
      if (KEEP_UPPER.has(bare)) return word.toUpperCase()
      const lower = word.toLowerCase()
      if (idx > 0 && LOWERCASE_WORDS.has(lower)) return lower
      return lower.charAt(0).toUpperCase() + lower.slice(1)
    })
    .join(' ')
}

export function normalizeStatusKey(raw) {
  return String(raw || '').trim().replace(/\s+/g, ' ').toLowerCase()
}

export function buildFilterOptions(bills = []) {
  const ministryMap = new Map()
  const statusMap = new Map()

  for (const b of bills) {
    if (b?.ministry) {
      const key = normalizeMinistryKey(b.ministry)
      if (key && !ministryMap.has(key)) {
        ministryMap.set(key, formatMinistryLabel(b.ministry))
      }
    }
    if (b?.status) {
      const key = normalizeStatusKey(b.status)
      if (key && !statusMap.has(key)) {
        statusMap.set(key, String(b.status).trim())
      }
    }
  }

  const ministryOptions = Array.from(ministryMap.entries())
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => a.label.localeCompare(b.label))

  const statusOptions = Array.from(statusMap.entries())
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => a.label.localeCompare(b.label))

  return { ministryOptions, statusOptions }
}

function tokenizeQuery(query) {
  return String(query || '')
    .toLowerCase()
    .replace(/[()[\]{}.,/\\'"“”‘’—–-]+/g, ' ')
    .split(/\s+/)
    .map((t) => t.trim())
    .filter(Boolean)
}

export function matchesBillKeyword(bill, keyword) {
  const tokens = tokenizeQuery(keyword)
  if (tokens.length === 0) return true

  const haystack = [
    bill.title,
    bill.ministry,
    bill.status,
    bill.bill_id,
    bill.bill_number,
    bill.house,
    bill.bill_year,
    bill.bill_category,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()

  return tokens.every((tok) => {
    if (haystack.includes(tok)) return true
    const expanded = SEARCH_SYNONYMS[tok]
    if (expanded && expanded.every((part) => haystack.includes(part))) return true
    return false
  })
}

export function matchesBillFilters(bill, { keyword = '', ministry = '', status = '', dateFrom = '', dateTo = '' }) {
  if (!matchesBillKeyword(bill, keyword)) return false

  if (ministry) {
    if (normalizeMinistryKey(bill.ministry) !== normalizeMinistryKey(ministry)) return false
  }

  if (status) {
    if (normalizeStatusKey(bill.status) !== normalizeStatusKey(status)) return false
  }

  if (dateFrom) {
    if (!bill.introduction_date || new Date(bill.introduction_date) < new Date(dateFrom)) return false
  }

  if (dateTo) {
    if (!bill.introduction_date || new Date(bill.introduction_date) > new Date(dateTo)) return false
  }

  return true
}
