// Run page sections added in Stage 3: what went wrong (+ fixes), bug report, visual baseline and comparison.
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, fileUrl } from '../api.js'
import { can, useSession } from '../session.jsx'
import { ErrorBox } from '../ui.jsx'

const CATEGORY = {
  APP_CRASH: { icon: '✕', cls: 'border-fail text-fail' },
  APP_BUG: { icon: '✕', cls: 'border-fail text-fail' },
  TEST_PROBLEM: { icon: '✎', cls: 'border-indigo-500 text-indigo-700 dark:text-indigo-300' },
  SLOW: { icon: '◷', cls: 'border-amber-500 text-amber-800 dark:text-amber-300' },
  ENVIRONMENT: { icon: '⚙', cls: 'border-neutral-500 text-neutral-700 dark:text-neutral-300' },
  NEEDS_LOOK: { icon: '?', cls: 'border-neutral-500 text-neutral-700 dark:text-neutral-300' },
  UNKNOWN: { icon: '?', cls: 'border-neutral-500 text-neutral-700 dark:text-neutral-300' },
}

export function Diagnosis({ run, plan, onFixed }) {
  const [error, setError] = useState(null)
  const [done, setDone] = useState('')
  const user = useSession().user
  const d = run.diagnosis
  if (!d) return null
  const c = CATEGORY[d.category] || CATEGORY.UNKNOWN
  const fix = async (f) => {
    setError(null)
    try { await api.post(`/api/runs/${run.id}/fix`, f); setDone(`Step ${f.step} of the plan was updated.`); onFixed?.() } catch (e) { setError(e) }
  }
  return (
    <div className="card mb-5 border-l-4 border-l-fail">
      <div className="text-sm muted">What went wrong</div>
      <h2 className="mt-1 text-lg font-bold">{d.title}</h2>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
        <span className={`rounded-md border px-2 py-0.5 text-xs font-semibold ${c.cls}`}><span aria-hidden>{c.icon}</span> {d.label}</span>
        <span className="muted">{d.sure === 'certain' ? 'certain' : run.device?.platform === 'API' ? 'most likely, check the request and answer' : 'most likely, check the screenshot'}</span>
      </div>
      <p className="mt-2 wrap-any">{d.explanation}</p>
      {d.suggestions?.length > 0 && (
        <>
          <h3 className="mt-3 text-sm font-semibold">What to do</h3>
          <ul className="mt-1 space-y-1.5">
            {d.suggestions.map((s, i) => (
              <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
                <span className="min-w-0 wrap-any">• {s.text}</span>
                {s.fix && run.plan_id && !done && can(user, 'tester') && <button className="btn-ghost px-2 py-1 text-xs" onClick={() => fix(s.fix)}>Use this</button>}
              </li>
            ))}
          </ul>
        </>
      )}
      {done && <p className="mt-2 text-sm text-green-700 dark:text-green-400">✓ {done} Run it again to check.</p>}
      <ErrorBox error={error} />
      {['FAILED', 'ERROR'].includes(run.status) && run.folder && (
        <a className="btn-ghost mt-3" href={`/api/runs/${run.id}/bug-report`}>Download bug report (.md)</a>
      )}
      {plan?.flaky && (
        <p className="mt-3 text-sm"><b>! Possibly flaky:</b> this plan has both passed and failed since it was last edited. Run it again before reporting.</p>
      )}
    </div>
  )
}

// Jira, Slack and Teams: nothing is sent unless a person clicks and confirms.
export function Share({ run, onChange }) {
  const [st, setSt] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const user = useSession().user
  useEffect(() => { api.get('/api/integrations').then(setSt).catch(() => {}) }, [])
  if (!st || !run.folder) return null
  const sent = run.integrations || {}
  const canJira = st.jira.configured && !['PASSED', 'STOPPED'].includes(run.status)
  if (!st.jira.configured && !st.slack.configured && !st.teams?.configured) {
    return <p className="mb-5 text-sm muted">Jira, Slack and Teams are not set up. See <Link className="underline" to="/devices">Devices &amp; settings</Link>.</p>
  }
  const go = async (what, question) => {
    if (!window.confirm(question)) return
    setBusy(what); setError(null)
    try { await api.post(`/api/runs/${run.id}/${what}`); onChange?.() } catch (e) { setError(e) } finally { setBusy('') }
  }
  return (
    !can(user, 'tester') ? null : <div className="card mb-5">
      <h2 className="mb-2 font-semibold">Share</h2>
      <div className="flex flex-wrap items-center gap-2">
        {sent.jira ? (
          <a className="btn-ghost" href={sent.jira.url} target="_blank" rel="noreferrer">Jira {sent.jira.key}{sent.jira.duplicate ? ' (already open)' : ''} ↗</a>
        ) : canJira && (
          <button className="btn-ghost" disabled={!!busy} onClick={() => go('jira',
            `Create a Jira issue in project ${st.jira.project} on ${st.jira.site}?

It contains the bug report, plus the failed step's screenshot and evidence (secrets are already hidden). If an open issue for the same problem exists, Test Buddy links to it instead.`)}>
            {busy === 'jira' ? 'Creating…' : 'Create Jira issue…'}
          </button>
        )}
        {st.slack.configured && (
          <button className="btn-ghost" disabled={!!busy} onClick={() => go('slack', 'Send a short summary of this run to Slack?')}>
            {busy === 'slack' ? 'Sending…' : sent.slack ? 'Send to Slack again…' : 'Send to Slack…'}
          </button>
        )}
        {sent.slack && <span className="text-sm muted">✓ Sent to Slack</span>}
        {st.teams?.configured && (
          <button className="btn-ghost" disabled={!!busy} onClick={() => go('teams', 'Send a short summary of this run to Microsoft Teams?')}>
            {busy === 'teams' ? 'Sending…' : sent.teams ? 'Send to Teams again…' : 'Send to Teams…'}
          </button>
        )}
        {sent.teams && <span className="text-sm muted">✓ Sent to Teams</span>}
      </div>
      <ErrorBox error={error} />
    </div>
  )
}

