import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { can, useSession } from '../session.jsx'
import { Badge, ErrorBox, FINISHED, PageTitle, usePoll, when } from '../ui.jsx'
import { startRun } from './Plans.jsx'

const FIRST_TEST = 'Website: my first test'          // an example in engine/examples: needs no password or setting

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

// Until something has run: adds the first-test example to the plans and runs it. Its plan may already be there from a
// try that could not start: then that plan is run, not a second one. Any other plan means the person is not new.
function FirstTest({ websitesReady }) {
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [plans, , reload] = usePoll(() => api.get('/api/plans'), 2000)

  const go = async () => {
    setBusy(true); setError(null)
    try {
      let plan = (await api.get('/api/plans')).find((p) => p.name === FIRST_TEST)
      if (!plan) {
        const example = (await api.get('/api/examples')).find((ex) => ex.name === FIRST_TEST)
        if (!example) throw new Error(`This copy of Test Buddy is incomplete: the example "${FIRST_TEST}" is missing from engine/examples. Download Test Buddy again, or add another example in Test plans.`)
        plan = await api.post('/api/plans', { plan: example.plan })
        reload()
      }
      await startRun(plan.id, navigate, setError)
    } catch (e) { setError(e) }
    setBusy(false)
  }
  if (!plans?.every((p) => p.name === FIRST_TEST)) return null

  return (
    <div className="card mb-5">
      <h2 className="mb-1 font-semibold">New here?</h2>
      <p className="mb-3 text-sm">See Test Buddy test a small demo website that comes with it. It takes a few seconds and needs no password or phone.</p>
      <ErrorBox error={error} />
      {error && <p className="mb-3 text-sm">{plans.length > 0 && <>The test is in <Link className="text-indigo-600 underline dark:text-indigo-400" to="/plans">Test plans</Link>, but it did not start. </>}Fix the problem above, then click the button again.</p>}
      {websitesReady
        ? <button className="btn-primary" disabled={busy} onClick={go}>{busy ? 'Starting…' : '▶ Run your first test'}</button>
        : <p className="text-sm">First, website testing needs setting up on this computer: <Link className="text-indigo-600 underline dark:text-indigo-400" to="/devices">see what is missing</Link>.</p>}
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
  const tester = can(useSession().user, 'tester')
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
          {tester && !s.runs && <FirstTest websitesReady={!missing.includes('Websites')} />}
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
