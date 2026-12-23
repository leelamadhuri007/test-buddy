import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Badge, ErrorBox, FINISHED, PageTitle, usePoll, when } from '../ui.jsx'

function Tile({ label, value, note }) {
  return (
    <div className="card">
      <div className="text-sm muted">{label}</div>
      <div className="mt-1 text-3xl font-bold tabular-nums">{value}</div>
      {note && <div className="mt-1 text-xs muted">{note}</div>}
    </div>
  )
}

export function RunTable({ runs }) {
  if (!runs?.length) return <p className="muted text-sm">No runs yet.</p>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead><tr className="border-b border-neutral-200 text-left muted dark:border-neutral-800">
          <th className="py-2 pr-3 font-medium">Result</th><th className="py-2 pr-3 font-medium">Test</th>
          <th className="py-2 pr-3 font-medium">Steps</th><th className="py-2 pr-3 font-medium">Why</th>
          <th className="py-2 pr-3 font-medium">When</th><th className="py-2 font-medium text-right">Time</th>
        </tr></thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id} className="border-b border-neutral-100 align-top last:border-0 dark:border-neutral-800">
              <td className="py-2.5 pr-3"><Link to={`/runs/${r.id}`}><Badge status={r.status} /></Link></td>
              <td className="py-2.5 pr-3"><Link className="font-medium hover:underline" to={`/runs/${r.id}`}>{r.plan_name}</Link></td>
              <td className="py-2.5 pr-3 tabular-nums muted whitespace-nowrap">
                {r.counts ? `${r.counts.PASSED} passed${r.counts.FAILED ? `, ${r.counts.FAILED} failed` : ''}` : ''}
              </td>
              <td className="py-2.5 pr-3 max-w-md text-neutral-700 dark:text-neutral-300">{r.message}</td>
              <td className="py-2.5 pr-3 whitespace-nowrap muted">{when(r.created)}</td>
              <td className="py-2.5 text-right tabular-nums muted">{r.seconds ? `${Math.round(r.seconds)}s` : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function Dashboard() {
  const [s, error] = usePoll(() => api.get('/api/summary'), 2000,
    (d) => d?.last_run && !FINISHED.includes(d.last_run.status))
  const [doctor] = usePoll(() => api.get('/api/doctor'), 0)
  const named = (status) => (doctor?.areas || []).filter((a) => a.status === status).map((a) => a.name)
  const ready = named('ready')
  const missing = named('setup')
  const calm = ready.includes('Websites') && ready.includes('APIs')          // nothing a beginner needs is missing

  return (
    <>
      <PageTitle actions={<Link className="btn-primary" to="/plans">Run a test</Link>}>Dashboard</PageTitle>
      <ErrorBox error={error} />
      {/* iPhone apps alone are no reason for a note: they are optional, and need a Mac */}
      {doctor && !doctor.ready && missing.some((name) => name !== 'iPhone apps') && (
        <div className={calm ? 'card mb-4 text-sm' : 'mb-4 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200'}>
          {ready.length > 0 && <><b>Ready to test:</b> {ready.join(', ')}. </>}
          <b>Not set up:</b> {missing.join(', ')}.{' '}
          <Link className="underline" to="/devices">See what is missing</Link>
        </div>
      )}
      {s && (
        <>
          <div className="mb-5 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Tile label="Test plans" value={s.plans} />
            <Tile label="Runs" value={s.runs} note={s.runs ? `${s.by_status.PASSED} passed · ${s.by_status.FAILED} failed · ${s.by_status.BLOCKED + s.by_status.ERROR} blocked or error` : 'none yet'} />
            <Tile label="Pass rate" value={s.pass_rate === null ? '—' : `${s.pass_rate}%`}
              note={s.recent_count ? `last ${s.recent_count} run${s.recent_count === 1 ? '' : 's'}` : 'no runs yet'} />
          </div>
          <div className="card">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="font-semibold">Recent runs</h2>
              <Link className="text-sm text-indigo-600 hover:underline dark:text-indigo-400" to="/runs">All runs</Link>
            </div>
            <RunTable runs={s.recent} />
            {!s.plans && <p className="mt-2 text-sm">Start by adding a test plan: <Link className="text-indigo-600 underline dark:text-indigo-400" to="/plans">Test plans</Link>.</p>}
          </div>
        </>
      )}
    </>
  )
}
