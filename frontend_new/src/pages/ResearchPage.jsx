import { useState, useRef, useEffect, Fragment } from 'react'
import ReactMarkdown from 'react-markdown'
import { ArrowUp, Scale, Bot, FileText, ChevronDown, ChevronRight, Cpu, Clock } from 'lucide-react'
import { getArchitecture, getSystemStats, runAgentResearch } from '../services/api'
import Vid from '../components/Vid'

const SUGGESTIONS = [
  'What does the Central Goods and Services Tax (Amendment) Bill, 2026 propose?',
  'Explain the National Anti-Doping (Amendment) Bill, 2026',
  'What does The Tribunals Reforms Bill, 2026 change?',
  'Explain The Telecommunications Bill, 2023',
  'Find bills related to criminal law reform',
  'Summarize The Indian Statistical Institute Bill, 2026',
]

const STAGES = [
  'Checking legislative scope & safety',
  'Searching SQLite bills & ChromaDB vectors',
  'Cross-checking facts & sections',
  'Synthesizing grounded answer',
]

function extractUrls(text) {
  const found = (text || '').match(/https?:\/\/[^\s)\]'"<>]+/g) || []
  return [...new Set(found.map((u) => u.replace(/[.,;:]+$/, '')))]
}

function domainOf(url) {
  let label = url.replace(/^https?:\/\//, '').split('/')[0]
  if (label.startsWith('www.')) label = label.slice(4)
  return label
}

const BR_SPLIT_RE = /<br\s*\/?>/gi
const TABLE_SEP_RE = /^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/

function splitTableRow(line) {
  let trimmed = line.trim()
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1)
  if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1)
  return trimmed.split('|').map((c) => c.trim())
}

function renderSafeInline(text) {
  const parts = String(text || '').split(BR_SPLIT_RE)
  return parts.map((part, idx) => (
    <Fragment key={idx}>
      {idx > 0 && <br />}
      <ReactMarkdown
        components={{
          p: ({ children }) => <>{children}</>,
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noopener noreferrer" style={{ color: 'var(--accent-2)', wordBreak: 'break-all' }}>
              {children}
            </a>
          ),
        }}
      >
        {part}
      </ReactMarkdown>
    </Fragment>
  ))
}

function parseMarkdownBlocks(md) {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  let buf = []
  const flushText = () => {
    if (buf.length) {
      blocks.push({ type: 'text', content: buf.join('\n') })
      buf = []
    }
  }

  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    const next = i + 1 < lines.length ? lines[i + 1] : ''
    if (line.includes('|') && TABLE_SEP_RE.test(next)) {
      flushText()
      const headers = splitTableRow(line)
      i += 2
      const rows = []
      while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
        rows.push(splitTableRow(lines[i]))
        i += 1
      }
      blocks.push({ type: 'table', headers, rows })
      continue
    }
    buf.push(line)
    i += 1
  }
  flushText()
  return blocks
}

