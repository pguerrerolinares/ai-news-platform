import { getAccessToken, storeGuestToken, clearTokens, isTokenExpired } from './auth'

const BASE_URL = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

let inflightGuestToken: Promise<void> | null = null

async function fetchGuestToken(): Promise<void> {
  const res = await fetch(`${BASE_URL}/api/auth/guest`, { method: 'POST' })
  if (!res.ok) {
    throw new Error('Failed to obtain guest token')
  }
  const data = await res.json()
  storeGuestToken(data.access_token, data.expires_in)
}

async function ensureToken(): Promise<void> {
  if (getAccessToken() && !isTokenExpired()) return

  if (inflightGuestToken) return inflightGuestToken
  inflightGuestToken = fetchGuestToken()
  try {
    await inflightGuestToken
  } finally {
    inflightGuestToken = null
  }
}

async function authorizedGet(url: string, signal?: AbortSignal): Promise<Response> {
  await ensureToken()
  return fetch(url, {
    signal,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${getAccessToken()}`,
    },
  })
}

export async function apiGet<T>(
  path: string,
  params?: Record<string, string>,
  signal?: AbortSignal,
): Promise<{ data: T; totalCount: number | null }> {
  const query = params ? `?${new URLSearchParams(params)}` : ''
  const url = `${BASE_URL}${path}${query}`

  let res = await authorizedGet(url, signal)
  if (res.status === 401) {
    clearTokens()
    res = await authorizedGet(url, signal)
  }

  if (!res.ok) {
    let message = `Error ${res.status}`
    try {
      const body = await res.json()
      message = body.error?.message ?? message
    } catch {
      // ignore parse errors
    }
    throw new Error(message)
  }

  const totalCount = res.headers.get('X-Total-Count')
  return { data: await res.json(), totalCount: totalCount ? Number(totalCount) : null }
}
