import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, PageTitle } from '../ui.jsx'
import { startRun } from './Plans.jsx'

const UI = ['android', 'ios', 'web']
const APPS = ['android', 'ios']
const ACTIONS = {
  request: { label: 'Send request', target: true, value: true, on: ['api'], hint: 'method and path: GET /products · POST /cart · GET /orders/{{order_id}}', valueHint: 'body as JSON (optional); secrets as {{env:NAME}}' },
  check_status: { label: 'Check status', target: false, value: true, on: ['api'], valueHint: 'e.g. 200, 201, 404 or 2xx' },
  save: { label: 'Save a value', target: true, value: true, on: ['api'], hint: 'json=token · json=items[0].id', valueHint: 'a name; later steps use it as {{name}}' },
  check_time: { label: 'Check speed (ms)', target: false, value: true, on: ['api'], valueHint: 'the most milliseconds the last request may take' },
  tap: { label: 'Tap', target: true, value: false, on: UI, hint: 'id=loginBtn · text=Log In · desc=Cart · textcontains=Back · add |2 for the 2nd match' },
  type: { label: 'Type text', on: UI, target: true, value: true, valueHint: 'text to type, or env:NAME to read a secret from the computer' },
  check: { label: 'Check text / shown', target: true, value: true, valueHint: 'exact text expected (leave empty: just check it is shown)' },
  check_not_shown: { label: 'Check NOT shown', target: true, value: false },
  scroll_to: { label: 'Scroll to text', on: UI, target: true, value: false, hint: 'the visible text to scroll to, e.g. Sauce Labs Onesie' },
  back: { label: 'Press Back', on: UI, target: false, value: false },
  hide_keyboard: { label: 'Hide keyboard', target: false, value: false, on: APPS },
  swipe: { label: 'Swipe', target: true, value: true, on: APPS, hint: 'optional: the element to swipe on (a carousel, a list); empty = the whole screen', valueHint: 'up, down, left or right (the way the finger moves)' },
  long_press: { label: 'Long press', target: true, value: true, on: APPS, valueHint: 'seconds to hold (optional, default 1)' },
  double_tap: { label: 'Double tap', target: true, value: false, on: APPS },
  drag: { label: 'Drag and drop', target: true, value: true, on: APPS, valueHint: 'the element to drop it on, e.g. id=cartIcon' },
  pinch: { label: 'Pinch (zoom)', target: true, value: true, on: APPS, hint: 'optional: the element to zoom; empty = the whole screen', valueHint: 'out (zoom in) or in (zoom out)' },
  wait: { label: 'Wait (seconds)', target: false, value: true, valueHint: 'seconds, at most 30' },
  open: { label: 'Open address', target: false, value: true, on: ['web'], valueHint: 'a full address, or a path like /cart or #/cart' },
  press: { label: 'Press key', target: false, value: true, on: ['web'], valueHint: 'Enter, Tab, Escape, ArrowDown…' },
  check_accessibility: { label: 'Check accessibility', target: true, value: true, on: UI, hint: 'empty = the whole screen; websites: css=main for a part of the page', valueHint: 'lowest problem level that fails: critical, serious (default), moderate or minor; optional ignore:rule-id' },
  check_speed: { label: 'Check page speed', target: false, value: true, on: ['web'], valueHint: 'limits for the last page load: load<3000 lcp<2500 cls<0.1 tbt<300 (ms; cls has no unit)' },
  load_test: { label: 'Load test', target: true, value: true, on: ['api'], hint: 'GET or HEAD and a path: GET /products', valueHint: 'requests=50 at_once=5 p95<800 avg<400 errors=0 (test servers only; at most 500 requests, 10 at once)' },
}
const API_CHECK_HINT = 'json=items[0].name · json=items.length · header=Content-Type'
const IOS_HINT = 'id=login-button (accessibility identifier) · text=Log In · desc=Cart · predicate=label BEGINSWITH "Add" · chain=**/XCUIElementTypeCell[1] · add |2 for the 2nd match'
const WEB_HINT = 'id=login · text=Log in · desc=Search (label, placeholder or alt text) · testid=cart-count · css=.card a · add |2 for the 2nd match'

const EMPTY = { name: '', instruction: '', platform: 'android', app: { package: '', bundle_id: '', path: '', url: '' }, steps: [{ action: 'tap', target: '', value: '', description: '' }] }