function SafeResearchMarkdown({ content }) {
  const blocks = parseMarkdownBlocks(content)
  return (
    <>
      {blocks.map((blk, bi) => {
        if (blk.type === 'table') {
          return (
            <div key={bi} style={{ overflowX: 'auto', WebkitOverflowScrolling: 'touch', margin: '0.85rem 0', borderRadius: 10, border: '1px solid var(--border)' }}>
              <table style={{ width: '100%', minWidth: 520, borderCollapse: 'collapse', fontSize: '0.84rem', lineHeight: 1.55 }}>
                <thead>
                  <tr style={{ background: 'var(--surface-2, rgba(99,102,241,0.08))' }}>
                    {blk.headers.map((h, hi) => (
                      <th key={hi} style={{ textAlign: 'left', padding: '0.55rem 0.7rem', borderBottom: '1px solid var(--border)', fontWeight: 700, verticalAlign: 'top' }}>
                        {renderSafeInline(h)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {blk.rows.map((row, ri) => (
                    <tr key={ri} style={{ borderBottom: ri < blk.rows.length - 1 ? '1px solid var(--border)' : 'none' }}>
                      {blk.headers.map((_, ci) => (
                        <td key={ci} style={{ padding: '0.55rem 0.7rem', verticalAlign: 'top', wordBreak: 'break-word' }}>
                          {renderSafeInline(row[ci] ?? '')}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
        return (
          <ReactMarkdown
            key={bi}
            components={{
              a: ({ href, children }) => (
                <a href={href} target="_blank" rel="noopener noreferrer" style={{ color: 'var(--accent-2)', wordBreak: 'break-word' }}>
                  {children}
                </a>
              ),
            }}
          >
            {blk.content.replace(BR_SPLIT_RE, '  \n')}
          </ReactMarkdown>
        )
      })}
    </>
  )
}

function greetingPrefix() {
  const h = new Date().getHours()
  if (h < 12) return 'Good morning,'
  if (h < 17) return 'Good afternoon,'
  return 'Good evening,'
}

const QUERY_BUBBLE = {
  background: 'var(--accent-soft)',
  border: '1px solid rgba(99,102,241,0.25)',
  color: 'var(--text-1)',
  padding: '0.6rem 1rem',
  borderRadius: 16,
  fontSize: '0.9rem',
  maxWidth: '72%',
}

export default function ResearchPage() {
  const [input, setInput] = useState('')
  const [useLlm, setUseLlm] = useState(false)
  const [phase, setPhase] = useState('idle')
  const [activeQuery, setActiveQuery] = useState('')
  const [answer, setAnswer] = useState('')
  const [trace, setTrace] = useState([])
  const [meta, setMeta] = useState(null)
  const [showTrace, setShowTrace] = useState(true)
  const [progress, setProgress] = useState(0)
  const [stats, setStats] = useState(null)
  const [arch, setArch] = useState(null)
  const inputRef = useRef(null)

  const loading = phase === 'processing'

  useEffect(() => {
    let cancelled = false
    Promise.all([
      getSystemStats().catch(() => null),
      getArchitecture().catch(() => null),
    ]).then(([st, ar]) => {
      if (cancelled) return
      if (st?.stats) setStats(st.stats)
      if (ar?.architecture) setArch(ar.architecture)
    })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    if (phase !== 'processing') return
    setProgress(1)
    const iv = setInterval(() => setProgress((p) => Math.min(p + 1, 4)), 2400)
    return () => clearInterval(iv)
  }, [phase])

  const currentOp = STAGES[Math.max(0, Math.min(progress - 1, STAGES.length - 1))]

  const send = async (question) => {
    const q = (question ?? input).trim()
    if (!q || loading) return
    setInput('')
    setActiveQuery(q)
    setAnswer('')
    setTrace([])
    setMeta(null)
    setPhase('processing')
    try {
      const data = await runAgentResearch(q, 6, useLlm)
      if (data?.success) {
        setAnswer(data.answer || '')
        setTrace(Array.isArray(data.trace) ? data.trace : [])
        setMeta({
          mode: data.mode || (useLlm ? 'crewai' : 'rule_based'),
          model: data.model || stats?.active_model || 'groq',
          elapsed_ms: data.elapsed_ms,
          token_usage: data.token_usage || {},
        })
      } else {
        setAnswer(`⚠️ ${data?.error || 'Research failed. Try rephrasing.'}`)
      }
    } catch (err) {
      setAnswer(`Network error: ${err?.response?.data?.error || err?.message || err}. Is the backend on :5000?`)
    } finally {
      setPhase('result')
      inputRef.current?.focus()
    }
  }

  const onSubmit = (e) => {
    e?.preventDefault()
    send()
  }

  const resultUrls = phase === 'result' ? extractUrls(answer) : []

  const totalBills = stats?.total_bills ?? '…'
  const fullTextBills = stats?.bills_with_content ?? '…'
  const vectorsCount = stats?.total_vectors ?? '…'
  const toolsCount = arch?.tools?.length ?? stats?.agent_tools_count ?? 8
  const activeModelName = stats?.active_model || arch?.llm_backends?.[0]?.name || 'groq'

  const KPIS = [
    { icon: Scale, chipBg: 'rgba(99,102,241,0.12)', chipColor: 'var(--accent)', value: String(totalBills), label: 'Bills indexed', sub: `${stats?.total_versions ?? '…'} tracked versions`, purple: true },
    { icon: Bot, chipBg: 'rgba(251,191,36,0.16)', chipColor: '#b45309', value: String(toolsCount), label: 'Agent tools', sub: activeModelName, purple: false },
    { icon: FileText, chipBg: 'rgba(251,191,36,0.16)', chipColor: '#b45309', value: String(fullTextBills), label: 'Full-text bills', sub: `${vectorsCount} ChromaDB chunks`, purple: false },
  ]

  const tok = meta?.token_usage || {}
  const totalTokens = tok.total_tokens ?? null

  return (
    <div className="ask-page" aria-label="Ask VidhanAI chat">
      <header style={{ padding: '1.5rem 2rem 0.9rem', display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: '1rem', flexWrap: 'wrap' }}>
        <div>
          <h1 style={{ fontSize: '1.35rem', fontWeight: 800, letterSpacing: '-0.02em', margin: 0 }}>Ask VidhanAI</h1>
          <p style={{ color: 'var(--text-2)', fontSize: '0.85rem', margin: '0.15rem 0 0' }}>
            Evidence-backed parliamentary research with live execution traces & source citations
          </p>
        </div>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.72rem', fontWeight: 600, color: 'var(--text-2)', cursor: 'pointer', flexShrink: 0, background: 'var(--chat-card)', border: '1px solid var(--border)', borderRadius: 999, padding: '0.45rem 0.9rem', boxShadow: 'var(--shadow-sm)' }}>
          <input
            type="checkbox"
            checked={useLlm}
            onChange={(e) => setUseLlm(e.target.checked)}
            style={{ width: 13, height: 13, accentColor: 'var(--accent)' }}
          />
          CrewAI LLM planner
        </label>
      </header>

      <div style={{ flex: 1, display: 'flex', overflow: 'hidden', position: 'relative' }}>
        <div style={{ pointerEvents: 'none', position: 'absolute', inset: 0, background: 'var(--chat-glow)' }} aria-hidden="true" />
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', minWidth: 0 }}>
          <div style={{ position: 'relative', flex: 1, overflowY: 'auto', padding: '1rem 2rem 1.5rem' }}>

            {phase === 'idle' && (
              <div style={{ position: 'relative', display: 'flex', flexDirection: 'column', alignItems: 'flex-start', justifyContent: 'center', minHeight: '100%', padding: '0.5rem 0' }}>
                <div style={{ position: 'relative', marginBottom: '1.15rem' }}>
                  <Vid size={112} expression="cheerful" lively />
                  <div aria-hidden="true" style={{ position: 'absolute', left: '50%', transform: 'translateX(-50%)', bottom: -12, width: 88, height: 16, borderRadius: '50%', background: 'var(--orb-shadow)', filter: 'blur(5px)' }} />
                </div>
                <h2 style={{ fontSize: 'clamp(1.8rem, 3.6vw, 2.5rem)', fontWeight: 800, letterSpacing: '-0.03em', lineHeight: 1.14, margin: '0 0 0.7rem' }}>
                  {greetingPrefix()}
                  <br />
                  VidhanAI is ready for
                  <br />
                  Parliament.
                </h2>
                <p style={{ color: 'var(--text-2)', fontSize: '1rem', lineHeight: 1.65, margin: 0, maxWidth: '46ch' }}>
                  Ask about indexed Indian bills, provisions, sections, or amendments — every answer cites official sources.
                </p>
              </div>
            )}

            {phase === 'processing' && (
              <div style={{ position: 'relative', display: 'flex', flexDirection: 'column' }}>
                <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: '1rem' }}>
                  <div style={QUERY_BUBBLE}>{activeQuery}</div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '1rem', paddingTop: '1.25rem' }}>
                  <div style={{ display: 'flex', alignItems: 'center', width: 'min(380px, 90%)' }}>
                    {STAGES.map((_, sIdx) => {
                      const s = sIdx + 1
                      const done = s <= progress
                      return (
                        <Fragment key={s}>
                          {sIdx > 0 && (
                            <div style={{ flex: 1, height: 2, borderRadius: 1, background: done ? 'var(--accent)' : 'var(--line-2)', transition: 'background .3s ease' }} />
                          )}
                          <div
                            style={{
                              width: 16, height: 16, borderRadius: '50%', flexShrink: 0,
                              background: done ? 'var(--accent)' : 'transparent',
                              border: done ? 'none' : '2px solid var(--line-2)',
                              boxShadow: done ? '0 0 0 3px var(--accent-soft)' : 'none',
                              transition: 'all .3s ease',
                            }}
                          />
                        </Fragment>
                      )
                    })}
                  </div>
                  <p style={{ color: 'var(--text-2)', fontSize: '0.92rem', fontWeight: 600, margin: 0 }}>{currentOp}</p>
                  <div style={{ position: 'relative', marginTop: '0.75rem' }}>
                    <Vid size={80} expression="cheerful" walking />
                    <div aria-hidden="true" style={{ position: 'absolute', left: '50%', transform: 'translateX(-50%)', bottom: -10, width: 72, height: 14, borderRadius: '50%', background: 'var(--orb-shadow)', filter: 'blur(4px)' }} />
                  </div>
                </div>
              </div>
            )}

            {phase === 'result' && (
              <div style={{ position: 'relative', display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
                <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                  <div style={QUERY_BUBBLE}>{activeQuery}</div>
                </div>
                <div className="card" style={{ padding: '1.25rem 1.4rem', background: 'var(--chat-card)', boxShadow: 'var(--shadow-sm)' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem', flexWrap: 'wrap', marginBottom: '0.75rem' }}>
                    <Vid size={30} lively />
                    <span style={{ fontWeight: 700, fontSize: '0.88rem', color: 'var(--accent-ink)' }}>VidhanAI</span>
                    {meta && (
                      <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap', marginLeft: 'auto' }}>
                        <span className="chip" style={{ fontSize: '0.68rem' }}>
                          {meta.mode === 'crewai' ? 'CrewAI Planner' : 'Grounded Pipeline'}
                        </span>
                        <span className="chip" style={{ fontSize: '0.68rem' }}>
                          <Cpu size={10} /> {meta.model}
                        </span>
                        {meta.elapsed_ms != null && (
                          <span className="chip" style={{ fontSize: '0.68rem' }}>
                            <Clock size={10} /> {(meta.elapsed_ms / 1000).toFixed(2)}s
                          </span>
                        )}
                        {totalTokens != null && totalTokens > 0 && (
                          <span className="chip" style={{ fontSize: '0.68rem' }}>
                            Tokens: {totalTokens.toLocaleString()} (in {tok.prompt_tokens ?? 0} / out {tok.completion_tokens ?? 0})
                          </span>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="markdown-body" style={{ fontSize: '0.93rem', lineHeight: 1.7 }}>
                    <SafeResearchMarkdown content={answer || ''} />
                  </div>

                  {resultUrls.length > 0 && (
                    <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', marginTop: '0.9rem' }}>
                      {resultUrls.slice(0, 5).map((u) => (
                        <a
                          key={u}
                          href={u}
                          target="_blank"
                          rel="noopener noreferrer"
                          style={{
                            display: 'inline-flex', alignItems: 'center', gap: '0.25rem',
                            fontSize: '0.72rem', fontWeight: 600,
                            color: 'var(--accent-2)', background: 'var(--accent-soft)',
                            border: '1px solid rgba(99,102,241,0.25)', borderRadius: 999,
                            padding: '0.2rem 0.6rem', textDecoration: 'none',
                          }}
                        >
                          {domainOf(u)} <span style={{ opacity: 0.6 }}>↗</span>
                        </a>
                      ))}
                    </div>
                  )}

                  {trace.length > 0 && (
                    <div style={{ marginTop: '1rem', paddingTop: '0.8rem', borderTop: '1px solid var(--border)' }}>
                      <button
                        type="button"
                        onClick={() => setShowTrace((t) => !t)}
                        className="btn btn-ghost"
                        style={{ padding: '0.25rem 0.5rem', fontSize: '0.76rem' }}
                      >
                        {showTrace ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                        Execution Trace ({trace.length} step{trace.length === 1 ? '' : 's'})
                      </button>
                      {showTrace && (
                        <ol style={{ listStyle: 'none', padding: 0, margin: '0.55rem 0 0', display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
                          {trace.map((step, i) => (
                            <li key={i} style={{ background: 'var(--surface-2)', borderRadius: 8, padding: '0.5rem 0.7rem', fontSize: '0.76rem' }}>
                              <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center', marginBottom: '0.15rem' }}>
                                <span className="badge badge-vidhan" style={{ fontSize: '0.66rem' }}>{step.agent || `Step ${i + 1}`}</span>
                                {step.description && <span style={{ color: 'var(--text-3)' }}>{step.description}</span>}
                              </div>
                              <div style={{ color: 'var(--text-2)', whiteSpace: 'pre-wrap' }}>{step.output}</div>
                            </li>
                          ))}
                        </ol>
                      )}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right KPI column */}
        <aside className="ask-kpi" style={{ flexShrink: 0, padding: '1.25rem 2rem 1.5rem 2.75rem', overflowY: 'auto' }} aria-label="Key metrics">
          <p style={{ fontFamily: 'var(--font-mono)', fontSize: '0.66rem', letterSpacing: '0.16em', textTransform: 'uppercase', color: 'var(--text-3)', margin: '0 0 0.85rem' }}>
            Right now
          </p>
          {KPIS.map((k) => (
            <div
              key={k.label}
              className="card"
              style={{ padding: '1rem 1.1rem', marginBottom: '0.75rem', display: 'flex', gap: '0.85rem', alignItems: 'center', boxShadow: 'var(--shadow-sm)', background: 'var(--chat-card)' }}
            >
              <span
                style={{
                  width: 42, height: 42, borderRadius: 12, background: k.chipBg, color: k.chipColor,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0,
                }}
                aria-hidden="true"
              >
                <k.icon size={19} />
              </span>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: '1.4rem', fontWeight: 800, letterSpacing: '-0.02em', lineHeight: 1.1, color: k.purple ? 'var(--accent-ink)' : 'var(--text-1)' }}>
                  {k.value}
                </div>
                <div style={{ fontSize: '0.78rem', fontWeight: 600, marginTop: '0.15rem' }}>{k.label}</div>
                <div style={{ fontSize: '0.7rem', color: 'var(--text-3)', marginTop: '0.1rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{k.sub}</div>
              </div>
            </div>
          ))}
          <div className="card" style={{ padding: '0.62rem 0.9rem', borderRadius: 999, fontSize: '0.72rem', color: 'var(--text-2)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', background: 'var(--chat-card)' }}>
            <b style={{ fontFamily: 'var(--font-mono)', color: 'var(--accent-ink)', fontSize: '0.64rem', letterSpacing: '0.14em', marginRight: '0.45rem' }}>LIVE</b>
            {totalBills} bills · {toolsCount} tools · {vectorsCount} vectors
          </div>
        </aside>
      </div>

      {/* Input + suggestions */}
      <div style={{ padding: '1rem 2rem 1.75rem' }}>
        <form onSubmit={onSubmit} style={{ display: 'flex', gap: '0.6rem', alignItems: 'center' }}>
          <input
            ref={inputRef}
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask about bills, provisions, sections, or amendments…"
            disabled={loading}
            className="premium-input"
            style={{ flex: 1, padding: '0.95rem 1.25rem', fontSize: '0.95rem', borderRadius: 18, background: 'var(--chat-card)', borderColor: 'rgba(99,102,241,0.45)', boxShadow: '0 10px 28px rgba(99,102,241,0.12)' }}
            aria-label="Ask a question about Indian legislation"
          />
          <button
            type="submit"
            disabled={loading || !input.trim()}
            className="btn btn-primary"
            style={{ padding: '0.95rem 1.5rem', borderRadius: 18, fontSize: '0.92rem', fontWeight: 700, flexShrink: 0 }}
          >
            {loading ? <><span className="spinner-ring" /> Asking</> : <><span>Ask</span> <ArrowUp size={17} /></>}
          </button>
        </form>
        {phase !== 'processing' && (
          <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.75rem' }}>
            {SUGGESTIONS.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => send(s)}
                className="chip"
                style={{ fontSize: '0.76rem', padding: '0.4rem 0.9rem', background: 'var(--chat-card)' }}
              >
                {s}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
