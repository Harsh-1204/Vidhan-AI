import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { X, Bell, ExternalLink, ShieldCheck, Cpu, CalendarDays, History, FileDiff, FileText, Newspaper, Activity } from 'lucide-react'
import { getBillAmendments, getBillById, getBillNews, getBillSummary, getBillVersions, markNotificationSent, subscribeToAlerts } from '../services/api'
import { useUser } from '../context/UserContext'
import SignInModal from './SignInModal'

const FREQUENCIES = [
  { value: 'instant', label: 'Instant' },
  { value: 'daily', label: 'Daily digest' },
  { value: 'weekly', label: 'Weekly digest' },
]

// n8n welcome-email webhook (same wiring as AlertsPage).
const N8N_WEBHOOK_URL = import.meta.env.VITE_N8N_WEBHOOK_URL || 'http://localhost:5678/webhook/vidhanai-welcome-email'

async function triggerWelcomeEmail(subscribeResponse) {
  try {
    const res = await fetch(N8N_WEBHOOK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(subscribeResponse),
    })
    if (!res.ok) return { delivered: false, markedSent: false }
    let payload = {}
    try { payload = await res.json() } catch { /* empty */ }
    const delivered = payload?.delivered === true || payload?.success === true || Array.isArray(payload?.accepted)
    let markedSent = payload?.marked_sent === true || payload?.success === true
    // Safe fallback if email succeeded in n8n but n8n->Flask callback failed
    if (delivered && !markedSent) {
      const ids = (subscribeResponse.welcome_alerts || []).map((a) => a.notification_id).filter(Boolean)
      for (const nid of ids) {
        try { await markNotificationSent(nid); markedSent = true } catch { /* ignore */ }
      }
    }
    return { delivered, markedSent }
  } catch {
    return { delivered: false, markedSent: false }
  }
}

