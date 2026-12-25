import { useState, useEffect, useCallback } from 'react'
import {
  ShieldCheck,
  Database,
  Clock,
  CheckCircle2,
  XCircle,
  GitMerge,
  RefreshCw,
  LogIn,
  Lock,
} from 'lucide-react'
import {
  getIngestionHistory,
  getIngestionStatus,
  getMatchReviews,
  getSystemStats,
  resolveMatchReview,
} from '../services/api'
import { useUser } from '../context/UserContext'
import SignInModal from '../components/SignInModal'

function fmtDateTime(iso) {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })
  } catch {
    return String(iso)
  }
}

export default function AdminPage() {
  const { user } = useUser()
  const isAuthenticated = Boolean(user && user.token)
  const isAdmin = Boolean(isAuthenticated && user?.is_admin)

  const [statusData, setStatusData] = useState(null)
  const [sysStats, setSysStats] = useState(null)
  const [history, setHistory] = useState([])
  const [reviews, setReviews] = useState([])
  const [reviewFilter, setReviewFilter] = useState('pending')
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [signInOpen, setSignInOpen] = useState(false)

  const loadAdmin = useCallback(async () => {
    if (!isAdmin) return
    setLoading(true)
    setError('')
    try {
      const [stRes, dbRes, histRes, revRes] = await Promise.all([
        getIngestionStatus(),
        getSystemStats(),
        getIngestionHistory(20),
        getMatchReviews(reviewFilter),
      ])
      if (stRes?.success) setStatusData(stRes)
      if (dbRes?.success) setSysStats(dbRes.stats)
      if (histRes?.success) setHistory(histRes.runs || [])
      if (revRes?.success) setReviews(revRes.reviews || [])
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to load admin console.')
    } finally {
      setLoading(false)
    }
  }, [isAdmin, reviewFilter])

  useEffect(() => {
    loadAdmin()
  }, [loadAdmin])

  const handleResolve = async (review, action) => {
    if (!isAdmin || busyId) return
    setBusyId(review.id)
    setError('')
    setNotice('')
    try {
      const res = await resolveMatchReview(review.id, action)
      if (res?.success) {
        setNotice(`Match review #${review.id} updated to "${res.review?.status}".`)
        await loadAdmin()
      } else {
        setError(res?.error || 'Could not resolve match review.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to resolve review.')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="container animate-fade-in" style={{ padding: '2.25rem 1.25rem', maxWidth: 1080 }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', flexWrap: 'wrap', gap: '1rem', marginBottom: '1.5rem' }}>
        <div>
          <h1 className="page-title">🛡️ Admin Console</h1>
          <p className="page-sub">Protected system status, ingestion audit log, and ambiguous bill match reviews</p>
        </div>
        {isAdmin && (
          <button type="button" onClick={loadAdmin} disabled={loading} className="btn btn-secondary" style={{ padding: '0.45rem 0.9rem', fontSize: '0.82rem' }}>
            <RefreshCw size={14} /> Refresh
          </button>
        )}
      </header>

      {!isAuthenticated ? (
        <div className="card" style={{ padding: '1.8rem', textAlign: 'center' }}>
          <Lock size={28} color="var(--accent)" style={{ margin: '0 auto 0.65rem' }} />
          <h2 style={{ margin: '0 0 0.45rem', fontSize: '1.1rem' }}>Administrator Sign-In Required</h2>
          <p style={{ margin: '0 0 1.2rem', color: 'var(--text-2)', fontSize: '0.88rem' }}>
            All administrative monitoring and match-review endpoints require a signed administrator JWT.
          </p>
          <button type="button" onClick={() => setSignInOpen(true)} className="btn btn-primary" style={{ padding: '0.65rem 1.35rem' }}>
            <LogIn size={16} /> Sign in
          </button>
        </div>
      ) : !isAdmin ? (
        <div role="alert" className="card" style={{ padding: '1.8rem', textAlign: 'center', borderLeft: '3px solid var(--danger)' }}>
          <ShieldCheck size={28} color="var(--danger)" style={{ margin: '0 auto 0.65rem' }} />
          <h2 style={{ margin: '0 0 0.45rem', fontSize: '1.1rem', color: 'var(--danger)' }}>403 · Administrator Access Required</h2>
          <p style={{ margin: 0, color: 'var(--text-2)', fontSize: '0.88rem' }}>
            Signed in as <strong>{user.email}</strong>. Only accounts with administrator privileges can view ingestion telemetry or resolve match reviews.
          </p>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
          {notice && (
            <div role="status" className="card" style={{ padding: '0.85rem 1.15rem', borderLeft: '3px solid var(--ok)', fontSize: '0.85rem' }}>
              {notice}
            </div>
          )}
          {error && (
            <div role="alert" className="card" style={{ padding: '0.85rem 1.15rem', borderLeft: '3px solid var(--danger)', color: 'var(--danger)', fontSize: '0.85rem' }}>
              ⚠️ {error}
            </div>
          )}

          {/* System & Ingestion Status Cards */}
          <section style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '0.85rem' }} aria-label="System and database status">
            <div className="card" style={{ padding: '1.05rem 1.2rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', color: 'var(--text-3)', fontSize: '0.76rem' }}>
                <Database size={14} color="var(--accent)" /> SQLite &amp; ChromaDB
              </div>
              <div style={{ fontSize: '1.25rem', fontWeight: 800, marginTop: '0.25rem' }}>
                {sysStats?.total_bills ?? statusData?.counts?.bills ?? '…'} bills · {sysStats?.total_versions ?? statusData?.counts?.versions ?? '…'} versions
              </div>
              <div style={{ fontSize: '0.74rem', color: 'var(--text-3)', marginTop: '0.2rem' }}>
                {sysStats?.total_vectors?.toLocaleString?.() ?? '…'} RAG vectors · {sysStats?.active_model || 'Groq'}
              </div>
            </div>

            <div className="card" style={{ padding: '1.05rem 1.2rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', color: 'var(--text-3)', fontSize: '0.76rem' }}>
                <Clock size={14} color="var(--accent)" /> Scheduler &amp; Ingestion
              </div>
              <div style={{ fontSize: '1.15rem', fontWeight: 700, marginTop: '0.3rem', display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                <span className={`badge ${statusData?.scheduler?.enabled ? 'badge-emerald' : 'badge-slate'}`}>
                  Scheduler: {statusData?.scheduler?.enabled ? 'Enabled' : 'Disabled'}
                </span>
                <span className={`badge ${statusData?.is_running ? 'badge-amber' : 'badge-emerald'}`}>
                  {statusData?.is_running ? 'Running' : 'Idle'}
                </span>
              </div>
              <div style={{ fontSize: '0.73rem', color: 'var(--text-3)', marginTop: '0.3rem' }}>
                Read-only monitoring view (auto-sync remains disabled).
              </div>
            </div>

            <div className="card" style={{ padding: '1.05rem 1.2rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', color: 'var(--text-3)', fontSize: '0.76rem' }}>
                <GitMerge size={14} color="var(--accent)" /> Pending Match Reviews
              </div>
              <div style={{ fontSize: '1.55rem', fontWeight: 800, marginTop: '0.25rem' }}>
                {statusData?.counts?.pending_match_reviews ?? 0}
              </div>
              <div style={{ fontSize: '0.73rem', color: 'var(--text-3)', marginTop: '0.15rem' }}>
                Latest sync: {fmtDateTime(statusData?.latest_run?.started_at)}
              </div>
            </div>
          </section>

          {/* Match Reviews */}
          <section className="card" style={{ padding: '1.35rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.6rem', marginBottom: '1rem' }}>
              <h2 style={{ margin: 0, fontSize: '1.05rem' }}>Bill Match Reviews ({reviews.length})</h2>
              <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                {[
                  { id: 'pending', label: 'Pending' },
                  { id: 'approved_merge', label: 'Approved' },
                  { id: 'created_new', label: 'Created New' },
                  { id: 'ignored', label: 'Rejected' },
                  { id: 'all', label: 'All' },
                ].map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setReviewFilter(tab.id)}
                    className="chip"
                    style={reviewFilter === tab.id ? { background: 'var(--accent-soft)', borderColor: 'rgba(99,102,241,.5)', color: 'var(--accent-3)', fontWeight: 600 } : undefined}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            {reviews.length === 0 ? (
              <p className="empty-state-text" style={{ margin: 0, fontSize: '0.86rem' }}>
                No {reviewFilter === 'all' ? '' : reviewFilter} match reviews found.
              </p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.65rem' }}>
                {reviews.map((r) => (
                  <div key={r.id} style={{ padding: '0.85rem 1rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '0.75rem' }}>
                    <div style={{ flex: 1, minWidth: 240 }}>
                      <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.3rem' }}>
                        <span className="badge badge-slate">#{r.id} · {r.source_name}</span>
                        {r.external_house && <span className="badge badge-slate">{r.external_house}</span>}
                        {r.external_bill_year && <span className="badge badge-slate">{r.external_bill_year}</span>}
                        <span className={`badge ${r.status === 'pending' ? 'badge-amber' : r.status === 'approved_merge' ? 'badge-emerald' : 'badge-slate'}`}>
                          {r.status}
                        </span>
                      </div>
                      <strong style={{ fontSize: '0.9rem', display: 'block', marginBottom: '0.2rem' }}>{r.external_title}</strong>
                      <div style={{ fontSize: '0.76rem', color: 'var(--text-3)' }}>
                        Reason: {r.match_reason || 'Ambiguous match'}
                        {r.candidate_bill_id ? ` · Candidate Bill ID: ${r.candidate_bill_id}` : ''}
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
                      <button
                        type="button"
                        disabled={busyId === r.id || r.status === 'approved_merge'}
                        onClick={() => handleResolve(r, 'approved_merge')}
                        className="btn btn-secondary"
                        style={{ padding: '0.35rem 0.7rem', fontSize: '0.76rem', color: 'var(--ok)' }}
                      >
                        <CheckCircle2 size={13} /> Approve Merge
                      </button>
                      <button
                        type="button"
                        disabled={busyId === r.id || r.status === 'created_new'}
                        onClick={() => handleResolve(r, 'created_new')}
                        className="btn btn-secondary"
                        style={{ padding: '0.35rem 0.7rem', fontSize: '0.76rem' }}
                      >
                        Keep Separate
                      </button>
                      <button
                        type="button"
                        disabled={busyId === r.id || r.status === 'ignored'}
                        onClick={() => handleResolve(r, 'ignored')}
                        className="btn btn-ghost"
                        style={{ padding: '0.35rem 0.7rem', fontSize: '0.76rem', color: 'var(--danger)' }}
                      >
                        <XCircle size={13} /> Reject
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Ingestion History Table */}
          <section className="card" style={{ padding: '1.35rem', overflowX: 'auto' }}>
            <h2 style={{ margin: '0 0 0.85rem', fontSize: '1.05rem' }}>Ingestion Run History ({history.length})</h2>
            {history.length === 0 ? (
              <p className="empty-state-text" style={{ margin: 0, fontSize: '0.86rem' }}>No ingestion runs logged yet.</p>
            ) : (
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.8rem' }}>
                <thead>
                  <tr style={{ textAlign: 'left', borderBottom: '1px solid var(--border)', color: 'var(--text-3)' }}>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Run</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Source</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Status</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Checked</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Created / Updated</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Versions</th>
                    <th style={{ padding: '0.5rem 0.6rem' }}>Started</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((run) => (
                    <tr key={run.id} style={{ borderBottom: '1px solid var(--border)' }}>
                      <td style={{ padding: '0.55rem 0.6rem', fontWeight: 600 }}>#{run.id} ({run.trigger_type})</td>
                      <td style={{ padding: '0.55rem 0.6rem' }}>{run.source}</td>
                      <td style={{ padding: '0.55rem 0.6rem' }}>
                        <span className={`badge ${run.status === 'completed' ? 'badge-emerald' : run.status === 'failed' ? 'badge-rose' : 'badge-amber'}`}>
                          {run.status}
                        </span>
                      </td>
                      <td style={{ padding: '0.55rem 0.6rem' }}>{run.bills_checked}</td>
                      <td style={{ padding: '0.55rem 0.6rem' }}>{run.bills_created} / {run.bills_updated}</td>
                      <td style={{ padding: '0.55rem 0.6rem' }}>{run.versions_created}</td>
                      <td style={{ padding: '0.55rem 0.6rem', color: 'var(--text-3)' }}>{fmtDateTime(run.started_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        </div>
      )}

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} />
    </div>
  )
}
