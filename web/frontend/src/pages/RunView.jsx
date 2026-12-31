import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, fileUrl } from '../api.js'
import { can, useSession } from '../session.jsx'
import { Badge, ErrorBox, FINISHED, PageTitle, usePoll, when } from '../ui.jsx'
import { startRun } from './Plans.jsx'
import { Baseline, Diagnosis, Share, Visual } from './RunExtras.jsx'
import { AiHelp } from './AiHelp.jsx'
import { StepDetails } from './StepDetails.jsx'

function ApprovalCard({ run, onDone }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const answer = async (approve) => {
    setBusy(true)
    try { await api.post(`/api/runs/${run.id}/approval`, { approve }); onDone() } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <div role="alertdialog" aria-labelledby="approval-title" className="card mb-5 border-2 border-amber-400 dark:border-amber-500">
      <h2 id="approval-title" className="text-lg font-bold">! Your approval is needed</h2>
      <p className="mt-1">The next step <b>“{run.approval.summary}”</b> {run.approval.reason}.</p>
      <p className="mt-1 text-sm muted">Approve only if this is a test environment and nothing real will be paid, sent or deleted. If nobody answers in 10 minutes, it is blocked.</p>
      <ErrorBox error={error} />
      {!can(useSession().user, 'tester') ? <p className="mt-3 text-sm font-medium">A tester or admin must answer this.</p> :
      <div className="mt-3 flex gap-2">
        <button className="btn-danger" disabled={busy} onClick={() => answer(false)}>Block this step</button>
        <button className="btn-primary" disabled={busy} onClick={() => answer(true)}>Approve and run it</button>
      </div>}
    </div>
  )
}

// Shown only to who may stop this run (the server decides, and checks again). The run ends itself after its current step.
function StopButton({ run, onDone }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  if (!run.can_stop && !run.stopping) return null
  const stop = async () => {
    if (run.status !== 'QUEUED' && !window.confirm('Stop this run?\n\nThe current step finishes first, then the browser or device is closed. Anything the test already did, such as orders or messages, is not undone.')) return
    setBusy(true); setError(null)
    try { await api.post(`/api/runs/${run.id}/stop`) } catch (e) { setError(e) }
    await onDone()
    setBusy(false)
  }
  return <>
    <button className="btn-danger" disabled={busy || run.stopping} onClick={stop}>{busy || run.stopping ? 'Stopping…' : '■ Stop'}</button>
    {error && <span role="alert" className="text-sm">{error.message}</span>}
  </>
}

// An API step's request and answer (secrets already masked by the engine), shown on demand.
function Exchange({ runId, file }) {
  const [text, setText] = useState(null)
  const toggle = async () => {
    if (text !== null) { setText(null); return }
    try { setText(await (await fetch(fileUrl(runId, file))).text()) } catch { setText('(could not load)') }
  }
  return (<div className="mt-1">
    <button className="text-xs text-indigo-600 underline dark:text-indigo-400" onClick={toggle}>{text === null ? 'Show request and answer' : 'Hide request and answer'}</button>
    {text !== null && <pre className="mono mt-1 max-h-80 overflow-auto whitespace-pre-wrap rounded-md border border-neutral-200 p-2 wrap-any dark:border-neutral-700">{text}</pre>}
  </div>)
}

function StepRow({ step, runId, current, live }) {
  const status = current && live ? 'RUNNING' : step.status
  return (
    <li className={`grid grid-cols-[2rem_1fr] gap-3 border-t border-neutral-100 py-3 first:border-0 sm:grid-cols-[2rem_1fr_8rem] dark:border-neutral-800 ${status === 'SKIPPED' ? 'opacity-55' : ''}`}>
      <div className="pt-0.5 text-right font-bold muted">{step.number}</div>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          {live && status === 'SKIPPED' ? <span className="text-xs muted">waiting</span> : <Badge status={status} />}
          <span className="font-medium">{step.summary}</span>
        </div>
        <div className="mono mt-1 break-all muted">{step.action} {step.target}{step.value ? ` = ${step.value}` : ''}{step.seconds ? ` · ${step.seconds.toFixed(1)}s` : ''}</div>
        {(step.expected || step.actual) && (
          <div className="mt-1 text-sm">
            <div><span className="inline-block w-20 muted">Expected</span>{step.expected}</div>
            <div><span className="inline-block w-20 muted">Actual</span>{step.actual}</div>
          </div>
        )}
        {step.message && <div className={`mt-1 text-sm wrap-any ${step.status === 'FAILED' ? 'font-semibold text-red-700 dark:text-red-400' : ''}`}>{step.message}</div>}
        {step.page_errors?.map((e, i) => <div key={i} className="mt-1 text-sm wrap-any text-amber-800 dark:text-amber-300">⚠ {e}</div>)}
        <StepDetails details={step.details} />
        {step.crash_log && <a className="mr-3 text-xs text-indigo-600 underline dark:text-indigo-400" href={fileUrl(runId, step.crash_log)} target="_blank" rel="noreferrer">Crash log</a>}
        {step.response && <Exchange runId={runId} file={step.response} />}
        {step.page_source && <a className="text-xs text-indigo-600 underline dark:text-indigo-400" href={fileUrl(runId, step.page_source)} target="_blank" rel="noreferrer">Screen source (XML)</a>}
      </div>
      {step.screenshot && (
        <a className="col-start-2 sm:col-start-3" href={fileUrl(runId, step.screenshot)} target="_blank" rel="noreferrer">
          <img className="w-32 rounded-md border border-neutral-200 dark:border-neutral-700" src={fileUrl(runId, step.screenshot)} alt={`Screen after step ${step.number}`} loading="lazy" />
        </a>
      )}
    </li>
  )
}

