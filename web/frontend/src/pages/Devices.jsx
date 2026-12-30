import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { can, useSession } from '../session.jsx'
import { ErrorBox, PageTitle, PythonCommand, usePoll } from '../ui.jsx'

const MARK = {
  true: { icon: '✓', cls: 'text-green-700 dark:text-green-400', label: 'OK' },
  false: { icon: '✕', cls: 'text-red-700 dark:text-red-400', label: 'Needs fixing' },
  null: { icon: '–', cls: 'muted', label: 'Optional' },
}

const ANDROID_GUIDE = 'https://github.com/leelamadhuri007/test-buddy/blob/main/docs/android-setup.md'

const AREA = {
  ready: { ...MARK.true, label: 'Ready' },
  setup: { ...MARK.false, label: 'Needs setup' },
  unknown: { icon: '?', cls: 'muted', label: "Can't check from here" },
}

export default function Devices() {
  const [doctor, doctorError, recheck] = usePoll(() => api.get('/api/doctor'), 0)
  const [settings, setSettings] = useState(null)
  const [error, setError] = useState(null)
  const [errors, setErrors] = useState([])
  const [saved, setSaved] = useState(false)
  const [checking, setChecking] = useState(false)
  const admin = can(useSession().user, 'admin')
  const [devices, devicesError, reloadDevices] = usePoll(() => api.get('/api/devices'), 0)

  const chooseDevice = async (udid) => {
    setError(null)
    try { setSettings(await api.put('/api/settings', { udid })); reloadDevices() } catch (e) { setError(e) }
  }

  useEffect(() => { api.get('/api/settings').then(setSettings).catch(setError) }, [])

  const save = async () => {
    setErrors([]); setError(null); setSaved(false)
    try {
      const body = { ...settings, timeout: Number(settings.timeout), parallel_runs: Number(settings.parallel_runs || 2) }
      setSettings(await api.put('/api/settings', body)); setSaved(true)
    } catch (e) { if (e.errors) setErrors(e.errors); else setError(e) }
  }
  const again = async () => { setChecking(true); await recheck(); setChecking(false) }
  const field = (key, label, hint, placeholder) => (
    <label className="block text-sm font-medium">{label}
      <input className="input mono mt-1" value={settings[key] ?? ''} placeholder={placeholder}
        onChange={(e) => { setSettings({ ...settings, [key]: e.target.value }); setSaved(false) }} />
      <span className="mt-1 block text-xs font-normal muted">{hint}</span>
    </label>
  )

  return (
    <>
      <PageTitle>Devices &amp; settings</PageTitle>
      <div className="card mb-5">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-semibold">Is this computer ready?</h2>
          <button className="btn-ghost" onClick={again} disabled={checking}>{checking ? 'Checking…' : 'Check again'}</button>
        </div>
        <ErrorBox error={doctorError} />
        {doctor && (
          <>
            <h3 className="text-sm font-semibold">What you can test</h3>
            <ul className="mb-5 divide-y divide-neutral-100 dark:divide-neutral-800">
              {(doctor.areas || []).map((a) => {
                const m = AREA[a.status]
                return (
                  <li key={a.name} className="flex flex-wrap gap-x-3 py-2.5 text-sm">
                    <span className="w-28 shrink-0 font-medium">{a.name}</span>
                    <span className={`w-44 shrink-0 font-semibold ${m.cls}`}><span aria-hidden>{m.icon}</span> {m.label}</span>
                    <span className="min-w-0 break-words muted">{a.detail}</span>
                  </li>
                )
              })}
            </ul>
            <h3 className="text-sm font-semibold">All checks</h3>
            <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {doctor.checks.map((c) => {
                const m = c.status ? AREA[c.status] : MARK[String(c.ok)]
                return (
                  <li key={c.name} className="flex gap-3 py-2.5 text-sm">
                    <span className={`w-28 shrink-0 font-semibold ${m.cls}`}><span aria-hidden>{m.icon}</span> {m.label}</span>
                    <span className="w-36 shrink-0 font-medium">{c.name}</span>
                    <span className="min-w-0 break-words muted">{c.detail}</span>
                  </li>
                )
              })}
            </ul>
          </>
        )}
      </div>

      <div className="card mb-5">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-semibold">Phones and emulators</h2>
          <button className="btn-ghost" onClick={reloadDevices}>Look again</button>
        </div>
        <ErrorBox error={devicesError} />
        {devices?.help && <p className="text-sm muted">{devices.help}</p>}
        {devices?.devices?.length > 0 && (
          <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {devices.devices.map((d) => {
              const onlyReady = !devices.chosen && d.ready && devices.devices.filter((x) => x.ready).length === 1
              const chosen = devices.chosen === d.udid || onlyReady
              return (
                <li key={d.udid} className="flex flex-wrap items-center gap-3 py-2.5 text-sm">
                  <span className={`w-28 shrink-0 font-semibold ${d.ready ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                    {d.ready ? '✓ Ready' : '✕ Not ready'}</span>
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{d.label}</span> <span className="mono muted">{d.udid}</span>
                    {d.problem && <span className="block text-red-700 dark:text-red-400">{d.problem}</span>}
                  </span>
                  {chosen ? <span className="text-xs font-semibold">Tests run here</span>
                    : admin && d.ready && <button className="btn-ghost" onClick={() => chooseDevice(d.udid)}>Use this device</button>}
                </li>
              )
            })}
          </ul>
        )}
        <p className="mt-3 text-xs muted">A real phone: turn on Developer options (Settings › About phone › tap Build number 7 times), then USB debugging; plug it in and tap Allow on the phone. Tests install the app and tap through it like a person would.</p>
        <p className="mt-2 text-sm">First time with Android? <a className="underline" href={ANDROID_GUIDE} target="_blank" rel="noreferrer">Android setup guide</a> (opens GitHub)</p>
      </div>

      <div className="card">
        <h2 className="mb-3 font-semibold">Settings</h2>
        <ErrorBox error={error} />
        {errors.length > 0 && <div role="alert" className="mb-3 text-sm text-red-700 dark:text-red-400">{errors.join(' ')}</div>}
        {settings && (
          <div className="grid gap-4 md:grid-cols-2">
            {field('app_path', 'App file (.apk)', 'Installed before each run. Plans can set their own. Only apps in web/data/apps/shared/ (for everyone) or web/data/apps/<project id>/ on the computer that runs Test Buddy: give the file name.', 'mda-2.3.0-27.apk')}
            {field('udid', 'Device', 'Leave empty to use the only connected device, or choose one above (Use this device).', 'emulator-5554')}
            {field('appium_url', 'Appium server', 'Where Appium is running.', 'http://127.0.0.1:4723')}
            {field('timeout', 'Wait for elements (seconds)', 'How long a step waits for an element to appear.', '10')}
            <label className="block text-sm font-medium">App tests run on
              <select className="input mt-1" value={settings.cloud || ''}
                onChange={(e) => { setSettings({ ...settings, cloud: e.target.value }); setSaved(false) }}>
                <option value="">This computer's Appium (emulator or plugged-in phone)</option>
                <option value="perfecto">Perfecto device cloud (real Android phones and iPhones)</option>
              </select>
              <span className="mt-1 block text-xs font-normal muted">{settings.cloud === 'perfecto'
                ? <>The security token is never stored here. Set it on the computer that runs Test Buddy, then restart it: <span className="mono">setx TB_PERFECTO_TOKEN "…"</span> on Windows, or <span className="mono">export TB_PERFECTO_TOKEN="…"</span> on macOS and Linux, in the terminal that starts it. App file: the app's key in Perfecto's repository, e.g. <span className="mono">PRIVATE:my-app.apk</span>, or empty for an app already installed. Your company must allow Test Buddy on its Perfecto account.</>
                : 'Android: an emulator or phone connected to this computer. iPhone: a Mac running Appium (set the Appium server).'}</span>
            </label>
            {settings.cloud === 'perfecto' && <>
              {field('cloud_name', 'Perfecto cloud name', 'The first part of your Perfecto address: https://<name>.perfectomobile.com', 'mycompany')}
              {field('cloud_model', 'Device model (optional)', 'Any free device of this model, a pattern such as Galaxy S.* or iPhone.*. Empty = any device.', 'Galaxy S.*')}
              {field('cloud_device', 'Device id (optional)', 'One particular device (its id in Perfecto). Overrides the model.', '')}
              {field('cloud_os_version', 'OS version (optional)', 'The Android or iOS version.', '14')}
            </>}
            <label className="block text-sm font-medium">Website tests run with
              <select className="input mt-1" value={settings.web_engine}
                onChange={(e) => { setSettings({ ...settings, web_engine: e.target.value, ...(e.target.value === 'selenium' && ['webkit', 'iphone'].includes(settings.web_browser) ? { web_browser: 'chrome' } : {}) }); setSaved(false) }}>
                <option value="playwright">Playwright (its own Chromium, Firefox or WebKit browser)</option>
                <option value="selenium">Selenium (Chrome, Edge or Firefox, here or on a Grid)</option>
              </select>
              <span className="mt-1 block text-xs font-normal muted">Same plans and results either way. Choose Selenium where Playwright cannot be installed.</span>
            </label>
            <label className="block text-sm font-medium">Browser
              <select className="input mt-1" value={settings.web_engine === 'playwright' && settings.web_browser === 'edge' ? 'chrome' : settings.web_browser}
                onChange={(e) => { setSettings({ ...settings, web_browser: e.target.value }); setSaved(false) }}>
                {settings.web_engine === 'selenium' ? <>
                  <option value="chrome">Google Chrome</option>
                  <option value="edge">Microsoft Edge</option>
                  <option value="firefox">Mozilla Firefox</option>
                </> : <>
                  <option value="chrome">Chromium (Playwright's own)</option>
                  <option value="firefox">Firefox (Playwright's own)</option>
                  <option value="webkit">WebKit (Safari's engine)</option>
                  <option value="iphone">iPhone 15 (WebKit with an iPhone's screen and touch)</option>
                </>}
              </select>
              <span className="mt-1 block text-xs font-normal muted">{settings.web_engine === 'selenium'
                ? (settings.selenium_grid ? 'The Grid must offer this browser.' : 'Must be installed on this computer. The matching driver is found or downloaded by Selenium the first time.')
                : settings.web_browser === 'iphone'
                  ? <>Websites as an iPhone shows them: its screen size, touch and Safari's browser name. It is an emulation on this computer, not Safari on a real iPhone. One-time download: <PythonCommand args="-m playwright install webkit" />.</>
                  : <>Firefox and WebKit need a one-time download: <PythonCommand args="-m playwright install firefox webkit" />.</>}</span>
            </label>
            {settings.web_engine === 'selenium' &&
              field('selenium_grid', 'Selenium Grid (optional)', 'Run the browsers on a Selenium Grid instead of this computer. Empty = this computer.', 'http://127.0.0.1:4444')}
            <label className="block text-sm font-medium">Website and API tests at the same time
              <input className="input mt-1" type="number" min="1" max="8" value={settings.parallel_runs ?? 2}
                onChange={(e) => { setSettings({ ...settings, parallel_runs: e.target.value }); setSaved(false) }} />
              <span className="mt-1 block text-xs font-normal muted">1 to 8. More tests wait their turn. App tests always run one at a time on the device.</span>
            </label>
            <div className="md:col-span-2 flex items-center gap-3">
              {admin ? <button className="btn-primary" onClick={save}>Save settings</button>
                : <span className="text-sm muted">Only an admin can change settings.</span>}
              {saved && <span className="text-sm text-green-700 dark:text-green-400">✓ Saved</span>}
            </div>
          </div>
        )}
        <p className="mt-4 text-xs muted">
          Secrets such as passwords are never stored here. A plan step with the value <span className="mono">env:NAME</span> reads it
          from an environment variable on this computer when the test runs.
        </p>
      </div>
      <Integrations />
    </>
  )
}

// Jira, Slack and Teams. Keys come from environment variables only, so they are never stored or shown here.
function Integrations() {
  const [st, setSt] = useState(null)
  const [msg, setMsg] = useState('')
  const [error, setError] = useState(null)
  const admin = can(useSession().user, 'admin')
  useEffect(() => { api.get('/api/integrations').then(setSt).catch(setError) }, [])
  const test = async (where, name) => {
    setMsg(''); setError(null)
    try { await api.post(`/api/integrations/${where}/test`); setMsg(`✓ Test message sent. Check your ${name} channel.`) } catch (e) { setError(e) }
  }
  if (!st) return <ErrorBox error={error} />
  const row = (name, s, detail) => (
    <li className="flex flex-wrap items-baseline gap-2">
      <span className={`font-semibold ${s.configured ? 'text-green-700 dark:text-green-400' : ''}`}>{s.configured ? '✓' : '–'} {name}</span>
      <span className="text-sm muted">{s.configured ? detail : `not set up (missing ${s.missing.join(', ')})`}</span>
    </li>
  )
  return (
    <div className="card mt-5">
      <h2 className="mb-2 font-semibold">Jira, Slack and Teams</h2>
      <p className="mb-3 text-sm">Nothing is sent on its own: on a run page you click <b>Create Jira issue</b>, <b>Send to Slack</b> or <b>Send to Teams</b>, and confirm.</p>
      <ul className="space-y-1">
        {row('Slack', st.slack, 'messages go to the channel of your incoming webhook')}
        {st.teams && row('Microsoft Teams', st.teams, 'messages go to the channel of your Teams workflow webhook')}
        {row('Jira', st.jira, `${st.jira.site}, project ${st.jira.project}, issue type ${st.jira.issue_type}, login with ${st.jira.login}`)}
      </ul>
      <div className="mt-3 flex flex-wrap gap-2">
        {st.slack.configured && admin && <button className="btn-ghost" onClick={() => test('slack', 'Slack')}>Send a Slack test message</button>}
        {st.teams?.configured && admin && <button className="btn-ghost" onClick={() => test('teams', 'Teams')}>Send a Teams test message</button>}
      </div>
      {msg && <p className="mt-2 text-sm text-green-700 dark:text-green-400">{msg}</p>}
      <ErrorBox error={error} />
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer font-medium">How to set them up</summary>
        <p className="mt-2">Set these environment variables on the computer that runs Test Buddy. The keys stay on that computer and
          are never shown or saved by Test Buddy.</p>
        <p className="mt-2">Windows: in PowerShell, then close and restart Test Buddy.</p>
        <pre className="mono mt-2 overflow-auto whitespace-pre rounded-md border border-neutral-200 p-2 dark:border-neutral-700">{`setx TB_SLACK_WEBHOOK "https://hooks.slack.com/services/..."
setx TB_TEAMS_WEBHOOK "https://...powerplatform.com/... (Teams workflow webhook)"
setx TB_JIRA_URL "https://yourcompany.atlassian.net"
setx TB_JIRA_PROJECT "QA"
setx TB_JIRA_EMAIL "you@yourcompany.com"
setx TB_JIRA_TOKEN "<your Jira API token>"`}</pre>
        <p className="mt-2">macOS and Linux: in the terminal that starts Test Buddy, then start it again there. They last only for that window.</p>
        <pre className="mono mt-2 overflow-auto whitespace-pre rounded-md border border-neutral-200 p-2 dark:border-neutral-700">{`export TB_SLACK_WEBHOOK="https://hooks.slack.com/services/..."
export TB_TEAMS_WEBHOOK="https://...powerplatform.com/... (Teams workflow webhook)"
export TB_JIRA_URL="https://yourcompany.atlassian.net"
export TB_JIRA_PROJECT="QA"
export TB_JIRA_EMAIL="you@yourcompany.com"
export TB_JIRA_TOKEN="<your Jira API token>"`}</pre>
        <p className="mt-2 muted">Slack: create an incoming webhook for your channel (Slack app settings, Incoming Webhooks). Teams: in the
          channel, choose ⋯ → Workflows → “Post to a channel when a webhook request is received”, and copy its address. Jira Cloud: create an API
          token in your Atlassian account settings. Jira Server or Data Center: use a personal access token and leave TB_JIRA_EMAIL unset.
          Optional: TB_JIRA_ISSUE_TYPE (default Bug).</p>
      </details>
    </div>
  )
}
