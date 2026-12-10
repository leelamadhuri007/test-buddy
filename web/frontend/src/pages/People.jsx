// Admins: people (roles, projects, passwords), projects, and the activity log. Everyone: change own password.
import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { can, useSession } from '../session.jsx'
import { ErrorBox, PageTitle, when } from '../ui.jsx'

const ROLES = ['viewer', 'tester', 'admin']

function MyPassword() {
  const [f, setF] = useState({ current: '', new: '', again: '' })
  const [error, setError] = useState(null)
  const [done, setDone] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setError(null); setDone(false)
    if (f.new !== f.again) { setError(new Error('The two new passwords are different.')); return }
    try { await api.post('/api/auth/password', { current: f.current, new: f.new }); setDone(true); setF({ current: '', new: '', again: '' }) }
    catch (err) { setError(err) }
  }
  return (
    <form onSubmit={submit} className="card space-y-3 p-5">
      <h2 className="font-semibold">My password</h2>
      <ErrorBox error={error} />
      {done && <p role="status" className="text-sm text-green-700 dark:text-green-400">Password changed. Your other sessions were logged out.</p>}
      <div className="grid gap-3 sm:grid-cols-3">
        {[['current', 'Current password', 'current-password'], ['new', 'New password', 'new-password'], ['again', 'New password again', 'new-password']].map(([k, label, ac]) => (
          <label key={k} className="block text-sm font-medium">{label}
            <input className="input mt-1" type="password" autoComplete={ac} required value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
          </label>
        ))}
      </div>
      <button className="btn-primary">Change password</button>
    </form>
  )
}

function ProjectBoxes({ projects, value, onChange }) {
  return (
    <div className="flex flex-wrap gap-3">
      {projects.map((p) => (
        <label key={p.id} className="inline-flex items-center gap-1 text-sm">
          <input type="checkbox" checked={value.includes(p.id)}
            onChange={(e) => onChange(e.target.checked ? [...value, p.id] : value.filter((x) => x !== p.id))} />
          {p.name}
        </label>
      ))}
    </div>
  )
}

function PersonRow({ u, me, projects, onSaved }) {
  const [edit, setEdit] = useState(null)
  const [error, setError] = useState(null)
  const save = async (body) => {
    setError(null)
    try { await api.put(`/api/users/${u.id}`, body); setEdit(null); onSaved() } catch (err) { setError(err) }
  }
  return (
    <li className="space-y-2 border-t border-neutral-200 py-3 dark:border-neutral-800">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-40">
          <div className="font-medium">{u.display_name} {u.id === me.id && <span className="text-xs muted">(you)</span>}</div>
          <div className="text-xs muted mono">{u.username}</div>
        </div>
        <span className="rounded bg-neutral-100 px-2 py-0.5 text-xs font-semibold dark:bg-neutral-800">{u.role}</span>
        {!u.active && <span className="rounded bg-neutral-300 px-2 py-0.5 text-xs font-semibold text-neutral-800">switched off</span>}
        <span className="text-xs muted">{u.role === 'admin' ? 'all projects' : projects.filter((p) => u.projects.includes(p.id)).map((p) => p.name).join(', ') || 'no projects'}</span>
        <span className="text-xs muted">last login {when(u.last_login)}</span>
        <button className="btn-ghost ml-auto" onClick={() => setEdit(edit ? null : { role: u.role, projects: u.projects, password: '' })}>
          {edit ? 'Cancel' : 'Change'}
        </button>
      </div>
      <ErrorBox error={error} />
      {edit && (
        <div className="space-y-3 rounded-lg bg-neutral-50 p-3 dark:bg-neutral-900">
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm font-medium">Role
              <select className="input mt-1" value={edit.role} disabled={u.id === me.id} onChange={(e) => setEdit({ ...edit, role: e.target.value })}>
                {ROLES.map((r) => <option key={r}>{r}</option>)}
              </select>
            </label>
            <label className="text-sm font-medium">New password (optional)
              <input className="input mt-1" type="password" autoComplete="new-password" value={edit.password}
                onChange={(e) => setEdit({ ...edit, password: e.target.value })} />
            </label>
          </div>
          <div className="text-sm font-medium">Projects</div>
          <ProjectBoxes projects={projects} value={edit.projects} onChange={(v) => setEdit({ ...edit, projects: v })} />
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary" onClick={() => save({ role: edit.role, projects: edit.projects, ...(edit.password ? { password: edit.password } : {}) })}>Save</button>
            {u.id !== me.id && <button className={u.active ? 'btn-danger' : 'btn-ghost'} onClick={() => save({ active: !u.active })}>
              {u.active ? 'Switch off this account' : 'Switch on this account'}
            </button>}
          </div>
        </div>
      )}
    </li>
  )
}

