// Log in, or (the very first time) create the first admin account.
import { useState } from 'react'
import { api } from '../api.js'
import { ErrorBox, PythonCommand } from '../ui.jsx'

export default function Login({ setup, onDone }) {
  const [form, setForm] = useState({ username: '', display_name: '', password: '', again: '' })
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })

  const submit = async (e) => {
    e.preventDefault()
    setError(null)
    if (setup && form.password !== form.again) { setError(new Error('The two passwords are different.')); return }
    setBusy(true)
    try {
      const body = setup ? { username: form.username, display_name: form.display_name, password: form.password }
        : { username: form.username, password: form.password }
      onDone(await api.post(setup ? '/api/auth/setup' : '/api/auth/login', body))
    } catch (err) { setError(err) } finally { setBusy(false) }
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-5">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-6">
        <div className="text-xl font-bold"><span className="text-indigo-600 dark:text-indigo-400">Test</span> Buddy</div>
        <h1 className="text-lg font-semibold">{setup ? 'Create the first account' : 'Log in'}</h1>
        {setup && <p className="text-sm muted">This account is an admin: it can add other people and projects later.
          Choose a password of at least 10 characters. No password is stored, only a scrambled check value.</p>}
        <ErrorBox error={error} />
        <label className="block text-sm font-medium">Username
          <input className="input mt-1" autoComplete="username" required value={form.username} onChange={set('username')} autoFocus />
        </label>
        {setup && <label className="block text-sm font-medium">Your name (optional)
          <input className="input mt-1" autoComplete="name" value={form.display_name} onChange={set('display_name')} />
        </label>}
        <label className="block text-sm font-medium">Password
          <input className="input mt-1" type="password" autoComplete={setup ? 'new-password' : 'current-password'} required
            value={form.password} onChange={set('password')} />
        </label>
        {setup && <label className="block text-sm font-medium">Password again
          <input className="input mt-1" type="password" autoComplete="new-password" required value={form.again} onChange={set('again')} />
        </label>}
        <button className="btn-primary w-full" disabled={busy}>{busy ? 'Please wait…' : setup ? 'Create account' : 'Log in'}</button>
        {!setup && <p className="text-xs muted">Forgot your password? An admin can set a new one on the People page, or on the
          computer that runs Test Buddy: <PythonCommand args="-m testbuddy_web --reset-password USERNAME" />. In Docker: see docs/docker.md.</p>}
      </form>
    </div>
  )
}
