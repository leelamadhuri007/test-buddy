// Accessibility problems, page speed numbers and load test numbers of one step (Stage 12).
const IMPACT_STYLE = {
  critical: 'bg-red-600 text-white',
  serious: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
  moderate: 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200',
  minor: 'bg-neutral-200 text-neutral-800 dark:bg-neutral-700 dark:text-neutral-200',
}
const SPEED = [['load', 'Page load'], ['dcl', 'Page ready'], ['ttfb', 'First byte'], ['fcp', 'First content shown'],
  ['lcp', 'Largest content shown'], ['cls', 'Layout shift'], ['tbt', 'Page blocked']]

export function StepDetails({ details: d }) {
  if (!d?.kind) return null
  if (d.kind === 'accessibility') return <Accessibility d={d} />
  if (d.kind === 'speed') return <Speed d={d} />
  if (d.kind === 'load') return <Load d={d} />
  return null
}

function Accessibility({ d }) {
  return (
    <div className="mt-2 text-sm" data-testid="a11y-details">
      <p className="text-xs muted">
        {d.engine}{d.rules_passed != null && ` · ${d.rules_passed} rules passed`}
        {d.needs_review > 0 && ` · ${d.needs_review} need a person to check`}
        {d.ignored?.length > 0 && ` · ignoring ${d.ignored.join(', ')}`}
      </p>
      {d.issues.length === 0 && <p className="mt-1">No accessibility problems found.</p>}
      <ul className="mt-1 space-y-2">
        {d.issues.map((i) => (
          <li key={i.rule}>
            <span className={`mr-2 rounded px-1.5 py-0.5 text-xs font-semibold ${IMPACT_STYLE[i.impact] || IMPACT_STYLE.minor}`}>{i.impact}</span>
            <b>{i.help}</b>
            <span className="ml-1 text-xs muted">{i.count} place(s) · {i.standard || i.rule}</span>
            {i.url && <a className="ml-2 text-xs text-indigo-600 underline dark:text-indigo-400" href={i.url} target="_blank" rel="noreferrer">How to fix</a>}
            <ul className="mt-0.5 pl-4 text-xs">
              {i.nodes.slice(0, 3).map((n, k) => (
                <li key={k} className="wrap-any"><span className="mono">{n.target}</span>{n.fix && <span className="muted"> — {n.fix.split('\n').slice(0, 3).join(' ')}</span>}</li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
      {d.notes?.map((n, k) => <p key={k} className="mt-1 text-xs muted">{n}</p>)}
    </div>
  )
}

function Speed({ d }) {
  return (
    <div className="mt-2 text-sm" data-testid="speed-details">
      <dl className="grid max-w-md grid-cols-[1fr_auto_auto] gap-x-4 gap-y-0.5">
        {SPEED.map(([k, label]) => {
          const v = d[k]
          const lim = d.limits?.[k]
          const over = lim != null && v != null && v > lim
          return [
            <dt key={`${k}l`} className="muted">{label}</dt>,
            <dd key={`${k}v`} className={`mono text-right ${over ? 'font-semibold text-red-700 dark:text-red-400' : ''}`}>{v == null ? 'not measured' : `${v}${k === 'cls' ? '' : ' ms'}`}</dd>,
            <dd key={`${k}m`} className="mono text-xs muted">{lim != null ? `limit ${lim}` : ''}</dd>,
          ]
        })}
      </dl>
      <p className="mt-1 text-xs muted">{d.requests} requests · {d.kilobytes} KB · measured by the browser on this computer</p>
    </div>
  )
}

function Load({ d }) {
  return (
    <div className="mt-2 text-sm" data-testid="load-details">
      <p>{d.requests} requests to <span className="mono">{d.method} {d.url}</span>, {d.at_once} at a time, in {d.seconds}s ({d.per_second}/s)</p>
      <p>Average {d.avg} ms · median {d.p50} ms · 95% within {d.p95} ms · slowest {d.max} ms</p>
      <p>Answers: {Object.entries(d.statuses || {}).map(([k, v]) => `${k}: ${v}`).join(', ')} · failed: {d.errors}</p>
    </div>
  )
}
