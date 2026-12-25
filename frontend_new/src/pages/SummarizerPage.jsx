import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { FileText, Link2, Upload, Sparkles, Copy, Check, ExternalLink, ShieldCheck, Cpu } from 'lucide-react'
import { summarizeArticle } from '../services/api'

const SAMPLE_ARTICLE = `Parliamentary Standing Committee Reviews GST Compliance Reforms (2026)

New Delhi, December 22, 2026: The Ministry of Finance tabled the Central Goods and Services Tax (Amendment) Bill, 2026 in the Lok Sabha following recommendations from the 57th GST Council meeting held on October 8, 2026. Key proposals include raising the monetary threshold for launching GST prosecution to Rs. 5 crore, replacing several minor criminal fines with civil penalties capped at Rs. 10,000 plus Rs. 100 per day for continuing non-compliance, and introducing a Rs. 10,000 minimum demand notice threshold.

Industry bodies and MSME associations welcomed the shift toward civil compliance and faster provisional refunds (90%) for inverted duty structures, while e-commerce operators sought clarity on notified services under Section 9(5). States and taxpayers are expected to transition to automated registration revocation workflows within 90 days of enactment.`

const SECTION_META = [
  { key: 'executive_summary', title: '1. Executive Summary', tone: 'var(--accent)' },
  { key: 'key_points', title: '2. Key Points', tone: 'var(--accent-2)' },
  { key: 'facts_and_figures', title: '3. Important Facts & Figures', tone: 'var(--ok)' },
  { key: 'ministries_and_stakeholders', title: '4. Relevant Ministries & Stakeholders', tone: 'var(--accent-3)' },
  { key: 'potential_impact', title: '5. Potential Impact', tone: 'var(--warn)' },
  { key: 'important_dates', title: '6. Important Dates', tone: 'var(--text-2)' },
]

