export type SignedInSession = {
  authenticated: true
  csrf_token: string
  account_id: string
  display_name: string
}

export type Session = SignedInSession | { authenticated: false; csrf_token: string }

let requestSession: { accountId: string | null } = { accountId: null }

export function bindRequestSession(session: Session | null) {
  const accountId = session?.authenticated ? session.account_id : null
  if (accountId !== requestSession.accountId) requestSession = { accountId }
}

export type World = {
  id: string
  name: string
  title_revision: number
  role: 'owner' | 'editor' | 'reader' | 'player'
  capabilities: string[]
  title_collision?: boolean
}

export type WorldPage = { items: World[]; next_cursor: string | null }

const blankWorldNameBases = new Set('\u115f\u1160\u2800\u3164\uffa0')

export function normalizedSearch(value: string) {
  return value.normalize('NFC').replace(/[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/gu, ' ')
    .replace(/^ | $/g, '')
}

export function worldNameHasVisibleBase(name: string) {
  return Array.from(name).some(character => !blankWorldNameBases.has(character) && /[\p{L}\p{N}\p{P}\p{S}]/u.test(character))
}

export function worldDisplayName(name: string, id: string) {
  return worldNameHasVisibleBase(name) ? name : 'Unnamed world · ' + id.slice(0, 8)
}

type CreatedWorld = {
  world: World
  draft_id: string
  head_revision: number
  receipt_id: string
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly fieldErrors: { code: string; message: string; pointer?: string;
      related_record?: { kind: 'history_boundary'; id: string; entry_id: string } }[] = [],
    readonly conflictRevision?: number,
  ) {
    super(code)
  }
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')
  const scope = /^\/(?:worlds|authoring)(?:\/|\?|$)/.test(path) ? requestSession : null
  if (scope) {
    if (!scope.accountId) throw new ApiError(401, 'SIGN_IN_REQUIRED')
    headers.set('X-CGS-Account', scope.accountId)
  }
  const response = await fetch('/api/v1' + path, {
    ...options,
    credentials: 'same-origin',
    headers,
  })

  if (scope && scope !== requestSession) throw new ApiError(409, 'SESSION_REQUEST_SUPERSEDED')
  if (!response.ok) {
    const body = await response.json().catch(() => null) as {
      code?: string
      field_errors?: ApiError['fieldErrors']
      conflict_revision?: number
    } | null
    throw new ApiError(response.status, body?.code ?? 'UNEXPECTED_RESPONSE', body?.field_errors, body?.conflict_revision)
  }

  if (response.status === 204) return undefined as T
  const result = await response.json() as T
  if (scope && scope !== requestSession) throw new ApiError(409, 'SESSION_REQUEST_SUPERSEDED')
  return result
}

export function getSession(signal?: AbortSignal) {
  return request<Session>('/session', { signal })
}

export function signIn(username: string, password: string, token: string) {
  return request<SignedInSession>('/session/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
    body: JSON.stringify({ username, password }),
  })
}

export function signOut(token: string) {
  return request<void>('/session/logout', {
    method: 'POST',
    headers: { 'X-CSRFToken': token },
  })
}

export function listWorlds(cursor?: string, signal?: AbortSignal, query = '') {
  const params = new URLSearchParams()
  if (cursor) params.set('cursor', cursor)
  if (query) params.set('q', query)
  const suffix = params.size ? '?' + params : ''
  return request<WorldPage>('/worlds' + suffix, { signal })
}

export function getWorld(worldId: string, signal?: AbortSignal) {
  return request<World>('/worlds/' + encodeURIComponent(worldId), { signal })
}

export function createWorld(name: string, key: string, token: string) {
  return request<CreatedWorld>('/worlds', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': token,
      'Idempotency-Key': key,
    },
    body: JSON.stringify({ name }),
  })
}

export type PendingWorldRename = { name: string; expected_title_revision: number; key: string }

export function renameWorld(worldId: string, attempt: PendingWorldRename, token: string) {
  return request<{ world: World; receipt_id: string; saved_title_revision: number }>('/worlds/' + encodeURIComponent(worldId), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token, 'Idempotency-Key': attempt.key },
    body: JSON.stringify({ name: attempt.name, expected_title_revision: attempt.expected_title_revision }),
  })
}

// The UI waits to confirm creation before releasing its idempotency key.
export type PendingCreation = { name: string; key: string }

const creationStorageKey = (accountId: string) => 'cgs.world-create.' + accountId

export function readPendingCreation(accountId: string): PendingCreation | null {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(creationStorageKey(accountId)) ?? 'null')
    if (
      value && typeof value === 'object' &&
      'name' in value && typeof value.name === 'string' &&
      'key' in value && typeof value.key === 'string'
    ) {
      return { name: value.name, key: value.key }
    }
  } catch {
    // A blocked or unavailable storage API does not prevent in-page retry.
  }
  return null
}

export function savePendingCreation(accountId: string, attempt: PendingCreation | null) {
  try {
    const key = creationStorageKey(accountId)
    if (attempt) sessionStorage.setItem(key, JSON.stringify(attempt))
    else sessionStorage.removeItem(key)
  } catch {
    // A blocked or unavailable storage API does not prevent in-page retry.
  }
}
