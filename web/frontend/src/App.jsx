import { useCallback, useEffect, useState } from 'react'
import { NavLink, Route, Routes } from 'react-router-dom'
import { api, PROJECT_KEY } from './api.js'
import { can, Session } from './session.jsx'
import Login from './pages/Login.jsx'
import People from './pages/People.jsx'
import Dashboard from './pages/Dashboard.jsx'
import Analytics from './pages/Analytics.jsx'
import Plans from './pages/Plans.jsx'
import PlanEditor from './pages/PlanEditor.jsx'
import Runs from './pages/Runs.jsx'
import RunView from './pages/RunView.jsx'
import Devices from './pages/Devices.jsx'
import Agent from './pages/Agent.jsx'
import ApiRecorder from './pages/ApiRecorder.jsx'
import Recorder from './pages/Recorder.jsx'

const NAV = [
  ['/', 'Dashboard'],
  ['/agent', 'AI agent'],
  ['/record', 'Record a test'],
  ['/plans', 'Test plans'],
  ['/runs', 'Runs'],
  ['/analytics', 'Analytics'],
  ['/devices', 'Devices & settings'],
]

export default function App() {
  const [state, setState] = useState(null)        // { setup_needed, user, projects }
  const [failed, setFailed] = useState(null)
  const [project, setProjectId] = useState(() => Number(localStorage.getItem(PROJECT_KEY)) || null)

  const load = useCallback(() => api.get('/api/auth/state').then(setState).catch(setFailed), [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    const out = () => load()
    window.addEventListener('tb-logged-out', out)
    return () => window.removeEventListener('tb-logged-out', out)
  }, [load])

  const projects = state?.projects || []
  const current = projects.find((p) => p.id === project) || projects[0] || null
  useEffect(() => {                                 // remember a project this person can actually see
    if (current && current.id !== project) { localStorage.setItem(PROJECT_KEY, String(current.id)); setProjectId(current.id) }
  }, [current, project])

  if (failed && !state) return <p className="p-8">Cannot reach the Test Buddy server. Is it still running? If not, start it the way you started it before.</p>
  if (!state) return <p className="p-8 muted">Loading…</p>
  if (!state.user) return <Login setup={state.setup_needed} onDone={setState} />

  const user = state.user
  const choose = (id) => { localStorage.setItem(PROJECT_KEY, String(id)); setProjectId(id) }
  const logout = async () => { try { setState(await api.post('/api/auth/logout')) } catch { load() } }
  const nav = [...NAV.filter(([to]) => can(user, 'tester') || !['/agent', '/record'].includes(to)), ['/people', can(user, 'admin') ? 'People & projects' : 'My account']]

  return (
    <Session.Provider value={{ user, projects, project: current, reload: load }}>
    <div className="min-h-screen md:flex">
      <aside className="border-b border-neutral-200 bg-white px-4 py-4 md:min-h-screen md:w-56 md:shrink-0 md:border-b-0 md:border-r dark:border-neutral-800 dark:bg-neutral-950">
        <div className="mb-5 px-2 text-lg font-bold">
          <span className="text-indigo-600 dark:text-indigo-400">Test</span> Buddy
        </div>
        {projects.length > 0 && (
          <label className="mb-4 block px-2 text-xs font-medium muted">Project
            <select className="input mt-1 text-sm" value={current?.id ?? ''} onChange={(e) => choose(Number(e.target.value))}>
              {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
        )}
        <nav className="flex flex-wrap gap-1 md:flex-col">
          {nav.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === '/'}
              className={({ isActive }) => `rounded-lg px-3 py-2 text-sm font-medium ${isActive
                ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300'
                : 'text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800'}`}>
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="mt-6 px-2 text-xs">
          <div className="font-medium">{user.display_name}</div>
          <div className="muted">{user.role}</div>
          <button className="btn-ghost mt-2 px-2 py-1 text-xs" onClick={logout}>Log out</button>
          <p className="mt-4 hidden muted md:block">Runs on this computer only.</p>
        </div>
      </aside>
      <main className="mx-auto w-full max-w-6xl p-5 md:p-8" key={current?.id ?? 0}>
        {projects.length === 0 && <p className="card mb-4 p-4 text-sm">You are not in any project yet. Ask an admin to add you to one.</p>}
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/agent" element={<Agent />} />
          <Route path="/record" element={<Recorder />} />
          <Route path="/record/api" element={<ApiRecorder />} />
          <Route path="/plans" element={<Plans />} />
          <Route path="/plans/new" element={<PlanEditor />} />
          <Route path="/plans/:id" element={<PlanEditor />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:id" element={<RunView />} />
          <Route path="/devices" element={<Devices />} />
          <Route path="/people" element={<People onChanged={load} />} />
          <Route path="*" element={<p>Page not found.</p>} />
        </Routes>
      </main>
    </div>
    </Session.Provider>
  )
}
