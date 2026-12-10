import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, PageTitle } from '../ui.jsx'
import { startRun } from './Plans.jsx'

const ACTIONS = {
  tap: { label: 'Tap', target: true, value: false, hint: 'id=loginBtn · text=Log In · desc=Cart · textcontains=Back · add |2 for the 2nd match' },
  type: { label: 'Type text', target: true, value: true, valueHint: 'text to type, or env:NAME to read a secret from the computer' },
  check: { label: 'Check text / shown', target: true, value: true, valueHint: 'exact text expected (leave empty: just check it is shown)' },
  check_not_shown: { label: 'Check NOT shown', target: true, value: false },
  scroll_to: { label: 'Scroll to text', target: true, value: false, hint: 'the visible text to scroll to, e.g. Sauce Labs Onesie' },
  back: { label: 'Press Back', target: false, value: false },
  hide_keyboard: { label: 'Hide keyboard', target: false, value: false, only: 'android' },
  wait: { label: 'Wait (seconds)', target: false, value: true, valueHint: 'seconds, at most 30' },
  open: { label: 'Open address', target: false, value: true, only: 'web', valueHint: 'a full address, or a path like /cart or #/cart' },
  press: { label: 'Press key', target: false, value: true, only: 'web', valueHint: 'Enter, Tab, Escape, ArrowDown…' },
}
const WEB_HINT = 'id=login · text=Log in · desc=Search (label, placeholder or alt text) · testid=cart-count · css=.card a · add |2 for the 2nd match'

const EMPTY = { name: '', instruction: '', platform: 'android', app: { package: '', path: '', url: '' }, steps: [{ action: 'tap', target: '', value: '', description: '' }] }

function clean(plan) {
  const web = plan.platform === 'web'
  const app = web ? { url: plan.app?.url?.trim() || '' } : { package: plan.app?.package?.trim() || '' }
  if (!web && plan.app?.path?.trim()) app.path = plan.app.path.trim()
  return {
    name: plan.name.trim(), instruction: plan.instruction?.trim() || '', ...(web ? { platform: 'web' } : {}), app,
    steps: plan.steps.map((s) => {
      const a = ACTIONS[s.action] || {}
      const out = { action: s.action }
      if (a.target) out.target = (s.target || '').trim()
      if (a.value && s.value !== '') out.value = s.value
      if (s.description?.trim()) out.description = s.description.trim()
      return out
    }),
  }
}

