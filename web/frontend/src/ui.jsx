// Shared bits: status badge (always icon + word, never colour alone), time formatting, polling.
import { useEffect, useRef, useState } from 'react'

const STATUS = {
  PASSED: { cls: 'bg-pass text-white', icon: '✓', label: 'Passed' },
  FAILED: { cls: 'bg-fail text-white', icon: '✕', label: 'Failed' },
  BLOCKED: { cls: 'bg-block text-neutral-950', icon: '!', label: 'Blocked' },
  ERROR: { cls: 'bg-err text-neutral-950', icon: '!', label: 'Error' },
  STOPPED: { cls: 'bg-neutral-600 text-white', icon: '■', label: 'Stopped' },
  SKIPPED: { cls: 'bg-neutral-300 text-neutral-700 dark:bg-neutral-700 dark:text-neutral-200', icon: '–', label: 'Not run' },
  QUEUED: { cls: 'bg-neutral-300 text-neutral-800 dark:bg-neutral-700 dark:text-neutral-100', icon: '…', label: 'Queued' },
  STARTING: { cls: 'bg-indigo-600 text-white', icon: '…', label: 'Starting' },
  RUNNING: { cls: 'bg-indigo-600 text-white', icon: '▶', label: 'Running' },
  WAITING_APPROVAL: { cls: 'bg-block text-neutral-950', icon: '?', label: 'Needs approval' },
}

export const FINISHED = ['PASSED', 'FAILED', 'BLOCKED', 'ERROR', 'STOPPED']

export function Badge({ status, big }) {
  const s = STATUS[status] || { cls: 'bg-neutral-300 text-neutral-800', icon: '?', label: status || 'Never run' }
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md font-semibold ${s.cls} ${big ? 'px-3 py-1 text-base' : 'px-2 py-0.5 text-xs'}`}>
      <span aria-hidden>{s.icon}</span>{s.label}
    </span>
  )
}

export function when(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  const diff = (Date.now() - d.getTime()) / 1000
  if (diff < 60) return 'just now'
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`
  if (diff < 86400 && d.getDate() === new Date().getDate()) return `today ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
  return d.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

// Calls load() now and every `ms` while keepGoing(data) is true. Returns [data, error, reload].
export function usePoll(load, ms, keepGoing = () => false, deps = []) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const timer = useRef(null)
  const tick = useRef(0)

  const run = async () => {
    const mine = ++tick.current
    clearTimeout(timer.current)
    try {
      const d = await load()
      if (mine !== tick.current) return
      setData(d); setError(null)
      if (keepGoing(d)) timer.current = setTimeout(run, ms)
    } catch (e) {
      if (mine !== tick.current) return
      setError(e)
      timer.current = setTimeout(run, ms * 3)
    }
  }
  useEffect(() => { run(); return () => { tick.current++; clearTimeout(timer.current) } }, deps) // eslint-disable-line
  return [data, error, run]
}

/** A command for the project's own Python, for every system: this page may be open on another computer than Test Buddy's. */
export function PythonCommand({ args }) {
  return <>in the Test Buddy folder run <span className="mono">{'.venv\\Scripts\\python'} {args}</span> (Windows)
    or <span className="mono">.venv/bin/python {args}</span> (macOS and Linux)</>
}

export function ErrorBox({ error }) {
  if (!error) return null
  return (
    <div role="alert" className="mb-4 whitespace-pre-line rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-300">
      {error.status === undefined && /fetch/i.test(error.message)
        ? 'Cannot reach the Test Buddy server. Is it still running? If not, start it the way you started it before.'
        : error.message}
    </div>
  )
}

export function PageTitle({ children, actions }) {
  return (
    <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-2xl font-bold">{children}</h1>
      <div className="flex gap-2">{actions}</div>
    </div>
  )
}