export default function RunView() {
  const { id } = useParams()
  const navigate = useNavigate()
  const [error, setError] = useState(null)
  const [run, loadError, reload] = usePoll(() => api.get(`/api/runs/${id}`), 1000, (r) => r && !FINISHED.includes(r.status), [id])

  const [plan, setPlan] = useState(null)
  const finished = run && FINISHED.includes(run.status)
  const loadPlan = () => run?.plan_id && api.get(`/api/plans/${run.plan_id}`).then(setPlan).catch(() => setPlan(null))
  useEffect(() => { if (finished) loadPlan() }, [run?.id, finished])          // eslint-disable-line

  const tester = can(useSession().user, 'tester')
  if (!run) return <ErrorBox error={loadError} />
  const live = !FINISHED.includes(run.status)
  const done = run.steps.filter((s) => s.status !== 'SKIPPED').length
  const device = Object.entries(run.device || {}).map(([k, v]) => `${k}: ${v}`).join(' · ')

  return (
    <>
      <PageTitle actions={<>
        {live && <StopButton run={run} onDone={reload} />}
        {run.folder && !live && <a className="btn-ghost" href={fileUrl(run.id, 'report.html')} target="_blank" rel="noreferrer">Open report</a>}
        {run.plan_id && !live && <Link className="btn-ghost" to={`/plans/${run.plan_id}`}>Edit plan</Link>}
        {run.plan_id && !live && tester && <button className="btn-primary" onClick={() => startRun(run.plan_id, navigate, setError)}>▶ Run again</button>}
      </>}>{run.plan_name}</PageTitle>
      <ErrorBox error={error || loadError} />

      {run.status === 'WAITING_APPROVAL' && run.approval && !run.stopping && <ApprovalCard run={run} onDone={reload} />}

      <div className="card mb-5">
        <div className="flex flex-wrap items-center gap-3">
          <Badge status={run.status} big />
          <span className="min-w-0 text-base wrap-any">{run.stopping && live ? (run.status === 'STARTING' ? 'Stopping: waiting for the browser or device to open, so that it can be closed safely. On a phone this can take several minutes.' : 'Stopping: the current step finishes first, then the browser or device is closed.') : run.message || (live ? `Step ${run.current_step || 1} of ${run.steps.length}…` : '')}</span>
        </div>
        {live && (
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-neutral-200 dark:bg-neutral-700" role="progressbar" aria-valuemin={0} aria-valuemax={run.steps.length} aria-valuenow={done} aria-label="Steps finished">
            <div className="h-full rounded-full bg-indigo-600 transition-all" style={{ width: `${(100 * done) / run.steps.length}%` }} />
          </div>
        )}
        <div className="mt-3 text-sm muted">
          Started {when(run.started || run.created)}{run.seconds ? ` · took ${Math.round(run.seconds)}s` : ''}
          {device && <div className="mt-1 break-words">Device: {device}</div>}
          {run.test_data?.of > 0 && <div className="mt-1 break-words">Test data row {run.test_data.row} of {run.test_data.of}: {Object.entries(run.test_data.values || {}).map(([k, v]) => `${k} = ${v}`).join(' · ')}</div>}
          {Object.keys(run.test_data?.made_up || {}).length > 0 && <div className="mt-1 break-words">Made-up values: {Object.entries(run.test_data.made_up).map(([k, v]) => `${k} = ${v}`).join(' · ')}</div>}
        </div>
      </div>

      {!live && <Diagnosis run={run} plan={plan} onFixed={loadPlan} />}
      {!live && <AiHelp run={run} tester={tester} onPlanChanged={loadPlan} />}
      {!live && <Share run={run} onChange={reload} />}
      {!live && run.device?.platform !== 'API' && <Baseline run={run} plan={plan} onChange={loadPlan} />}
      {!live && run.device?.platform !== 'API' && <Visual run={run} plan={plan} />}

      <div className="card">
        <h2 className="mb-1 font-semibold">Steps</h2>
        <ol>
          {run.steps.map((s) => <StepRow key={s.number} step={s} runId={run.id} live={live} current={live && run.current_step === s.number} />)}
        </ol>
      </div>
    </>
  )
}
