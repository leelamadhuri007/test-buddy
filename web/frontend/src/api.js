// Small wrapper around the Test Buddy API. Errors become readable messages.
// Every request says it comes from this page (X-TestBuddy: the server refuses changes without it) and which
// project is open (X-Project). A 401 means the session ended: the app shows the login page again.
export const PROJECT_KEY = 'tb_project'

async function call(method, url, body) {
  const headers = { 'X-TestBuddy': '1' }
  const project = localStorage.getItem(PROJECT_KEY)
  if (project) headers['X-Project'] = project
  if (body) headers['Content-Type'] = 'application/json'
  const res = await fetch(url, { method, headers, body: body ? JSON.stringify(body) : undefined })
  if (res.status === 204) return null
  let data = null
  try { data = await res.json() } catch { /* not JSON */ }
  if (!res.ok) {
    if (res.status === 401 && !url.startsWith('/api/auth/')) window.dispatchEvent(new Event('tb-logged-out'))
    const d = data?.detail
    const err = new Error(typeof d === 'string' ? d : d?.errors ? d.errors.join('\n') : `Request failed (${res.status})`)
    err.errors = d?.errors
    err.detail = d
    err.status = res.status
    throw err
  }
  return data
}

export const api = {
  get: (u) => call('GET', u),
  post: (u, b) => call('POST', u, b ?? {}),
  put: (u, b) => call('PUT', u, b),
  del: (u) => call('DELETE', u),
}

export const fileUrl = (runId, path) => `/api/runs/${runId}/files/${path}`
