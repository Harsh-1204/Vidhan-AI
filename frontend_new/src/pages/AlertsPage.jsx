import { useState, useEffect, useCallback, useMemo } from 'react'
import {
  Bell,
  CheckCircle,
  X,
  RefreshCw,
  LogIn,
  ExternalLink,
  Clock,
  MailCheck,
  AlertTriangle,
  Trash2,
} from 'lucide-react'
import {
  fetchAllBills,
  getMySubscriptions,
  markNotificationFailed,
  markNotificationSent,
  retryNotification,
  subscribeToAlerts,
  unsubscribeFromAlerts,
} from '../services/api'
import { useUser } from '../context/UserContext'
import BillPicker from '../components/BillPicker'
import SignInModal from '../components/SignInModal'
import { buildFilterOptions } from '../utils/billFilters'

const BASE_MINISTRIES = [
  'Finance', 'Home Affairs', 'Law and Justice',
  'Electronics and Information Technology', 'Health and Family Welfare',
  'Agriculture and Farmers Welfare', 'Education', 'Defence',
  'Commerce and Industry', 'Railways', 'Road Transport and Highways',
  'Civil Aviation', 'Environment, Forests and Climate Change',
  'Housing and Urban Affairs', 'Rural Development',
]

const KEYWORD_SUGGESTIONS = ['tax', 'gaming', 'data protection', 'telecom', 'health', 'education', 'criminal law', 'environment']
const FREQUENCIES = [
  { value: 'instant', label: 'Instant', hint: 'Email as soon as a matching bill appears' },
  { value: 'daily', label: 'Daily digest', hint: 'Grouped digest once per day with all updates' },
  { value: 'weekly', label: 'Weekly digest', hint: 'Grouped digest once per week with all updates' },
]

const TYPE_LABELS = {
  welcome: 'Welcome',
  new_bill: 'New Bill',
  status_update: 'Status Update',
  amendment_update: 'Amendment',
  daily_digest: 'Daily Digest',
  weekly_digest: 'Weekly Digest',
}

const labelStyle = {
  display: 'block',
  fontSize: '0.72rem',
  fontWeight: 600,
  color: 'var(--text-2)',
  textTransform: 'uppercase',
  letterSpacing: '0.06em',
  marginBottom: '0.4rem',
}

function fmtDateTime(iso) {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })
  } catch {
    return String(iso)
  }
}

