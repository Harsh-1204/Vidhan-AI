// Advanced filter panel for ExplorePage. Controlled component — options and state
// live in the parent so dropdowns always reflect live database values.

const selectStyle = {
  width: '100%',
  padding: '0.6rem 0.85rem',
  background: 'var(--surface-2)',
  border: '1px solid var(--border-strong)',
  borderRadius: 10,
  color: 'var(--text-1)',
  fontFamily: 'inherit',
  fontSize: '0.85rem',
  outline: 'none',
  cursor: 'pointer',
}

const labelStyle = {
  display: 'block',
  fontSize: '0.75rem',
  fontWeight: 600,
  color: 'var(--text-2)',
  marginBottom: '0.35rem',
  textTransform: 'uppercase',
  letterSpacing: '0.05em',
}

export default function AdvancedFilters({
  activeFilters,
  onFilterChange,
  ministryOptions = [],
  statusOptions = [],
}) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '0.85rem' }}>
      <div>
        <label htmlFor="af-ministry" style={labelStyle}>Ministry</label>
        <select
          id="af-ministry"
          value={activeFilters.ministry}
          onChange={(e) => onFilterChange('ministry', e.target.value)}
          style={selectStyle}
        >
          <option value="">All Ministries ({ministryOptions.length})</option>
          {ministryOptions.map((m) => (
            <option key={m.value} value={m.value}>{m.label}</option>
          ))}
        </select>
      </div>

      <div>
        <label htmlFor="af-status" style={labelStyle}>Status</label>
        <select
          id="af-status"
          value={activeFilters.status}
          onChange={(e) => onFilterChange('status', e.target.value)}
          style={selectStyle}
        >
          <option value="">All Statuses ({statusOptions.length})</option>
          {statusOptions.map((s) => (
            <option key={s.value} value={s.value}>{s.label}</option>
          ))}
        </select>
      </div>

      <div>
        <label htmlFor="af-from" style={labelStyle}>Introduced From</label>
        <input
          id="af-from"
          type="date"
          value={activeFilters.dateFrom}
          onChange={(e) => onFilterChange('dateFrom', e.target.value)}
          className="premium-input"
          style={{ width: '100%', padding: '0.55rem 0.7rem', fontSize: '0.82rem' }}
        />
      </div>

      <div>
        <label htmlFor="af-to" style={labelStyle}>Introduced To</label>
        <input
          id="af-to"
          type="date"
          value={activeFilters.dateTo}
          onChange={(e) => onFilterChange('dateTo', e.target.value)}
          className="premium-input"
          style={{ width: '100%', padding: '0.55rem 0.7rem', fontSize: '0.82rem' }}
        />
      </div>
    </div>
  )
}
