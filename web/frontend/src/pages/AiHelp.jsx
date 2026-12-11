import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox } from '../ui.jsx'

// Failed runs: the AI explains the failure, or proposes a fix to the plan. A fix is saved only after the person
// approves it, and the plan is then run again to check it. Everything here is labelled as written by AI (or MOCK).
export function AiHelp({ run, tester, onPlanChanged }) {
  const navigate = useNavigate()
  const [status, setStatus] = useState(null)
  const [saved, setSaved] = useState({ explanation: null, fix: null })
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [accept, setAccept] = useState(false)

  useEffect(() => {
    api.get('/api/ai/status').then(setStatus).catch(() => setStatus(null))
    api.get(`/api/runs/${run.id}/ai`).then(setSaved).catch(() => {})
  }, [run.id])

  if (!['FAILED', 'ERROR'].includes(run.status) || !run.folder) return null
  const ready = status?.configured
  const go = async (what) => {
    setBusy(what); setError(null)
    try {
      const out = await api.post(`/api/runs/${run.id}/ai/${what}`)
      setSaved((s) => ({ ...s, [what === 'explain' ? 'explanation' : 'fix']: out }))
      setAccept(false)
    } catch (e) { setError(e) }
    setBusy('')
  }
  const apply = async () => {
    setBusy('apply'); setError(null)
    try {
      const out = await api.post(`/api/runs/${run.id}/ai/fix/apply`, { accept_warnings: accept })
      onPlanChanged?.()
      if (out.run_ids?.length === 1) navigate(`/runs/${out.run_ids[0]}`)
      else if (out.run_ids?.length > 1) navigate('/runs')
      else { setError({ message: out.message }); setSaved((s) => ({ ...s, fix: { ...s.fix, applied: { at: 'now' } } })) }
    } catch (e) { setError(e) }
    setBusy('')
  }
  const undo = async () => {
    setBusy('undo'); setError(null)
    try {
      await api.post(`/api/runs/${run.id}/ai/fix/undo`)
      setSaved((s) => ({ ...s, fix: { ...s.fix, undone: { at: 'now' } } }))
      onPlanChanged?.()
    } catch (e) { setError(e) }
    setBusy('')
  }
  const { explanation: ex, fix } = saved

  return (
    <div className="card mb-5" data-testid="ai-help">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">AI help</h2>
        {ready && tester && (
          <div className="flex flex-wrap gap-2">
            <button className="btn-ghost" disabled={!!busy} onClick={() => go('explain')}>
              {busy === 'explain' ? 'Explaining…' : ex ? '✦ Explain again' : '✦ Explain with AI'}
            </button>
            {run.plan_id && (
              <button className="btn-ghost" disabled={!!busy} onClick={() => go('fix')}>
                {busy === 'fix' ? 'Looking for a fix…' : fix ? '✦ Suggest another fix' : '✦ Suggest a fix with AI'}
              </button>
            )}
          </div>
        )}
      </div>
      {!ready && (
        <p className="mt-1 text-sm muted">
          An AI can explain this failure and suggest a fix. <Link className="text-indigo-600 underline dark:text-indigo-400" to="/agent">Set up AI</Link> to use it.
        </p>
      )}
      {ready && !status.mock && !ex && !fix && (
        <p className="mt-1 text-sm muted">The steps, the failure screen and its screenshot are sent to {status.label}. Passwords are never read from the screen.</p>
      )}
      <div className="mt-2"><ErrorBox error={error} /></div>

      {ex && (
        <div className="mt-3 rounded-lg border border-neutral-200 p-3 dark:border-neutral-700" data-testid="ai-explanation">
          <WhoWrote item={ex} />
          <p className="mt-2"><b>{ex.label}:</b> {ex.summary}</p>
          {ex.cause && <p className="mt-1 text-sm"><b>Why:</b> {ex.cause}</p>}
          <List title="Evidence" items={ex.evidence} />
          <List title="What to do" items={ex.next_steps} />
        </div>
      )}

      {fix && (
        <div className="mt-3 rounded-lg border border-neutral-200 p-3 dark:border-neutral-700" data-testid="ai-fix">
          <WhoWrote item={fix} what="Proposed" />
          <p className="mt-2 text-sm">{fix.explanation}</p>
          {fix.diff.length === 0 && (
            <p className="mt-2 text-sm font-semibold">
              {fix.kind === 'app_bug' ? 'No change: the AI thinks the app is wrong, not the test.' : 'No change proposed.'}
            </p>
          )}
          {fix.diff.length > 0 && (
            <ul className="mt-2 space-y-1.5 text-sm">
              {fix.diff.map((d, i) => (
                <li key={i}>
                  <b>Step {d.step}:</b>{' '}
                  {d.change === 'edit' && <><span className="mono line-through muted">{d.before}</span> → <span className="mono">{d.after}</span></>}
                  {d.change === 'insert_before' && <>add before it: <span className="mono">{d.after}</span></>}
                  {d.change === 'remove' && <>remove <span className="mono line-through">{d.before}</span></>}
                  {d.why && <div className="text-xs muted">because: {d.why}</div>}
                </li>
              ))}
            </ul>
          )}
          {fix.warnings.length > 0 && !fix.applied && (
            <div className="mt-3 rounded-lg border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
              {fix.warnings.map((w, i) => <p key={i}>⚠ {w}</p>)}
              <label className="mt-2 flex items-center gap-2 font-semibold">
                <input type="checkbox" checked={accept} onChange={(e) => setAccept(e.target.checked)} /> I understand
              </label>
            </div>
          )}
          {fix.diff.length > 0 && tester && !fix.applied && (
            <div className="mt-3">
              <button className="btn-primary" disabled={!!busy || (fix.warnings.length > 0 && !accept)} onClick={apply}>
                {busy === 'apply' ? 'Saving…' : '✓ Approve: save the fix and run again'}
              </button>
              <p className="mt-1 text-xs muted">Nothing changes until you approve. You can undo it afterwards.</p>
            </div>
          )}
          {fix.applied && (
            <p className="mt-3 text-sm">
              {fix.undone ? 'The fix was applied, then undone.' : <>The fix is saved in the plan{fix.check_runs?.length ? <> and was <Link className="text-indigo-600 underline dark:text-indigo-400" to={`/runs/${fix.check_runs[0]}`}>run again</Link></> : ''}.</>}
              {!fix.undone && tester && <button className="btn-ghost ml-2" disabled={!!busy} onClick={undo}>{busy === 'undo' ? 'Undoing…' : 'Undo the fix'}</button>}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

function WhoWrote({ item, what = 'Written' }) {
  const tokens = (item.usage || []).reduce((s, u) => s + u.input_tokens + u.output_tokens, 0)
  const costs = (item.usage || []).map((u) => u.cost_usd)
  const cost = costs.length && costs.every((c) => c !== null) ? costs.reduce((a, b) => a + b, 0) : null
  return item.mock
    ? <span className="rounded bg-amber-400 px-2 py-0.5 text-xs font-bold text-black">MOCK — NOT AI: fixed rules</span>
    : (
      <p className="text-xs muted">
        <span className="mr-1 rounded bg-indigo-600 px-2 py-0.5 font-bold text-white">AI</span>
        {what} by {item.provider} {item.model}. Check it against the steps and screenshots below.
        {tokens > 0 && ` · ${tokens.toLocaleString()} tokens`}{cost !== null ? ` · about $${cost.toFixed(4)}` : tokens > 0 ? ' · cost not known' : ''}
      </p>
    )
}

function List({ title, items }) {
  if (!items?.length) return null
  return (
    <div className="mt-2 text-sm">
      <b>{title}</b>
      <ul className="list-disc pl-5">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </div>
  )
}