// Slide-over panel showing one bill's AI summary (markdown-rendered) plus a
// "Get alerts for this bill" control that subscribes with the profile email.
export default function BillSummaryPanel({ bill, onClose }) {
  const { user } = useUser()
  const [summary, setSummary] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [billDetail, setBillDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(true)
  const [detailError, setDetailError] = useState('')
  const [versionsData, setVersionsData] = useState(null)
  const [amendmentsData, setAmendmentsData] = useState(null)
  const [newsData, setNewsData] = useState([])
  const [newsLoading, setNewsLoading] = useState(true)
  const [newsError, setNewsError] = useState('')
  const [activeTab, setActiveTab] = useState('summary')
  const [freq, setFreq] = useState('instant')
  const [subBusy, setSubBusy] = useState(false)
  const [subMsg, setSubMsg] = useState(null)
  const [signInOpen, setSignInOpen] = useState(false)

  const isAuthenticated = Boolean(user && user.token)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadError('')
    setSummary(null)
    setBillDetail(null)
    setDetailLoading(true)
    setDetailError('')
    setVersionsData(null)
    setAmendmentsData(null)
    setNewsData([])
    setNewsLoading(true)
    setNewsError('')
    setActiveTab('summary')
    setSubMsg(null)

    getBillSummary(bill.id)
      .then((data) => { if (!cancelled) setSummary(data?.summary || null) })
      .catch((err) => { if (!cancelled) setLoadError(err?.response?.data?.error || err?.message || 'Could not load the summary.') })
      .finally(() => { if (!cancelled) setLoading(false) })

    getBillById(bill.id, isAuthenticated ? user.id : null, isAuthenticated)
      .then((data) => { if (!cancelled && data?.success) setBillDetail(data.bill || null) })
      .catch((err) => { if (!cancelled) setDetailError(err?.response?.data?.error || err?.message || 'Could not load bill details.') })
      .finally(() => { if (!cancelled) setDetailLoading(false) })

    const billSlug = bill.bill_id || bill.id
    getBillVersions(billSlug, 20)
      .then((data) => { if (!cancelled) setVersionsData(data) })
      .catch(() => { /* optional metadata */ })

    getBillAmendments(billSlug)
      .then((data) => { if (!cancelled) setAmendmentsData(data) })
      .catch(() => { /* optional metadata */ })

    getBillNews(bill.id, 5)
      .then((data) => { if (!cancelled) setNewsData(data?.articles || []) })
      .catch((err) => { if (!cancelled) setNewsError(err?.response?.data?.error || err?.message || 'Could not load related news.') })
      .finally(() => { if (!cancelled) setNewsLoading(false) })

    return () => { cancelled = true }
  }, [bill.id, bill.bill_id, isAuthenticated, user?.id])

  useEffect(() => {
    if (!onClose) return undefined
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = prevOverflow
    }
  }, [onClose])

  const subscribe = async () => {
    setSubBusy(true)
    setSubMsg(null)
    try {
      const res = await subscribeToAlerts({
        email: user.email,
        specificBills: [bill.id],
        frequency: freq,
      })
      const alertsCount = (res.welcome_alerts || []).length
      if (alertsCount > 0) {
        const { delivered } = await triggerWelcomeEmail(res)
        setSubMsg({
          kind: 'ok',
          text: delivered
            ? `Subscribed to this bill. A welcome email with its summary is on its way to ${user.email}.`
            : 'Subscribed to this bill. Welcome email is pending (n8n/SMTP offline — you can retry from Alerts).',
        })
      } else {
        setSubMsg({
          kind: 'ok',
          text: res.pending_notifications_count > 0
            ? 'You are already tracking this bill (welcome email is pending delivery in Alerts).'
            : 'You are already tracking this bill — status-change alerts stay active.',
        })
      }
    } catch (err) {
      const m = err?.response?.data?.error || err?.message || 'Subscribe failed.'
      setSubMsg(/already/i.test(m) ? { kind: 'ok', text: `${m} — status-change alerts stay active.` } : { kind: 'err', text: m })
    } finally {
      setSubBusy(false)
    }
  }

  const dateLabel = bill.introduction_date
    ? new Date(bill.introduction_date).toLocaleDateString('en-IN', { year: 'numeric', month: 'short', day: 'numeric' })
    : null

  const statusTone = bill.status?.toLowerCase().includes('pass')
    ? 'badge-emerald'
    : bill.status?.toLowerCase().includes('withdraw') || bill.status?.toLowerCase().includes('laps')
      ? 'badge-rose'
      : 'badge-vidhan'

  const sourceInfo = amendmentsData?.source_info || versionsData?.source_info || {}
  const versions = versionsData?.versions || []
  const amendments = amendmentsData?.amendments || []
  const mergedBill = billDetail || bill
  const officialUrl = mergedBill.official_source_url || sourceInfo.official_source_url
  const statutoryPdfUrl = billDetail?.content?.pdf_link || sourceInfo.pdf_link || (officialUrl && officialUrl.toLowerCase().includes('.pdf') ? officialUrl : null)
  const houseLabel = mergedBill.house || sourceInfo.house
  const billNoLabel = mergedBill.bill_number || sourceInfo.bill_number
  const billYearLabel = mergedBill.bill_year || sourceInfo.bill_year
  const sentiment = billDetail?.sentiment || null
  const timelineEvents = billDetail?.timeline?.events || []
  const contentObj = billDetail?.content || null
  const sections = Array.isArray(contentObj?.sections) ? contentObj.sections : []
  const paragraphs = Array.isArray(contentObj?.paragraphs) ? contentObj.paragraphs : []

  const polarityLabel = sentiment
    ? sentiment.overall_polarity > 0.05
      ? 'Positive'
      : sentiment.overall_polarity < -0.05
        ? 'Critical / Negative'
        : 'Neutral'
    : null

  return (
    <div className="dialog-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="bill-panel glass-panel animate-slide-in" role="dialog" aria-modal="true" aria-label={`Summary for ${bill.title}`}>
        {/* Header */}
        <header className="bill-panel-header">
          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem', marginBottom: '0.45rem' }}>
              {bill.status && <span className={`badge ${statusTone}`}>{bill.status}</span>}
              {(bill.official_status || sourceInfo.official_status) && (bill.official_status || sourceInfo.official_status) !== bill.status && (
                <span className="badge badge-slate">Sansad: {bill.official_status || sourceInfo.official_status}</span>
              )}
              {(bill.prs_status || sourceInfo.prs_status) && (bill.prs_status || sourceInfo.prs_status) !== bill.status && (
                <span className="badge badge-amber">PRS: {bill.prs_status || sourceInfo.prs_status}</span>
              )}
              {houseLabel && <span className="badge badge-slate">{houseLabel}</span>}
              {billNoLabel && <span className="badge badge-slate">Bill No. {billNoLabel}{billYearLabel ? ` of ${billYearLabel}` : ''}</span>}
              {dateLabel && <span className="badge badge-slate"><CalendarDays size={11} /> {dateLabel}</span>}
            </div>
            <h2 style={{ margin: 0, fontSize: '1.15rem', lineHeight: 1.35, letterSpacing: '-0.01em' }}>{bill.title}</h2>
            {bill.ministry && <p style={{ margin: '0.3rem 0 0', fontSize: '0.8rem', color: 'var(--text-2)' }}>🏛️ {bill.ministry}</p>}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem', alignItems: 'flex-end' }}>
            <button type="button" onClick={onClose} className="btn btn-ghost p-2" aria-label="Close panel"><X size={18} /></button>
            <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
              {statutoryPdfUrl && (
                <a href={statutoryPdfUrl} target="_blank" rel="noopener noreferrer" className="btn btn-secondary" style={{ fontSize: '0.72rem', padding: '0.3rem 0.65rem' }}>
                  Official PDF <ExternalLink size={12} />
                </a>
              )}
              {officialUrl && officialUrl !== statutoryPdfUrl && (
                <a href={officialUrl} target="_blank" rel="noopener noreferrer" className="btn btn-ghost" style={{ fontSize: '0.72rem', padding: '0.3rem 0.6rem' }}>
                  Sansad <ExternalLink size={12} />
                </a>
              )}
              {bill.url && bill.url !== officialUrl && bill.url !== statutoryPdfUrl && (
                <a href={bill.url} target="_blank" rel="noopener noreferrer" className="btn btn-ghost" style={{ fontSize: '0.72rem', padding: '0.3rem 0.6rem' }}>
                  Source <ExternalLink size={12} />
                </a>
              )}
            </div>
          </div>
        </header>

        {/* Sub-navigation tabs */}
        <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', padding: '0.55rem 1.25rem 0', borderBottom: '1px solid var(--border-subtle)' }}>
          <button
            type="button"
            onClick={() => setActiveTab('summary')}
            className={`btn ${activeTab === 'summary' ? 'btn-primary' : 'btn-ghost'}`}
            style={{ fontSize: '0.76rem', padding: '0.35rem 0.75rem', borderRadius: '8px 8px 0 0' }}
          >
            AI Summary
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('details')}
            className={`btn ${activeTab === 'details' ? 'btn-primary' : 'btn-ghost'}`}
            style={{ fontSize: '0.76rem', padding: '0.35rem 0.75rem', borderRadius: '8px 8px 0 0' }}
          >
            <FileText size={13} /> Details & Text
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('versions')}
            className={`btn ${activeTab === 'versions' ? 'btn-primary' : 'btn-ghost'}`}
            style={{ fontSize: '0.76rem', padding: '0.35rem 0.75rem', borderRadius: '8px 8px 0 0' }}
          >
            <History size={13} /> Versions ({versions.length})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('amendments')}
            className={`btn ${activeTab === 'amendments' ? 'btn-primary' : 'btn-ghost'}`}
            style={{ fontSize: '0.76rem', padding: '0.35rem 0.75rem', borderRadius: '8px 8px 0 0' }}
          >
            <FileDiff size={13} /> Amendments ({amendments.length})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('news')}
            className={`btn ${activeTab === 'news' ? 'btn-primary' : 'btn-ghost'}`}
            style={{ fontSize: '0.76rem', padding: '0.35rem 0.75rem', borderRadius: '8px 8px 0 0' }}
          >
            <Newspaper size={13} /> News ({newsData.length})
          </button>
        </div>

        {/* Body */}
        <div className="bill-panel-body">
          {activeTab === 'summary' && (
            <>
              {loading && (
                <div style={{ textAlign: 'center', padding: '3rem 0' }}>
                  <span className="spinner-ring" style={{ width: 30, height: 30, borderWidth: 3 }} />
                  <p className="empty-state-text" style={{ marginTop: '1rem' }}>Generating the plain-English summary…</p>
                </div>
              )}

              {!loading && loadError && (
                <p role="alert" style={{ color: 'var(--danger)', fontSize: '0.85rem', padding: '0.5rem 0' }}>⚠️ {loadError}</p>
              )}

              {!loading && !loadError && summary && (
                <>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginBottom: '1rem' }}>
                    {summary.model_version && (
                      <span className="chip" title="Model that produced this summary">
                        <Cpu size={11} /> {summary.model_version}
                      </span>
                    )}
                    {summary.guardrail_applied && (
                      <span className="chip" title="Legal disclaimer appended"><ShieldCheck size={11} /> Guardrail applied</span>
                    )}
                    {summary.generated_at && (
                      <span className="chip">
                        {new Date(summary.generated_at).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })}
                      </span>
                    )}
                    {sentiment && (
                      <span className="chip" title="TextBlob polarity across bill text">
                        <Activity size={11} /> Tone: {polarityLabel} ({sentiment.overall_polarity})
                      </span>
                    )}
                  </div>
                  <div className="markdown-body">
                    <ReactMarkdown>{summary.summary || ''}</ReactMarkdown>
                  </div>
                </>
              )}
            </>
          )}

          {activeTab === 'details' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
              {detailLoading && (
                <div style={{ textAlign: 'center', padding: '2rem 0' }}>
                  <span className="spinner-ring" style={{ width: 26, height: 26, borderWidth: 3 }} />
                  <p className="empty-state-text" style={{ marginTop: '0.75rem' }}>Loading bill details, timeline & text…</p>
                </div>
              )}

              {!detailLoading && detailError && (
                <p role="alert" style={{ color: 'var(--danger)', fontSize: '0.85rem' }}>⚠️ {detailError}</p>
              )}

              {!detailLoading && !detailError && (
                <>
                  {/* Sentiment summary */}
                  <section className="glass-panel rounded-xl" style={{ padding: '0.9rem 1rem' }} aria-label="Sentiment analysis">
                    <h3 style={{ margin: '0 0 0.45rem', fontSize: '0.85rem' }}>📊 Tone & Sentiment Analysis</h3>
                    {sentiment ? (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.45rem', alignItems: 'center', fontSize: '0.78rem' }}>
                        <span className="badge badge-vidhan">{polarityLabel} ({sentiment.overall_polarity})</span>
                        <span className="badge badge-emerald">Positive: {sentiment.sentiment_distribution?.positive ?? 0}</span>
                        <span className="badge badge-slate">Neutral: {sentiment.sentiment_distribution?.neutral ?? 0}</span>
                        <span className="badge badge-rose">Negative: {sentiment.sentiment_distribution?.negative ?? 0}</span>
                        {sentiment.is_predicted && (
                          <span style={{ color: 'var(--text-3)', fontSize: '0.72rem' }}>(Estimated from title/ministry)</span>
                        )}
                      </div>
                    ) : (
                      <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-3)' }}>Sentiment metrics unavailable for this bill.</p>
                    )}
                  </section>

                  {/* Legislative Timeline */}
                  <section className="glass-panel rounded-xl" style={{ padding: '0.9rem 1rem' }} aria-label="Legislative timeline">
                    <h3 style={{ margin: '0 0 0.55rem', fontSize: '0.85rem' }}>🗓️ Legislative Timeline</h3>
                    {timelineEvents.length === 0 ? (
                      <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-3)' }}>No timeline milestones recorded yet.</p>
                    ) : (
                      <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
                        {timelineEvents.map((ev, idx) => (
                          <li key={idx} style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '0.6rem 0.75rem' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap' }}>
                              <strong style={{ fontSize: '0.82rem' }}>{ev.title}</strong>
                              {ev.date && (
                                <span style={{ fontSize: '0.72rem', color: 'var(--text-3)' }}>
                                  {new Date(ev.date).toLocaleDateString('en-IN', { year: 'numeric', month: 'short', day: 'numeric' })}
                                </span>
                              )}
                            </div>
                            {ev.notes && <p style={{ margin: '0.2rem 0 0', fontSize: '0.78rem', color: 'var(--text-2)' }}>{ev.notes}</p>}
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>

                  {/* Bill Full Text / Sections */}
                  <section className="glass-panel rounded-xl" style={{ padding: '0.9rem 1rem' }} aria-label="Bill content">
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', marginBottom: '0.55rem', flexWrap: 'wrap' }}>
                      <h3 style={{ margin: 0, fontSize: '0.85rem' }}>📄 Legislative Text</h3>
                      {statutoryPdfUrl && (
                        <a href={statutoryPdfUrl} target="_blank" rel="noopener noreferrer" style={{ fontSize: '0.76rem', color: 'var(--accent-2)' }}>
                          Open Official PDF ↗
                        </a>
                      )}
                    </div>
                    {sections.length > 0 ? (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.55rem', maxHeight: 360, overflowY: 'auto' }}>
                        {sections.slice(0, 30).map((sec, i) => (
                          <div key={i} style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '0.6rem 0.75rem' }}>
                            <strong style={{ fontSize: '0.8rem', display: 'block', marginBottom: '0.2rem' }}>
                              {sec.title || sec.section || `Section ${i + 1}`}
                            </strong>
                            <p style={{ margin: 0, fontSize: '0.77rem', color: 'var(--text-2)', whiteSpace: 'pre-line', lineHeight: 1.55 }}>
                              {String(sec.content || '').slice(0, 1200)}
                            </p>
                          </div>
                        ))}
                        {sections.length > 30 && (
                          <p style={{ margin: 0, fontSize: '0.75rem', color: 'var(--text-3)' }}>
                            Showing first 30 of {sections.length} sections. Open the official PDF for the complete text.
                          </p>
                        )}
                      </div>
                    ) : paragraphs.length > 0 ? (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.45rem', maxHeight: 340, overflowY: 'auto' }}>
                        {paragraphs.slice(0, 25).map((p, i) => (
                          <p key={i} style={{ margin: 0, fontSize: '0.78rem', color: 'var(--text-2)', lineHeight: 1.55 }}>{p}</p>
                        ))}
                      </div>
                    ) : contentObj?.full_text ? (
                      <div>
                        <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontFamily: 'inherit', fontSize: '0.78rem', color: 'var(--text-2)', lineHeight: 1.6, maxHeight: 340, overflowY: 'auto', background: 'var(--surface-2)', padding: '0.75rem', borderRadius: 8 }}>
                          {contentObj.full_text}
                        </pre>
                        {contentObj.full_text_truncated && (
                          <p style={{ margin: '0.45rem 0 0', fontSize: '0.74rem', color: 'var(--text-3)' }}>
                            Showing first 20,000 of {contentObj.full_text_length.toLocaleString()} characters. Open the Official PDF for the complete text.
                          </p>
                        )}
                      </div>
                    ) : (
                      <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-3)' }}>
                        Full bill text is not yet stored in HTML format. Please check the official source or PDF link above.
                      </p>
                    )}
                  </section>
                </>
              )}
            </div>
          )}

          {activeTab === 'versions' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
              {versions.length === 0 ? (
                <p style={{ color: 'var(--text-2)', fontSize: '0.85rem' }}>
                  No separate version transitions recorded yet. Full baseline text is active from initial ingestion.
                </p>
              ) : (
                versions.map((v) => (
                  <div key={v.id} className="glass-panel rounded-xl" style={{ padding: '0.85rem 1rem' }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', alignItems: 'center', marginBottom: '0.35rem' }}>
                      <strong style={{ fontSize: '0.88rem' }}>Version {v.version_number}</strong>
                      {v.document_stage && <span className="badge badge-vidhan">{v.document_stage}</span>}
                      <span className={`badge ${v.is_official_amendment ? 'badge-emerald' : 'badge-amber'}`}>
                        {v.is_official_amendment ? 'Official Stage' : (v.verification_status === 'baseline' ? 'Baseline' : 'Detected Change')}
                      </span>
                      {v.version_date && (
                        <span style={{ fontSize: '0.74rem', color: 'var(--text-3)', marginLeft: 'auto' }}>
                          {new Date(v.version_date).toLocaleDateString('en-IN', { dateStyle: 'medium' })}
                        </span>
                      )}
                    </div>
                    {v.changes_summary && (
                      <p style={{ margin: '0.25rem 0', fontSize: '0.8rem', color: 'var(--text-2)', whiteSpace: 'pre-line' }}>
                        {v.changes_summary}
                      </p>
                    )}
                    <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.4rem', fontSize: '0.74rem', color: 'var(--text-3)' }}>
                      {v.source_name && <span>Source: {v.source_name}</span>}
                      {v.pdf_url && (
                        <a href={v.pdf_url} target="_blank" rel="noopener noreferrer" style={{ color: 'var(--accent-2)' }}>
                          Document PDF ↗
                        </a>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {activeTab === 'amendments' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
              {amendments.length === 0 ? (
                <p style={{ color: 'var(--text-2)', fontSize: '0.85rem' }}>
                  No amendments or inter-version text changes detected yet for this bill. Use the Amendments page to compare any two bills or stored versions.
                </p>
              ) : (
                amendments.map((ev) => (
                  <div key={ev.version_number} className="glass-panel rounded-xl" style={{ padding: '0.9rem 1rem' }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', alignItems: 'center', marginBottom: '0.45rem' }}>
                      <strong style={{ fontSize: '0.88rem' }}>v{ev.version_number} ({ev.document_stage || ev.change_type})</strong>
                      <span className={`badge ${ev.is_official_amendment ? 'badge-emerald' : 'badge-amber'}`}>
                        {ev.is_official_amendment ? 'Official Parliamentary Amendment/Stage' : 'Detected Content Difference'}
                      </span>
                      {ev.pdf_url && (
                        <a href={ev.pdf_url} target="_blank" rel="noopener noreferrer" style={{ marginLeft: 'auto', fontSize: '0.74rem', color: 'var(--accent-2)' }}>
                          Evidence PDF ↗
                        </a>
                      )}
                    </div>
                    {ev.comparison_reliable === false && ev.alignment_warning && (
                      <div style={{ padding: '0.55rem 0.7rem', marginBottom: '0.55rem', borderRadius: 8, background: 'rgba(245, 158, 11, 0.1)', borderLeft: '3px solid var(--warn)', fontSize: '0.76rem', color: 'var(--text-1)' }}>
                        ⚠️ {ev.alignment_warning}
                      </div>
                    )}
                    {ev.narrative && (
                      <p style={{ margin: '0 0 0.6rem', fontSize: '0.82rem', color: 'var(--text-1)', whiteSpace: 'pre-line' }}>
                        {ev.narrative}
                      </p>
                    )}
                    {(ev.changes || []).slice(0, 8).map((ch, idx) => (
                      <div key={idx} style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '0.6rem 0.75rem', marginBottom: '0.45rem' }}>
                        <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', alignItems: 'center', marginBottom: '0.2rem' }}>
                          <span className="badge badge-vidhan" style={{ fontSize: '0.68rem' }}>{ch.change_category}</span>
                          <strong style={{ fontSize: '0.78rem' }}>{ch.clause_reference}</strong>
                          <span style={{ fontSize: '0.68rem', color: 'var(--text-3)', marginLeft: 'auto' }}>confidence: {ch.confidence}</span>
                        </div>
                        <p style={{ margin: '0.2rem 0', fontSize: '0.78rem', color: 'var(--text-1)' }}>{ch.plain_english_explanation}</p>
                        {ch.potential_implications && (
                          <p style={{ margin: '0.15rem 0 0', fontSize: '0.73rem', color: 'var(--text-2)' }}>
                            Impact: {ch.potential_implications}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                ))
              )}
            </div>
          )}

          {activeTab === 'news' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
              {newsLoading && (
                <div style={{ textAlign: 'center', padding: '2rem 0' }}>
                  <span className="spinner-ring" style={{ width: 24, height: 24, borderWidth: 3 }} />
                  <p className="empty-state-text" style={{ marginTop: '0.75rem' }}>Fetching related parliamentary coverage…</p>
                </div>
              )}
              {!newsLoading && newsError && (
                <p role="alert" style={{ color: 'var(--danger)', fontSize: '0.84rem' }}>⚠️ {newsError}</p>
              )}
              {!newsLoading && !newsError && newsData.length === 0 && (
                <p style={{ color: 'var(--text-3)', fontSize: '0.84rem' }}>No recent media articles found for this bill.</p>
              )}
              {!newsLoading && !newsError && newsData.map((art, i) => (
                <a
                  key={i}
                  href={art.link || '#'}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="glass-panel card-hover rounded-xl"
                  style={{ display: 'block', padding: '0.85rem 1rem', textDecoration: 'none', color: 'inherit' }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', alignItems: 'flex-start' }}>
                    <strong style={{ fontSize: '0.86rem', color: 'var(--text-1)', lineHeight: 1.4 }}>{art.title}</strong>
                    <ExternalLink size={13} style={{ flexShrink: 0, color: 'var(--accent-2)', marginTop: 2 }} />
                  </div>
                  <div style={{ fontSize: '0.74rem', color: 'var(--text-3)', marginTop: '0.35rem' }}>
                    {art.source || 'News'}{art.published ? ` · ${art.published}` : ''}
                  </div>
                </a>
              ))}
            </div>
          )}
        </div>

        {/* Footer — get alerts */}
        <footer className="bill-panel-footer">
          {user && user.token ? (
            subMsg?.kind === 'ok' ? (
              <div className="chip" style={{ color: 'var(--ok)', gap: '0.4rem' }}>✓ {subMsg.text}</div>
            ) : (
              <>
                <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center', flexWrap: 'wrap' }}>
                  <label htmlFor="bp-freq" style={{ fontSize: '0.8rem', color: 'var(--text-2)' }}>Get alerts for this bill</label>
                  <select id="bp-freq" value={freq} onChange={(e) => setFreq(e.target.value)} className="premium-input" style={{ padding: '0.5rem 0.7rem', fontSize: '0.82rem' }}>
                    {FREQUENCIES.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
                  </select>
                  <button type="button" onClick={subscribe} disabled={subBusy} className="btn btn-primary" style={{ padding: '0.5rem 1rem', fontSize: '0.82rem' }}>
                    {subBusy ? <><span className="spinner-ring" style={{ width: 14, height: 14, borderWidth: 2 }} /> Subscribing…</> : <><Bell size={14} /> Subscribe</>}
                  </button>
                </div>
                {subMsg?.kind === 'err' && <p role="alert" style={{ margin: '0.5rem 0 0', color: 'var(--danger)', fontSize: '0.8rem' }}>⚠️ {subMsg.text}</p>}
                <p style={{ margin: '0.55rem 0 0', fontSize: '0.72rem', color: 'var(--text-3)' }}>
                  Alerts to <strong>{user.email}</strong> · status changes (e.g. Introduced → Passed) and updates.
                </p>
              </>
            )
          ) : (
            <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center', flexWrap: 'wrap' }}>
              <button type="button" onClick={() => setSignInOpen(true)} className="btn btn-primary" style={{ padding: '0.55rem 1rem', fontSize: '0.85rem' }}>
                <Bell size={15} /> {user ? 'Sign in to refresh session' : 'Get alerts for this bill'}
              </button>
              <span style={{ fontSize: '0.78rem', color: 'var(--text-2)' }}>
                {user ? `Confirm sign-in for ${user.email} to enable authenticated alerts.` : 'Sign in once — we use the email from your profile.'}
              </span>
            </div>
          )}
        </footer>
      </div>

      <SignInModal open={signInOpen} onClose={() => setSignInOpen(false)} initialEmail={user?.email || ''} />
    </div>
  )
}
