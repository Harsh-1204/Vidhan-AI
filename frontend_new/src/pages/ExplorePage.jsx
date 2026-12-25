import { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight, Download, Heart, X } from 'lucide-react'
import {
  addFavorite,
  fetchAllBills,
  getUserFavorites,
  removeFavorite,
  searchBills,
} from '../services/api'
import { useUser } from '../context/UserContext'
import BillCard from '../components/BillCard'
import AdvancedFilters from '../components/AdvancedFilters'
import BillSummaryPanel from '../components/BillSummaryPanel'
import SignInModal from '../components/SignInModal'
import Vid from '../components/Vid'
import { buildFilterOptions, matchesBillFilters } from '../utils/billFilters'

// Explore all bills — fetches every page from GET /api/bills with client-side
// multi-keyword search, normalized ministry/status filters, sorting,
// authenticated favorites, grid/list views, bulk select + CSV export.
export default function ExplorePage() {
  const { user } = useUser()
  const isAuthenticated = Boolean(user && user.token)
  const [searchParams] = useSearchParams()

  const [bills, setBills] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [rawSearch, setRawSearch] = useState('')
  const [searchKeyword, setSearchKeyword] = useState('')
  const [activeFilters, setActiveFilters] = useState({ ministry: '', status: '', dateFrom: '', dateTo: '' })
  const [sortBy, setSortBy] = useState('relevance')
  const [viewMode, setViewMode] = useState('grid')
  const [currentPage, setCurrentPage] = useState(1)
  const itemsPerPage = 12
  const [selectedBills, setSelectedBills] = useState(new Set())
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false)
  const [favoritesOnly, setFavoritesOnly] = useState(false)
  const [favoriteMap, setFavoriteMap] = useState({})
  const [favoriteBusyId, setFavoriteBusyId] = useState(null)
  const [favNotice, setFavNotice] = useState(null)
  const [signInOpen, setSignInOpen] = useState(false)
  const debounceRef = useRef(null)

  // In-app bill summary overlay + AI (semantic) search mode.
  const [selectedBill, setSelectedBill] = useState(null)
  const [aiMode, setAiMode] = useState(false)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiError, setAiError] = useState('')
  const [aiResults, setAiResults] = useState([])

  // Debounced semantic search: only fires when AI search is on + a query typed.
  useEffect(() => {
    const q = searchKeyword.trim()
    if (!aiMode || !q) { setAiResults([]); setAiError(''); setAiLoading(false); return undefined }
    let cancelled = false
    setAiLoading(true)
    setAiError('')
    const t = setTimeout(() => {
      searchBills(q, isAuthenticated ? user.id : null)
        .then((data) => { if (!cancelled) setAiResults((data && data.results) || []) })
        .catch((err) => {
          if (cancelled) return
          if (err?.response?.status === 403 && err?.response?.data?.is_guardrailed) setAiError(err.response.data.error || 'That query was blocked by the safety filter.')
          else setAiError(err?.response?.data?.error || err?.message || 'AI search failed.')
        })
        .finally(() => { if (!cancelled) setAiLoading(false) })
    }, 350)
    return () => { cancelled = true; clearTimeout(t) }
  }, [aiMode, searchKeyword, isAuthenticated, user?.id])

  useEffect(() => {
    let cancelled = false
    fetchAllBills(100)
      .then((response) => {
        if (!cancelled && response?.success) {
          const list = response.bills || []
          setBills(list)
          const targetParam = searchParams.get('bill')
          if (targetParam) {
            const match = list.find((b) => String(b.id) === targetParam || b.bill_id === targetParam)
            if (match) setSelectedBill(match)
          }
        }
        else if (!cancelled) setError('Failed to load bills')
      })
      .catch((err) => { if (!cancelled) setError(err?.message || 'Failed to load bills') })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [searchParams])

  const loadFavorites = useCallback(async () => {
    if (!isAuthenticated || !user?.id) {
      setFavoriteMap({})
      setFavoritesOnly(false)
      return
    }
    try {
      const data = await getUserFavorites(user.id)
      if (data?.success && Array.isArray(data.favorites)) {
        const nextMap = {}
        for (const item of data.favorites) {
          if (item?.bill?.id) nextMap[item.bill.id] = item.favorite_id
        }
        setFavoriteMap(nextMap)
      }
    } catch {
      /* ignore transient auth errors */
    }
  }, [isAuthenticated, user?.id])

  useEffect(() => {
    loadFavorites()
  }, [loadFavorites])

  const handleToggleFavorite = async (bill) => {
    if (!isAuthenticated || !user?.id) {
      setFavNotice({ kind: 'err', text: 'Please sign in to save favorite bills.' })
      setSignInOpen(true)
      return
    }
    if (favoriteBusyId === bill.id) return
    setFavoriteBusyId(bill.id)
    setFavNotice(null)
    try {
      const existingFavId = favoriteMap[bill.id]
      if (existingFavId) {
        const res = await removeFavorite(existingFavId)
        if (res?.success) {
          setFavoriteMap((prev) => {
            const next = { ...prev }
            delete next[bill.id]
            return next
          })
          setFavNotice({ kind: 'ok', text: `Removed "${bill.title}" from favorites.` })
        } else {
          setFavNotice({ kind: 'err', text: res?.error || 'Could not remove favorite.' })
        }
      } else {
        const res = await addFavorite(user.id, bill.id)
        if (res?.success && res?.favorite_id) {
          setFavoriteMap((prev) => ({ ...prev, [bill.id]: res.favorite_id }))
          setFavNotice({ kind: 'ok', text: `Saved "${bill.title}" to favorites.` })
        } else {
          setFavNotice({ kind: 'err', text: res?.error || 'Could not add favorite.' })
        }
      }
    } catch (err) {
      setFavNotice({
        kind: 'err',
        text: err?.response?.data?.error || err?.message || 'Favorite action failed.',
      })
    } finally {
      setFavoriteBusyId(null)
    }
  }

  // Debounced keyword lives in state; filtering is derived on render.
  const handleSearchInput = (value) => {
    setRawSearch(value)
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      setSearchKeyword(value)
      setCurrentPage(1)
    }, 300)
  }

  const handleFilterChange = (key, value) => {
    setActiveFilters((prev) => ({ ...prev, [key]: value }))
    setCurrentPage(1)
  }

  const clearFilters = () => {
    if (debounceRef.current) clearTimeout(debounceRef.current)
    setRawSearch('')
    setSearchKeyword('')
    setActiveFilters({ ministry: '', status: '', dateFrom: '', dateTo: '' })
    setFavoritesOnly(false)
    setSortBy('relevance')
    setCurrentPage(1)
  }

  const toggleSelectBill = (billId) => {
    setSelectedBills((prev) => {
      const next = new Set(prev)
      if (next.has(billId)) next.delete(billId)
      else next.add(billId)
      return next
    })
  }

  const exportSelected = () => {
    const selected = bills.filter((b) => selectedBills.has(b.id))
    if (selected.length === 0) return
    const csv = [
      ['Title', 'Ministry', 'Status', 'Introduction Date', 'URL'],
      ...selected.map((b) => [b.title, b.ministry || '', b.status || '', b.introduction_date || '', b.url || '']),
    ]
      .map((row) => row.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(','))
      .join('\n')

    const blob = new Blob([csv], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `vidhanai-bills-${new Date().toISOString().split('T')[0]}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  const { ministryOptions, statusOptions } = useMemo(() => buildFilterOptions(bills), [bills])
  const favoriteCount = Object.keys(favoriteMap).length

  // Derived filter/sort/pagination — no duplicated state.
  const kwTrim = searchKeyword.trim()
  const aiActive = aiMode && kwTrim !== ''
  const openBill = (b) => setSelectedBill(b)
  const filtered = bills
    .filter((b) => matchesBillFilters(b, { keyword: searchKeyword, ...activeFilters }))
    .filter((b) => !favoritesOnly || Boolean(favoriteMap[b.id]))

  const sorted = [...filtered]
  if (sortBy === 'date_desc') sorted.sort((a, b) => new Date(b.introduction_date || 0) - new Date(a.introduction_date || 0))
  else if (sortBy === 'date_asc') sorted.sort((a, b) => new Date(a.introduction_date || 0) - new Date(b.introduction_date || 0))
  else if (sortBy === 'title_asc') sorted.sort((a, b) => (a.title || '').localeCompare(b.title || ''))
  else if (sortBy === 'title_desc') sorted.sort((a, b) => (b.title || '').localeCompare(a.title || ''))

  const totalPages = Math.ceil(sorted.length / itemsPerPage) || 1
  const page = Math.min(currentPage, totalPages)
  const paginated = sorted.slice((page - 1) * itemsPerPage, page * itemsPerPage)

  return (
    <div className="container animate-fade-in" style={{ padding: '2rem 1rem' }}>
      {/* Header */}
      <header style={{ marginBottom: '1.5rem' }}>
        <h1 style={{ fontSize: '1.6rem', fontWeight: 800, letterSpacing: '-0.5px', margin: 0 }}>
          📂 Explore Legislation
        </h1>
        <p style={{ color: 'var(--text-2)', fontSize: '0.85rem', margin: 0 }}>
          Browse, search, and analyze Indian parliamentary bills from PRS Legislative Research
        </p>
      </header>

      {/* Search & filters */}
      <section className="glass-panel" style={{ borderRadius: 16, padding: '1.25rem', marginBottom: '1.25rem' }} aria-label="Search and filters">
        <div style={{ display: 'flex', gap: '0.75rem', marginBottom: showAdvancedFilters ? '1rem' : 0, flexWrap: 'wrap' }}>
          <input
            value={rawSearch}
            onChange={(e) => handleSearchInput(e.target.value)}
            placeholder="Search bills… e.g. 'gst 2026', 'anti-doping', 'finance'"
            className="premium-input"
            style={{ flex: 1, minWidth: 220, padding: '0.7rem 1rem', fontSize: '0.9rem' }}
            aria-label="Search bills by keyword"
          />
          <button
            type="button"
            aria-pressed={aiMode}
            onClick={() => setAiMode((m) => !m)}
            title="Semantic search over the bill index by meaning"
            className={aiMode ? 'btn btn-primary' : 'btn btn-secondary'}
            style={{ padding: '0.5rem 1rem', fontSize: '0.82rem', whiteSpace: 'nowrap' }}
          >
            ✨ AI search
          </button>
          <button
            type="button"
            onClick={() => setShowAdvancedFilters((s) => !s)}
            className={showAdvancedFilters ? 'btn btn-primary' : 'btn btn-secondary'}
            style={{ padding: '0.5rem 1rem', fontSize: '0.82rem', whiteSpace: 'nowrap' }}
            aria-expanded={showAdvancedFilters}
          >
            {showAdvancedFilters ? 'Hide Filters' : 'Advanced Filters'}
          </button>
        </div>

        {showAdvancedFilters && (
          <div className="animate-fade-in">
            <AdvancedFilters
              activeFilters={activeFilters}
              onFilterChange={handleFilterChange}
              ministryOptions={ministryOptions}
              statusOptions={statusOptions}
            />
            <div style={{ display: 'flex', gap: '0.6rem', marginTop: '0.85rem' }}>
              <button type="button" onClick={clearFilters} className="btn btn-secondary" style={{ padding: '0.45rem 1rem', fontSize: '0.82rem' }}>
                Clear All
              </button>
            </div>
          </div>
        )}
      </section>

      {favNotice && (
        <div
          role={favNotice.kind === 'err' ? 'alert' : 'status'}
          className="card animate-fade-in"
          style={{
            padding: '0.75rem 1rem',
            marginBottom: '1rem',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            borderLeft: `3px solid ${favNotice.kind === 'err' ? 'var(--danger)' : 'var(--ok)'}`,
          }}
        >
          <span style={{ fontSize: '0.84rem', color: favNotice.kind === 'err' ? 'var(--danger)' : 'var(--ok)' }}>
            {favNotice.text}
          </span>
          <button type="button" onClick={() => setFavNotice(null)} aria-label="Dismiss notice" className="btn btn-ghost p-1">
            <X size={14} />
          </button>
        </div>
      )}

      {/* Toolbar */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.75rem', alignItems: 'center', marginBottom: '1.25rem' }}>
        <span style={{ color: 'var(--text-1)', fontSize: '0.85rem' }}>
          <strong>{sorted.length}</strong> bill{sorted.length === 1 ? '' : 's'}
          {selectedBills.size > 0 && <span style={{ color: 'var(--ok)' }}> · {selectedBills.size} selected</span>}
        </span>

        {isAuthenticated && (
          <button
            type="button"
            aria-pressed={favoritesOnly}
            onClick={() => { setFavoritesOnly((f) => !f); setCurrentPage(1) }}
            className={favoritesOnly ? 'btn btn-primary' : 'btn btn-secondary'}
            style={{ padding: '0.38rem 0.85rem', fontSize: '0.8rem' }}
          >
            <Heart size={13} fill={favoritesOnly ? 'currentColor' : 'none'} /> Favorites ({favoriteCount})
          </button>
        )}

        <label htmlFor="explore-sort" style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0,0,0,0)' }}>Sort bills</label>
        <select
          id="explore-sort"
          value={sortBy}
          onChange={(e) => setSortBy(e.target.value)}
          className="premium-input"
          style={{ marginLeft: 'auto', padding: '0.4rem 0.7rem', fontSize: '0.82rem', cursor: 'pointer' }}
        >
          <option value="relevance">Default order</option>
          <option value="date_desc">Newest first</option>
          <option value="date_asc">Oldest first</option>
          <option value="title_asc">Title A–Z</option>
          <option value="title_desc">Title Z–A</option>
        </select>

        {selectedBills.size > 0 && (
          <button type="button" onClick={exportSelected} className="btn btn-secondary" style={{ padding: '0.4rem 0.85rem', fontSize: '0.8rem' }}>
            <Download size={14} /> Export CSV
          </button>
        )}

        <div style={{ display: 'flex', gap: '0.3rem' }} role="group" aria-label="View mode">
          <button type="button" onClick={() => setViewMode('grid')} aria-pressed={viewMode === 'grid'} title="Grid view"
            className={viewMode === 'grid' ? 'btn btn-primary' : 'btn btn-ghost'}
            style={{ padding: '0.4rem 0.7rem', fontSize: '0.8rem' }}>▦</button>
          <button type="button" onClick={() => setViewMode('list')} aria-pressed={viewMode === 'list'} title="List view"
            className={viewMode === 'list' ? 'btn btn-primary' : 'btn btn-ghost'}
            style={{ padding: '0.4rem 0.7rem', fontSize: '0.8rem' }}>☰</button>
        </div>
      </div>

      {/* AI semantic matches (shown only when ✨ AI search is on with a query) */}
      {aiActive && (
        <section className="animate-fade-in" style={{ marginBottom: '1.25rem' }} aria-label="AI semantic matches">
          <h2 style={{ fontSize: '1.05rem', fontWeight: 700, margin: '0 0 0.75rem' }}>✨ AI matches for “{kwTrim}”</h2>
          {aiLoading ? (
            <div style={{ textAlign: 'center', padding: '2.5rem' }}>
              <span className="spinner-ring" style={{ width: 26, height: 26, borderWidth: 3 }} />
              <p className="empty-state-text" style={{ marginTop: '0.75rem' }}>Searching the bill index by meaning…</p>
            </div>
          ) : aiError ? (
            <p role="alert" style={{ color: 'var(--danger)', margin: 0 }}>⚠️ {aiError}</p>
          ) : aiResults.length === 0 ? (
            <p className="empty-state-text">No semantic matches. Try different words, or turn AI search off to browse.</p>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 300px), 1fr))', gap: '1rem' }}>
              {aiResults.map((bill) => (
                <BillCard
                  key={bill.id}
                  bill={bill}
                  onViewDetails={() => openBill(bill)}
                  onAddFavorite={() => handleToggleFavorite(bill)}
                  isFavorite={Boolean(favoriteMap[bill.id])}
                  favoriteBusy={favoriteBusyId === bill.id}
                  isSelected={selectedBills.has(bill.id)}
                  onToggleSelect={() => toggleSelectBill(bill.id)}
                />
              ))}
            </div>
          )}
        </section>
      )}

      {/* Browse states + results (hidden while AI matches are shown) */}
      {!aiActive && (
        <>
      {/* States */}
      {loading && (
        <div style={{ textAlign: 'center', padding: '4rem' }}>
          <span className="spinner-ring" style={{ width: 32, height: 32, borderWidth: 3 }} />
          <p className="empty-state-text" style={{ marginTop: '1rem' }}>Loading bills…</p>
        </div>
      )}

      {!loading && error && (
        <div className="glass-panel rounded-xl" style={{ padding: '2rem', textAlign: 'center' }}>
          <p style={{ color: 'var(--danger)', margin: 0 }}>⚠️ {error}</p>
          <p className="empty-state-text" style={{ marginTop: '0.5rem' }}>Is the backend running on :5000?</p>
        </div>
      )}

      {!loading && !error && paginated.length === 0 && (
        <div className="empty-state" style={{ padding: '4rem 1rem' }}>
          <Vid size={64} expression="curious" lively style={{ margin: '0 auto 1rem' }} />
          <p className="empty-state-text">No bills match your criteria.</p>
          <button type="button" onClick={clearFilters} className="btn btn-secondary" style={{ marginTop: '0.85rem' }}>
            Clear All Filters
          </button>
        </div>
      )}

      {/* Results */}
      {!loading && !error && paginated.length > 0 && (
        <>
          <div
            style={
              viewMode === 'grid'
                ? { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 300px), 1fr))', gap: '1rem' }
                : { display: 'flex', flexDirection: 'column', gap: '0.75rem', maxWidth: 900, margin: '0 auto' }
            }
          >
            {paginated.map((bill) => (
              <BillCard
                key={bill.id}
                bill={bill}
                onViewDetails={() => openBill(bill)}
                onAddFavorite={() => handleToggleFavorite(bill)}
                isFavorite={Boolean(favoriteMap[bill.id])}
                favoriteBusy={favoriteBusyId === bill.id}
                isSelected={selectedBills.has(bill.id)}
                onToggleSelect={() => toggleSelectBill(bill.id)}
              />
            ))}
          </div>

          {/* Pagination */}
          {totalPages > 1 && (
            <nav style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: '0.5rem', marginTop: '1.75rem' }} aria-label="Pagination">
              <button type="button" onClick={() => setCurrentPage((p) => Math.max(1, p - 1))} disabled={page === 1} className="btn btn-secondary" aria-label="Previous page" style={{ padding: '0.4rem 0.7rem' }}>
                <ChevronLeft size={16} />
              </button>
              <span style={{ color: 'var(--text-2)', fontSize: '0.85rem', padding: '0 0.5rem' }}>Page {page} of {totalPages}</span>
              <button type="button" onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))} disabled={page === totalPages} className="btn btn-secondary" aria-label="Next page" style={{ padding: '0.4rem 0.7rem' }}>
                <ChevronRight size={16} />
              </button>
            </nav>
          )}
        </>
      )}
        </>
      )}

      {selectedBill && (
        <BillSummaryPanel bill={selectedBill} onClose={() => setSelectedBill(null)} />
      )}

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} />
    </div>
  )
}
