import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import {
  BarChart3,
  FileText,
  Layers,
  Database,
  TrendingUp,
  RefreshCw,
  Building2,
  Clock,
} from 'lucide-react'
import {
  getMinistryAnalytics,
  getReadingHeatmap,
  getSystemStats,
  getTrendingSearches,
} from '../services/api'

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const HOURS = Array.from({ length: 24 }, (_, i) => i)

export default function AnalyticsPage() {
  const [stats, setStats] = useState(null)
  const [ministries, setMinistries] = useState([])
  const [trending, setTrending] = useState([])
  const [heatmap, setHeatmap] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const loadAnalytics = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [sRes, mRes, tRes, hRes] = await Promise.all([
        getSystemStats(),
        getMinistryAnalytics(),
        getTrendingSearches(10),
        getReadingHeatmap(30),
      ])
      if (sRes?.success) setStats(sRes.stats)
      if (mRes?.success) setMinistries(mRes.ministries || [])
      if (tRes?.success) setTrending(tRes.trending || [])
      if (hRes?.success) setHeatmap(hRes.data || [])
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to load analytics.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadAnalytics()
  }, [loadAnalytics])

  const topMinistries = ministries.slice(0, 12)
  const maxMinistryCount = Math.max(1, ...topMinistries.map((m) => m.bill_count || 0))

  const statusDist = stats?.status_distribution || []
  const totalStatusBills = Math.max(1, statusDist.reduce((acc, s) => acc + (s.bill_count || 0), 0))

  const heatLookup = {}
  let maxHeat = 1
  for (const cell of heatmap) {
    const k = `${cell.day_of_week}-${cell.hour}`
    heatLookup[k] = cell.views || 0
    if (cell.views > maxHeat) maxHeat = cell.views
  }

  return (
    <div className="container animate-fade-in" style={{ padding: '2.25rem 1.25rem', maxWidth: 1080 }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', flexWrap: 'wrap', gap: '1rem', marginBottom: '1.5rem' }}>
        <div>
          <h1 className="page-title">📊 Platform Analytics</h1>
          <p className="page-sub">Live parliamentary coverage, ministry distribution, bill status breakdown, and reading telemetry</p>
        </div>
        <button type="button" onClick={loadAnalytics} disabled={loading} className="btn btn-secondary" style={{ padding: '0.45rem 0.9rem', fontSize: '0.82rem' }}>
          <RefreshCw size={14} /> Refresh
        </button>
      </header>

      {error && (
        <div role="alert" className="card" style={{ padding: '0.9rem 1.2rem', marginBottom: '1.1rem', borderLeft: '3px solid var(--danger)', color: 'var(--danger)' }}>
          ⚠️ {error}
        </div>
      )}

      {/* KPI Grid */}
      <section style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '0.8rem', marginBottom: '1.35rem' }} aria-label="Live platform metrics">
        {[
          { label: 'Bills Indexed', val: stats?.total_bills, icon: FileText },
          { label: 'Full-Text Bills', val: stats?.bills_with_content, icon: Layers },
          { label: 'Tracked Versions', val: stats?.total_versions, icon: BarChart3 },
          { label: 'RAG Vectors', val: stats?.total_vectors?.toLocaleString?.() ?? stats?.total_vectors, icon: Database },
          { label: 'Platform Searches', val: stats?.total_searches, icon: TrendingUp },
          { label: 'Bill Views Logged', val: stats?.reading_events_count, icon: Clock },
        ].map((kpi) => {
          const Icon = kpi.icon
          return (
            <div key={kpi.label} className="card" style={{ padding: '1rem 1.1rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.75rem', color: 'var(--text-3)' }}>
                <Icon size={14} color="var(--accent)" /> {kpi.label}
              </div>
              <div style={{ fontSize: '1.55rem', fontWeight: 800, marginTop: '0.25rem' }}>
                {loading && kpi.val == null ? '…' : (kpi.val ?? 0)}
              </div>
            </div>
          )
        })}
      </section>

      {/* Charts Row: Ministry Distribution & Bill Status Distribution */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '1rem', marginBottom: '1.25rem' }}>
        <section className="card" style={{ padding: '1.35rem' }}>
          <h2 style={{ margin: '0 0 0.25rem', fontSize: '1.02rem', display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
            <Building2 size={16} color="var(--accent)" /> Ministry-wise Bill Distribution
          </h2>
          <p style={{ margin: '0 0 1rem', fontSize: '0.78rem', color: 'var(--text-3)' }}>
            Top {topMinistries.length} normalized ministries across {ministries.length} total ministries
          </p>
          {topMinistries.length === 0 ? (
            <p className="empty-state-text" style={{ margin: 0 }}>No ministry data available.</p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
              {topMinistries.map((m) => {
                const pct = Math.max(4, Math.round((m.bill_count / maxMinistryCount) * 100))
                return (
                  <div key={m.ministry}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', marginBottom: '0.2rem' }}>
                      <span style={{ color: 'var(--text-1)', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '80%' }}>
                        {m.ministry}
                      </span>
                      <span style={{ color: 'var(--text-2)', fontWeight: 700 }}>{m.bill_count}</span>
                    </div>
                    <div style={{ height: 8, borderRadius: 999, background: 'var(--surface-2)', overflow: 'hidden' }}>
                      <div style={{ width: `${pct}%`, height: '100%', borderRadius: 999, background: 'linear-gradient(90deg, var(--accent), #8b5cf6)' }} />
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        <section className="card" style={{ padding: '1.35rem' }}>
          <h2 style={{ margin: '0 0 0.25rem', fontSize: '1.02rem', display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
            <BarChart3 size={16} color="var(--accent)" /> Legislative Status Distribution
          </h2>
          <p style={{ margin: '0 0 1rem', fontSize: '0.78rem', color: 'var(--text-3)' }}>
            Current parliamentary stage counts across {stats?.total_bills ?? totalStatusBills} bills
          </p>
          {statusDist.length === 0 ? (
            <p className="empty-state-text" style={{ margin: 0 }}>No status distribution available.</p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem' }}>
              {statusDist.map((s) => {
                const pct = Math.round((s.bill_count / totalStatusBills) * 100)
                return (
                  <div key={s.status}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', marginBottom: '0.2rem' }}>
                      <span style={{ color: 'var(--text-1)', fontWeight: 500 }}>{s.status}</span>
                      <span style={{ color: 'var(--text-2)', fontWeight: 700 }}>{s.bill_count} ({pct}%)</span>
                    </div>
                    <div style={{ height: 8, borderRadius: 999, background: 'var(--surface-2)', overflow: 'hidden' }}>
                      <div style={{ width: `${Math.max(3, pct)}%`, height: '100%', borderRadius: 999, background: 'linear-gradient(90deg, #10b981, #3b82f6)' }} />
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>
      </div>

      {/* Trending Bills + Trending Searches */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '1rem', marginBottom: '1.25rem' }}>
        <section className="card" style={{ padding: '1.35rem' }}>
          <h2 style={{ margin: '0 0 0.85rem', fontSize: '1.02rem' }}>Trending &amp; Highlighted Bills</h2>
          {(stats?.trending_bills || []).length === 0 ? (
            <p className="empty-state-text" style={{ margin: 0 }}>No bill activity recorded yet.</p>
          ) : (
            <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
              {(stats?.trending_bills || []).map((b) => (
                <li key={b.id} style={{ padding: '0.6rem 0.8rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                  <div style={{ minWidth: 0 }}>
                    <Link to={`/explore?bill=${b.id}`} style={{ fontWeight: 600, fontSize: '0.84rem', color: 'var(--text-1)', textDecoration: 'none', display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {b.title}
                    </Link>
                    <span style={{ fontSize: '0.73rem', color: 'var(--text-3)' }}>{b.ministry || 'Parliament'} · {b.status}</span>
                  </div>
                  <span className="badge badge-vidhan" style={{ flexShrink: 0 }}>
                    {b.view_count > 0 ? `${b.view_count} views` : b.status || 'Recent'}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card" style={{ padding: '1.35rem' }}>
          <h2 style={{ margin: '0 0 0.85rem', fontSize: '1.02rem' }}>Trending Searches (7 Days)</h2>
          {trending.length === 0 ? (
            <p className="empty-state-text" style={{ margin: 0 }}>No search queries logged in the last 7 days.</p>
          ) : (
            <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
              {trending.map((t, idx) => (
                <li key={`${t.keyword}-${idx}`} style={{ padding: '0.6rem 0.8rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                  <span style={{ fontSize: '0.84rem', fontWeight: 500, color: 'var(--text-1)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {t.keyword}
                  </span>
                  <span className="badge badge-slate" style={{ flexShrink: 0 }}>{t.search_count} search(es)</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Reading Activity Heatmap */}
      <section className="card" style={{ padding: '1.35rem', overflowX: 'auto' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.85rem' }}>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.02rem' }}>Parliamentary Reading Activity Heatmap (30 Days)</h2>
            <p style={{ margin: '0.15rem 0 0', fontSize: '0.76rem', color: 'var(--text-3)' }}>
              Views grouped by day of week and UTC hour ({heatmap.reduce((acc, c) => acc + (c.views || 0), 0)} total events)
            </p>
          </div>
          <span className="badge badge-slate">Peak cell: {maxHeat} view(s)</span>
        </div>
        <div style={{ minWidth: 620 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '42px repeat(24, 1fr)', gap: 3, fontSize: '0.65rem', color: 'var(--text-3)', marginBottom: 4 }}>
            <span />
            {HOURS.map((h) => (
              <span key={h} style={{ textAlign: 'center' }}>{h % 3 === 0 ? `${h}h` : ''}</span>
            ))}
          </div>
          {DAYS.map((dayName, dIdx) => (
            <div key={dayName} style={{ display: 'grid', gridTemplateColumns: '42px repeat(24, 1fr)', gap: 3, marginBottom: 3, alignItems: 'center' }}>
              <span style={{ fontSize: '0.72rem', color: 'var(--text-2)', fontWeight: 600 }}>{dayName}</span>
              {HOURS.map((h) => {
                const v = heatLookup[`${dIdx}-${h}`] || 0
                const alpha = v > 0 ? Math.max(0.25, v / maxHeat) : 0
                return (
                  <div
                    key={h}
                    title={`${dayName} ${String(h).padStart(2, '0')}:00 — ${v} view(s)`}
                    style={{
                      height: 18,
                      borderRadius: 4,
                      border: '1px solid var(--border)',
                      background: v > 0 ? `rgba(99, 102, 241, ${alpha.toFixed(2)})` : 'var(--surface-2)',
                    }}
                  />
                )
              })}
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
