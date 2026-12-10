import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, PageTitle } from '../ui.jsx'

const MODES = [
  ['tap', 'Tap', 'Click a button or text on the screen: it is tapped on the phone and recorded.'],
  ['type', 'Type text', 'Enter the text, then click the field. For passwords enter env:NAME.'],
  ['check_text', 'Check text', 'Click a text: the test will check it shows exactly this text.'],
  ['check_shown', 'Check it is shown', 'Click an element: the test will check it is on the screen.'],
]

function smallestAt(elements, x, y) {
  let best = null
  for (const e of elements) {
    const [x1, y1, x2, y2] = e.box
    if (x >= x1 && x < x2 && y >= y1 && y < y2) {
      const area = (x2 - x1) * (y2 - y1)
      if (!best || area <= best.area) best = { ...e, area }
    }
  }
  return best
}

function Start({ onStarted }) {
  const [pkg, setPkg] = useState(localStorage.getItem('tb.rec.package') || '')
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const start = async () => {
    setBusy(true); setError(null)
    try {
      localStorage.setItem('tb.rec.package', pkg)
      onStarted(await api.post('/api/recorder/start', { package: pkg, app_path: path || null }))
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <div className="card max-w-2xl">
      <p className="mb-4">The phone screen appears here. Click on it to tap, type and check things; every action becomes a
        test step. No AI, no code. The app starts fresh, as in a test run.</p>
      <ErrorBox error={error} />
      <label className="block text-sm font-medium">App package
        <input className="input mono mt-1" value={pkg} onChange={(e) => setPkg(e.target.value)} placeholder="com.saucelabs.mydemoapp.android" />
      </label>
      <label className="mt-3 block text-sm font-medium">App file <span className="font-normal muted">(optional; otherwise the one in Devices &amp; settings)</span>
        <input className="input mono mt-1" value={path} onChange={(e) => setPath(e.target.value)} placeholder="C:\apps\my-app.apk" />
      </label>
      <button className="btn-primary mt-4" disabled={busy || !pkg.trim()} onClick={start}>
        {busy ? 'Opening the app on the phone… (up to a minute)' : '● Start recording'}
      </button>
    </div>
  )
}

export default function Recorder() {
  const navigate = useNavigate()
  const [state, setState] = useState(null)
  const [mode, setMode] = useState('tap')
  const [text, setText] = useState('')
  const [hover, setHover] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [name, setName] = useState('')
  const [steps, setSteps] = useState([])
  const img = useRef(null)

  useEffect(() => { api.get('/api/recorder').then(setState).catch(setError) }, [])
  useEffect(() => { if (state) setSteps(state.steps) }, [state?.steps])                 // eslint-disable-line
  useEffect(() => setHover(null), [state?.version])                                     // new screen: old box is wrong
  const syncSteps = async (next) => {
    setSteps(next)
    try { setState(await api.put('/api/recorder/steps', { steps: next })) } catch (e) { setError(e) }
  }

  const act = async (kind, extra = {}, label = 'Doing it on the phone…') => {
    setBusy(label); setError(null); setConfirm(null)
    try {
      const s = await api.post('/api/recorder/action', { kind, ...extra })
      if (s.needs_confirm) setConfirm(s.needs_confirm)
      setState(s)
    } catch (e) { setError(e) } finally { setBusy('') }
  }

  if (!state) return <ErrorBox error={error} />
  if (!state.active) return (<><PageTitle>Record a test</PageTitle><Start onStarted={setState} /></>)

  const toDevice = (ev) => {
    const r = img.current.getBoundingClientRect()
    return { x: ((ev.clientX - r.left) / r.width) * state.width, y: ((ev.clientY - r.top) / r.height) * state.height }
  }
  const onClick = (ev) => {
    if (busy) return
    const { x, y } = toDevice(ev)
    if (mode === 'type') {
      if (!text) { setError(new Error('Enter the text to type first (above the screen).')); return }
      act('type', { x, y, value: text })
    } else act(mode, { x, y })
  }
  const save = async () => {
    setBusy('Saving…'); setError(null)
    try {
      const p = await api.post('/api/recorder/save', { name, steps })
      navigate(`/plans/${p.id}`)
    } catch (e) { setError(e); setBusy('') }
  }
  const cancel = async () => {
    if (steps.length && !window.confirm('Close the recording without saving? The recorded steps are lost.')) return
    await api.post('/api/recorder/stop'); setState({ ...state, active: false, steps: [] })
  }
  const notShown = () => {
    const t = window.prompt('Text that must NOT be on the screen:')
    if (t) act('check_not_shown', { value: t }, 'Adding the check…')
  }
  const pct = (v, total) => `${(100 * v) / total}%`
  const modeHelp = MODES.find((m) => m[0] === mode)[2]

  return (
    <>
      <PageTitle actions={<>
        <button className="btn-ghost" onClick={cancel}>Cancel</button>
        <button className="btn-primary" disabled={!steps.length || !name.trim() || !!busy} onClick={save}>Save as plan</button>
      </>}>Recording <span className="text-base font-normal muted">{state.package}</span></PageTitle>
      <ErrorBox error={error} />
      {state.message && <p className="mb-3 text-sm muted">{state.message}</p>}
      {confirm && (
        <div role="alertdialog" className="card mb-4 border-2 border-amber-400">
          <b>! “{confirm.summary}” {confirm.reason}.</b>
          <p className="mt-1 text-sm muted">Only continue if this is a test environment and nothing real will be paid, sent or deleted.</p>
          <div className="mt-3 flex gap-2">
            <button className="btn-ghost" onClick={() => setConfirm(null)}>Don’t do it</button>
            <button className="btn-primary" onClick={() => act('tap', { x: confirm.x, y: confirm.y, confirm: true })}>Do it on the phone and record it</button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
        <div className="min-w-0 max-w-sm">
          <div className="mb-2 flex flex-wrap gap-1" role="radiogroup" aria-label="What a click does">
            {MODES.map(([k, label]) => (
              <button key={k} role="radio" aria-checked={mode === k} onClick={() => setMode(k)}
                className={`btn ${mode === k ? 'bg-indigo-600 text-white' : 'border border-neutral-300 dark:border-neutral-700'}`}>{label}</button>
            ))}
          </div>
          {mode === 'type' && (
            <input className="input mono mb-2" value={text} onChange={(e) => setText(e.target.value)} placeholder="text to type, or env:NAME for a secret" aria-label="Text to type" />
          )}
          <p className="mb-2 text-xs muted">{modeHelp}</p>
          <div className="relative select-none overflow-hidden rounded-xl border border-neutral-300 bg-black dark:border-neutral-700">
            <img ref={img} src={`/api/recorder/screen.png?v=${state.version}`} alt="Live phone screen" draggable={false}
              className={`block w-full ${busy ? 'opacity-60' : 'cursor-crosshair'}`}
              onMouseMove={(ev) => { const { x, y } = toDevice(ev); setHover(smallestAt(state.elements, x, y)) }}
              onMouseLeave={() => setHover(null)} onClick={onClick} />
            {hover && state.width > 0 && (
              <div className="pointer-events-none absolute rounded border-2 border-indigo-500 bg-indigo-500/15"
                style={{ left: pct(hover.box[0], state.width), top: pct(hover.box[1], state.height),
                  width: pct(hover.box[2] - hover.box[0], state.width), height: pct(hover.box[3] - hover.box[1], state.height) }} />
            )}
            {busy && <div className="absolute inset-x-0 top-0 bg-indigo-600 py-1 text-center text-xs font-semibold text-white">{busy}</div>}
          </div>
          <div className="mt-1 h-5 truncate mono muted">{hover ? `${hover.locator}${hover.label && !hover.locator.includes(hover.label) ? ` · ${hover.label}` : ''}` : ' '}</div>
          <div className="mt-2 flex flex-wrap gap-1">
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('back')}>◀ Back</button>
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('scroll_down', {}, 'Scrolling…')}>Scroll down</button>
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('scroll_up', {}, 'Scrolling…')}>Scroll up</button>
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('hide_keyboard')}>Hide keyboard</button>
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('wait', { value: '2' }, 'Waiting 2 s…')}>Wait 2 s</button>
            <button className="btn-ghost" disabled={!!busy} onClick={notShown}>Check NOT shown…</button>
            <button className="btn-ghost" disabled={!!busy} onClick={() => act('refresh', {}, 'Refreshing…')}>↻ Refresh</button>
          </div>
        </div>

        <div className="card h-fit min-w-0">
          <label className="block text-sm font-medium">Test name
            <input className="input mt-1" value={name} onChange={(e) => setName(e.target.value)} placeholder="Add the backpack to the cart" />
          </label>
          <div className="mt-4 mb-2 flex items-center justify-between">
            <h2 className="font-semibold">Recorded steps ({steps.length})</h2>
            <button className="btn-ghost" disabled={!steps.length || !!busy} onClick={async () => setState(await api.post('/api/recorder/undo'))}>Undo last</button>
          </div>
          {!steps.length && <p className="text-sm muted">Nothing yet. Click on the phone screen to start.</p>}
          <ol className="space-y-2">
            {steps.map((s, i) => (
              <li key={i} className="flex items-start gap-2">
                <span className="mt-2 w-6 text-right text-sm font-bold muted">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <input className="input" aria-label={`Step ${i + 1} description`} value={s.description || ''}
                    onChange={(e) => setSteps(steps.map((t, j) => (j === i ? { ...t, description: e.target.value } : t)))}
                    onBlur={() => syncSteps(steps)} />
                  <div className="mono mt-0.5 truncate muted">{s.action} {s.target}{s.value ? ` = ${s.value.startsWith('env:') ? `(hidden, ${s.value})` : s.value}` : ''}</div>
                </div>
                <button className="btn-ghost px-2" aria-label={`Remove step ${i + 1}`} onClick={() => syncSteps(steps.filter((_, j) => j !== i))}>✕</button>
              </li>
            ))}
          </ol>
          <p className="mt-4 text-xs muted">Removing a step here does not undo it on the phone. Taps that pay, buy or delete ask you first.</p>
        </div>
      </div>
    </>
  )
}