export default function PlanEditor() {
  const { id } = useParams()
  const navigate = useNavigate()
  const [plan, setPlan] = useState(id ? null : EMPTY)
  const [errors, setErrors] = useState([])
  const [error, setError] = useState(null)
  const [saved, setSaved] = useState('')
  const [showJson, setShowJson] = useState(false)
  const [json, setJson] = useState('')

  useEffect(() => {
    if (!id) return
    api.get(`/api/plans/${id}`).then((p) => setPlan({ ...EMPTY, ...p.plan, app: { ...EMPTY.app, ...(p.plan.app || {}) } }))
      .catch(setError)
  }, [id])

  if (!plan) return <ErrorBox error={error} />

  const set = (patch) => { setPlan({ ...plan, ...patch }); setSaved('') }
  const setStep = (i, patch) => set({ steps: plan.steps.map((s, j) => (j === i ? { ...s, ...patch } : s)) })
  const move = (i, d) => {
    const steps = [...plan.steps]; const [s] = steps.splice(i, 1); steps.splice(i + d, 0, s); set({ steps })
  }

  const save = async () => {
    setErrors([]); setError(null)
    const body = clean(plan)
    try {
      const res = id ? await api.put(`/api/plans/${id}`, { plan: body }) : await api.post('/api/plans', { plan: body })
      setSaved('Saved.')
      if (!id) navigate(`/plans/${res.id}`, { replace: true })
      return res.id
    } catch (e) {
      if (e.errors) setErrors(e.errors); else setError(e)
      return null
    }
  }

  const saveAndRun = async () => {
    const pid = await save()
    if (pid) startRun(pid, navigate, setError)
  }

  const remove = async () => {
    if (!window.confirm(`Delete the plan "${plan.name}"? Its past runs stay in Runs.`)) return
    try { await api.del(`/api/plans/${id}`); navigate('/plans') } catch (e) { setError(e) }
  }

  const applyJson = () => {
    try {
      const p = JSON.parse(json)
      setPlan({ ...EMPTY, ...p, app: { ...EMPTY.app, ...(p.app || {}) },
        steps: (p.steps || []).map((s) => ({ target: '', value: '', description: '', ...s, value: s.value ?? '' })) })
      setShowJson(false); setErrors([])
    } catch (e) { setErrors([`That is not valid JSON: ${e.message}`]) }
  }

  return (
    <>
      <PageTitle actions={<>
        {id && <button className="btn-danger" onClick={remove}>Delete</button>}
        <button className="btn-ghost" onClick={() => { setJson(JSON.stringify(clean(plan), null, 2)); setShowJson(!showJson) }}>
          {showJson ? 'Back to form' : 'JSON'}
        </button>
        <button className="btn-ghost" onClick={save}>Save</button>
        <button className="btn-primary" onClick={saveAndRun}>▶ Save &amp; run</button>
      </>}>{id ? 'Edit plan' : 'New plan'}</PageTitle>

      <ErrorBox error={error} />
      {errors.length > 0 && (
        <div role="alert" className="mb-4 rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-300">
          <b>Please fix these before saving:</b>
          <ul className="mt-1 list-disc pl-5">{errors.map((e) => <li key={e}>{e}</li>)}</ul>
        </div>
      )}
      {saved && <p className="mb-3 text-sm text-green-700 dark:text-green-400">✓ {saved}</p>}

      {showJson ? (
        <div className="card">
          <p className="mb-2 text-sm muted">Paste or edit the plan as JSON, then press Use this.</p>
          <textarea className="input mono h-96" value={json} onChange={(e) => setJson(e.target.value)} spellCheck={false} />
          <button className="btn-primary mt-3" onClick={applyJson}>Use this</button>
        </div>
      ) : (
        <>
          <div className="card mb-5 grid gap-4 md:grid-cols-2">
            <label className="text-sm font-medium md:col-span-2">Name
              <input className="input mt-1" value={plan.name} onChange={(e) => set({ name: e.target.value })} placeholder="Log in and add the backpack to the cart" />
            </label>
            <label className="text-sm font-medium md:col-span-2">What should this test prove? <span className="muted font-normal">(optional, shown in the report)</span>
              <textarea className="input mt-1" rows={2} value={plan.instruction} onChange={(e) => set({ instruction: e.target.value })} />
            </label>
            <div className="md:col-span-2 flex flex-wrap gap-4 text-sm" role="radiogroup" aria-label="What is tested">
              {[['android', 'Android app'], ['web', 'Website']].map(([k, label]) => (
                <label key={k} className="flex items-center gap-2">
                  <input type="radio" name="platform" checked={(plan.platform || 'android') === k} onChange={() => set({ platform: k })} /> {label}
                </label>
              ))}
            </div>
            {plan.platform === 'web' ? (
            <label className="text-sm font-medium md:col-span-2">Website address <span className="muted font-normal">(the page the test starts on)</span>
              <input className="input mt-1 mono" value={plan.app.url} onChange={(e) => set({ app: { ...plan.app, url: e.target.value } })} placeholder="https://staging.example.com/" />
            </label>
            ) : (<>
            <label className="text-sm font-medium">App package
              <input className="input mt-1 mono" value={plan.app.package} onChange={(e) => set({ app: { ...plan.app, package: e.target.value } })} placeholder="com.saucelabs.mydemoapp.android" />
            </label>
            <label className="text-sm font-medium">App file <span className="muted font-normal">(optional; otherwise the one in Settings)</span>
              <input className="input mt-1 mono" value={plan.app.path} onChange={(e) => set({ app: { ...plan.app, path: e.target.value } })} placeholder="C:\apps\my-app.apk" />
            </label>
            </>)}
          </div>

          <div className="card">
            <h2 className="mb-3 font-semibold">Steps</h2>
            <ol className="space-y-3">
              {plan.steps.map((s, i) => {
                const a = ACTIONS[s.action] || ACTIONS.tap
                const platform = plan.platform || 'android'
                const hint = platform === 'web' && s.action !== 'scroll_to' && a.hint ? WEB_HINT : a.hint
                return (
                  <li key={i} className="rounded-lg border border-neutral-200 p-3 dark:border-neutral-700">
                    <div className="flex flex-wrap items-start gap-2">
                      <span className="mt-2 w-6 text-right font-bold muted">{i + 1}</span>
                      <select aria-label={`Step ${i + 1} action`} className="input w-44" value={s.action} onChange={(e) => setStep(i, { action: e.target.value })}>
                        {Object.entries(ACTIONS).filter(([k, v]) => !v.only || v.only === platform || k === s.action).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
                      </select>
                      {a.target && <input aria-label={`Step ${i + 1} element`} className="input mono min-w-48 flex-1" value={s.target} placeholder={s.action === 'scroll_to' ? 'text to scroll to' : 'id=loginBtn'} onChange={(e) => setStep(i, { target: e.target.value })} />}
                      {a.value && <input aria-label={`Step ${i + 1} value`} className="input mono min-w-40 flex-1" value={s.value} placeholder={{ wait: '2', open: '/cart', press: 'Enter' }[s.action] || 'value'} onChange={(e) => setStep(i, { value: e.target.value })} />}
                      <div className="flex gap-1">
                        <button className="btn-ghost px-2" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                        <button className="btn-ghost px-2" aria-label="Move down" disabled={i === plan.steps.length - 1} onClick={() => move(i, 1)}>↓</button>
                        <button className="btn-ghost px-2" aria-label="Remove step" onClick={() => set({ steps: plan.steps.filter((_, j) => j !== i) })}>✕</button>
                      </div>
                    </div>
                    <div className="ml-8 mt-2">
                      <input aria-label={`Step ${i + 1} description`} className="input" value={s.description} placeholder="Description in plain English (shown in the report)" onChange={(e) => setStep(i, { description: e.target.value })} />
                      {(hint || a.valueHint) && <p className="mt-1 text-xs muted">{[hint, a.valueHint].filter(Boolean).join(' — ')}</p>}
                    </div>
                  </li>
                )
              })}
            </ol>
            <button className="btn-ghost mt-3" onClick={() => set({ steps: [...plan.steps, { action: 'tap', target: '', value: '', description: '' }] })}>+ Add step</button>
          </div>
        </>
      )}
    </>
  )
}
