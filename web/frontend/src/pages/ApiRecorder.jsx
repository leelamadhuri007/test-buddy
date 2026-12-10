import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, PageTitle } from '../ui.jsx'

const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']

// The answer as rows: one per field, with its path (items[0].name) and depth for indenting.
function rows(value, path = '', depth = 0, out = []) {
  if (Array.isArray(value)) {
    out.push({ path, depth, kind: 'list', size: value.length })
    value.slice(0, 50).forEach((v, i) => rows(v, `${path}[${i}]`, depth + 1, out))
  } else if (value && typeof value === 'object') {
    if (path) out.push({ path, depth, kind: 'object' })
    Object.entries(value).forEach(([k, v]) => rows(v, path ? `${path}.${k}` : k, path ? depth + 1 : depth, out))
  } else {
    out.push({ path, depth, kind: 'value', value })
  }
  return out
}

function parseHeaders(text) {
  const out = {}
  for (const line of text.split('\n')) {
    const i = line.indexOf(':')
    if (i > 0) out[line.slice(0, i).trim()] = line.slice(i + 1).trim()
  }
  return out
}

const show = (v) => (typeof v === 'string' ? v : JSON.stringify(v))
const leaf = (p) => p.split(/[.[]/).pop().replace(']', '')

export function ApiStart({ onStarted }) {
  const [url, setUrl] = useState(localStorage.getItem('tb.rec.apiurl') || `${window.location.origin}/demo-shop/api/`)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const start = async () => {
    setBusy(true); setError(null)
    try {
      localStorage.setItem('tb.rec.apiurl', url)
      onStarted(await api.post('/api/api-recorder/start', { url }))
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (<>
    <ErrorBox error={error} />
    <label className="block text-sm font-medium">API base address
      <input className="input mono mt-1" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://api.staging.example.com/" />
    </label>
    <p className="mt-1 text-xs muted">Request paths start from here. Try it with the Buddy Shop demo API: {window.location.origin}/demo-shop/api/</p>
    <button className="btn-primary mt-4" disabled={busy || !url.trim()} onClick={start}>{busy ? 'Connecting…' : '● Start recording'}</button>
  </>)
}

export default function ApiRecorder() {
  const navigate = useNavigate()
  const [state, setState] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState('')
  const [method, setMethod] = useState('GET')
  const [path, setPath] = useState('/products')
  const [headers, setHeaders] = useState('')
  const [body, setBody] = useState('')
  const [confirm, setConfirm] = useState(null)
  const [name, setName] = useState('')
  const [steps, setSteps] = useState([])

  useEffect(() => { api.get('/api/api-recorder').then((s) => { if (!s.active) navigate('/record'); else setState(s) }).catch(setError) }, []) // eslint-disable-line
  useEffect(() => { if (state) setSteps(state.steps) }, [state?.steps])                  // eslint-disable-line

  const call = async (fn, label = 'Working…') => {
    setBusy(label); setError(null)
    try {
      const s = await fn()
      if (s?.needs_confirm) setConfirm(s.needs_confirm); else setConfirm(null)
      if (s) setState(s)
    } catch (e) { setError(e) } finally { setBusy('') }
  }
  const send = (yes = false) => call(() => api.post('/api/api-recorder/send', {
    method, path, body: method === 'GET' || method === 'DELETE' ? '' : body, headers: parseHeaders(headers), confirm: yes,
  }), 'Sending…')
  const check = (kind, p, value) => call(() => api.post('/api/api-recorder/check', { kind, path: p, value }))
  const saveValue = (p) => {
    const n = window.prompt('Name for this value (use it later as {{name}}):', leaf(p).replace(/[^A-Za-z0-9_]/g, '_'))
    if (n) call(() => api.post('/api/api-recorder/save-value', { path: p, name: n }))
  }
  const syncSteps = async (next) => {
    setSteps(next)
    try { setState(await api.put('/api/api-recorder/steps', { steps: next })) } catch (e) { setError(e) }
  }
  const savePlan = async () => {
    setBusy('Saving…'); setError(null)
    try { const p = await api.post('/api/api-recorder/save', { name, steps }); navigate(`/plans/${p.id}`) } catch (e) { setError(e); setBusy('') }
  }
  const cancel = async () => {
    if (steps.length && !window.confirm('Close the recording without saving? The recorded steps are lost.')) return
    await api.post('/api/api-recorder/stop'); navigate('/record')
  }

  if (!state) return <ErrorBox error={error} />
  const a = state.answer
  const ok = a && a.status < 400

  return (
    <>
      <PageTitle actions={<>
        <button className="btn-ghost" onClick={cancel}>Cancel</button>
        <button className="btn-primary" disabled={!steps.length || !name.trim() || !!busy} onClick={savePlan}>Save as plan</button>
      </>}>Recording an API test <span className="text-base font-normal muted wrap-any">{state.url}</span></PageTitle>
      <ErrorBox error={error} />
      {state.message && <p className="mb-3 text-sm muted">{state.message}</p>}
      {confirm && (
        <div role="alertdialog" className="card mb-4 border-2 border-amber-400">
          <b>! “{confirm.summary}” {confirm.reason}.</b>
          <p className="mt-1 text-sm muted">Only continue if this is a test environment and nothing real will be paid, sent or deleted.</p>
          <div className="mt-3 flex gap-2">
            <button className="btn-ghost" onClick={() => setConfirm(null)}>Don’t send it</button>
            <button className="btn-primary" onClick={() => send(true)}>Send it and record it</button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="min-w-0 space-y-4">
          <div className="card">
            <h2 className="mb-3 font-semibold">Request</h2>
            <div className="flex flex-wrap gap-2">
              <select aria-label="Method" className="input w-28" value={method} onChange={(e) => setMethod(e.target.value)}>
                {METHODS.map((m) => <option key={m}>{m}</option>)}
              </select>
              <input aria-label="Path" className="input mono min-w-48 flex-1" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/products" />
              <button className="btn-primary" disabled={!!busy || !path.trim()} onClick={() => send()}>{busy === 'Sending…' ? 'Sending…' : 'Send'}</button>
            </div>
            <label className="mt-3 block text-sm font-medium">Headers <span className="font-normal muted">(one per line, Name: value)</span>
              <textarea className="input mono mt-1" rows={2} value={headers} onChange={(e) => setHeaders(e.target.value)} placeholder="Authorization: Bearer {{token}}" />
            </label>
            {method !== 'GET' && method !== 'DELETE' && (
              <label className="mt-3 block text-sm font-medium">Body <span className="font-normal muted">(JSON)</span>
                <textarea className="input mono mt-1" rows={4} value={body} onChange={(e) => setBody(e.target.value)} placeholder={'{"email": "demo@example.com", "password": "{{env:TB_WEB_PASSWORD}}"}'} />
              </label>
            )}
            <p className="mt-2 text-xs muted">
              Passwords and keys: write <span className="mono">{'{{env:NAME}}'}</span> (read from this computer, never stored).
              {state.saved.length > 0 && <> Saved values you can use: {state.saved.map((s) => <span key={s} className="mono mr-1">{`{{${s}}}`}</span>)}</>}
            </p>
          </div>

          {a && (
            <div className="card">
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <h2 className="font-semibold">Answer</h2>
                <span className={`rounded-md px-2 py-0.5 text-sm font-bold ${ok ? 'bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300' : 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300'}`}>{a.status}</span>
                <span className="text-sm muted">{a.ms} ms · {a.method} <span className="mono wrap-any">{a.url}</span></span>
              </div>
              <div className="mb-3 flex flex-wrap gap-2">
                <button className="btn-ghost" disabled={!!busy} onClick={() => check('status')}>✓ Check status is {a.status}</button>
                <button className="btn-ghost" disabled={!!busy} onClick={() => {
                  const ms = window.prompt('The answer must come within how many milliseconds?', String(Math.max(1000, a.ms * 3)))
                  if (ms) check('time', '', ms)
                }}>⏱ Check speed…</button>
              </div>
              <p className="mb-2 text-xs muted">Click <b>Check</b> next to a value to test it is exactly that, or <b>Save</b> to use it in later requests (for example a login token or a new id). Secrets show as •••.</p>
              {a.json !== null && a.json !== undefined ? (
                <ul className="divide-y divide-neutral-100 text-sm dark:divide-neutral-800">
                  {rows(a.json).map((r) => (
                    <li key={r.path || '(root)'} className="flex flex-wrap items-center gap-2 py-1" style={{ paddingLeft: `${r.depth * 16}px` }}>
                      <span className="mono font-semibold">{leaf(r.path) || '(answer)'}</span>
                      {r.kind === 'value' && <span className="mono min-w-0 flex-1 wrap-any">{show(r.value)}</span>}
                      {r.kind === 'list' && <span className="min-w-0 flex-1 muted">list of {r.size}</span>}
                      {r.kind === 'object' && <span className="min-w-0 flex-1 muted">object</span>}
                      <span className="flex gap-1">
                        {r.kind === 'value' && r.value !== '•••' && <button className="btn-ghost px-2 py-0.5 text-xs" disabled={!!busy} onClick={() => check('field', r.path)}>Check</button>}
                        {r.kind === 'list' && <button className="btn-ghost px-2 py-0.5 text-xs" disabled={!!busy} onClick={() => check('field', `${r.path ? r.path + '.' : ''}length`)}>Check count</button>}
                        {r.kind !== 'value' && r.path && <button className="btn-ghost px-2 py-0.5 text-xs" disabled={!!busy} onClick={() => check('exists', r.path)}>Check it exists</button>}
                        {r.kind === 'value' && <button className="btn-ghost px-2 py-0.5 text-xs" disabled={!!busy} onClick={() => saveValue(r.path)}>Save</button>}
                      </span>
                    </li>
                  ))}
                </ul>
              ) : <pre className="mono max-h-64 overflow-auto whitespace-pre-wrap wrap-any">{a.text || '(empty answer)'}</pre>}
              <details className="mt-3 text-sm">
                <summary className="cursor-pointer muted">Answer headers ({Object.keys(a.headers).length})</summary>
                <ul className="mt-1">
                  {Object.entries(a.headers).map(([k, v]) => (
                    <li key={k} className="flex flex-wrap items-center gap-2 py-0.5">
                      <span className="mono font-semibold">{k}</span><span className="mono min-w-0 flex-1 wrap-any">{v}</span>
                      {v !== '•••' && <button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => check('field', `header:${k}`)}>Check</button>}
                    </li>
                  ))}
                </ul>
              </details>
            </div>
          )}
        </div>

        <div className="card h-fit min-w-0">
          <label className="block text-sm font-medium">Test name
            <input className="input mt-1" value={name} onChange={(e) => setName(e.target.value)} placeholder="Log in and add to the cart" />
          </label>
          <div className="mt-4 mb-2 flex items-center justify-between">
            <h2 className="font-semibold">Recorded steps ({steps.length})</h2>
            <button className="btn-ghost" disabled={!steps.length || !!busy} onClick={() => call(() => api.post('/api/api-recorder/undo'))}>Undo last</button>
          </div>
          {!steps.length && <p className="text-sm muted">Nothing yet. Send a request to start.</p>}
          <ol className="space-y-2">
            {steps.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="mt-2 w-6 text-right text-sm font-bold muted">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <input className="input" aria-label={`Step ${i + 1} description`} value={s.description || ''}
                    onChange={(e) => setSteps(steps.map((t, j) => (j === i ? { ...t, description: e.target.value } : t)))}
                    onBlur={() => syncSteps(steps)} />
                  <div className="mono mt-0.5 truncate muted">{s.action} {s.target}{s.value !== undefined && s.value !== '' ? ` = ${s.value}` : ''}{s.body ? ` ${JSON.stringify(s.body)}` : ''}</div>
                </div>
                <button className="btn-ghost px-2" aria-label={`Remove step ${i + 1}`} onClick={() => syncSteps(steps.filter((_, j) => j !== i))}>✕</button>
              </li>
            ))}
          </ol>
          <p className="mt-4 text-xs muted">Removing a step does not undo a request on the server. Requests that delete, pay or order ask you first.</p>
        </div>
      </div>
    </>
  )
}
