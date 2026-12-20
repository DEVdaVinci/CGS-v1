import { useEffect, useState } from 'react'
import { request } from './api'

export type DirectInventorySummary = { assembly_ordinal: number; windows: number; reading_count: number;
  candidate_count: number; issue_count: number; digest: string }
type SourceRange = { source_id: string; source_session_id: string; start: number; end: number }
type Anchor = SourceRange & { id: string; quote: string; relation: string; source_label?: string }
type Finding = { source_id: string | null; source_session_id: string; start: number | null; end: number | null;
  category: string; reason: string; subtype?: string | null; relation?: string | null;
  qualifier?: string | null; limits: string[]; unresolved: string[]; evidence: Anchor[];
  proposals: { id: string; title: string; kind: string }[] }
type HeldResponse = SourceRange & { ordinal: number; stage: string; reason: string; raw_response: string; response_digest: string; output_tokens: number | null }
type Snapshot = { issue_count: number; inventory_digest: string | null; issues: Finding[]; held_responses: HeldResponse[] }

function passage(item: SourceRange, session: string) {
  return '/authoring/?' + new URLSearchParams({ session: item.source_session_id || session, source: item.source_id,
    start: String(item.start), end: String(item.end) })
}

function label(value: string) {
  return value.replaceAll('_', ' ')
}

export function DirectReviewPanel({ session, run, inventory, focusProposal, report }: {
  session: string; run: string; inventory?: DirectInventorySummary; focusProposal: (id: string) => void;
  report: (error: unknown) => void
}) {
  const [attempt, setAttempt] = useState(0)
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (!attempt) return
    const controller = new AbortController()
    setSnapshot(undefined); setFailed(false)
    void request<Snapshot>(`/authoring/sessions/${session}/runs/${run}/direct-review`,
      { signal: controller.signal, cache: 'no-store' }).then(value => {
        if (controller.signal.aborted) return
        if (value.inventory_digest !== (inventory?.digest ?? null)) { setFailed(true); return }
        setSnapshot(value)
      }, error => {
        if (controller.signal.aborted) return
        setFailed(true); report(error)
      })
    return () => controller.abort()
  }, [attempt, session, run, inventory?.digest, report])
  return <section className="authoring-fields" aria-label="Experimental direct interpretation review">
    <div className="authoring-heading"><h3>Direct interpretation review</h3>
      <button className="button secondary" type="button" disabled={attempt > 0 && !snapshot && !failed}
        onClick={() => setAttempt(value => value + 1)}>{attempt ? 'Refresh findings' : 'Inspect retained findings'}</button></div>
    {inventory ? <>
      <p>{inventory.windows} independently audited source windows · {inventory.reading_count} readings · {inventory.candidate_count} provisional candidates before global reconciliation</p>
      <p>{snapshot?.issue_count ?? inventory.issue_count} retained comparison findings. Inspect affected material and exact evidence before deciding. These findings preserve the earlier draft and audit, including material since reconciled.</p>
    </> : <p>No global candidate inventory has been assembled yet. Inspect any retained response that requires repair before further processing.</p>}
    {failed && <p role="status">The retained review is unavailable. Refresh to try again.</p>}
    {attempt > 0 && !snapshot && !failed && <p role="status">Loading retained findings…</p>}
    {snapshot?.issues.map((issue, index) => <div className="authoring-proposal" key={index}>
      <h4>{label(issue.category)}{issue.subtype && ` · ${label(issue.subtype)}`}</h4>
      <p>{issue.reason}</p>
      {issue.relation && <p>Relationship · {label(issue.relation)}{issue.qualifier && ` · ${issue.qualifier}`}</p>}
      {[...issue.limits, ...issue.unresolved].map((text, i) => <p key={i}>{text}</p>)}
      <div className="authoring-actions">
        {issue.proposals.map(proposal => <button key={proposal.id} type="button" className="button secondary"
          onClick={() => focusProposal(proposal.id)}>Review {proposal.title}</button>)}
        {issue.source_id && issue.start !== null && issue.end !== null &&
          <a href={passage({ source_id: issue.source_id, source_session_id: issue.source_session_id,
            start: issue.start, end: issue.end }, session)} target="_blank" rel="noopener">Open source range</a>}
      </div>
      {!!issue.evidence.length && <details><summary>Exact evidence ({issue.evidence.length})</summary>
        {issue.evidence.map((anchor, i) => <blockquote key={`${anchor.id}:${i}`}><p>{anchor.quote}</p>
          <a href={passage(anchor, session)} target="_blank" rel="noopener">Open original passage</a></blockquote>)}</details>}
    </div>)}
    {snapshot?.held_responses.map(held => <div className="authoring-proposal" key={held.ordinal}>
      <h4>Held response · {label(held.stage)} · region {held.ordinal + 1}</h4>
      <p>{label(held.reason)}. The original output was retained for review. This operation cannot be automatically repeated.</p>
      <a href={passage(held, session)} target="_blank" rel="noopener">Open source range</a>
      <details><summary>Retained response ({held.output_tokens ?? 'unknown'} output tokens)</summary><pre style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{held.raw_response}</pre></details>
    </div>)}
  </section>
}
