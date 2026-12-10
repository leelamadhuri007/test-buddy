import { NavLink, Route, Routes } from 'react-router-dom'
import Dashboard from './pages/Dashboard.jsx'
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
  ['/devices', 'Devices & settings'],
]

export default function App() {
  return (
    <div className="min-h-screen md:flex">
      <aside className="border-b border-neutral-200 bg-white px-4 py-4 md:min-h-screen md:w-56 md:shrink-0 md:border-b-0 md:border-r dark:border-neutral-800 dark:bg-neutral-950">
        <div className="mb-5 px-2 text-lg font-bold">
          <span className="text-indigo-600 dark:text-indigo-400">Test</span> Buddy
        </div>
        <nav className="flex flex-wrap gap-1 md:flex-col">
          {NAV.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === '/'}
              className={({ isActive }) => `rounded-lg px-3 py-2 text-sm font-medium ${isActive
                ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300'
                : 'text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800'}`}>
              {label}
            </NavLink>
          ))}
        </nav>
        <p className="mt-6 hidden px-2 text-xs muted md:block">Runs on this computer only.</p>
      </aside>
      <main className="mx-auto w-full max-w-6xl p-5 md:p-8">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/agent" element={<Agent />} />
          <Route path="/record" element={<Recorder />} />
          <Route path="/record/api" element={<ApiRecorder />} />
          <Route path="/plans" element={<Plans />} />
          <Route path="/plans/new" element={<PlanEditor />} />
          <Route path="/plans/:id" element={<PlanEditor />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:id" element={<RunView />} />
          <Route path="/devices" element={<Devices />} />
          <Route path="*" element={<p>Page not found.</p>} />
        </Routes>
      </main>
    </div>
  )
}
