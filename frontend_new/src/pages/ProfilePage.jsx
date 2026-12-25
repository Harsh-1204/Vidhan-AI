import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import {
  User,
  LogOut,
  LogIn,
  BookOpen,
  Heart,
  Search,
  Bell,
  Clock,
  Save,
  Shield,
  RefreshCw,
} from 'lucide-react'
import {
  getUserAnalytics,
  getUserById,
  getUserHistory,
  getUserSearchHistory,
  updateUserProfile,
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

export default function ProfilePage() {
  const { user, signOut, updateAccount } = useUser()
  const isAuthenticated = Boolean(user && user.token && user.id)

  const [profile, setProfile] = useState(null)
  const [analytics, setAnalytics] = useState(null)
  const [history, setHistory] = useState([])
  const [searches, setSearches] = useState([])
  const [loading, setLoading] = useState(false)

  const [usernameInput, setUsernameInput] = useState('')
  const [fullNameInput, setFullNameInput] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [signInOpen, setSignInOpen] = useState(false)

  const loadAll = useCallback(async () => {
    if (!isAuthenticated) return
    setLoading(true)
    setError('')
    try {
      const [uRes, aRes, hRes, sRes] = await Promise.all([
        getUserById(user.id),
        getUserAnalytics(user.id),
        getUserHistory(user.id),
        getUserSearchHistory(user.id, 20),
      ])
      if (uRes?.success && uRes.user) {
        setProfile(uRes.user)
        setUsernameInput(uRes.user.username || '')
        setFullNameInput(uRes.user.full_name || '')
      }
      if (aRes?.success) setAnalytics(aRes.analytics)
      if (hRes?.success) setHistory(Array.isArray(hRes.history) ? hRes.history : [])
      if (sRes?.success) setSearches(Array.isArray(sRes.searches) ? sRes.searches : [])
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to load profile data.')
    } finally {
      setLoading(false)
    }
  }, [isAuthenticated, user?.id])

  useEffect(() => {
    loadAll()
  }, [loadAll])

  const handleSaveProfile = async (e) => {
    e.preventDefault()
    if (!isAuthenticated || saving) return
    setSaving(true)
    setError('')
    setSuccess('')
    try {
      const res = await updateUserProfile(user.id, {
        username: usernameInput.trim(),
        full_name: fullNameInput.trim(),
      })
      if (res?.success && res.user) {
        setProfile(res.user)
        updateAccount(res.user)
        setSuccess('Profile details updated.')
      } else {
        setError(res?.error || 'Could not update profile.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Update failed.')
    } finally {
      setSaving(false)
    }
  }

  const stats = analytics?.stats || {}

  return (
    <div className="container animate-fade-in" style={{ padding: '2.25rem 1.25rem', maxWidth: 980 }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', flexWrap: 'wrap', gap: '1rem', marginBottom: '1.5rem' }}>
        <div>
          <h1 className="page-title">👤 Profile &amp; Activity</h1>
          <p className="page-sub">Manage your VidhanAI account, reading history, and personal legislative analytics</p>
        </div>
        {isAuthenticated && (
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button type="button" onClick={loadAll} disabled={loading} className="btn btn-secondary" style={{ padding: '0.45rem 0.85rem', fontSize: '0.82rem' }}>
              <RefreshCw size={14} /> Refresh
            </button>
            <button type="button" onClick={signOut} className="btn btn-ghost" style={{ padding: '0.45rem 0.85rem', fontSize: '0.82rem', color: 'var(--danger)' }}>
              <LogOut size={14} /> Log out
            </button>
          </div>
        )}
      </header>

      {!isAuthenticated ? (
        <div className="card" style={{ padding: '1.8rem', textAlign: 'center' }}>
          <User size={28} color="var(--accent)" style={{ margin: '0 auto 0.65rem' }} />
          <h2 style={{ margin: '0 0 0.45rem', fontSize: '1.1rem' }}>Sign in to view your profile</h2>
          <p style={{ margin: '0 0 1.2rem', color: 'var(--text-2)', fontSize: '0.88rem' }}>
            Your profile, reading history, saved bills, and search history are protected by JWT authentication.
          </p>
          <button type="button" onClick={() => setSignInOpen(true)} className="btn btn-primary" style={{ padding: '0.65rem 1.35rem' }}>
            <LogIn size={16} /> Sign in / Sign up
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
          {success && (
            <div role="status" className="card" style={{ padding: '0.85rem 1.15rem', borderLeft: '3px solid var(--ok)', fontSize: '0.85rem' }}>
              {success}
            </div>
          )}
          {error && (
            <div role="alert" className="card" style={{ padding: '0.85rem 1.15rem', borderLeft: '3px solid var(--danger)', color: 'var(--danger)', fontSize: '0.85rem' }}>
              ⚠️ {error}
            </div>
          )}

          {/* Personal KPI summary */}
          <section style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(185px, 1fr))', gap: '0.85rem' }} aria-label="User activity summary">
            <div className="card" style={{ padding: '1.05rem 1.2rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: 'var(--text-3)', fontSize: '0.78rem' }}>
                <BookOpen size={15} color="var(--accent)" /> Bills Viewed
              </div>
              <div style={{ fontSize: '1.7rem', fontWeight: 800, marginTop: '0.25rem' }}>{stats.total_reads ?? history.length}</div>
            </div>
            <Link to="/favorites" className="card card-hover" style={{ padding: '1.05rem 1.2rem', textDecoration: 'none', color: 'inherit' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: 'var(--text-3)', fontSize: '0.78rem' }}>
                <Heart size={15} color="var(--danger)" /> Favorite Bills
              </div>
              <div style={{ fontSize: '1.7rem', fontWeight: 800, marginTop: '0.25rem' }}>{stats.favorites ?? 0}</div>
            </Link>
            <div className="card" style={{ padding: '1.05rem 1.2rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: 'var(--text-3)', fontSize: '0.78rem' }}>
                <Search size={15} color="var(--accent)" /> Search Queries
              </div>
              <div style={{ fontSize: '1.7rem', fontWeight: 800, marginTop: '0.25rem' }}>{stats.searches ?? searches.length}</div>
            </div>
            <Link to="/alerts" className="card card-hover" style={{ padding: '1.05rem 1.2rem', textDecoration: 'none', color: 'inherit' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: 'var(--text-3)', fontSize: '0.78rem' }}>
                <Bell size={15} color="var(--ok)" /> Tracked Alert Bills
              </div>
              <div style={{ fontSize: '1.7rem', fontWeight: 800, marginTop: '0.25rem' }}>{stats.tracked_bills ?? 0}</div>
            </Link>
          </section>

          {/* Profile Form + Account Metadata */}
          <section className="card" style={{ padding: '1.4rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.75rem', marginBottom: '1rem' }}>
              <h2 style={{ margin: 0, fontSize: '1.05rem' }}>Account Details</h2>
              <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
                {profile?.is_admin ? (
                  <span className="badge badge-vidhan" style={{ gap: '0.3rem' }}>
                    <Shield size={12} /> Administrator
                  </span>
                ) : (
                  <span className="badge badge-slate">Standard Member</span>
                )}
                <span className={`badge ${profile?.is_active !== false ? 'badge-emerald' : 'badge-rose'}`}>
                  {profile?.is_active !== false ? 'Active Account' : 'Inactive'}
                </span>
              </div>
            </div>

            <form onSubmit={handleSaveProfile} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: '1rem' }}>
              <div>
                <label htmlFor="pf-email" style={{ display: 'block', fontSize: '0.74rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
                  Email (Account Identifier)
                </label>
                <input id="pf-email" value={profile?.email || user.email || ''} readOnly className="input" style={{ opacity: 0.78, cursor: 'not-allowed' }} />
              </div>
              <div>
                <label htmlFor="pf-username" style={{ display: 'block', fontSize: '0.74rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
                  Username
                </label>
                <input
                  id="pf-username"
                  value={usernameInput}
                  onChange={(e) => setUsernameInput(e.target.value)}
                  minLength={3}
                  maxLength={80}
                  required
                  className="input"
                />
              </div>
              <div>
                <label htmlFor="pf-fullname" style={{ display: 'block', fontSize: '0.74rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
                  Full Name
                </label>
                <input
                  id="pf-fullname"
                  value={fullNameInput}
                  onChange={(e) => setFullNameInput(e.target.value)}
                  maxLength={200}
                  placeholder="Optional display name"
                  className="input"
                />
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', justifyContent: 'flex-end' }}>
                <button type="submit" disabled={saving} className="btn btn-primary" style={{ padding: '0.62rem 1.15rem' }}>
                  <Save size={15} /> {saving ? 'Saving…' : 'Save profile'}
                </button>
              </div>
            </form>

            <div style={{ display: 'flex', gap: '1.25rem', flexWrap: 'wrap', marginTop: '1rem', fontSize: '0.76rem', color: 'var(--text-3)' }}>
              <span>Created: {fmtDateTime(profile?.created_at)}</span>
              <span>Last login: {fmtDateTime(profile?.last_login)}</span>
            </div>
          </section>

          {/* Two-column: Reading History + Search History */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '1rem' }}>
            <section className="card" style={{ padding: '1.3rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.85rem' }}>
                <h2 style={{ margin: 0, fontSize: '1rem' }}>Recently Viewed Bills ({history.length})</h2>
                <Link to="/explore" style={{ fontSize: '0.78rem', color: 'var(--accent)', fontWeight: 600 }}>Explore all</Link>
              </div>
              {history.length === 0 ? (
                <p className="empty-state-text" style={{ margin: 0, fontSize: '0.85rem' }}>
                  No bill reading activity recorded yet. Open any bill on Explore to start tracking.
                </p>
              ) : (
                <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
                  {history.slice(0, 12).map((item, idx) => (
                    <li key={`${item.bill?.id}-${item.viewed_at}-${idx}`} style={{ padding: '0.65rem 0.8rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                      <Link to={`/explore?bill=${item.bill?.id}`} style={{ fontWeight: 600, fontSize: '0.85rem', color: 'var(--text-1)', textDecoration: 'none', display: 'block', marginBottom: '0.2rem' }}>
                        {item.bill?.title || 'Parliamentary Bill'}
                      </Link>
                      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', fontSize: '0.73rem', color: 'var(--text-3)' }}>
                        <span><Clock size={11} style={{ verticalAlign: 'middle' }} /> {fmtDateTime(item.viewed_at)}</span>
                        {item.bill?.ministry && <span>· {item.bill.ministry}</span>}
                        {item.time_spent_seconds > 0 && <span>· {item.time_spent_seconds}s</span>}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="card" style={{ padding: '1.3rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.85rem' }}>
                <h2 style={{ margin: 0, fontSize: '1rem' }}>Recent Search Queries ({searches.length})</h2>
                <Link to="/research" style={{ fontSize: '0.78rem', color: 'var(--accent)', fontWeight: 600 }}>Ask VidhanAI</Link>
              </div>
              {searches.length === 0 ? (
                <p className="empty-state-text" style={{ margin: 0, fontSize: '0.85rem' }}>
                  No search history logged for your account yet.
                </p>
              ) : (
                <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
                  {searches.slice(0, 12).map((s, idx) => (
                    <li key={`${s.keyword}-${s.timestamp}-${idx}`} style={{ padding: '0.6rem 0.8rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                      <div style={{ fontWeight: 600, fontSize: '0.84rem', color: 'var(--text-1)' }}>{s.keyword}</div>
                      <div style={{ fontSize: '0.73rem', color: 'var(--text-3)', marginTop: '0.15rem' }}>
                        {s.results_count ?? 0} match(es) · {fmtDateTime(s.timestamp)}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>
      )}

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} />
    </div>
  )
}
