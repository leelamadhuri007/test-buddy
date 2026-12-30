import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { ErrorBox, PageTitle, usePoll } from '../ui.jsx'
import { startRun } from './Plans.jsx'
import { Explore } from './Explore.jsx'

// Describe a test in words; the AI writes a plan; you review it, then save or run it.
// The AI never runs anything itself. Without a provider this page says so and explains the setup.
export default function Agent() {
  const navigate = useNavigate()
  const [status, statusError] = usePoll(() => api.get('/api/ai/status'), 0)
  const [request, setRequest] = useState('')
  const [platform, setPlatform] = useState('web')
  const [url, setUrl] = useState('')
  const [pkg, setPkg] = useState('')
  const [draft, setDraft] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)
  const [chosenMode, setMode] = useState(null)        // 'auto' (AI provider) or 'paste' (Copilot Chat)
  const [prompt, setPrompt] = useState('')
  const [answer, setAnswer] = useState('')
  const [copied, setCopied] = useState(false)

  const form = { request, platform, url, package: pkg }
  const getPrompt = async () => {
    setBusy('prompt'); setError(null); setDraft(null); setCopied(false)
    try { setPrompt((await api.post('/api/ai/prompt', form)).prompt) } catch (e) { setError(e) }
    setBusy('')
  }
  const copy = async () => {
    try { await navigator.clipboard.writeText(prompt); setCopied(true) } catch { setCopied(false) }
  }
  const checkAnswer = async () => {
    setBusy('check'); setError(null); setDraft(null)
    try { setDraft(await api.post('/api/ai/answer', { ...form, answer })) }
    catch (e) {
      setError(e)
      if (e.detail?.fix_prompt) { setPrompt(e.detail.fix_prompt); setAnswer(''); setCopied(false) }
    }
    setBusy('')
  }

  const write = async () => {
    setBusy('write'); setError(null); setDraft(null)
    try { setDraft(await api.post('/api/ai/draft', { request, platform, url, package: pkg })) }
    catch (e) { setError(e) }
    setBusy('')
  }
  const save = async (andRun) => {
    if (andRun && draft.risky.length && !window.confirm(
      `${draft.risky.length} step(s) will ask for your approval while the test runs. Start the test?`)) return
    setBusy(andRun ? 'run' : 'save'); setError(null)
    try {
      const p = await api.post('/api/plans', { plan: draft.plan })
      if (andRun) await startRun(p.id, navigate, setError)
      else navigate(`/plans/${p.id}`)
    } catch (e) { setError(e) }
    setBusy('')
  }

  if (!status) return <><PageTitle>AI agent</PageTitle><ErrorBox error={statusError} /></>
  const mode = chosenMode || (status.configured ? 'auto' : 'paste')
  return (
    <>
      <PageTitle>AI agent</PageTitle>
      <div className="mb-4 flex flex-wrap gap-2" role="tablist">
        {[['auto', status.configured ? `Automatic: ${status.mock ? 'Mock' : status.label}` : 'Automatic (not set up)'],
          ['paste', 'GitHub Copilot Chat (copy and paste)'],
          ...(status.configured ? [['explore', '✦ Explore the app live']] : [])].map(([k, label]) => (
          <button key={k} role="tab" aria-selected={mode === k} className={mode === k ? 'btn-primary' : 'btn-ghost'}
            onClick={() => { setMode(k); setDraft(null); setError(null) }}>{label}</button>
        ))}
      </div>
      {mode !== 'paste' && <ProviderCard status={status} />}
      {mode === 'explore' && <Explore status={status} />}
      {mode === 'paste' && (
        <div className="card max-w-3xl">
          <p className="font-semibold">Use GitHub Copilot Chat: no key, no setup</p>
          <p className="mt-1 text-sm">Describe the test, copy the prompt into Copilot Chat (VS Code, Visual Studio or github.com; any AI chat works),
            then paste Copilot's answer back here. Test Buddy checks it exactly like any AI plan. Test Buddy sends nothing itself.</p>
          <p className="mt-1 text-xs muted">At work, follow your company's rules for what may be pasted into Copilot.</p>
        </div>
      )}
      {(mode === 'paste' || (mode === 'auto' && status.configured)) && (
        <div className="card mt-4 max-w-3xl">
          <label className="font-semibold" htmlFor="ai-request">What should the test check?</label>
          <textarea id="ai-request" className="input mt-1 min-h-24" maxLength={4000} value={request}
            onChange={(e) => setRequest(e.target.value)}
            placeholder="Log in as the demo user, add the Trail Backpack to the cart and check the cart shows 1 item" />
          <div className="mt-3 flex flex-wrap gap-4 text-sm">
            {[['web', 'Website'], ['api', 'API'], ['android', 'Android app'], ['ios', 'iPhone app']].map(([k, label]) => (
              <label key={k} className="flex items-center gap-1.5">
                <input type="radio" name="ai-platform" checked={platform === k} onChange={() => setPlatform(k)} /> {label}
              </label>
            ))}
          </div>
          {platform === 'android' || platform === 'ios' ? (
            <input className="input mono mt-2" value={pkg} onChange={(e) => setPkg(e.target.value)}
              placeholder={platform === 'ios' ? 'Bundle id (optional), e.g. com.saucelabs.mydemo.app.ios' : 'App package (optional), e.g. com.saucelabs.mydemoapp.android'}
              aria-label={platform === 'ios' ? 'Bundle id' : 'App package'} />
          ) : (
            <input className="input mono mt-2" value={url} onChange={(e) => setUrl(e.target.value)}
              placeholder={platform === 'api' ? 'API address, e.g. http://127.0.0.1:8765/demo-shop/api/' : 'Start address, e.g. http://127.0.0.1:8765/demo-shop/'}
              aria-label="Address" />
          )}
          <p className="mt-2 text-xs muted">
            Never write passwords here: the plan will read them from this computer (env:NAME).
            {mode === 'auto' && !status.mock && ` Your description is sent to ${status.label}.`}
          </p>
          <div className="mt-3 flex gap-2">
            {mode === 'auto' ? (
              <button className="btn-primary" disabled={!request.trim() || !!busy} onClick={write}>
                {busy === 'write' ? 'Writing the plan…' : '✦ Write the plan'}
              </button>
            ) : (
              <button className="btn-primary" disabled={!request.trim() || !!busy} onClick={getPrompt}>1. Get the prompt</button>
            )}
          </div>
        </div>
      )}
      {mode === 'paste' && prompt && (
        <div className="card mt-4 max-w-3xl">
          <div className="flex items-center justify-between gap-2">
            <label className="font-semibold" htmlFor="ai-prompt">2. Paste this into Copilot Chat</label>
            <button className="btn-ghost" onClick={copy}>{copied ? '✓ Copied' : 'Copy'}</button>
          </div>
          <textarea id="ai-prompt" className="input mono mt-1 h-40" readOnly value={prompt} />
          <label className="mt-3 block font-semibold" htmlFor="ai-answer">3. Paste Copilot's answer here</label>
          <textarea id="ai-answer" className="input mono mt-1 h-40" value={answer} onChange={(e) => setAnswer(e.target.value)}
            placeholder='{"name": "...", "steps": [...]}  (a ```json block is fine too)' />
          <div className="mt-3">
            <button className="btn-primary" disabled={!answer.trim() || !!busy} onClick={checkAnswer}>
              {busy === 'check' ? 'Checking…' : '4. Check the answer'}
            </button>
          </div>
          {error?.detail?.fix_prompt && <p className="mt-2 text-sm">The prompt above now asks Copilot to fix the problems: copy it into the same chat.</p>}
        </div>
      )}
      <div className="mt-4 max-w-3xl"><ErrorBox error={error} /></div>
      {draft && <DraftView draft={draft} busy={busy} onSave={() => save(false)} onRun={() => save(true)} />}
    </>
  )
}

