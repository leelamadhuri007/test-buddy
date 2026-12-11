// Analytics (Stage 13): pass rate over time, each test's record, flaky tests, why runs fail, slow tests.
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Badge, ErrorBox, PageTitle } from '../ui.jsx'

// Status colours (good / critical / warning), always shown with an icon and a word, never colour alone.
const SERIES = [
  { key: 'PASSED', label: 'Passed', icon: '✓', color: '#0aac23' },
  { key: 'FAILED', label: 'Failed', icon: '✗', color: '#dc3c3d' },
  { key: 'OTHER', label: 'Blocked or could not run', icon: '!', color: '#fbb315' },
]
const RANGES = [7, 30, 90]

const pct = (v) => (v == null ? '—' : `${Math.round(v)}%`)
const shortDay = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })

export default function Analytics() {
  const [days, setDays] = useState(30)
  const [s, setS] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    setError(null)
    api.get(`/api/analytics?days=${days}`).then(setS).catch(setError)
  }, [days])

  return (
    <>
      <PageTitle>Analytics</PageTitle>
      <div className="mb-4 flex flex-wrap items-center gap-2" role="group" aria-label="Time range">
        {RANGES.map((d) => (
          <button key={d} className={d === days ? 'btn-primary px-3 py-1.5' : 'btn-ghost px-3 py-1.5'} aria-pressed={d === days} onClick={() => setDays(d)}>
            Last {d} days
          </button>
        ))}
      </div>
      <ErrorBox error={error} />
      {s && (s.totals.runs === 0 ? (
        <div className="card"><p>No finished runs in the last {days} days. Run some tests, then come back.</p></div>
      ) : (
        <>
          <div className="mb-5 grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Tile label="Pass rate" value={pct(s.totals.pass_rate)} note="passed ÷ (passed + failed)" />
            <Tile label="Runs" value={s.totals.runs} note={`${s.totals.PASSED} passed · ${s.totals.FAILED} failed`} />
            <Tile label="Blocked or could not run" value={s.totals.BLOCKED + s.totals.ERROR} note="approvals, device or setup" />
            <Tile label="Flaky tests" value={s.flaky.length} note="switched 2+ times between pass and fail" />
          </div>
          <div className="card mb-5">
            <h2 className="font-semibold">Runs per day</h2>
            <DayChart data={s.by_day} />
          </div>
          {s.flaky.length > 0 && (
            <div className="card mb-5">
              <h2 className="mb-1 font-semibold">Flaky tests</h2>
              <p className="mb-3 text-sm muted">The result switched between passed and failed at least twice in the last 10 results since the plan was last edited, with nothing changed in the plan. Usually timing, test data shared between tests, or an unstable test server. Fix these before trusting their failures.</p>
              <ul className="space-y-2">
                {s.flaky.map((f) => (
                  <li key={f.key} className="flex flex-wrap items-center gap-3">
                    <TestName row={f} />
                    <History statuses={f.window} />
                    <span className="text-sm muted">{f.flips} switches</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="card mb-5">
            <h2 className="mb-3 font-semibold">Tests, worst first</h2>
            <TestTable tests={s.tests} />
          </div>
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="card">
              <h2 className="mb-1 font-semibold">Why runs failed</h2>
              <p className="mb-3 text-sm muted">Test Buddy’s diagnosis of each failed or broken run.</p>
              {s.causes.length ? <Bars rows={s.causes.map((c) => ({ label: c.label, value: c.count, text: `${c.count}` }))} /> : <p className="text-sm">No failures. ✓</p>}
            </div>
            <div className="card">
              <h2 className="mb-1 font-semibold">Slowest tests</h2>
              <p className="mb-3 text-sm muted">Average time per run.</p>
              <Bars rows={s.slowest.map((p) => ({ label: p.name, value: p.avg_seconds, text: `${p.avg_seconds}s`, to: p.plan_id ? `/plans/${p.plan_id}` : null }))} />
            </div>
          </div>
        </>
      ))}
    </>
  )
}

function Tile({ label, value, note }) {
  return (
    <div className="card">
      <div className="text-sm muted">{label}</div>
      <div className="mt-1 text-3xl font-bold tabular-nums">{value}</div>
      {note && <div className="mt-1 text-xs muted">{note}</div>}
    </div>
  )
}

function TestName({ row }) {
  return row.plan_id ? <Link className="font-medium hover:underline" to={`/plans/${row.plan_id}`}>{row.name}</Link> : <span className="font-medium">{row.name}</span>
}

function History({ statuses }) {
  return (
    <span className="inline-flex gap-0.5" aria-label={`Results, oldest first: ${statuses.map((x) => x.toLowerCase()).join(', ')}`}>
      {statuses.map((st, i) => {
        const s = SERIES.find((x) => x.key === st) || SERIES[2]
        return <span key={i} title={s.label} className="inline-flex h-4 w-4 items-center justify-center rounded-sm text-[10px] font-bold" style={{ background: s.color, color: st === 'PASSED' || st === 'FAILED' ? '#fff' : '#0b0b0b' }}>{s.icon}</span>
      })}
    </span>
  )
}

// Stacked columns, one per day: passed, failed, blocked or could not run. Hover or focus a day for its numbers;
// "Show as a table" gives the same numbers without the chart.
function DayChart({ data }) {
  const [hover, setHover] = useState(null)
  const [table, setTable] = useState(false)
  const rows = data.map((d) => ({ ...d, OTHER: d.BLOCKED + d.ERROR }))
  const max = Math.max(1, ...rows.map((d) => d.PASSED + d.FAILED + d.OTHER))
  const W = 760, H = 200, left = 34, bottom = 24, top = 8
  const slot = (W - left) / rows.length
  const bw = Math.min(24, Math.max(3, slot * 0.7))
  const y = (v) => H - bottom - (v / max) * (H - bottom - top)
  const ticks = [...new Set([0, Math.ceil(max / 2), max])]
  const every = Math.ceil(rows.length / 8)
  const h = hover != null ? rows[hover] : null
  return (
    <div className="mt-2">
      <div className="mb-2 flex flex-wrap items-center gap-4 text-sm">
        {SERIES.map((s) => <span key={s.key} className="inline-flex items-center gap-1.5"><span className="inline-block h-3 w-3 rounded-sm" style={{ background: s.color }} />{s.icon} {s.label}</span>)}
        <button className="ml-auto text-sm text-indigo-600 underline dark:text-indigo-400" onClick={() => setTable(!table)}>{table ? 'Show as a chart' : 'Show as a table'}</button>
      </div>
      {table ? (
        <div className="max-h-72 overflow-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left muted"><th className="py-1 pr-3 font-medium">Day</th>{SERIES.map((s) => <th key={s.key} className="py-1 pr-3 text-right font-medium">{s.label}</th>)}<th className="py-1 text-right font-medium">Pass rate</th></tr></thead>
            <tbody>{rows.filter((d) => d.PASSED + d.FAILED + d.OTHER).map((d) => (
              <tr key={d.day} className="border-t border-neutral-100 dark:border-neutral-800"><td className="py-1 pr-3">{shortDay(d.day)}</td>{SERIES.map((s) => <td key={s.key} className="py-1 pr-3 text-right tabular-nums">{d[s.key]}</td>)}<td className="py-1 text-right tabular-nums">{pct(d.pass_rate)}</td></tr>
            ))}</tbody>
          </table>
        </div>
      ) : (
        <div className="relative">
          <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label="Runs per day: passed, failed, and blocked or could not run" onMouseLeave={() => setHover(null)}>
            {ticks.map((t) => (
              <g key={t}>
                <line x1={left} x2={W} y1={y(t)} y2={y(t)} className="stroke-neutral-200 dark:stroke-neutral-800" strokeWidth={t ? 1 : 1.5} />
                <text x={left - 6} y={y(t) + 4} textAnchor="end" className="fill-neutral-500 text-[11px]">{t}</text>
              </g>
            ))}
            {rows.map((d, i) => {
              const x = left + i * slot + (slot - bw) / 2
              let base = 0
              const parts = SERIES.map((s) => ({ s, v: d[s.key] })).filter((p) => p.v > 0)
              return (
                <g key={d.day} tabIndex={0} onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)} aria-label={`${shortDay(d.day)}: ${d.PASSED} passed, ${d.FAILED} failed, ${d.OTHER} blocked or could not run`}>
                  <rect x={left + i * slot} y={top} width={slot} height={H - bottom - top} fill={hover === i ? 'rgba(99,102,241,0.08)' : 'transparent'} />
                  {parts.map((p, k) => {
                    const y0 = y(base), y1 = y(base + p.v)
                    base += p.v
                    const last = k === parts.length - 1
                    const hgt = Math.max(0, y0 - y1 - (k ? 2 : 0))    // 2px gap between stacked parts
                    return last
                      ? <path key={p.s.key} fill={p.s.color} d={roundedTop(x, y1, bw, hgt, Math.min(4, bw / 2, hgt))} />
                      : <rect key={p.s.key} x={x} y={y1} width={bw} height={hgt} fill={p.s.color} />
                  })}
                  {i % every === 0 && <text x={x + bw / 2} y={H - 6} textAnchor="middle" className="fill-neutral-500 text-[11px]">{shortDay(d.day)}</text>}
                </g>
              )
            })}
          </svg>
          {h && (
            <div className="pointer-events-none absolute top-0 rounded-md border border-neutral-200 bg-white px-3 py-2 text-sm shadow dark:border-neutral-700 dark:bg-neutral-900"
              style={{ left: `${Math.min(80, ((left + hover * slot) / W) * 100)}%` }}>
              <div className="mb-1 font-semibold">{shortDay(h.day)}</div>
              {SERIES.map((s) => <div key={s.key} className="flex items-center gap-2"><span className="inline-block h-0.5 w-3" style={{ background: s.color }} /><b className="tabular-nums">{h[s.key]}</b> {s.label.toLowerCase()}</div>)}
              <div className="mt-1 muted">Pass rate {pct(h.pass_rate)}</div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function roundedTop(x, y, w, h, r) {
  if (h <= 0) return ''
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`
}

function TestTable({ tests }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead><tr className="border-b border-neutral-200 text-left muted dark:border-neutral-800">
          <th className="py-2 pr-3 font-medium">Test</th><th className="py-2 pr-3 text-right font-medium">Pass rate</th>
          <th className="py-2 pr-3 text-right font-medium">Runs</th><th className="py-2 pr-3 font-medium">Recent results (oldest first)</th>
          <th className="py-2 pr-3 font-medium">Usually fails at</th><th className="py-2 pr-3 text-right font-medium">Avg time</th><th className="py-2 font-medium">Last</th>
        </tr></thead>
        <tbody>
          {tests.map((t) => (
            <tr key={t.key} className="border-b border-neutral-100 align-top last:border-0 dark:border-neutral-800">
              <td className="py-2 pr-3"><TestName row={t} />{t.flaky && <span className="ml-2 rounded-md border border-amber-500 px-1.5 text-xs font-semibold text-amber-800 dark:text-amber-300">! Flaky</span>}</td>
              <td className="py-2 pr-3 text-right tabular-nums font-semibold">{pct(t.pass_rate)}</td>
              <td className="py-2 pr-3 text-right tabular-nums">{t.runs}</td>
              <td className="py-2 pr-3"><History statuses={t.recent} /></td>
              <td className="py-2 pr-3 text-neutral-700 dark:text-neutral-300">{t.fails_at.map(([where, n]) => <div key={where}>{where} <span className="muted">({n}×)</span></div>)}</td>
              <td className="py-2 pr-3 text-right tabular-nums muted">{t.avg_seconds ? `${t.avg_seconds}s` : ''}</td>
              <td className="py-2">{t.last_id ? <Link to={`/runs/${t.last_id}`}><Badge status={t.last_status} /></Link> : <Badge status={t.last_status} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// One measure per row (a single series): one colour, the value written at the bar's end.
function Bars({ rows }) {
  const max = Math.max(1, ...rows.map((r) => r.value))
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.label} className="grid grid-cols-[minmax(0,10rem)_1fr] items-center gap-3 text-sm">
          <span className="truncate" title={r.label}>{r.to ? <Link className="hover:underline" to={r.to}>{r.label}</Link> : r.label}</span>
          <span className="flex items-center gap-2">
            <span className="h-3 rounded-r bg-indigo-500 dark:bg-indigo-400" style={{ width: `${Math.max(2, (r.value / max) * 85)}%` }} />
            <span className="tabular-nums muted">{r.text}</span>
          </span>
        </li>
      ))}
    </ul>
  )
}
