import { useEffect, useRef, useState } from 'react'
import { ApiError, request, type SignedInSession } from './api'

type Reason = { type: 'joint_group' | 'dependency' | 'link'; parent_title: string; target_record_id: string; code?: string }
type Required = { id: string; title: string; decision: string; reasons: Reason[] }
type Preview = { selected_count: number; closure_count: number; additional_count: number; additional: Required[]
  non_approved: { id: string; title: string; decision: string }[]; unresolved: Reason[]; structural_complete: boolean }

export function ReviewDependenciesPanel({ account, session, run, proposalIds, snapshotKey, label, focus }: {
  account: SignedInSession; session: string; run: string; proposalIds: readonly string[]; snapshotKey: string
  label: string; focus: (id: string) => void
}) {
  const [preview, setPreview] = useState<{ key: string; value: Preview }>()
  const [error, setError] = useState<{ key: string; message: string }>()
  const [loading, setLoading] = useState(false)
  const controller = useRef<AbortController | undefined>(undefined)
  const key = JSON.stringify([account.account_id, session, run, [...proposalIds].sort(), snapshotKey])
  useEffect(() => {
    setLoading(false)
    return () => controller.current?.abort()
  }, [key])
  if (!proposalIds.length) return null

  async function inspect() {
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    setLoading(true); setPreview(undefined); setError(undefined)
    try {
      const value = await request<Preview>(`/authoring/sessions/${session}/runs/${run}/save-dependencies`, {
        method: 'POST', cache: 'no-store', signal: current.signal,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': account.csrf_token },
        body: JSON.stringify({ proposal_ids: proposalIds }),
      })
      if (!current.signal.aborted) setPreview({ key, value })
    } catch (reason) {
      if (!current.signal.aborted) setError({ key, message: reason instanceof ApiError ? reason.message : 'Could not inspect the current save requirements.' })
    } finally {
      if (!current.signal.aborted) setLoading(false)
    }
  }

  const value = preview?.key === key ? preview.value : undefined
  const relation = (reason: Reason) => reason.type === 'joint_group' ? 'Joint group with' : reason.type === 'dependency' ? 'Required by' : 'Linked from'
  return <section className="authoring-fields" aria-label={label}>
    <button type="button" className="button secondary" disabled={loading} onClick={() => void inspect()}>{loading ? 'Checking save requirements…' : label}</button>
    {error?.key === key && <p role="alert" className="error-message">{error.message}</p>}
    {value && <div aria-live="polite">
      <p><strong>{value.closure_count} proposals in the required save set</strong> · {value.selected_count} selected here · {value.additional_count} additional</p>
      <p className="muted">Dependencies include linked targets and joint groups. The final save checks current approvals, revisions and graph validity.</p>
      {!value.structural_complete && <p role="alert" className="error-message">Some required records are unavailable. Review the originating proposals.</p>}
      {!!value.unresolved.length && <ul>{value.unresolved.map((reason, index) => <li key={index}>{relation(reason)} {reason.parent_title} · {reason.code?.replaceAll('_', ' ')}</li>)}</ul>}
      {!!value.additional.length && <details><summary>Additional required proposals ({value.additional_count})</summary>
        <ul>{value.additional.map(row => <li key={row.id}>
          <button type="button" className="button secondary" onClick={() => focus(row.id)}>Review {row.title}</button> · {row.decision}
          <ul>{row.reasons.map((reason, index) => <li key={index}>{relation(reason)} {reason.parent_title}</li>)}</ul>
        </li>)}</ul>
      </details>}
      {!!value.non_approved.length && <details><summary>Proposals that still need a decision ({value.non_approved.length})</summary>
        <ul>{value.non_approved.map(row => <li key={row.id}><button type="button" className="button secondary" onClick={() => focus(row.id)}>Review {row.title}</button> · {row.decision}</li>)}</ul>
      </details>}
    </div>}
  </section>
}