function ProviderCard({ status }) {
  const u = status.usage
  if (!status.provider || !status.configured) {
    return (
      <div className="card max-w-3xl">
        <p className="text-lg font-semibold">{status.provider ? `${status.label} is not set up yet` : 'AI is off'}</p>
        {status.missing?.length > 0 && <p className="mt-1 text-sm">Missing: <span className="mono">{status.missing.join(', ')}</span></p>}
        <p className="mt-2 text-sm">Set these on the computer that runs Test Buddy (copy <span className="mono">.env.example</span> to <span className="mono">.env</span>, or set them as environment variables: <span className="mono">setx</span> on Windows, <span className="mono">export</span> on macOS and Linux), then restart Test Buddy:</p>
        <ul className="mt-2 list-disc pl-5 text-sm">
          <li><b>Free, on this computer:</b> install Ollama, run <span className="mono">ollama pull llama3.1</span>, then <span className="mono">TB_AI_PROVIDER=ollama</span> and <span className="mono">TB_AI_MODEL=llama3.1</span></li>
          <li><b>Claude:</b> <span className="mono">TB_AI_PROVIDER=claude</span> and sign in with <span className="mono">ant auth login</span> (or set <span className="mono">ANTHROPIC_API_KEY</span>)</li>
          <li><b>GitHub Copilot (automatic):</b> install GitHub's Copilot CLI (<span className="mono">npm install -g @github/copilot</span>), run <span className="mono">copilot login</span> once, then <span className="mono">TB_AI_PROVIDER=copilot</span>. Or use the <b>Copilot Chat</b> tab above with no setup</li>
          <li><b>OpenAI / Gemini:</b> <span className="mono">TB_AI_PROVIDER=openai</span> or <span className="mono">gemini</span>, <span className="mono">TB_AI_MODEL</span>, and the key</li>
          <li><b>Try without AI:</b> <span className="mono">TB_AI_PROVIDER=mock</span> (fixed rules, clearly labelled, no AI)</li>
        </ul>
        <p className="mt-3 text-sm muted">
          Keys stay on this computer and are never shown here. Test Buddy works fully without AI:{' '}
          <Link className="text-indigo-600 underline dark:text-indigo-400" to="/record">record a test</Link> or write plans in{' '}
          <Link className="text-indigo-600 underline dark:text-indigo-400" to="/plans">Test plans</Link>.
        </p>
      </div>
    )
  }
  return (
    <div className={`card max-w-3xl ${status.mock ? 'border-amber-400 dark:border-amber-600' : ''}`}>
      <div className="flex flex-wrap items-center gap-2">
        {status.mock
          ? <span className="rounded bg-amber-400 px-2 py-0.5 text-xs font-bold text-black">MOCK — NOT AI</span>
          : <span className="rounded bg-indigo-600 px-2 py-0.5 text-xs font-bold text-white">AI</span>}
        <span className="font-semibold">{status.label}</span>
        {!status.mock && <span className="mono muted">{status.model}</span>}
      </div>
      {status.note && <p className="mt-1 text-sm muted">{status.note}</p>}
      {!status.mock && u?.requests > 0 && (
        <p className="mt-1 text-xs muted">
          Used so far: {u.requests} request(s), {(u.input_tokens + u.output_tokens).toLocaleString()} tokens
          {u.cost_unknown ? ' (cost not known for this provider)' : `, about $${u.cost_usd.toFixed(4)}`}
        </p>
      )}
    </div>
  )
}