export function Baseline({ run, plan, onChange }) {
  const [error, setError] = useState(null)
  const user = useSession().user
  if (!plan || run.status !== 'PASSED' || !can(user, 'tester')) return null
  const isBase = plan.baseline_run_id === run.id
  const set = async (runId) => {
    try { await api.put(`/api/plans/${plan.id}/baseline`, { run_id: runId }); onChange() } catch (e) { setError(e) }
  }
  return (
    <div className="mb-5 flex flex-wrap items-center gap-3 text-sm">
      <ErrorBox error={error} />
      {isBase
        ? <><span className="font-semibold">✓ This run is the visual baseline for its plan.</span>
          <button className="btn-ghost px-2 py-1 text-xs" onClick={() => set(null)}>Stop using it</button></>
        : <><button className="btn-ghost" onClick={() => set(run.id)}>Use as visual baseline</button>
          <span className="muted">Later runs of this plan are compared with these screenshots.</span></>}
    </div>
  )
}

export function Visual({ run, plan }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [open, setOpen] = useState(null)
  const base = plan?.baseline_run_id
  useEffect(() => {
    if (!base || base === run.id) return
    setData(null)
    api.get(`/api/runs/${run.id}/visual`).then(setData).catch(setError)
  }, [run.id, base])
  if (!base || base === run.id) return null
  return (
    <div className="card mb-5">
      <h2 className="font-semibold">Visual comparison <span className="text-sm font-normal muted">with baseline run #{base}</span></h2>
      <ErrorBox error={error} />
      {!data && !error && <p className="mt-2 text-sm muted">Comparing screenshots…</p>}
      {data && (
        <>
          {data.note && <p className="mt-1 text-sm muted">{data.note}</p>}
          {data.steps.length > 0 && (
            <p className="mt-2">{data.changed
              ? <b>! {data.changed} of {data.steps.length} screens look different from the baseline.</b>
              : <b>✓ All {data.steps.length} screens look the same as the baseline.</b>}
              {plan?.plan?.platform !== 'web' && <span className="text-sm muted"> The clock and navigation bars are ignored.</span>}</p>
          )}
          <div className="mt-3 overflow-x-auto"><table className="w-full text-sm">
            <thead><tr className="text-left muted"><th className="whitespace-nowrap py-1 pr-3 font-medium">Step</th><th className="py-1 pr-3 font-medium">Screen</th><th className="whitespace-nowrap py-1 pr-3 font-medium">Different</th><th /></tr></thead>
            <tbody>
              {data.steps.map((s) => (
                <tr key={s.number} className="border-t border-neutral-100 dark:border-neutral-800">
                  <td className="py-1.5 pr-3 tabular-nums">{s.number}</td>
                  <td className="py-1.5 pr-3">{s.summary}</td>
                  <td className="py-1.5 pr-3 tabular-nums">{s.changed ? <b>! changed</b> : <span className="muted">same</span>} <span className="whitespace-nowrap muted">{s.changed_percent}%</span></td>
                  <td className="py-1.5 text-right"><button className="btn-ghost whitespace-nowrap px-2 py-1 text-xs" onClick={() => setOpen(open === s.number ? null : s.number)}>{open === s.number ? 'Hide' : 'Show'}</button></td>
                </tr>
              ))}
            </tbody>
          </table></div>
          {open && (() => {
            const s = data.steps.find((x) => x.number === open)
            return (
              <div className="mt-4 grid grid-cols-3 gap-3 text-center text-xs muted">
                {[['Baseline', fileUrl(data.baseline_run_id, s.baseline)], ['This run', fileUrl(run.id, s.current)], ['Differences in red', fileUrl(run.id, s.diff)]].map(([label, src]) => (
                  <figure key={label}><a href={src} target="_blank" rel="noreferrer"><img className="w-full rounded-md border border-neutral-200 dark:border-neutral-700" src={src} alt={`${label}, step ${s.number}`} /></a><figcaption className="mt-1">{label}</figcaption></figure>
                ))}
              </div>
            )
          })()}
        </>
      )}
    </div>
  )
}
