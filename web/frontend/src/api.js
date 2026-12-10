// Small wrapper around the Test Buddy API. Errors become readable messages.
async function call(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  if (res.status === 204) return null
  let data = null
  try { data = await res.json() } catch { /* not JSON */ }
  if (!res.ok) {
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
