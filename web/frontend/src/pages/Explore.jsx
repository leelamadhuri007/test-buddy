import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, usePoll } from '../ui.jsx'
import { startRun } from './Plans.jsx'

const ENDED = {
  done: 'Goal reached: the last checks pass on the screen.',
  stuck: 'The AI could not reach the goal.',
  limit: 'Stopped at the step limit.',
  blocked: 'Stopped: you did not approve a risky step.',
  stopped: 'Stopped.',
  error: 'Stopped by a problem.',
}

// The AI drives the app live towards a goal; the person watches, approves risky steps, and gets a plan to review.
export function Explore({ status }) {
  const navigate = useNavigate()
  const [goal, setGoal] = useState('')
  const [platform, setPlatform] = useState('web')
  const [url, setUrl] = useState('')
  const [pkg, setPkg] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [state, , reload] = usePoll(() => api.get('/api/ai/explore'), 1000, (s) => s?.active)

  const call = async (what, fn) => {
    setBusy(what); setError(null)
    try { await fn() } catch (e) { setError(e) }
    setBusy(''); reload()
  }
  const start = () => call('start', () => api.post('/api/ai/explore', { goal, platform, url, package: pkg }))
  const answer = (yes) => call('approval', () => api.post('/api/ai/explore/approval', { approve: yes }))
  const stop = () => call('stop', () => api.post('/api/ai/explore/stop'))
  const save = (andRun) => call(andRun ? 'run' : 'save', async () => {
    const p = await api.post('/api/plans', { plan: state.plan })
    if (andRun) await startRun(p.id, navigate, setError)
    else navigate(`/plans/${p.id}`)
  })

  const s = state || {}
  const showing = s.active || s.status
  return (
    <>
      <div className="card mt-4 max-w-3xl">
        <p className="font-semibold">Explore the app live</p>
        <p className="mt-1 text-sm">
          Describe a goal. The AI looks at the screen, chooses one step, Test Buddy does it, and so on until the goal is reached.
          You watch it here, approve risky steps, and get a test plan to review. Nothing is saved until you click.
        </p>
        {status.mock && <p className="mt-2 text-sm font-semibold text-amber-700 dark:text-amber-400">The mock provider is not AI and cannot explore: set up a real provider.</p>}
        {!status.mock && <p className="mt-1 text-xs muted">Each screen (screenshot and element list) is sent to {status.label}. Passwords are never read from the screen; the AI may only type env:NAME or made-up values.</p>}
        <label className="mt-3 block font-semibold" htmlFor="ex-goal">Goal</label>
        <textarea id="ex-goal" className="input mt-1 min-h-20" maxLength={2000} value={goal} onChange={(e) => setGoal(e.target.value)}
          disabled={s.active} placeholder="Add the Trail Backpack to the cart and check the cart shows 1 item" />
        <div className="mt-3 flex flex-wrap gap-4 text-sm">
          {[['web', 'Website'], ['android', 'Android app'], ['ios', 'iPhone app']].map(([k, label]) => (
            <label key={k} className="flex items-center gap-1.5">
              <input type="radio" name="ex-platform" checked={platform === k} onChange={() => setPlatform(k)} disabled={s.active} /> {label}
            </label>
          ))}
        </div>
        {platform === 'android' || platform === 'ios'
          ? <input className="input mono mt-2" value={pkg} onChange={(e) => setPkg(e.target.value)} disabled={s.active}
              placeholder={platform === 'ios' ? 'Bundle id, e.g. com.saucelabs.mydemo.app.ios' : 'App package, e.g. com.saucelabs.mydemoapp.android'}
              aria-label={platform === 'ios' ? 'Bundle id' : 'App package'} />
          : <input className="input mono mt-2" value={url} onChange={(e) => setUrl(e.target.value)} disabled={s.active}
              placeholder="Start address, e.g. http://127.0.0.1:8765/demo-shop/" aria-label="Start address" />}
        <div className="mt-3 flex gap-2">
          {!s.active && <button className="btn-primary" disabled={!goal.trim() || !!busy} onClick={start}>{busy === 'start' ? 'Starting…' : '✦ Start exploring'}</button>}
          {s.active && <button className="btn-ghost" disabled={busy === 'stop'} onClick={stop}>■ Stop</button>}
        </div>
      </div>
      <div className="mt-4 max-w-3xl"><ErrorBox error={error} /></div>

      {showing && (
        <div className="mt-4 grid max-w-6xl gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]" data-testid="exploration">
          <div className="card">
            <p className="text-sm font-semibold">{s.active ? 'The app now' : 'The last screen'}</p>
            {s.version > 0 && <img key={s.version} className="mt-2 w-full rounded border border-neutral-200 dark:border-neutral-700" alt="The app's current screen"
              src={`/api/ai/explore/screen.png?v=${s.version}`} onError={(e) => { e.currentTarget.style.visibility = 'hidden' }} />}
          </div>
          <div className="card">
            {s.approval && (
              <div className="mb-3 rounded-lg border-2 border-amber-400 bg-amber-50 p-3 text-amber-900 dark:bg-amber-950 dark:text-amber-200" role="alert">
                <p className="font-semibold">The AI wants to: {s.approval.description || s.approval.summary}</p>
                <p className="text-sm">This step {s.approval.reason}. Allow it?</p>
                <div className="mt-2 flex gap-2">
                  <button className="btn-primary" disabled={!!busy} onClick={() => answer(true)}>Yes, do it</button>
                  <button className="btn-ghost" disabled={!!busy} onClick={() => answer(false)}>No, stop here</button>
                </div>
              </div>
            )}
            <p className="font-semibold">{s.active ? 'Exploring…' : ENDED[s.status] || s.status}</p>
            {s.message && <p className="mt-1 text-sm">{s.message}</p>}
            <ol className="mt-3 space-y-2 text-sm">
              {(s.log || []).map((e) => (
                <li key={e.turn} className="border-l-2 border-neutral-300 pl-2 dark:border-neutral-600">
                  <div>
                    <b>{e.turn}.</b>{' '}
                    {e.step?.checks ? `Final checks: ${e.step.checks.map((c) => c.description || c.target).join('; ')}`
                      : e.step ? (e.step.description || `${e.step.action} ${e.step.target || ''}`) : e.status}
                    {e.outcome && <span className={`ml-2 text-xs ${e.outcome === 'done' || e.outcome === 'checks passed' ? 'text-green-700 dark:text-green-400' : 'text-amber-700 dark:text-amber-400'}`}>{e.outcome}</span>}
                  </div>
                  {e.thought && <div className="text-xs muted">{s.mock ? 'Mock' : 'AI'}: {e.thought}</div>}
                </li>
              ))}
            </ol>
            {!s.active && s.usage?.length > 0 && !s.mock && (
              <p className="mt-3 text-xs muted">
                {s.usage.length} AI request(s), {s.usage.reduce((a, u) => a + u.input_tokens + u.output_tokens, 0).toLocaleString()} tokens
                {s.usage.every((u) => u.cost_usd !== null) ? `, about $${s.usage.reduce((a, u) => a + u.cost_usd, 0).toFixed(4)}` : ', cost not known'}
              </p>
            )}
            {!s.active && s.steps?.length > 0 && (
              <div className="mt-4 border-t border-neutral-200 pt-3 dark:border-neutral-700" data-testid="explored-plan">
                <p className="font-semibold">The test plan ({s.steps.length} {s.steps.length === 1 ? 'step' : 'steps'})</p>
                <ol className="mt-2 space-y-1 text-sm">
                  {s.steps.map((st, i) => (
                    <li key={i}>{i + 1}. {st.description || st.action} <span className="mono muted wrap-any">{st.action} {st.target || ''}{st.value ? ` = ${st.value}` : ''}</span></li>
                  ))}
                </ol>
                {Object.keys(s.made_up || {}).length > 0 && <p className="mt-2 text-xs muted">Made-up values used while exploring: {Object.entries(s.made_up).map(([k, v]) => `${k} = ${v}`).join(' · ')}. The plan makes new ones each run.</p>}
                {s.status !== 'done' && <p className="mt-2 text-sm text-amber-700 dark:text-amber-400">The goal was not reached: add the missing steps and a check in the editor.</p>}
                <div className="mt-3 flex flex-wrap gap-2">
                  <button className="btn-ghost" disabled={!!busy} onClick={() => save(false)}>{busy === 'save' ? 'Saving…' : 'Save and open in editor'}</button>
                  {s.status === 'done' && <button className="btn-primary" disabled={!!busy} onClick={() => save(true)}>{busy === 'run' ? 'Starting…' : '▶ Save and run'}</button>}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </>
  )
}