// Plans store a request's body as JSON and its headers as an object; the form edits both as text.
export function normalize(p) {
  return { ...EMPTY, ...p, app: { ...EMPTY.app, ...(p.app || {}) },
    steps: (p.steps || []).map((s) => ({ target: '', description: '', ...s,
      value: s.body !== undefined ? (typeof s.body === 'string' ? s.body : JSON.stringify(s.body)) : (s.value ?? ''),
      body: undefined,
      headersText: Object.entries(s.headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n') })) }
}

function clean(plan) {
  const platform = plan.platform || 'android'
  const app = platform === 'android' ? { package: plan.app?.package?.trim() || '' }
    : platform === 'ios' ? { bundle_id: plan.app?.bundle_id?.trim() || '' } : { url: plan.app?.url?.trim() || '' }
  if (APPS.includes(platform) && plan.app?.path?.trim()) app.path = plan.app.path.trim()
  if (platform === 'ios') for (const k of ['device', 'os_version']) if (plan.app?.[k]) app[k] = plan.app[k]
  if (platform === 'api' && plan.app?.headers && Object.keys(plan.app.headers).length) app.headers = plan.app.headers
  return {
    name: plan.name.trim(), instruction: plan.instruction?.trim() || '', ...(platform !== 'android' ? { platform } : {}), app,
    ...((typeof plan.data === 'string' || plan.data?.length) ? { data: plan.data } : {}),
    ...(plan.seed !== undefined && plan.seed !== '' ? { seed: plan.seed } : {}),
    steps: plan.steps.map((s) => {
      const a = ACTIONS[s.action] || {}
      const out = { action: s.action }
      if (a.target) out.target = (s.target || '').trim()
      if (s.action === 'request') {
        if (s.value?.trim()) { try { out.body = JSON.parse(s.value) } catch { out.value = s.value } }
        const headers = {}
        for (const line of (s.headersText || '').split('\n')) {
          const i = line.indexOf(':')
          if (i > 0) headers[line.slice(0, i).trim()] = line.slice(i + 1).trim()
        }
        if (Object.keys(headers).length) out.headers = headers
      } else if (a.value && s.value !== '') out.value = s.value
      if (s.description?.trim()) out.description = s.description.trim()
      return out
    }),
  }
}

// Download the saved plan as code (Playwright, Selenium, Appium, Cucumber or a Python API test).
function ExportBox({ id, platform }) {
  const [formats, setFormats] = useState([])
  const [fmt, setFmt] = useState('')
  const [styles, setStyles] = useState([])
  const [style, setStyle] = useState('plain')
  const [actor, setActor] = useState('')
  useEffect(() => {
    api.get(`/api/export-formats?platform=${platform || 'android'}`)
      .then((f) => { setFormats(f); setFmt(f[0]?.id || '') }).catch(() => setFormats([]))
  }, [platform])
  useEffect(() => { api.get('/api/cucumber-styles').then(setStyles).catch(() => setStyles([])) }, [])
  if (!formats.length) return null
  const cucumber = formats.find((f) => f.id === fmt)?.styles
  const chosen = styles.find((s) => s.id === style)
  const query = new URLSearchParams({ to: fmt, ...(cucumber ? { style, actor } : {}) })
  return (
    <div className="card mb-4 flex flex-wrap items-center gap-3 text-sm">
      <span className="font-semibold">Export as code</span>
      <select className="input w-auto" aria-label="Code format" value={fmt} onChange={(e) => setFmt(e.target.value)}>
        {formats.map((f) => <option key={f.id} value={f.id}>{f.label}</option>)}
      </select>
      {cucumber && (
        <>
          <select className="input w-auto" aria-label="Step style" value={style} onChange={(e) => setStyle(e.target.value)}>
            {styles.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          {chosen?.actor !== '' && chosen && (
            <input className="input w-40" aria-label="Who does the steps" placeholder={chosen.actor}
                   maxLength={40} value={actor} onChange={(e) => setActor(e.target.value)} />
          )}
        </>
      )}
      <a className="btn-ghost" href={`/api/plans/${id}/export?${query}`} download>Download</a>
      <span className="muted">
        {cucumber
          ? 'A zip: the feature file, the Java steps that run it, and HOW-TO-RUN.md. Your team\'s own wording: a style file, with testbuddy export --style.'
          : 'The last saved version. Secrets stay in environment variables; risky steps only run with TB_APPROVE_RISKY=yes.'}
      </span>
    </div>
  )
}

// The same rule as the engine: whole numbers and true/false become numbers and booleans; 01234 stays text.
function typed(v) {
  const s = String(v).trim()
  if (/^-?(0|[1-9]\d{0,14})$/.test(s) || /^-?(0|[1-9]\d*)\.\d+$/.test(s)) return Number(s)
  if (/^(true|false)$/i.test(s)) return s.toLowerCase() === 'true'
  return v
}

// Test data: the plan runs once per row; {{column}} in any step is that row's value.
function TestData({ rows, onChange }) {
  const [error, setError] = useState(null)
  const data = Array.isArray(rows) ? rows : []
  const columns = [...new Set(data.flatMap((r) => Object.keys(r)))]
  const setCell = (i, col, v) => onChange(data.map((r, j) => (j === i ? { ...r, [col]: typed(v) } : r)))
  const addColumn = () => {
    const name = window.prompt('Column name (letters, digits and _; steps use it as {{name}})')?.trim()
    if (!name) return
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) { setError(new Error('A column name is letters, digits and _, like user_email.')); return }
    setError(null)
    onChange((data.length ? data : [{}]).map((r) => ({ ...r, [name]: r[name] ?? '' })))
  }
  const removeColumn = (col) => onChange(data.map(({ [col]: _, ...r }) => r).filter((r) => Object.keys(r).length))
  const load = async (file) => {
    if (!file) return
    setError(null)
    try { onChange((await api.post('/api/test-data/parse', { text: await file.text(), filename: file.name })).rows) } catch (e) { setError(e) }
  }
  if (typeof rows === 'string') return <p className="text-sm muted">Test data comes from the file <span className="mono">{rows}</span> next to the plan (command line only). Load that file here to use it in the web app.</p>
  return (
    <>
      <p className="mb-3 text-sm muted">
        The plan runs once for each row, and <span className="mono">{'{{column}}'}</span> in any step becomes that row's value.
        Secrets never go in the table: put <span className="mono">env:NAME</span> and keep the value in that environment variable.
        Made-up values work anywhere, also without a table: <span className="mono">{'{{fake:email}}'}</span>, <span className="mono">{'{{fake:name}}'}</span>, <span className="mono">{'{{fake:phone}}'}</span>, <span className="mono">{'{{fake:number}}'}</span>, <span className="mono">{'{{fake:password}}'}</span>… (new for every run, shown in the results).
      </p>
      {columns.length > 0 && (
        <div className="overflow-x-auto">
          <table className="text-sm">
            <thead><tr>
              <th className="w-8" />
              {columns.map((c) => <th key={c} className="px-1 text-left font-medium mono">{c} <button className="muted" aria-label={`Remove column ${c}`} onClick={() => removeColumn(c)}>✕</button></th>)}
              <th />
            </tr></thead>
            <tbody>
              {data.map((r, i) => (
                <tr key={i}>
                  <td className="muted text-right pr-1">{i + 1}</td>
                  {columns.map((c) => <td key={c} className="p-1"><input aria-label={`Row ${i + 1} ${c}`} className="input mono min-w-32" value={r[c] ?? ''} onChange={(e) => setCell(i, c, e.target.value)} /></td>)}
                  <td><button className="btn-ghost px-2" aria-label={`Remove row ${i + 1}`} onClick={() => onChange(data.filter((_, j) => j !== i))}>✕</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
        <button className="btn-ghost" onClick={addColumn}>+ Column</button>
        {columns.length > 0 && <button className="btn-ghost" onClick={() => onChange([...data, Object.fromEntries(columns.map((c) => [c, '']))])}>+ Row</button>}
        <label className="btn-ghost cursor-pointer">Load CSV or JSON file…<input type="file" accept=".csv,.json" className="hidden" aria-label="Test data file" onChange={(e) => load(e.target.files[0])} /></label>
        {data.length > 0 && <span className="muted">{data.length} row{data.length === 1 ? '' : 's'}: {data.length} test{data.length === 1 ? '' : 's'} per run.</span>}
      </div>
      <div className="mt-2"><ErrorBox error={error} /></div>
    </>
  )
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
    api.get(`/api/plans/${id}`).then((p) => setPlan(normalize(p.plan)))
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
      setPlan(normalize(p))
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
      {id && <ExportBox id={id} platform={plan.platform} />}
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
              {[['android', 'Android app'], ['ios', 'iPhone app'], ['web', 'Website'], ['api', 'API']].map(([k, label]) => (
                <label key={k} className="flex items-center gap-2">
                  <input type="radio" name="platform" checked={(plan.platform || 'android') === k} onChange={() => set({ platform: k })} /> {label}
                </label>
              ))}
            </div>
            {plan.platform === 'api' ? (
            <label className="text-sm font-medium md:col-span-2">API base address <span className="muted font-normal">(request paths start from here)</span>
              <input className="input mt-1 mono" value={plan.app.url} onChange={(e) => set({ app: { ...plan.app, url: e.target.value } })} placeholder="https://api.staging.example.com/" />
            </label>
            ) : plan.platform === 'web' ? (
            <label className="text-sm font-medium md:col-span-2">Website address <span className="muted font-normal">(the page the test starts on)</span>
              <input className="input mt-1 mono" value={plan.app.url} onChange={(e) => set({ app: { ...plan.app, url: e.target.value } })} placeholder="https://staging.example.com/" />
            </label>
            ) : plan.platform === 'ios' ? (<>
            <label className="text-sm font-medium">Bundle id
              <input className="input mt-1 mono" value={plan.app.bundle_id} onChange={(e) => set({ app: { ...plan.app, bundle_id: e.target.value } })} placeholder="com.saucelabs.mydemo.app.ios" />
            </label>
            <label className="text-sm font-medium">App file <span className="muted font-normal">(optional: .app for the simulator, .ipa for an iPhone)</span>
              <input className="input mt-1 mono" value={plan.app.path} onChange={(e) => set({ app: { ...plan.app, path: e.target.value } })} placeholder="/Users/me/MyApp.app" />
            </label>
            <p className="text-xs muted md:col-span-2">iPhone tests run on a Mac with Xcode and Appium's XCUITest driver (Apple's rule), or a device cloud: set its Appium address in Devices &amp; settings.</p>
            </>) : (<>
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
                const hint = platform === 'api' && ['check', 'check_not_shown'].includes(s.action) ? API_CHECK_HINT
                  : platform === 'web' && s.action !== 'scroll_to' && a.hint ? WEB_HINT
                  : platform === 'ios' && ['tap', 'check', 'check_not_shown', 'type'].includes(s.action) ? IOS_HINT : a.hint
                return (
                  <li key={i} className="rounded-lg border border-neutral-200 p-3 dark:border-neutral-700">
                    <div className="flex flex-wrap items-start gap-2">
                      <span className="mt-2 w-6 text-right font-bold muted">{i + 1}</span>
                      <select aria-label={`Step ${i + 1} action`} className="input w-44" value={s.action} onChange={(e) => setStep(i, { action: e.target.value })}>
                        {Object.entries(ACTIONS).filter(([k, v]) => !v.on || v.on.includes(platform) || k === s.action).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
                      </select>
                      {a.target && <input aria-label={`Step ${i + 1} element`} className="input mono min-w-48 flex-1" value={s.target} placeholder={{ scroll_to: 'text to scroll to', request: 'GET /products', save: 'json=token', check_accessibility: platform === 'web' ? 'empty, or css=main' : 'leave empty', load_test: 'GET /products', swipe: 'empty = whole screen', pinch: 'empty = whole screen' }[s.action] || (platform === 'api' ? 'json=items[0].name' : 'id=loginBtn')} onChange={(e) => setStep(i, { target: e.target.value })} />}
                      {a.value && <input aria-label={`Step ${i + 1} value`} className="input mono min-w-40 flex-1" value={s.value} placeholder={{ wait: '2', open: '/cart', press: 'Enter', request: '{"product_id": 1}', check_status: '200', save: 'token', check_time: '2000', check_accessibility: 'serious', check_speed: 'load<3000 lcp<2500 cls<0.1', load_test: 'requests=50 at_once=5 p95<800', swipe: 'up', long_press: '1', drag: 'id=cartIcon', pinch: 'out' }[s.action] || 'value'} onChange={(e) => setStep(i, { value: e.target.value })} />}
                      <div className="flex gap-1">
                        <button className="btn-ghost px-2" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                        <button className="btn-ghost px-2" aria-label="Move down" disabled={i === plan.steps.length - 1} onClick={() => move(i, 1)}>↓</button>
                        <button className="btn-ghost px-2" aria-label="Remove step" onClick={() => set({ steps: plan.steps.filter((_, j) => j !== i) })}>✕</button>
                      </div>
                    </div>
                    <div className="ml-8 mt-2">
                      <input aria-label={`Step ${i + 1} description`} className="input" value={s.description} placeholder="Description in plain English (shown in the report)" onChange={(e) => setStep(i, { description: e.target.value })} />
                      {s.action === 'request' && (
                        <textarea aria-label={`Step ${i + 1} headers`} rows={1} className="input mono mt-2" value={s.headersText || ''} placeholder="Headers, one per line: Authorization: Bearer {{token}}" onChange={(e) => setStep(i, { headersText: e.target.value })} />
                      )}
                      {(hint || a.valueHint) && <p className="mt-1 text-xs muted">{[hint, a.valueHint].filter(Boolean).join(' — ')}</p>}
                    </div>
                  </li>
                )
              })}
            </ol>
            <button className="btn-ghost mt-3" onClick={() => set({ steps: [...plan.steps, { action: plan.platform === 'api' ? 'request' : 'tap', target: '', value: '', description: '' }] })}>+ Add step</button>
          </div>

          <div className="card mt-5">
            <h2 className="mb-1 font-semibold">Test data <span className="muted font-normal text-sm">(optional)</span></h2>
            <TestData rows={plan.data} onChange={(data) => set({ data })} />
          </div>
        </>
      )}
    </>
  )
}