function AddPerson({ projects, onSaved }) {
  const blank = { username: '', display_name: '', role: 'tester', password: '', projects: projects[0] ? [projects[0].id] : [] }
  const [f, setF] = useState(null)
  const [error, setError] = useState(null)
  if (!f) return <button className="btn-primary" onClick={() => setF(blank)}>Add a person</button>
  const submit = async (e) => {
    e.preventDefault(); setError(null)
    try { await api.post('/api/users', f); setF(null); onSaved() } catch (err) { setError(err) }
  }
  return (
    <form onSubmit={submit} className="space-y-3 rounded-lg bg-neutral-50 p-3 dark:bg-neutral-900">
      <ErrorBox error={error} />
      <div className="grid gap-3 sm:grid-cols-4">
        <label className="text-sm font-medium">Username<input className="input mt-1" required value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} /></label>
        <label className="text-sm font-medium">Name<input className="input mt-1" value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} /></label>
        <label className="text-sm font-medium">Role
          <select className="input mt-1" value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select>
        </label>
        <label className="text-sm font-medium">First password<input className="input mt-1" type="password" autoComplete="new-password" required value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></label>
      </div>
      <div className="text-sm font-medium">Projects</div>
      <ProjectBoxes projects={projects} value={f.projects} onChange={(v) => setF({ ...f, projects: v })} />
      <p className="text-xs muted">Give the person their password yourself (not by email in plain text). They can change it on this page after logging in.</p>
      <div className="flex gap-2"><button className="btn-primary">Add</button><button type="button" className="btn-ghost" onClick={() => setF(null)}>Cancel</button></div>
    </form>
  )
}

function Projects({ projects, onSaved }) {
  const [name, setName] = useState('')
  const [error, setError] = useState(null)
  const act = async (fn) => { setError(null); try { await fn(); onSaved() } catch (err) { setError(err) } }
  return (
    <section className="card space-y-3 p-5">
      <h2 className="font-semibold">Projects</h2>
      <p className="text-sm muted">Each project has its own plans and runs. People see only their projects; admins see all.</p>
      <ErrorBox error={error} />
      <ul>
        {projects.map((p) => (
          <li key={p.id} className="flex flex-wrap items-center gap-3 border-t border-neutral-200 py-2 dark:border-neutral-800">
            <span className="font-medium">{p.name}</span>
            <span className="text-xs muted">{p.plans} plans, {p.runs} runs</span>
            <button className="btn-ghost ml-auto" onClick={() => {
              const n = window.prompt('New name for the project', p.name)
              if (n && n !== p.name) act(() => api.put(`/api/projects/${p.id}`, { name: n }))
            }}>Rename</button>
            <button className="btn-danger" disabled={p.plans > 0 || p.runs > 0}
              title={p.plans || p.runs ? 'Only an empty project can be deleted' : ''}
              onClick={() => window.confirm(`Delete the project "${p.name}"?`) && act(() => api.del(`/api/projects/${p.id}`))}>Delete</button>
          </li>
        ))}
      </ul>
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); act(async () => { await api.post('/api/projects', { name }); setName('') }) }}>
        <input className="input" placeholder="New project name" value={name} required onChange={(e) => setName(e.target.value)} />
        <button className="btn-primary">Add project</button>
      </form>
    </section>
  )
}

function Activity() {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { api.get('/api/audit?limit=100').then(setRows).catch(setError) }, [])
  return (
    <section className="card space-y-3 p-5">
      <h2 className="font-semibold">Activity log</h2>
      <p className="text-sm muted">Who did what: logins, plan changes, runs, approvals, shares, account changes. Newest first.</p>
      <ErrorBox error={error} />
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="text-left muted"><th className="py-1 pr-3">When</th><th className="pr-3">Who</th><th className="pr-3">What</th><th className="pr-3">On</th><th>Details</th></tr></thead>
          <tbody>
            {(rows || []).map((a) => (
              <tr key={a.id} className="border-t border-neutral-200 dark:border-neutral-800">
                <td className="py-1 pr-3 whitespace-nowrap">{when(a.at)}</td><td className="pr-3 mono">{a.username}</td>
                <td className="pr-3 mono">{a.action}</td><td className="pr-3">{a.target}</td><td className="wrap-any">{a.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

export default function People({ onChanged }) {
  const { user } = useSession()
  const [users, setUsers] = useState(null)
  const [projects, setProjects] = useState([])
  const [error, setError] = useState(null)
  const [tick, setTick] = useState(0)
  const admin = can(user, 'admin')
  useEffect(() => {
    if (!admin) return
    Promise.all([api.get('/api/users'), api.get('/api/projects')])
      .then(([u, p]) => { setUsers(u); setProjects(p) }).catch(setError)
  }, [admin, tick])
  const reload = () => { setTick(tick + 1); onChanged?.() }

  return (
    <div className="space-y-5">
      <PageTitle>{admin ? 'People & projects' : 'My account'}</PageTitle>
      <MyPassword />
      {admin && <>
        <ErrorBox error={error} />
        <section className="card space-y-3 p-5">
          <h2 className="font-semibold">People</h2>
          <p className="text-sm muted">Viewer: can look at plans, runs and reports. Tester: can also write, record and run tests,
            approve risky steps and share results. Admin: can also manage people, projects and settings.</p>
          <ul>{(users || []).map((u) => <PersonRow key={u.id} u={u} me={user} projects={projects} onSaved={reload} />)}</ul>
          <AddPerson projects={projects} onSaved={reload} />
        </section>
        <Projects projects={projects} onSaved={reload} />
        <Activity key={tick} />
      </>}
    </div>
  )
}
