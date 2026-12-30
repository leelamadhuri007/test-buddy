import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { can, useSession } from '../session.jsx'
import { Badge, ErrorBox, PageTitle, usePoll, when } from '../ui.jsx'

// Public demo passwords of the bundled examples (Buddy Shop, My Demo App), shown in the setup hint. Not secrets.
const DEMO_VALUES = { TB_WEB_PASSWORD: 'buddy123', TB_DEMO_PASSWORD: '10203040' }
const KINDS = { web: 'website', api: 'API', android: 'Android app', ios: 'iPhone app' }

function ImportBox({ onDone }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [filename, setFilename] = useState('')
  const [url, setUrl] = useState('')
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const load = async (file) => { if (file) { setText(await file.text()); setFilename(file.name) } }
  const go = async () => {
    setError(null); setResult(null)
    try {
      const r = await api.post('/api/plans/import', { text, filename, url: url.trim() })
      setResult(r); setText(''); setFilename(''); onDone()
    } catch (e) { setError(e) }
  }
  if (!open) return <button className="btn-ghost" onClick={() => setOpen(true)}>Import OpenAPI, Postman or Maestro…</button>
  const kind = { openapi: 'an OpenAPI description', postman: 'a Postman collection', maestro: 'a Maestro flow' }
  return (
    <div className="card">
      <h2 className="mb-1 font-semibold">Import plans</h2>
      <p className="mb-3 text-sm muted">Paste or choose an <b>OpenAPI / Swagger</b> file (.yaml or .json) or a <b>Postman collection</b> (v2.1 .json) to get API plans, or a <b>Maestro flow</b> (.yaml) to get an Android plan. Nothing is run. Anything Test Buddy cannot convert is listed below, never dropped silently. Passwords, tokens and keys are never copied: they are read from environment variables.</p>
      <input type="file" accept=".yaml,.yml,.json" aria-label="File to import" className="mb-2 text-sm" onChange={(e) => load(e.target.files[0])} />
      <textarea className="input mono h-48" value={text} onChange={(e) => { setText(e.target.value); setFilename('') }}
        placeholder={'openapi: 3.0.3\ninfo: {title: My API, version: "1"}\npaths: ...'} aria-label="Text to import" />
      <label className="mt-2 block text-sm font-medium">API address <span className="muted font-normal">(optional: test this server instead of the one in the file)</span>
        <input className="input mt-1 mono" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://api.staging.example.com/" />
      </label>
      <div className="mt-2"><ErrorBox error={error} /></div>
      {result && (
        <div role="status" className="mt-3 text-sm">
          ✓ Read {kind[result.kind]}: {result.plans.length} plan{result.plans.length === 1 ? '' : 's'} added.
          <ul className="mt-1 list-disc pl-5">
            {result.plans.map((p) => <li key={p.id}><Link className="underline" to={`/plans/${p.id}`}>{p.name}</Link> <span className="muted">({p.steps} steps{p.rows ? ', test data' : ''})</span></li>)}
          </ul>
          {result.notes.length > 0 && <><p className="mt-2 font-medium">Please read:</p><ul className="list-disc pl-5 muted">{result.notes.map((n) => <li key={n}>{n}</li>)}</ul></>}
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <button className="btn-primary" disabled={!text.trim()} onClick={go}>Import</button>
        <button className="btn-ghost" onClick={() => setOpen(false)}>Close</button>
      </div>
    </div>
  )
}

export async function startRun(planId, navigate, setError) {
  try {
    const { run_id, run_ids } = await api.post(`/api/plans/${planId}/run`)
    navigate(run_ids?.length > 1 ? '/runs' : `/runs/${run_id}`)          // test data: one run per row
  } catch (e) { setError(e) }
}

export default function Plans() {
  const navigate = useNavigate()
  const [plans, loadError, reload] = usePoll(() => api.get('/api/plans'), 0)
  const [examples] = usePoll(() => api.get('/api/examples'), 0)
  const [error, setError] = useState(null)
  const tester = can(useSession().user, 'tester')
  const [picked, setPicked] = useState([])
  const [started, setStarted] = useState(null)

  const runMany = async (ids) => {
    setError(null); setStarted(null)
    try { setStarted(await api.post('/api/plans/run-many', { plan_ids: ids })); setPicked([]) } catch (e) { setError(e) }
  }

  // Examples that read a variable plans cannot read yet (testers only get "needs"; it never holds a value)
  const missing = [...new Map((examples || []).flatMap((ex) => ex.needs || []).filter((n) => n.status !== 'ok')
    .map((n) => [n.name, n])).values()]
  const listed = [...new Set((examples || []).flatMap((ex) => (ex.needs || []).map((n) => n.name)))].join(',')
  const usedBy = (name) => [...new Set((examples || []).filter((ex) => (ex.needs || []).some((n) => n.name === name))
    .map((ex) => KINDS[ex.plan?.platform || 'android'] || 'app'))].join(', ')    // no platform = Android

  const addExample = async (ex) => {
    try { await api.post('/api/plans', { plan: ex.plan }); reload() } catch (e) { setError(e) }
  }

  return (
    <>
      <PageTitle actions={tester && <><Link className="btn-ghost" to="/plans/new">+ New plan</Link><Link className="btn-primary" to="/record">● Record a test</Link></>}>Test plans</PageTitle>
      <ErrorBox error={error || loadError} />
      {started && (
        <div role="status" className="card mb-4 text-sm">
          ✓ Started {started.runs.length} test{started.runs.length === 1 ? '' : 's'}. Website and API tests run up
          to {started.parallel_runs} at a time; app tests one after another on the device. <Link className="underline" to="/runs">Follow them on Runs</Link>
        </div>
      )}
      {tester && plans?.length > 1 && (
        <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
          <button className="btn-ghost" disabled={!picked.length} onClick={() => runMany(picked)}>▶ Run selected ({picked.length})</button>
          <button className="btn-ghost" onClick={() => runMany(plans.map((p) => p.id))}>▶ Run all {plans.length}</button>
          <span className="muted">Tick plans to run several at once.</span>
        </div>
      )}
      <div className="card">
        {plans?.length === 0 && <p className="muted text-sm">No plans yet. Record one, create one, or add an example below.</p>}
        {plans?.length > 0 && (
          <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {plans.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center gap-3 py-3">
                {tester && plans.length > 1 && <input type="checkbox" aria-label={`Select ${p.name}`} checked={picked.includes(p.id)}
                  onChange={(e) => setPicked(e.target.checked ? [...picked, p.id] : picked.filter((x) => x !== p.id))} />}
                <div className="min-w-0 flex-1">
                  <Link to={`/plans/${p.id}`} className="font-semibold hover:underline">{p.name}</Link>
                  <div className="text-xs muted wrap-any">{p.platform === 'web' ? '🌐 Website · ' : p.platform === 'api' ? '⇄ API · ' : p.platform === 'ios' ? '📱 iPhone · ' : ''}{p.steps} steps · {p.app || 'no app set'} · edited {when(p.updated)}</div>
                </div>
                <div className="flex items-center gap-2 text-xs muted">
                  {p.flaky && <span className="rounded-md border border-amber-500 px-2 py-0.5 font-semibold text-amber-800 dark:text-amber-300" title="Passed and failed since its last edit">! Possibly flaky</span>}
                  {p.baseline_run_id && <span title="Has a visual baseline">◫ baseline</span>}
                  Last run: {p.last_status ? <Badge status={p.last_status} /> : 'never'}
                </div>
                <Link className="btn-ghost" to={`/plans/${p.id}`}>Edit</Link>
                {tester && <button className="btn-primary" onClick={() => startRun(p.id, navigate, setError)}>▶ Run</button>}
              </li>
            ))}
          </ul>
        )}
      </div>
      {tester && <div className="mt-5"><ImportBox onDone={reload} /></div>}
      {examples?.length > 0 && (
        <div className="card mt-5">
          <h2 className="mb-1 font-semibold">Examples</h2>
          <p className="mb-3 text-sm muted">Ready-made plans. Android ones use the free Sauce Labs demo app (set the app file in Devices &amp; settings first). Website ones use Buddy Shop, a demo website that comes with Test Buddy (no phone needed). API ones use the Buddy Shop demo API. The login examples read the demo password from <span className="mono">TB_WEB_PASSWORD</span>: before starting Test Buddy, run <span className="mono">$env:TB_WEB_PASSWORD = "buddy123"; $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"</span> in Windows PowerShell, or <span className="mono">export TB_WEB_PASSWORD="buddy123" TB_PLAN_VARIABLES="TB_WEB_PASSWORD"</span> on macOS and Linux (a public demo password, and the names plans may read).</p>
          {missing.length > 0 && (
            <div role="status" className="mb-3 rounded-md border border-amber-500 p-3 text-sm">
              <p className="font-semibold">Some examples cannot log in yet</p>
              <ul className="mt-1 list-disc pl-5">
                {missing.map((n) => (
                  <li key={n.name}><code>{n.name}</code> ({usedBy(n.name)} examples) {n.status === 'not set'
                    ? 'is listed in TB_PLAN_VARIABLES but has no value.'
                    : 'is not available to test plans: it must be set and listed in TB_PLAN_VARIABLES.'}
                  {DEMO_VALUES[n.name] && <> Its public demo value is <code>{DEMO_VALUES[n.name]}</code>.</>}</li>
                ))}
              </ul>
              <ol className="mt-2 list-decimal pl-5">
                <li>Stop Test Buddy: Ctrl+C in the window where it runs, or stop its container.</li>
                <li>Set {missing.map((n) => n.name).join(' and ')}, and set TB_PLAN_VARIABLES to <code>{listed}</code> (keep any
                  names it already lists, separated by commas). Windows PowerShell: <code>$env:NAME = "value"</code>.
                  macOS and Linux: <code>export NAME=value</code>. Docker: under <code>environment:</code> in your own
                  Compose file (docs/docker.md).</li>
                <li>Start Test Buddy again from that same window. A running Test Buddy does not see variables set later;
                  this message goes away when they are right.</li>
              </ol>
              <p className="mt-2 muted">You can still add these examples now.</p>
            </div>
          )}
          <ul className="space-y-2">
            {examples.map((ex) => (
              <li key={ex.file} className="flex items-center justify-between gap-3 text-sm">
                <span>{ex.plan?.platform === 'web' ? '🌐 ' : ex.plan?.platform === 'api' ? '⇄ ' : ex.plan?.platform === 'ios' ? '📱 ' : ''}{ex.name} <span className="muted">({ex.steps} steps)</span>{(ex.needs || []).filter((n) => n.status !== 'ok').map((n) => (
                  <span key={n.name} className="ml-2 rounded-md border border-amber-500 px-1.5 text-xs">needs {n.name}</span>))}</span>
                {tester && <button className="btn-ghost" onClick={() => addExample(ex)}>Add to my plans</button>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  )
}
