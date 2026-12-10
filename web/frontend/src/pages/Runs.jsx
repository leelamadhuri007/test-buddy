import { api } from '../api.js'
import { ErrorBox, FINISHED, PageTitle, usePoll } from '../ui.jsx'
import { RunTable } from './Dashboard.jsx'

export default function Runs() {
  const [runs, error] = usePoll(() => api.get('/api/runs?limit=200'), 2000,
    (d) => d?.some((r) => !FINISHED.includes(r.status)))
  return (
    <>
      <PageTitle>Runs</PageTitle>
      <ErrorBox error={error} />
      <div className="card">{runs && <RunTable runs={runs} />}</div>
    </>
  )
}
