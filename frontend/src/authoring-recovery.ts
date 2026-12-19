import { ApiError, request, type SignedInSession } from './api'

export type PendingAuthoringRequest = {
  key: string
  path: string
  digest: string
}

export type AuthoringReceipt = {
  receipt_id: string
  workspace_id: string
  operation: string
  state: string
  references: { session_id?: string; source_id?: string; run_id?: string; proposal_id?: string; record_id?: string; effect_count?: number; workspace_revision?: number }
}

const memory = new Map<string, PendingAuthoringRequest[]>()
const prefix = 'cgs.authoring.pending.'

function validPending(value: unknown): value is PendingAuthoringRequest {
  if (!value || typeof value !== 'object') return false
  const row = value as PendingAuthoringRequest
  return typeof row.key === 'string' && /^[a-f0-9-]{36}$/.test(row.key) &&
    typeof row.path === 'string' && /^\/(sessions|workspaces)(?:\/|$)/.test(row.path) &&
    typeof row.digest === 'string' && /^[a-f0-9]{64}$/.test(row.digest)
}

export function pendingAuthoringRequests(accountId: string): PendingAuthoringRequest[] {
  const cached = memory.get(accountId)
  if (cached) return cached
  try {
    const stored: unknown = JSON.parse(sessionStorage.getItem(prefix + accountId) || '[]')
    if (Array.isArray(stored)) return stored.filter(validPending)
  } catch { /* A new mutation still requires a durable marker before dispatch. */ }
  return memory.get(accountId) || []
}

function replacePending(accountId: string, rows: PendingAuthoringRequest[], requireDurable = false) {
  try {
    if (rows.length) sessionStorage.setItem(prefix + accountId, JSON.stringify(rows))
    else sessionStorage.removeItem(prefix + accountId)
  } catch {
    if (requireDurable) throw new ApiError(409, 'AUTHORING_RETRY_STORAGE_UNAVAILABLE')
    // A confirmed response remains committed even if its local marker cannot
    // be cleared. The receipt can still be recovered after reopening.
  }
  memory.set(accountId, rows)
}

export function clearAuthoringRequest(accountId: string, key: string) {
  replacePending(accountId, pendingAuthoringRequests(accountId).filter(row => row.key !== key))
}

function canonicalJson(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => {
    if (item && typeof item === 'object' && !Array.isArray(item)) {
      const object = item as Record<string, unknown>
      return Object.fromEntries(Object.keys(object).sort().map(key => [key, object[key]]))
    }
    return item
  })
}

async function pendingKey(accountId: string, path: string, body: unknown, proposed: string) {
  const bytes = new TextEncoder().encode(canonicalJson(body))
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  const digest = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
  const rows = pendingAuthoringRequests(accountId)
  const previous = rows.find(row => row.path === path && row.digest === digest)
  if (previous) {
    replacePending(accountId, rows, true)
    return previous.key
  }
  replacePending(accountId, [...rows, { key: proposed, path, digest }], true)
  return proposed
}

export async function trackedAuthoringPost<T>(path: string, account: SignedInSession, body: unknown, proposedKey: string): Promise<T> {
  const key = await pendingKey(account.account_id, path, body, proposedKey)
  try {
    const result = await request<T>('/authoring' + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': account.csrf_token, 'Idempotency-Key': key },
      body: JSON.stringify(body),
    })
    clearAuthoringRequest(account.account_id, key)
    return result
  } catch (failure) {
    // A transport interruption, unexpected response or superseded sign-in can
    // happen after commit; preserve the exact identity until receipt recovery.
    if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500 &&
        !['UNEXPECTED_RESPONSE', 'SESSION_REQUEST_SUPERSEDED'].includes(failure.code)) {
      clearAuthoringRequest(account.account_id, key)
    }
    throw failure
  }
}

export async function recoverAuthoringRequest(pending: PendingAuthoringRequest): Promise<AuthoringReceipt | null> {
  try {
    return await request<AuthoringReceipt>('/authoring/receipts/' + pending.key)
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 404) return null
    throw failure
  }
}