function DraftView({ draft, busy, onSave, onRun }) {
  const cost = draft.usage.every((u) => u.cost_usd !== null) ? draft.usage.reduce((s, u) => s + u.cost_usd, 0) : null
  const tokens = draft.usage.reduce((s, u) => s + u.input_tokens + u.output_tokens, 0)
  return (
    <div className="card mt-4 max-w-3xl" data-testid="ai-draft">
      {draft.mock && (
        <div className="mb-3 rounded-lg border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
          <b>MOCK:</b> this plan was made by fixed rules, not by AI. It does not understand your description.
        </div>
      )}
      <p className="text-lg font-semibold">{draft.plan.name}</p>
      {draft.plan.instruction && <p className="mt-1 text-sm">{draft.plan.instruction}</p>}
      <p className="mt-1 text-xs muted">
        {draft.usage.length === 0 ? 'Pasted from a chat' : `Written by ${draft.provider}${draft.mock ? '' : ` ${draft.model}`}`}
        {draft.attempts > 1 && ' (corrected once after the plan check)'}
        {!draft.mock && draft.usage.length > 0 && ` · ${tokens.toLocaleString()} tokens${cost === 0 ? ' · no cost' : cost !== null ? ` · about $${cost.toFixed(4)}` : ' · cost not known'}`}
        {' '}· The plan passed Test Buddy's plan check.
      </p>
      <ol className="mt-3 space-y-1.5">
        {draft.plan.steps.map((s, i) => {
          const risky = draft.risky.find((r) => r.step === i + 1)
          return (
            <li key={i} className="flex gap-2 text-sm">
              <span className="w-6 shrink-0 text-right muted">{i + 1}.</span>
              <span>
                {s.description || s.action}
                <span className="ml-2 mono muted wrap-any">{s.action} {s.target || ''}{s.value ? ` = ${s.value}` : ''}</span>
                {risky && <span className="ml-2 text-xs font-semibold text-amber-700 dark:text-amber-400">needs your approval when it runs ({risky.reason})</span>}
              </span>
            </li>
          )
        })}
      </ol>
      {[[draft.mock ? 'Note' : 'Guesses the AI made', draft.assumptions], ['Please check', draft.questions]].map(([title, items]) => items.length > 0 && (
        <div key={title} className="mt-3">
          <p className="text-sm font-semibold">{title}</p>
          <ul className="list-disc pl-5 text-sm">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
        </div>
      ))}
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn-ghost" disabled={!!busy} onClick={onSave}>{busy === 'save' ? 'Saving…' : 'Save and open in editor'}</button>
        <button className="btn-primary" disabled={!!busy} onClick={onRun}>{busy === 'run' ? 'Starting…' : '▶ Save and run'}</button>
      </div>
      <p className="mt-2 text-xs muted">Review the steps first. Nothing is saved or run until you click.</p>
    </div>
  )
}