export default function AlertsPage() {
  const { user } = useUser()
  const [mode, setMode] = useState('category')
  const [bills, setBills] = useState([])
  const [selectedBill, setSelectedBill] = useState('')
  const [keywords, setKeywords] = useState([])
  const [keywordInput, setKeywordInput] = useState('')
  const [ministries, setMinistries] = useState([])
  const [frequency, setFrequency] = useState('instant')
  const [loading, setLoading] = useState(false)
  const [billsLoading, setBillsLoading] = useState(true)
  const [error, setError] = useState(null)
  const [success, setSuccess] = useState(null)

  const [signInOpen, setSignInOpen] = useState(false)
  const [subsLoading, setSubsLoading] = useState(false)
  const [subscriptions, setSubscriptions] = useState([])
  const [actionBusy, setActionBusy] = useState('')
  const [historyFilter, setHistoryFilter] = useState('all')

  const email = user?.email || ''
  const isAuthenticated = Boolean(user && user.token)

  useEffect(() => {
    let cancelled = false
    fetchAllBills(100)
      .then((data) => { if (!cancelled && data?.success) setBills(data.bills || []) })
      .catch(() => {})
      .finally(() => { if (!cancelled) setBillsLoading(false) })
    return () => { cancelled = true }
  }, [])

  const ministrySuggestions = useMemo(() => {
    const { ministryOptions } = buildFilterOptions(bills)
    const seen = new Set()
    const merged = []
    for (const label of [...BASE_MINISTRIES, ...ministryOptions.map((o) => o.label)]) {
      const k = label.trim().toLowerCase()
      if (k && !seen.has(k)) {
        seen.add(k)
        merged.push(label.trim())
      }
    }
    return merged
  }, [bills])

  const loadSubscriptions = useCallback(async () => {
    if (!isAuthenticated) {
      setSubscriptions([])
      return
    }
    setSubsLoading(true)
    try {
      const data = await getMySubscriptions()
      if (data?.success) {
        const list = data.subscriptions || []
        setSubscriptions(list)
        if (list[0]?.email_frequency) {
          setFrequency(list[0].email_frequency)
        }
      }
    } catch (err) {
      if (err?.response?.status === 401) setSubscriptions([])
    } finally {
      setSubsLoading(false)
    }
  }, [isAuthenticated])

  useEffect(() => {
    loadSubscriptions()
  }, [loadSubscriptions])

  const addKeyword = (kw) => {
    const v = kw.trim().toLowerCase()
    if (v && !keywords.includes(v)) setKeywords((k) => [...k, v])
    setKeywordInput('')
  }
  const removeKeyword = (k) => setKeywords((prev) => prev.filter((x) => x !== k))
  const toggleMinistry = (m) => {
    setMinistries((prev) => (prev.includes(m) ? prev.filter((x) => x !== m) : [...prev, m]))
  }

  const sub = subscriptions[0] || null

  const isValid =
    isAuthenticated &&
    /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()) &&
    (mode === 'bill' ? Boolean(selectedBill) : (keywords.length > 0 || ministries.length > 0 || Boolean(sub)))

  const handleSubscribe = async (e) => {
    e.preventDefault()
    if (!isValid || loading) return
    setLoading(true)
    setError(null)
    setSuccess(null)
    try {
      const data = await subscribeToAlerts({
        email: email.trim(),
        specificBills: mode === 'bill' ? [selectedBill] : [],
        keywords: mode === 'category' ? keywords : undefined,
        ministries: mode === 'category' ? ministries : undefined,
        replaceTopics: mode === 'category',
        frequency,
      })
      if (data.success) {
        const n = (data.welcome_alerts || []).length
        const m = (data.recent_matches || []).length
        const { delivered } = n > 0 || m > 0 ? await triggerWelcomeEmail(data) : { delivered: false }
        setSuccess({
          billTracked: n > 0,
          message:
            n > 0
              ? `Tracking "${data.welcome_alerts[0].bill_title}". ${delivered ? 'A welcome email with its summary is on the way to ' + email.trim() + '.' : 'Welcome email is queued as Pending (retry anytime below).'}`
              : mode === 'bill'
                ? 'You are already tracking this bill — status and amendment alerts stay active.'
                : m > 0
                  ? `Subscribed! ${delivered ? `A welcome email with ${m} recent matching bills is on the way to ${email.trim()}.` : 'Could not reach the mail service for the welcome email.'} Frequency set to ${frequency}.`
                  : `Preferences saved (${frequency} alerts).`,
        })
        if (mode === 'bill') setSelectedBill('')
        await loadSubscriptions()
      } else {
        setError(data.error || 'Subscription failed')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Request failed — is the backend running?')
    } finally {
      setLoading(false)
    }
  }

  const handleUnsubscribe = async () => {
    if (!isAuthenticated || actionBusy) return
    setActionBusy('unsub')
    setError(null)
    setSuccess(null)
    try {
      const data = await unsubscribeFromAlerts(email)
      if (data?.success) {
        setSuccess({ billTracked: false, message: 'Alerts paused. Historical notification records have been preserved.' })
        await loadSubscriptions()
      } else {
        setError(data?.error || 'Could not unsubscribe.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Unsubscribe failed.')
    } finally {
      setActionBusy('')
    }
  }

  const handleUntrackBill = async (bill) => {
    if (!isAuthenticated || actionBusy) return
    setActionBusy(`untrack-${bill.id}`)
    setError(null)
    setSuccess(null)
    try {
      const data = await unsubscribeFromAlerts(email, bill.id)
      if (data?.success) {
        setSuccess({ billTracked: false, message: `Stopped tracking "${bill.title}". Existing delivery history preserved.` })
        await loadSubscriptions()
      } else {
        setError(data?.error || 'Could not remove bill.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Could not remove tracked bill.')
    } finally {
      setActionBusy('')
    }
  }

  const handleRetryNotification = async (notif) => {
    if (!isAuthenticated || actionBusy) return
    setActionBusy(`retry-${notif.id}`)
    setError(null)
    setSuccess(null)
    try {
      const data = await retryNotification(notif.id)
      if (data?.already_sent) {
        setSuccess({ billTracked: true, message: `Notification for "${notif.bill_title}" is already marked delivered.` })
        await loadSubscriptions()
        return
      }
      if (!data?.success) {
        setError(data?.error || 'Retry failed.')
        return
      }
      const { delivered, reason } = await triggerWelcomeEmail(data)
      if (delivered) {
        setSuccess({ billTracked: true, message: `Email delivered for "${notif.bill_title}".` })
      } else {
        await markNotificationFailed(notif.id, reason || 'Mail webhook offline or delivery failed').catch(() => {})
        setError(`Retry could not deliver email for "${notif.bill_title}" — marked Failed (${reason || 'n8n offline'}).`)
      }
      await loadSubscriptions()
    } catch (err) {
      const msg = err?.response?.data?.error || err?.message || 'Retry failed.'
      await markNotificationFailed(notif.id, msg).catch(() => {})
      setError(msg)
      await loadSubscriptions()
    } finally {
      setActionBusy('')
    }
  }

  const notifications = useMemo(() => sub?.notifications || [], [sub])
  const statusCounts = useMemo(() => {
    const counts = { all: notifications.length, sent: 0, pending: 0, failed: 0 }
    for (const n of notifications) {
      const st = n.delivery_status || (n.email_sent ? 'sent' : 'pending')
      if (st === 'sent') counts.sent += 1
      else if (st === 'failed') counts.failed += 1
      else counts.pending += 1
    }
    return counts
  }, [notifications])

  const filteredNotifications = useMemo(() => {
    if (historyFilter === 'all') return notifications
    return notifications.filter((n) => (n.delivery_status || (n.email_sent ? 'sent' : 'pending')) === historyFilter)
  }, [notifications, historyFilter])

  return (
    <div className="container animate-fade-in" style={{ padding: '2.25rem 1.25rem', maxWidth: 840 }}>
      <header style={{ marginBottom: '1.5rem' }}>
        <h1 className="page-title">🔔 Alerts</h1>
        <p className="page-sub">Get an email when bills you care about appear, change status, or receive amendments · powered by n8n + Gmail</p>
      </header>

      {!isAuthenticated ? (
        <div className="card" style={{ padding: '1.6rem', textAlign: 'center' }}>
          <h2 style={{ margin: '0 0 0.45rem', fontSize: '1.1rem' }}>Sign in to manage your bill alerts</h2>
          <p style={{ margin: '0 0 1.2rem', color: 'var(--text-2)', fontSize: '0.88rem' }}>
            {user
              ? `Please re-authenticate ${user.email} to access your private subscriptions and notification history.`
              : 'Subscriptions and delivery logs are private to your VidhanAI account.'}
          </p>
          <button type="button" onClick={() => setSignInOpen(true)} className="btn btn-primary" style={{ padding: '0.65rem 1.35rem' }}>
            <LogIn size={16} /> {user ? 'Refresh session' : 'Sign in / Sign up'}
          </button>
        </div>
      ) : (
        <>
          {success && (
            <div role="status" className="card animate-fade-in" style={{ padding: '1.1rem 1.25rem', marginBottom: '1.1rem', borderLeft: '3px solid var(--ok)' }}>
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: '0.75rem' }}>
                <CheckCircle size={18} color="var(--ok)" />
                <div style={{ flex: 1 }}>
                  <strong style={{ color: 'var(--ok)', fontSize: '0.88rem' }}>{success.billTracked ? 'Bill tracker active' : 'Subscription updated'}</strong>
                  <p style={{ margin: '0.25rem 0 0', color: 'var(--text-1)', fontSize: '0.86rem', lineHeight: 1.55 }}>{success.message}</p>
                </div>
                <button type="button" onClick={() => setSuccess(null)} aria-label="Dismiss" style={{ background: 'none', border: 'none', color: 'var(--text-3)', cursor: 'pointer' }}>
                  <X size={15} />
                </button>
              </div>
            </div>
          )}
          {error && (
            <div role="alert" className="card" style={{ padding: '0.9rem 1.25rem', marginBottom: '1.1rem', borderLeft: '3px solid var(--danger)' }}>
              <p style={{ margin: 0, color: 'var(--danger)', fontSize: '0.86rem' }}>⚠️ {error}</p>
            </div>
          )}

          <form onSubmit={handleSubscribe} className="card" style={{ padding: '1.5rem', marginBottom: '1.5rem' }}>
            {/* Mode tabs */}
            <div role="tablist" aria-label="Subscription type" style={{ display: 'flex', gap: '0.5rem', marginBottom: '1.25rem' }}>
              {[
                { id: 'bill', label: `🎯 Track a specific bill (${bills.length || '…'})` },
                { id: 'category', label: '🗂️ Follow a topic' },
              ].map((t) => (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={mode === t.id}
                  onClick={() => setMode(t.id)}
                  className={mode === t.id ? 'btn btn-primary' : 'btn btn-secondary'}
                >
                  {t.label}
                </button>
              ))}
            </div>

            {/* Signed-in account email */}
            <label htmlFor="al-email" style={labelStyle}>Account email</label>
            <input
              id="al-email"
              type="email"
              readOnly
              value={email}
              className="input"
              style={{ opacity: 0.85, cursor: 'not-allowed' }}
            />

            {/* Bill mode */}
            {mode === 'bill' && (
              <div className="animate-fade-in" style={{ marginTop: '1.25rem' }}>
                <label style={labelStyle}>Bill to track</label>
                <BillPicker bills={bills} value={selectedBill} onChange={setSelectedBill} loading={billsLoading} idPrefix="al" />
                <p style={{ margin: '0.55rem 0 0', color: 'var(--text-3)', fontSize: '0.76rem' }}>
                  Welcome email includes the AI summary; you&apos;ll get status-change and amendment alerts automatically.
                </p>
              </div>
            )}

            {/* Category mode */}
            {mode === 'category' && (
              <div className="animate-fade-in" style={{ marginTop: '1.25rem' }}>
                <label htmlFor="al-kw" style={labelStyle}>Keywords</label>
                {keywords.length > 0 && (
                  <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
                    {keywords.map((k) => (
                      <span key={k} className="badge badge-vidhan" style={{ fontSize: '0.78rem', padding: '0.3rem 0.7rem' }}>
                        {k}
                        <button type="button" onClick={() => removeKeyword(k)} aria-label={`Remove ${k}`} style={{ background: 'none', border: 'none', color: 'var(--accent-3)', cursor: 'pointer', marginLeft: '0.3rem' }}>✕</button>
                      </span>
                    ))}
                  </div>
                )}
                <input
                  id="al-kw"
                  value={keywordInput}
                  onChange={(e) => setKeywordInput(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addKeyword(keywordInput) } }}
                  placeholder="Type a keyword and press Enter…"
                  className="input"
                />
                <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginTop: '0.6rem' }}>
                  {KEYWORD_SUGGESTIONS.filter((s) => !keywords.includes(s)).map((s) => (
                    <button key={s} type="button" onClick={() => addKeyword(s)} className="chip">{s}</button>
                  ))}
                </div>

                <label style={{ ...labelStyle, marginTop: '1.1rem' }}>Ministries ({ministrySuggestions.length} available)</label>
                <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                  {ministrySuggestions.map((m) => (
                    <button
                      key={m}
                      type="button"
                      onClick={() => toggleMinistry(m)}
                      aria-pressed={ministries.includes(m)}
                      className="chip"
                      style={ministries.includes(m) ? { background: 'var(--accent-soft)', borderColor: 'rgba(99,102,241,.5)', color: 'var(--accent-3)' } : undefined}
                    >
                      {m}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Frequency */}
            <fieldset style={{ border: 'none', padding: 0, margin: '1.25rem 0 0' }}>
              <legend style={{ ...labelStyle, padding: 0 }}>Email frequency</legend>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '0.6rem' }}>
                {FREQUENCIES.map((f) => (
                  <label
                    key={f.value}
                    className="card card-hover"
                    style={{
                      display: 'block', padding: '0.8rem 0.9rem', cursor: 'pointer',
                      borderColor: frequency === f.value ? 'rgba(99,102,241,.5)' : 'var(--border)',
                      background: frequency === f.value ? 'var(--accent-soft)' : 'var(--surface-2)',
                    }}
                  >
                    <input
                      type="radio"
                      name="frequency"
                      value={f.value}
                      checked={frequency === f.value}
                      onChange={() => setFrequency(f.value)}
                      style={{ width: 13, height: 13, accentColor: '#6366f1', marginRight: '0.4rem' }}
                    />
                    <strong style={{ fontSize: '0.84rem' }}>{f.label}</strong>
                    <div style={{ color: 'var(--text-3)', fontSize: '0.7rem', marginTop: '0.25rem', marginLeft: '1.3rem' }}>{f.hint}</div>
                  </label>
                ))}
              </div>
            </fieldset>

            <button type="submit" disabled={!isValid || loading} className="btn btn-primary" style={{ marginTop: '1.4rem', padding: '0.7rem 1.5rem' }}>
              {loading ? <><span className="spinner-ring" /> Saving…</> : <><Bell size={15} /> {sub && !sub.is_active ? 'Reactivate & save alerts' : 'Subscribe / save alerts'}</>}
            </button>
          </form>

          {/* Active Subscriptions & Notification Delivery Status */}
          <section className="card" style={{ padding: '1.5rem' }} aria-label="Your active alerts and delivery status">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
              <div>
                <h2 style={{ margin: 0, fontSize: '1.05rem' }}>Your Active Alerts &amp; Delivery History</h2>
                <p style={{ margin: '0.2rem 0 0', fontSize: '0.78rem', color: 'var(--text-3)' }}>
                  Only showing subscriptions &amp; delivery logs for {email}
                </p>
              </div>
              <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                <button type="button" onClick={loadSubscriptions} disabled={subsLoading} className="btn btn-secondary" style={{ padding: '0.4rem 0.8rem', fontSize: '0.78rem' }}>
                  <RefreshCw size={13} /> Refresh
                </button>
                {sub?.is_active && (
                  <button
                    type="button"
                    onClick={handleUnsubscribe}
                    disabled={actionBusy === 'unsub'}
                    className="btn btn-ghost"
                    style={{ padding: '0.4rem 0.8rem', fontSize: '0.78rem', color: 'var(--danger)' }}
                  >
                    {actionBusy === 'unsub' ? 'Unsubscribing…' : 'Unsubscribe all'}
                  </button>
                )}
              </div>
            </div>

            {subsLoading && !sub ? (
              <p className="empty-state-text" style={{ margin: 0 }}>Loading your subscriptions…</p>
            ) : !sub ? (
              <p className="empty-state-text" style={{ margin: 0 }}>You have no subscriptions yet. Track a bill or topic above.</p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '1.15rem' }}>
                {/* Status + frequency + last notified */}
                <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
                  <span className={`badge ${sub.is_active ? 'badge-emerald' : 'badge-rose'}`}>
                    {sub.is_active ? 'Active' : 'Paused / Unsubscribed'}
                  </span>
                  <span className="badge badge-vidhan">{sub.email_frequency}</span>
                  <span className="badge badge-slate">Last notified: {fmtDateTime(sub.last_notified)}</span>
                </div>

                {/* Keywords & Ministries */}
                {(sub.keywords?.length > 0 || sub.ministries?.length > 0) && (
                  <div>
                    <div style={labelStyle}>Topics followed</div>
                    <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                      {(sub.keywords || []).map((k) => (
                        <span key={`kw-${k}`} className="chip">{k}</span>
                      ))}
                      {(sub.ministries || []).map((m) => (
                        <span key={`min-${m}`} className="badge badge-slate">🏛️ {m}</span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Tracked Bills */}
                <div>
                  <div style={labelStyle}>Tracked bills ({sub.tracked_bills?.length || 0})</div>
                  {!sub.tracked_bills || sub.tracked_bills.length === 0 ? (
                    <p style={{ margin: 0, fontSize: '0.82rem', color: 'var(--text-3)' }}>None yet.</p>
                  ) : (
                    <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
                      {sub.tracked_bills.map((b) => (
                        <li key={b.id} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.6rem', padding: '0.55rem 0.75rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                          <div style={{ minWidth: 0 }}>
                            <strong style={{ fontSize: '0.85rem', display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{b.title}</strong>
                            <span style={{ fontSize: '0.73rem', color: 'var(--text-3)' }}>{b.ministry || 'Parliament'}</span>
                          </div>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', flexShrink: 0 }}>
                            <span className="badge badge-vidhan">{b.status || 'Unknown'}</span>
                            {b.url && (
                              <a href={b.url} target="_blank" rel="noopener noreferrer" className="btn btn-ghost" style={{ padding: '0.25rem 0.45rem', fontSize: '0.72rem' }} aria-label={`Open ${b.title} on PRS`}>
                                <ExternalLink size={12} />
                              </a>
                            )}
                            <button
                              type="button"
                              disabled={actionBusy === `untrack-${b.id}`}
                              onClick={() => handleUntrackBill(b)}
                              className="btn btn-ghost"
                              style={{ padding: '0.25rem 0.45rem', fontSize: '0.72rem', color: 'var(--danger)' }}
                              aria-label={`Untrack ${b.title}`}
                              title="Stop tracking this bill"
                            >
                              <Trash2 size={12} />
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {/* Notification Delivery Log */}
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
                    <div style={{ ...labelStyle, marginBottom: 0 }}>Notification history ({notifications.length})</div>
                    <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                      {[
                        { id: 'all', label: `All (${statusCounts.all})` },
                        { id: 'sent', label: `Delivered (${statusCounts.sent})` },
                        { id: 'pending', label: `Pending (${statusCounts.pending})` },
                        { id: 'failed', label: `Failed (${statusCounts.failed})` },
                      ].map((tab) => (
                        <button
                          key={tab.id}
                          type="button"
                          onClick={() => setHistoryFilter(tab.id)}
                          className="chip"
                          style={historyFilter === tab.id ? { background: 'var(--accent-soft)', borderColor: 'rgba(99,102,241,.5)', color: 'var(--accent-3)', fontWeight: 600 } : undefined}
                        >
                          {tab.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  {filteredNotifications.length === 0 ? (
                    <p style={{ margin: 0, fontSize: '0.82rem', color: 'var(--text-3)' }}>
                      {notifications.length === 0 ? 'No notifications queued yet.' : `No ${historyFilter} notifications.`}
                    </p>
                  ) : (
                    <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                      {filteredNotifications.map((n) => {
                        const status = n.delivery_status || (n.email_sent ? 'sent' : 'pending')
                        const ntype = TYPE_LABELS[n.notification_type] || n.notification_type || 'Alert'
                        return (
                          <li key={n.id} style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: '0.75rem', flexWrap: 'wrap', padding: '0.7rem 0.85rem', borderRadius: 10, background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                            <div style={{ minWidth: 0, flex: 1 }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap', marginBottom: '0.2rem' }}>
                                <strong style={{ fontSize: '0.84rem' }}>{n.bill_title}</strong>
                                <span className="badge badge-slate" style={{ fontSize: '0.68rem' }}>{ntype}</span>
                                {n.bill_status && <span className="badge badge-vidhan" style={{ fontSize: '0.68rem' }}>{n.bill_status}</span>}
                              </div>
                              <div style={{ fontSize: '0.73rem', color: 'var(--text-3)' }}>
                                {n.email_sent
                                  ? `Delivered ${fmtDateTime(n.email_sent_at)}`
                                  : `Queued ${fmtDateTime(n.created_at)}`}
                                {n.last_attempt_at && !n.email_sent ? ` · Last attempt ${fmtDateTime(n.last_attempt_at)}` : ''}
                                {n.retry_count > 0 ? ` · Retries: ${n.retry_count}` : ''}
                                {n.matched_keywords?.length ? ` · ${n.matched_keywords.join(', ')}` : ''}
                              </div>
                              {status === 'failed' && n.delivery_error && (
                                <div style={{ marginTop: '0.35rem', fontSize: '0.74rem', color: 'var(--danger)' }}>
                                  Error: {n.delivery_error}
                                </div>
                              )}
                            </div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexShrink: 0 }}>
                              {status === 'sent' ? (
                                <span className="badge badge-emerald" style={{ gap: '0.3rem' }}>
                                  <MailCheck size={12} /> Delivered
                                </span>
                              ) : (
                                <>
                                  <span className={`badge ${status === 'failed' ? 'badge-rose' : 'badge-amber'}`} style={{ gap: '0.3rem' }}>
                                    {status === 'failed' ? <AlertTriangle size={12} /> : <Clock size={12} />}
                                    {status === 'failed' ? 'Failed' : 'Pending'}
                                  </span>
                                  <button
                                    type="button"
                                    disabled={actionBusy === `retry-${n.id}`}
                                    onClick={() => handleRetryNotification(n)}
                                    className="btn btn-secondary"
                                    style={{ padding: '0.3rem 0.65rem', fontSize: '0.74rem' }}
                                  >
                                    {actionBusy === `retry-${n.id}` ? 'Retrying…' : 'Retry delivery'}
                                  </button>
                                </>
                              )}
                            </div>
                          </li>
                        )
                      })}
                    </ul>
                  )}
                </div>
              </div>
            )}
          </section>
        </>
      )}

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} initialEmail={user?.email || ''} />
    </div>
  )
}

// n8n welcome-email webhook. Override at build time with VITE_N8N_WEBHOOK_URL.
const N8N_WEBHOOK_URL = import.meta.env.VITE_N8N_WEBHOOK_URL || 'http://localhost:5678/webhook/vidhanai-welcome-email'

// Fire-and-forget: the subscription is already saved when this runs, so an
// unreachable n8n must never crash subscription creation.
async function triggerWelcomeEmail(subscribeResponse) {
  try {
    const res = await fetch(N8N_WEBHOOK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(subscribeResponse),
    })
    if (!res.ok) {
      return { delivered: false, markedSent: false, reason: `Webhook HTTP ${res.status}` }
    }
    let payload = {}
    try { payload = await res.json() } catch { /* empty */ }
    const delivered = payload?.delivered === true || payload?.success === true || Array.isArray(payload?.accepted)
    let markedSent = payload?.marked_sent === true || payload?.success === true
    if (delivered && !markedSent) {
      const ids = (subscribeResponse.welcome_alerts || []).map((a) => a.notification_id).filter(Boolean)
      for (const nid of ids) {
        try { await markNotificationSent(nid); markedSent = true } catch { /* ignore */ }
      }
    }
    return {
      delivered,
      markedSent,
      reason: delivered ? null : (payload?.error || 'Mail relay did not confirm delivery'),
    }
  } catch (err) {
    return { delivered: false, markedSent: false, reason: err?.message || 'n8n service unreachable' }
  }
}
