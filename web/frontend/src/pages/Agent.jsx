import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { PageTitle, usePoll } from '../ui.jsx'

// The AI agent needs a Claude API key. Until it is built and connected this page says so plainly:
// no pretend chat box.
export default function Agent() {
  const [status] = usePoll(() => api.get('/api/status'), 0)
  return (
    <>
      <PageTitle>AI agent</PageTitle>
      <div className="card max-w-2xl">
        <p className="text-lg font-semibold">Not connected yet</p>
        <p className="mt-2">
          Here you will type what to test in plain English, for example
          <i> “log in with the test user and check the cart shows 1 item after adding a backpack”</i>.
          The agent will write the test plan, run it on the device, and explain the result.
        </p>
        <p className="mt-3">
          {status?.ai_connected
            ? '✓ A Claude API key is set on this computer. The agent itself is the next part to be built.'
            : '– No Claude API key is set on this computer yet. It is needed before the agent can be connected.'}
        </p>
        <p className="mt-3 text-sm muted">
          Test Buddy works fully without it: <Link className="text-indigo-600 underline dark:text-indigo-400" to="/record">record a test</Link> by
          clicking on the phone screen, or create plans yourself in <Link className="text-indigo-600 underline dark:text-indigo-400" to="/plans">Test plans</Link> and
          run them on the device.
        </p>
      </div>
    </>
  )
}
