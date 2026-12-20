import { useEffect, useState } from 'react'
import { ApiError, request, type SignedInSession } from './api'

type PreviousReview = {
  id: string; created_at: string; model: string; method: string; transport: string
  reviewed: boolean; differences: string[]
}
type Preview = {
  reviews: PreviousReview[]
  token?: string
  windows?: number
  eligible?: { extract: number; audit: number; recheck: number }
  base?: { run_id: string; ordinal: number } | null
  base_reviewed?: boolean
  direct_plan?: { windows: number; source_operations: number; initial_global_checks: number; protocol?: 'compact' }
}
type Snapshot = { key: string; data?: Preview; error?: string }

// Key by the submitted selection, never by connection polls or a component render.
export function useAnalysisPreflight(account: SignedInSession, session: string, body: string) {
  const [attempt, setAttempt] = useState(0)
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const key = JSON.stringify([account.account_id, session, body, attempt])
  useEffect(() => {
    setSnapshot(undefined)
    if (!session || !body) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void request<Preview>('/authoring/sessions/' + session + '/analysis-preflight', {
        method: 'POST', cache: 'no-store', signal: controller.signal, body,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': account.csrf_token },
      }).then(data => {
        if (!controller.signal.aborted) setSnapshot({ key, data })
      }, err => {
        if (controller.signal.aborted) return
        const error = err instanceof ApiError && [401, 403, 404].includes(err.status)
          ? 'Check your access and the selected material.'
          : 'Check the selected context and try again.'
        setSnapshot({ key, error })
      })
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [session, body, key, account.csrf_token])
  return { ...snapshot?.key === key ? snapshot : {}, refresh: () => setAttempt(n => n + 1) }
}

function ReviewLink({ session, review }: { session: string; review: PreviousReview }) {
  const href = '/authoring/?' + new URLSearchParams({ session, run: review.id })
  return <div>
    <a href={href} target="_blank" rel="noopener">Reopen review in a new tab</a>
    {' · '}{new Date(review.created_at).toLocaleString()} · {review.model} · {review.method} · {review.transport}
    {review.reviewed && <strong> · Includes author decisions or edits</strong>}
    {!!review.differences.length && <div>Different {review.differences.join(', ')}.</div>}
  </div>
}

export function AnalysisPreflight({ session, preview, reuse, retry }: {
  session: string; preview: ReturnType<typeof useAnalysisPreflight>; reuse: boolean; retry: () => void
}) {
  const { data, error } = preview
  const [latest, ...earlier] = data?.reviews ?? []
  const eligible = data?.eligible
  return <section className="authoring-proposal" aria-label="Before analysis" aria-live="polite">
    {error ? <div>Unable to check previous work. {error} <button className="button secondary" onClick={retry}>Check again</button></div>
      : !data ? <span>Checking previous work…</span> : <>
        {latest && <>
          <strong>Completed review for these same sources</strong>
          <ReviewLink session={session} review={latest} />
          {!!earlier.length && <details><summary>Other reviews for these sources ({earlier.length})</summary>
            {earlier.map(review => <ReviewLink key={review.id} session={session} review={review} />)}
          </details>}
          <span>Reopening uses no model calls. Access and editing permissions are checked again.</span>
        </>}
        {data.direct_plan ? <>
          <strong>Experimental direct drafting</strong>
          <span>{data.direct_plan.windows} source windows · {data.direct_plan.source_operations} initial source operations · {data.direct_plan.initial_global_checks} initial global comparison</span>
          {data.direct_plan.protocol === 'compact' && <span>Compact experimental audit, alignment and global review are selected. Some small requests may have additional instruction overhead.</span>}
          <span>Drafting, independent audit and alignment each use a bounded request. Additional reconciliation or author review may be required. The prior review is preserved and prior mapping reuse is unavailable for this strategy.</span>
          <span>Full-session quality and token savings are unverified. Your cumulative budget controls admission.</span>
        </> : !eligible ? <span>Choose a model to check what a new analysis can reuse.</span> : <>
          <strong>New analysis · Reuse {reuse ? 'requested' : 'off'}</strong>
          <span>Eligible readings · {eligible.extract} of {data.windows} source regions · {eligible.audit} audits · {eligible.recheck} follow-up readings</span>
          {data.base ? <span>Eligible mapping checkpoint from {data.reviews.some(r => r.id === data.base?.run_id)
            ? 'these sources' : 'a subset of these sources'} · {data.base.run_id.slice(0, 8)}. Further checks may require fresh mapping.</span>
            : <span>{data.reviews.some(r => r.differences.includes('context')) && 'The comparison context has changed. '}
              No eligible mapping checkpoint. A new analysis must map proposals again.</span>}
          {!reuse && (!!data.base || !!eligible.extract || !!eligible.audit || !!eligible.recheck) &&
            <strong>With reuse off, analysis starts over.</strong>}
          <span>Even with reuse, the model can still run reconciliation and consume tokens. Savings are uncertain.</span>
        </>}
        {(data.base_reviewed || data.reviews.some(r => r.reviewed)) &&
          <strong>Review edits and decisions stay on the earlier result. The mapping checkpoint predates review and won’t carry those edits forward.</strong>}
      </>}
  </section>
}