export default function SummarizerPage() {
  const [mode, setMode] = useState('text') // 'text' | 'url' | 'pdf'
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const [copied, setCopied] = useState(false)
  const [viewRawMd, setViewRawMd] = useState(false)

  const canSubmit =
    !busy &&
    ((mode === 'text' && text.trim().length >= 50) ||
      (mode === 'url' && url.trim().length > 0) ||
      (mode === 'pdf' && Boolean(file)))

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (!canSubmit) return
    setBusy(true)
    setError('')
    setResult(null)
    setCopied(false)
    try {
      const payload =
        mode === 'pdf'
          ? { file, title }
          : mode === 'url'
            ? { url: url.trim(), title }
            : { text: text.trim(), title }
      const data = await summarizeArticle(payload)
      if (data?.success) {
        setResult(data)
      } else {
        setError(data?.error || 'Summarization failed.')
      }
    } catch (err) {
      setError(err?.response?.data?.error || err?.message || 'Summarization request failed.')
    } finally {
      setBusy(false)
    }
  }

  const copySummary = async () => {
    if (!result?.summary) return
    try {
      await navigator.clipboard.writeText(result.summary)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      /* clipboard unavailable */
    }
  }

  const hasStructuredSections =
    result?.sections && Object.values(result.sections).some((v) => Boolean(v && v.trim()))

  return (
    <div className="container animate-fade-in" style={{ padding: '2rem 1rem', maxWidth: 920 }}>
      <header style={{ marginBottom: '1.5rem' }}>
        <h1 style={{ fontSize: '1.6rem', fontWeight: 800, letterSpacing: '-0.5px', margin: 0 }}>
          📝 AI Article & Document Summarizer
        </h1>
        <p style={{ color: 'var(--text-2)', fontSize: '0.86rem', margin: '0.2rem 0 0' }}>
          Summarize legislative articles, news URLs, or uploaded PDFs into structured executive takeaways, facts, ministries, impact & dates
        </p>
      </header>

      {/* Mode tabs */}
      <div role="tablist" aria-label="Document input mode" style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'text'}
          onClick={() => { setMode('text'); setError('') }}
          className={mode === 'text' ? 'btn btn-primary' : 'btn btn-secondary'}
          style={{ fontSize: '0.84rem' }}
        >
          <FileText size={14} /> Paste Article Text
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'url'}
          onClick={() => { setMode('url'); setError('') }}
          className={mode === 'url' ? 'btn btn-primary' : 'btn btn-secondary'}
          style={{ fontSize: '0.84rem' }}
        >
          <Link2 size={14} /> Article / PDF URL
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'pdf'}
          onClick={() => { setMode('pdf'); setError('') }}
          className={mode === 'pdf' ? 'btn btn-primary' : 'btn btn-secondary'}
          style={{ fontSize: '0.84rem' }}
        >
          <Upload size={14} /> Upload PDF
        </button>
      </div>

      {/* Input form */}
      <form onSubmit={handleSubmit} className="glass-panel" style={{ borderRadius: 16, padding: '1.25rem', marginBottom: '1.5rem' }}>
        <div style={{ marginBottom: '0.85rem' }}>
          <label htmlFor="sum-title" style={{ display: 'block', fontSize: '0.76rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
            Document Title (optional)
          </label>
          <input
            id="sum-title"
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Standing Committee Report on GST Compliance Reforms"
            className="premium-input"
            style={{ width: '100%', padding: '0.6rem 0.9rem', fontSize: '0.86rem' }}
          />
        </div>

        {mode === 'text' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.35rem' }}>
              <label htmlFor="sum-text" style={{ fontSize: '0.76rem', fontWeight: 600, color: 'var(--text-2)' }}>
                Article / Document Text (minimum 50 characters)
              </label>
              <button
                type="button"
                onClick={() => {
                  setTitle('Parliamentary Standing Committee Reviews GST Compliance Reforms (2026)')
                  setText(SAMPLE_ARTICLE)
                  setError('')
                }}
                className="btn-link"
                style={{ fontSize: '0.76rem', color: 'var(--accent)' }}
              >
                Load sample article
              </button>
            </div>
            <textarea
              id="sum-text"
              rows={8}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Paste a legislative brief, news article, or policy text here…"
              className="premium-input"
              style={{ width: '100%', padding: '0.75rem 0.9rem', fontSize: '0.86rem', lineHeight: 1.6, resize: 'vertical' }}
            />
            <div style={{ fontSize: '0.72rem', color: 'var(--text-3)', marginTop: '0.3rem' }}>
              {text.length.toLocaleString()} characters · Documents over 14,500 characters automatically use chunk-based map-reduce summarization.
            </div>
          </div>
        )}

        {mode === 'url' && (
          <div>
            <label htmlFor="sum-url" style={{ display: 'block', fontSize: '0.76rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
              Public Article or PDF URL (http:// or https://)
            </label>
            <input
              id="sum-url"
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://prsindia.org/billtrack/..."
              className="premium-input"
              style={{ width: '100%', padding: '0.68rem 0.9rem', fontSize: '0.86rem' }}
            />
            <p style={{ margin: '0.35rem 0 0', fontSize: '0.72rem', color: 'var(--text-3)' }}>
              Fetches public HTML articles or remote PDFs directly from source. Paywalled, JS-only, or private network URLs are rejected safely.
            </p>
          </div>
        )}

        {mode === 'pdf' && (
          <div>
            <label htmlFor="sum-pdf" style={{ display: 'block', fontSize: '0.76rem', fontWeight: 600, color: 'var(--text-2)', marginBottom: '0.35rem' }}>
              Upload Parliamentary or Policy PDF (max 10 MB)
            </label>
            <input
              id="sum-pdf"
              type="file"
              accept=".pdf,application/pdf"
              onChange={(e) => { setFile(e.target.files?.[0] || null); setError('') }}
              className="premium-input"
              style={{ width: '100%', padding: '0.6rem 0.85rem', fontSize: '0.84rem' }}
            />
            {file && (
              <p style={{ margin: '0.35rem 0 0', fontSize: '0.74rem', color: 'var(--text-2)' }}>
                Selected: <strong>{file.name}</strong> ({Math.max(1, Math.round(file.size / 1024)).toLocaleString()} KB)
              </p>
            )}
          </div>
        )}

        {error && (
          <p role="alert" style={{ margin: '0.85rem 0 0', color: 'var(--danger)', fontSize: '0.85rem' }}>
            ⚠️ {error}
          </p>
        )}

        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', marginTop: '1rem', flexWrap: 'wrap' }}>
          <button type="submit" disabled={!canSubmit} className="btn btn-primary" style={{ padding: '0.65rem 1.4rem', fontSize: '0.88rem' }}>
            {busy ? <><span className="spinner-ring" /> Summarizing…</> : <><Sparkles size={15} /> Summarize</>}
          </button>
          {result && (
            <button
              type="button"
              onClick={() => { setResult(null); setError('') }}
              className="btn btn-ghost"
              style={{ fontSize: '0.8rem' }}
            >
              Clear output
            </button>
          )}
        </div>
      </form>

      {/* Result display */}
      {result && (
        <section className="animate-fade-in" aria-label="Summarization result">
          <div className="card" style={{ padding: '1.25rem 1.4rem', marginBottom: '1rem' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.75rem' }}>
              <h2 style={{ margin: 0, fontSize: '1.15rem' }}>{result.title}</h2>
              <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
                <button type="button" onClick={() => setViewRawMd((v) => !v)} className="btn btn-secondary" style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}>
                  {viewRawMd ? 'Structured Cards' : 'Full Report View'}
                </button>
                <button type="button" onClick={copySummary} className="btn btn-secondary" style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}>
                  {copied ? <><Check size={13} /> Copied</> : <><Copy size={13} /> Copy</>}
                </button>
              </div>
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginBottom: '0.75rem' }}>
              <span className="chip"><Cpu size={11} /> {result.model_version}</span>
              <span className="chip">Strategy: {result.strategy} ({result.chunks_processed} chunk{result.chunks_processed === 1 ? '' : 's'})</span>
              <span className="chip">{result.source_char_count?.toLocaleString()} source chars</span>
              {result.page_count && <span className="chip">{result.page_count} PDF pages</span>}
              {result.guardrail_applied && <span className="chip"><ShieldCheck size={11} /> Disclaimer attached</span>}
              {result.source_url && (
                <a href={result.source_url} target="_blank" rel="noopener noreferrer" className="chip" style={{ color: 'var(--accent-2)', textDecoration: 'none' }}>
                  Source link <ExternalLink size={11} />
                </a>
              )}
            </div>

            {viewRawMd || !hasStructuredSections ? (
              <div className="markdown-body">
                <ReactMarkdown>{result.summary || ''}</ReactMarkdown>
              </div>
            ) : (
              <div style={{ display: 'grid', gap: '0.85rem' }}>
                {SECTION_META.map(({ key, title: heading, tone }) => {
                  const content = result.sections?.[key]
                  if (!content) return null
                  return (
                    <div
                      key={key}
                      className="glass-panel rounded-xl"
                      style={{ padding: '0.95rem 1.05rem', borderLeft: `3px solid ${tone}` }}
                    >
                      <h3 style={{ margin: '0 0 0.45rem', fontSize: '0.9rem', color: tone }}>{heading}</h3>
                      <div className="markdown-body" style={{ fontSize: '0.88rem' }}>
                        <ReactMarkdown>{content}</ReactMarkdown>
                      </div>
                    </div>
                  )
                })}
                <p style={{ margin: '0.25rem 0 0', fontSize: '0.76rem', color: 'var(--text-3)', lineHeight: 1.5 }}>
                  {result.disclaimer}
                </p>
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  )
}
