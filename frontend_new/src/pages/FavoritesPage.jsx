import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import { Heart, Trash2, ExternalLink, ArrowRight, LogIn, RefreshCw } from 'lucide-react'
import { getUserFavorites, removeFavorite } from '../services/api'
import { useUser } from '../context/UserContext'
import SignInModal from '../components/SignInModal'

function fmtDate(iso) {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
  } catch {
    return String(iso)
  }
}

export default function FavoritesPage() {
  const { user } = useUser()
  const isAuthenticated = Boolean(user && user.token && user.id)
  const [favorites, setFavorites] = useState([])
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [signInOpen, setSignInOpen] = useState(false)

  const loadFavorites = useCallback(async () => {
    if (!isAuthenticated) {
      setFavorites([])
      return
    }
    setLoading(true)
    setError('')
    try {
      const data = await getUserFavorites(user.id)
      if (data?.success) {
        setFavorites(Array.isArray(data.favorites) ? data.favorites : [])
      } else {
        setError(data?.error || 'Could not load favorites.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to load saved favorites.')
    } finally {
      setLoading(false)
    }
  }, [isAuthenticated, user?.id])

  useEffect(() => {
    loadFavorites()
  }, [loadFavorites])

  const handleRemove = async (fav) => {
    if (!isAuthenticated || busyId) return
    setBusyId(fav.favorite_id)
    setError('')
    setNotice('')
    try {
      const res = await removeFavorite(fav.favorite_id)
      if (res?.success) {
        setFavorites((prev) => prev.filter((item) => item.favorite_id !== fav.favorite_id))
        setNotice(`Removed "${fav.bill?.title || 'bill'}" from favorites.`)
      } else {
        setError(res?.error || 'Failed to remove favorite.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Failed to remove favorite.')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="container animate-fade-in" style={{ padding: '2.25rem 1.25rem', maxWidth: 920 }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', flexWrap: 'wrap', gap: '1rem', marginBottom: '1.5rem' }}>
        <div>
          <h1 className="page-title">❤️ Saved Favorites</h1>
          <p className="page-sub">Your bookmarked Indian parliamentary bills, persisted to your VidhanAI account</p>
        </div>
        {isAuthenticated && (
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button type="button" onClick={loadFavorites} disabled={loading} className="btn btn-secondary" style={{ padding: '0.45rem 0.9rem', fontSize: '0.82rem' }}>
              <RefreshCw size={14} /> Refresh
            </button>
            <Link to="/explore" className="btn btn-primary" style={{ padding: '0.45rem 0.95rem', fontSize: '0.82rem' }}>
              Browse Bills <ArrowRight size={14} />
            </Link>
          </div>
        )}
      </header>

      {!isAuthenticated ? (
        <div className="card" style={{ padding: '1.8rem', textAlign: 'center' }}>
          <Heart size={28} color="var(--accent)" style={{ margin: '0 auto 0.65rem' }} />
          <h2 style={{ margin: '0 0 0.45rem', fontSize: '1.1rem' }}>Sign in to view your saved bills</h2>
          <p style={{ margin: '0 0 1.2rem', color: 'var(--text-2)', fontSize: '0.88rem' }}>
            Bookmarked bills sync securely across logins and page refreshes.
          </p>
          <button type="button" onClick={() => setSignInOpen(true)} className="btn btn-primary" style={{ padding: '0.65rem 1.35rem' }}>
            <LogIn size={16} /> Sign in / Sign up
          </button>
        </div>
      ) : (
        <>
          {notice && (
            <div role="status" className="card" style={{ padding: '0.8rem 1.1rem', marginBottom: '1rem', borderLeft: '3px solid var(--ok)', fontSize: '0.85rem' }}>
              {notice}
            </div>
          )}
          {error && (
            <div role="alert" className="card" style={{ padding: '0.8rem 1.1rem', marginBottom: '1rem', borderLeft: '3px solid var(--danger)', color: 'var(--danger)', fontSize: '0.85rem' }}>
              ⚠️ {error}
            </div>
          )}

          {loading ? (
            <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-3)' }}>
              Loading saved bills…
            </div>
          ) : favorites.length === 0 ? (
            <div className="card" style={{ padding: '2.2rem', textAlign: 'center' }}>
              <p className="empty-state-text" style={{ marginBottom: '1rem' }}>
                You haven&apos;t saved any favorite bills yet.
              </p>
              <Link to="/explore" className="btn btn-primary">
                Explore Parliamentary Bills <ArrowRight size={15} />
              </Link>
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
              {favorites.map((fav) => {
                const b = fav.bill || {}
                return (
                  <article key={fav.favorite_id} className="card card-hover" style={{ padding: '1.1rem 1.25rem', display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '1rem', flexWrap: 'wrap' }}>
                    <div style={{ flex: 1, minWidth: 240 }}>
                      <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.45rem' }}>
                        {b.ministry && <span className="badge badge-slate">🏛️ {b.ministry}</span>}
                        {b.status && <span className="badge badge-vidhan">{b.status}</span>}
                        <span className="badge badge-slate">Saved {fmtDate(fav.added_at)}</span>
                      </div>
                      <h2 style={{ margin: '0 0 0.35rem', fontSize: '1.02rem', fontWeight: 700, color: 'var(--text-1)' }}>
                        {b.title}
                      </h2>
                      {fav.notes && (
                        <p style={{ margin: '0.2rem 0 0', fontSize: '0.83rem', color: 'var(--text-2)' }}>
                          Note: {fav.notes}
                        </p>
                      )}
                    </div>
                    <div style={{ display: 'flex', gap: '0.45rem', alignItems: 'center', flexWrap: 'wrap' }}>
                      <Link
                        to={`/explore?bill=${b.id}`}
                        className="btn btn-primary"
                        style={{ padding: '0.45rem 0.85rem', fontSize: '0.8rem' }}
                      >
                        Open Bill Details
                      </Link>
                      {b.url && (
                        <a
                          href={b.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="btn btn-secondary"
                          style={{ padding: '0.45rem 0.75rem', fontSize: '0.8rem' }}
                          aria-label={`Open ${b.title} on PRS`}
                        >
                          <ExternalLink size={13} /> PRS
                        </a>
                      )}
                      <button
                        type="button"
                        disabled={busyId === fav.favorite_id}
                        onClick={() => handleRemove(fav)}
                        className="btn btn-ghost"
                        style={{ padding: '0.45rem 0.75rem', fontSize: '0.8rem', color: 'var(--danger)' }}
                        aria-label={`Remove ${b.title} from favorites`}
                      >
                        <Trash2 size={14} /> {busyId === fav.favorite_id ? 'Removing…' : 'Remove'}
                      </button>
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </>
      )}

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} />
    </div>
  )
}
