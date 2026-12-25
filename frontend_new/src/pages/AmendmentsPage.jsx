import { useEffect, useState } from 'react'
import {
  compareBillVersions,
  diffAmendments,
  fetchAllBills,
  getBillVersions,
  getIngestionHistory,
  getIngestionStatus,
  getMatchReviews,
  triggerIngestion,
} from '../services/api'
import { useUser } from '../context/UserContext'

const STATS_LABELS = {
  v1_sections: 'v1 Sections',
  v2_sections: 'v2 Sections',
  added: 'Added',
  removed: 'Removed',
  modified: 'Modified',
  facts_added: 'Facts Added',
  facts_removed: 'Facts Removed',
}

export default function AmendmentsPage() {
  const { user } = useUser()
  const [mode, setMode] = useState('versions') // 'versions' | 'bills'
  const [billsList, setBillsList] = useState([])
  const [selectedBillId, setSelectedBillId] = useState('')
  const [versions, setVersions] = useState([])
  const [ver1, setVer1] = useState('')
  const [ver2, setVer2] = useState('')

  const [v1, setV1] = useState('')
  const [v2, setV2] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)

  // Admin ingestion panel state (visible only when authenticated user.is_admin === true)
  const [ingestStatus, setIngestStatus] = useState(null)
  const [ingestHistory, setIngestHistory] = useState([])
  const [matchReviews, setMatchReviews] = useState([])
  const [ingestBusy, setIngestBusy] = useState(false)
  const [ingestMsg, setIngestMsg] = useState(null)

  useEffect(() => {
    let cancelled = false
    fetchAllBills(100)
      .then((res) => {
        if (!cancelled && res?.success) setBillsList(res.bills || [])
      })
      .catch(() => {
        /* ignore fetch errors */
      })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    if (!selectedBillId) {
      setVersions([])
      setVer1('')
      setVer2('')
      return
    }
    getBillVersions(selectedBillId, 30)
      .then((d) => {
        const list = d?.versions || []
        setVersions(list)
        if (list.length >= 2) {
          setVer2(String(list[0].version_number))
          setVer1(String(list[1].version_number))
        } else if (list.length === 1) {
          setVer1(String(list[0].version_number))
          setVer2(String(list[0].version_number))
        } else {
          setVer1('')
          setVer2('')
        }
      })
      .catch(() => setVersions([]))
  }, [selectedBillId])

  const loadAdminStatus = async () => {
    if (!user?.is_admin || !user?.token) return
    try {
      const [st, hist, rev] = await Promise.all([
        getIngestionStatus(),
        getIngestionHistory(10),
        getMatchReviews('pending'),
      ])
      setIngestStatus(st)
      setIngestHistory(hist?.runs || [])
      setMatchReviews(rev?.reviews || [])
    } catch {
      /* ignore unauthorized/transient errors */
    }
  }

  useEffect(() => {
    loadAdminStatus()
  }, [user?.is_admin, user?.token])

  const handleManualSync = async () => {
    setIngestBusy(true)
    setIngestMsg(null)
    try {
      const res = await triggerIngestion({
        source: 'sansad',
        bill_year: new Date().getFullYear(),
        limit: 25,
        download_pdfs: true,
        index_vectors: true,
      })
      setIngestMsg(
        res.skipped
          ? `Skipped: ${res.reason}`
          : `Sync ${res.status}: checked ${res.bills_checked}, created ${res.bills_created}, updated ${res.bills_updated}, new versions ${res.versions_created}.`
      )
      await loadAdminStatus()
    } catch (err) {
      setIngestMsg(err?.response?.data?.error || err?.message || 'Manual ingestion failed')
    } finally {
      setIngestBusy(false)
    }
  }

  const handleDiff = async (e) => {
    e.preventDefault()
    if (loading) return
    setLoading(true)
    setError(null)
    setResult(null)
    try {
      if (mode === 'versions') {
        if (!selectedBillId.trim()) throw new Error('Select a bill first')
        const data = await compareBillVersions(selectedBillId.trim(), ver1 || null, ver2 || null)
        setResult(data)
      } else {
        if (!v1.trim() || !v2.trim()) return
        const data = await diffAmendments(v1.trim(), v2.trim())
        setResult(data)
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Diff failed')
    } finally {
      setLoading(false)
    }
  }

  const titleLeft = result?.title_v1 || (result?.version_1 ? `v${result.version_1.version_number} (${result.version_1.document_stage || result.version_1.change_type})` : '')
  const titleRight = result?.title_v2 || (result?.version_2 ? `v${result.version_2.version_number} (${result.version_2.document_stage || result.version_2.change_type})` : '')

  return (
    <div className="container animate-fade-in" style={{ padding: '2rem 1rem' }}>
      <header style={{ marginBottom: '1.75rem' }}>
        <h1 style={{ fontSize: '1.6rem', fontWeight: 800, letterSpacing: '-0.5px', margin: 0 }}>
          ⚖️ Amendments & Version Comparison
        </h1>
        <p style={{ color: 'var(--text-2)', fontSize: '0.85rem', margin: 0 }}>
          Compare tracked parliamentary versions or any two bills · distinguishes official parliamentary stages from detected text changes
        </p>
      </header>

      {/* Mode toggle */}
      <div style={{ display: 'flex', gap: '0.5rem', marginBottom: '1rem', flexWrap: 'wrap' }}>
        <button
          type="button"
          onClick={() => { setMode('versions'); setError(null); setResult(null) }}
          className={`btn ${mode === 'versions' ? 'btn-primary' : 'btn-ghost'}`}
          style={{ padding: '0.5rem 1rem', fontSize: '0.85rem' }}
        >
          Compare Bill Versions
        </button>
        <button
          type="button"
          onClick={() => { setMode('bills'); setError(null); setResult(null) }}
          className={`btn ${mode === 'bills' ? 'btn-primary' : 'btn-ghost'}`}
          style={{ padding: '0.5rem 1rem', fontSize: '0.85rem' }}
        >
          Compare Two Bills
        </button>
      </div>

      {/* Diff form */}
      <form onSubmit={handleDiff} className="glass-panel" style={{ borderRadius: 16, padding: '1.25rem', marginBottom: '1.5rem' }}>
        {mode === 'versions' ? (
          <div style={{ display: 'grid', gap: '0.85rem', marginBottom: '1rem' }}>
            <div>
              <label htmlFor="amp-bill" style={{ display: 'block', fontSize: '0.78rem', color: 'var(--text-2)', marginBottom: '0.35rem' }}>
                Select Bill
              </label>
              <select
                id="amp-bill"
                value={selectedBillId}
                onChange={(e) => setSelectedBillId(e.target.value)}
                className="premium-input"
                style={{ width: '100%', padding: '0.68rem 0.9rem', fontSize: '0.85rem' }}
              >
                <option value="">-- Choose a bill to inspect its versions --</option>
                {billsList.map((b) => (
                  <option key={b.bill_id} value={b.bill_id}>
                    {b.title} {b.house ? `(${b.house})` : ''}
                  </option>
                ))}
              </select>
            </div>

            {selectedBillId && (
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) auto minmax(0,1fr)', gap: '0.75rem', alignItems: 'center' }}>
                <select value={ver1} onChange={(e) => setVer1(e.target.value)} className="premium-input" style={{ padding: '0.65rem 0.9rem', fontSize: '0.83rem' }} aria-label="Earlier version">
                  {versions.map((v) => (
                    <option key={v.version_number} value={String(v.version_number)}>
                      v{v.version_number} · {v.document_stage || v.change_type} ({v.is_official_amendment ? 'Official' : 'Detected/Baseline'})
                    </option>
                  ))}
                </select>
                <span style={{ color: 'var(--accent)', fontWeight: 800, fontSize: '1.2rem' }}>→</span>
                <select value={ver2} onChange={(e) => setVer2(e.target.value)} className="premium-input" style={{ padding: '0.65rem 0.9rem', fontSize: '0.83rem' }} aria-label="Newer version">
                  {versions.map((v) => (
                    <option key={v.version_number} value={String(v.version_number)}>
                      v{v.version_number} · {v.document_stage || v.change_type} ({v.is_official_amendment ? 'Official' : 'Detected/Baseline'})
                    </option>
                  ))}
                </select>
              </div>
            )}
            {selectedBillId && versions.length < 2 && (
              <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-2)' }}>
                This bill currently has {versions.length} stored version(s). Version comparison activates once a second substantive stage or text update is recorded.
              </p>
            )}
          </div>
        ) : (
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) auto minmax(0,1fr)', gap: '0.75rem', alignItems: 'center', marginBottom: '1rem' }}>
            <input
              value={v1}
              onChange={(e) => setV1(e.target.value)}
              placeholder="Older bill slug (v1) — e.g. criminal-procedure-code-2022"
              className="premium-input"
              style={{ width: '100%', padding: '0.7rem 1rem', fontSize: '0.85rem', fontFamily: 'JetBrains Mono, monospace' }}
              aria-label="Older bill id"
            />
            <span style={{ color: 'var(--accent)', fontWeight: 800, fontSize: '1.2rem' }}>→</span>
            <input
              value={v2}
              onChange={(e) => setV2(e.target.value)}
              placeholder="Newer bill slug (v2) — e.g. central-universities-amendment-2023"
              className="premium-input"
              style={{ width: '100%', padding: '0.7rem 1rem', fontSize: '0.85rem', fontFamily: 'JetBrains Mono, monospace' }}
              aria-label="Newer bill id"
            />
          </div>
        )}

        <button
          type="submit"
          disabled={loading || (mode === 'versions' ? (!selectedBillId || versions.length < 2) : (!v1.trim() || !v2.trim()))}
          className="btn btn-primary"
          style={{ padding: '0.7rem 1.6rem', fontSize: '0.9rem' }}
        >
          {loading ? <><span className="spinner-ring" /> Computing delta…</> : '⚖️ Compare'}
        </button>
        {error && (
          <p role="alert" style={{ marginTop: '0.85rem', color: 'var(--danger)', fontSize: '0.85rem', marginBottom: 0 }}>
            ⚠️ {error}
          </p>
        )}
      </form>

      {loading && (
        <p className="empty-state-text" style={{ textAlign: 'center', padding: '2rem' }}>Running structural analysis…</p>
      )}

      {result && (
        <div className="animate-fade-in">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', alignItems: 'center', marginBottom: '1rem' }}>
            <strong style={{ color: 'var(--text-1)' }}>{titleLeft}</strong>
            <span style={{ color: 'var(--accent)' }}>→</span>
            <strong style={{ color: 'var(--text-1)' }}>{titleRight}</strong>
            {typeof result.is_official_amendment === 'boolean' && (
              <span className={`badge ${result.is_official_amendment ? 'badge-emerald' : 'badge-amber'}`}>
                {result.is_official_amendment ? 'Official Parliamentary Stage' : 'Detected Text Comparison'}
              </span>
            )}
            <span className="badge badge-vidhan" style={{ marginLeft: 'auto' }}>model: {result.model_version}</span>
          </div>

          {result.comparison_reliable === false && result.alignment_warning && (
            <div
              role="alert"
              className="glass-panel rounded-xl"
              style={{
                padding: '0.95rem 1.1rem',
                marginBottom: '1.1rem',
                borderLeft: '4px solid var(--warn)',
                background: 'rgba(245, 158, 11, 0.08)',
              }}
            >
              <strong style={{ display: 'block', fontSize: '0.86rem', color: 'var(--warn)', marginBottom: '0.25rem' }}>
                ⚠️ Non-Comparable Document Warning
              </strong>
              <p style={{ margin: 0, fontSize: '0.84rem', color: 'var(--text-1)', lineHeight: 1.55 }}>
                {result.alignment_warning}
              </p>
            </div>
          )}

          {(result.stripped_appendices_v1?.length > 0 || result.formatting_only_clauses > 0) && (
            <div
              className="glass-panel rounded-xl"
              style={{ padding: '0.75rem 1rem', marginBottom: '1rem', fontSize: '0.8rem', color: 'var(--text-2)' }}
            >
              {result.stripped_appendices_v1?.length > 0 && (
                <div>
                  ℹ️ Excluded non-operative appendices from earlier draft before comparison: <strong>{result.stripped_appendices_v1.join(', ')}</strong>.
                </div>
              )}
              {result.formatting_only_clauses > 0 && (
                <div>
                  ℹ️ Normalized PDF spacing/margin formatting across <strong>{result.formatting_only_clauses}</strong> aligned clause(s).
                </div>
              )}
            </div>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: '0.75rem', marginBottom: '1.25rem' }}>
            {Object.entries(result.stats || {}).map(([k, val]) => (
              <div key={k} className="glass-panel rounded-xl text-center" style={{ padding: '0.85rem 0.5rem' }}>
                <div style={{ fontSize: '1.4rem', fontWeight: 800, color: 'var(--accent-2)' }}>{String(val)}</div>
                <div style={{ fontSize: '0.7rem', color: 'var(--text-2)', fontWeight: 600, textTransform: 'uppercase' }}>{STATS_LABELS[k] || k.replace(/_/g, ' ')}</div>
              </div>
            ))}
          </div>

          <section className="glass-panel rounded-2xl" style={{ padding: '1.25rem', marginBottom: '1.25rem' }} aria-label="Change narrative">
            <h2 style={{ fontSize: '0.9rem', fontWeight: 700, color: 'var(--accent-2)', margin: '0 0 0.5rem' }}>🧠 Change Narrative</h2>
            <p style={{ margin: 0, color: 'var(--text-1)', fontSize: '0.92rem', lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
              {result.narrative || result.diff_summary_text}
            </p>
          </section>

          {(result.changes || []).length > 0 && (
            <section className="glass-panel rounded-2xl" style={{ padding: '1.25rem', marginBottom: '1.25rem' }} aria-label="Detailed structured changes">
              <h2 style={{ fontSize: '0.9rem', fontWeight: 700, color: 'var(--accent-2)', margin: '0 0 0.75rem' }}>
                🔍 Clause, Financial, Eligibility & Deadline Changes ({result.changes.length})
              </h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.65rem' }}>
                {result.changes.slice(0, 20).map((ch, idx) => (
                  <div key={idx} style={{ background: 'var(--surface-2)', borderRadius: 10, padding: '0.75rem 0.9rem' }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.45rem', alignItems: 'center', marginBottom: '0.3rem' }}>
                      <span className="badge badge-vidhan">{ch.change_category}</span>
                      <strong style={{ fontSize: '0.84rem' }}>{ch.clause_reference}</strong>
                      <span className="badge badge-slate" style={{ marginLeft: 'auto', fontSize: '0.68rem' }}>
                        {ch.verification_status} · {ch.confidence} confidence
                      </span>
                    </div>
                    <p style={{ margin: '0.2rem 0', fontSize: '0.82rem', color: 'var(--text-1)' }}>{ch.plain_english_explanation}</p>
                    {ch.potential_implications && (
                      <p style={{ margin: '0.15rem 0 0.35rem', fontSize: '0.76rem', color: 'var(--text-2)' }}>
                        Implications: {ch.potential_implications}
                      </p>
                    )}
                    {(ch.previous_text || ch.updated_text) && (
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '0.5rem', marginTop: '0.35rem', fontSize: '0.74rem' }}>
                        {ch.previous_text && (
                          <div style={{ padding: '0.45rem', borderRadius: 6, background: 'rgba(244,63,94,0.08)' }}>
                            <strong>Previous:</strong> {ch.previous_text}
                          </div>
                        )}
                        {ch.updated_text && (
                          <div style={{ padding: '0.45rem', borderRadius: 6, background: 'rgba(16,185,129,0.08)' }}>
                            <strong>Updated:</strong> {ch.updated_text}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </section>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '1rem' }}>
            <SectionList tone="emerald" icon="➕" heading={`Added (${(result.added_sections || []).length})`} sections={result.added_sections} />
            <SectionList tone="rose" icon="➖" heading={`Removed (${(result.removed_sections || []).length})`} sections={result.removed_sections} />
            <SectionList tone="amber" icon="✏️" heading={`Modified (${(result.modified_sections || []).length})`} sections={result.modified_sections} />
          </div>

          {(result.facts_added?.length > 0 || result.facts_removed?.length > 0) && (
            <section className="glass-panel rounded-2xl" style={{ padding: '1.25rem', marginTop: '1.25rem' }} aria-label="Factual changes">
              <h2 style={{ fontSize: '0.9rem', fontWeight: 700, color: 'var(--accent-2)', margin: '0 0 0.65rem' }}>🔢 Factual Figure Changes</h2>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.45rem' }}>
                {(result.facts_added || []).map((f, i) => (
                  <span key={`a${i}`} className="badge badge-emerald">+ {String(f)}</span>
                ))}
                {(result.facts_removed || []).map((f, i) => (
                  <span key={`r${i}`} className="badge badge-rose">− {String(f)}</span>
                ))}
              </div>
            </section>
          )}
        </div>
      )}

      {/* Admin-only ingestion status & manual trigger */}
      {user?.is_admin && (
        <section className="glass-panel rounded-2xl" style={{ padding: '1.25rem', marginTop: '2rem' }} aria-label="Administrator ingestion status">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.75rem', alignItems: 'center', marginBottom: '0.75rem' }}>
            <h2 style={{ fontSize: '0.95rem', fontWeight: 700, margin: 0 }}>🏛️ Parliamentary Ingestion Status (Admin)</h2>
            <button
              type="button"
              onClick={handleManualSync}
              disabled={ingestBusy || ingestStatus?.is_running}
              className="btn btn-primary"
              style={{ marginLeft: 'auto', padding: '0.45rem 0.9rem', fontSize: '0.8rem' }}
            >
              {ingestBusy ? 'Syncing Sansad…' : 'Trigger Manual Sansad Sync'}
            </button>
          </div>
          {ingestMsg && <p style={{ fontSize: '0.8rem', color: 'var(--text-1)', marginBottom: '0.6rem' }}>{ingestMsg}</p>}
          {ingestStatus && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.75rem' }}>
              <span className="badge badge-slate">Bills: {ingestStatus.counts?.bills ?? 0}</span>
              <span className="badge badge-slate">Versions: {ingestStatus.counts?.versions ?? 0}</span>
              <span className={`badge ${matchReviews.length > 0 ? 'badge-amber' : 'badge-emerald'}`}>
                Pending Match Reviews: {matchReviews.length}
              </span>
              <span className="badge badge-vidhan">
                Scheduler: {ingestStatus.scheduler?.running ? 'Running' : 'Manual / Off'}
              </span>
            </div>
          )}
          {ingestHistory.length > 0 && (
            <div style={{ fontSize: '0.76rem', color: 'var(--text-2)' }}>
              Latest run: <strong>{ingestHistory[0].source}</strong> ({ingestHistory[0].status}) · checked {ingestHistory[0].bills_checked}, created {ingestHistory[0].bills_created}, updated {ingestHistory[0].bills_updated}, versions {ingestHistory[0].versions_created}.
            </div>
          )}
        </section>
      )}
    </div>
  )
}

function SectionList({ tone, icon, heading, sections }) {
  const borderTone = { emerald: 'var(--ok)', rose: 'var(--danger)', amber: 'var(--warn)' }[tone]
  return (
    <section className="glass-panel rounded-2xl" style={{ padding: '1rem', borderLeft: `3px solid ${borderTone}` }} aria-label={heading}>
      <h3 style={{ fontSize: '0.82rem', fontWeight: 700, margin: '0 0 0.6rem', color: borderTone }}>
        {icon} {heading}
      </h3>
      {!sections || sections.length === 0 ? (
        <p style={{ margin: 0, color: 'var(--text-3)', fontSize: '0.8rem' }}>None</p>
      ) : (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: '0.55rem', maxHeight: 320, overflowY: 'auto' }}>
          {sections.map((s, i) => (
            <li key={i} style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '0.6rem 0.75rem' }}>
              <strong style={{ fontSize: '0.8rem', color: 'var(--text-1)', display: 'block', marginBottom: '0.25rem' }}>{s.title}</strong>
              {s.content_preview && (
                <p style={{ margin: 0, color: 'var(--text-2)', fontSize: '0.76rem', lineHeight: 1.55 }}>{s.content_preview}</p>
              )}
              {s.changed_facts?.length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.3rem', marginTop: '0.35rem' }}>
                  {s.changed_facts.map((cf, j) => (
                    <span key={j} className="badge badge-amber" style={{ fontSize: '0.68rem' }}>{String(cf)}</span>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
