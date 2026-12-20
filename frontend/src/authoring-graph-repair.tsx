import { useEffect, useRef, useState } from 'react'

type GraphLink = { relation: string; target: string; role: string; qualifier: string }
type GraphTarget = { id: string; title: string; kind: string; domain: string; proposal_id?: string }
type GraphEvidence = {
  id?: string; source_id?: string; source_session_id?: string; source_label?: string; start?: number; end?: number; quote?: string; relation: string
}
type ExactGraphEvidence = GraphEvidence & Required<Pick<GraphEvidence, 'id' | 'source_id' | 'start' | 'end' | 'quote'>>
type GraphReason = string | { code: string; contract_error?: string; target?: string; target_title?: string }
type GraphRoot = {
  proposal_id: string; record_id: string; review_revision: number; title: string; kind: string; domain: string
  link_index: number | null; link: GraphLink | null; target: GraphTarget | null; reason_codes: string[]; evidence: GraphEvidence[]
}
type GraphHeld = { proposal_id: string; record_id: string; title: string; reasons: GraphReason[] }
type OrderQuestion = GraphRoot & { question: GraphTarget; question_evidence: GraphEvidence[]; target_evidence: GraphEvidence[];
  review_again: { proposal_id: string; title: string }[] }

export type GraphReview = {
  snapshot_token: string; workspace_revision: number; candidate_count: number; existing_count: number
  root_count: number; held_count: number; admissible_count: number; status: string; issue: GraphReason | null; graph_checks: number
  roots: GraphRoot[]; held: GraphHeld[]; admissible_proposal_ids: string[]; order_questions?: OrderQuestion[]
}
export type SupportSelection = { proposal_id: string; review_revision: number; evidence_ids: string[] }

const reasonLabels: { [code: string]: string } = {
  invalid_narrative_link: 'This kind of record cannot depict or reveal another record',
  incompatible_order_domains: 'This ordering mixes world time with presentation order',
  incompatible_order_bounds: 'The proposed ordering conflicts with the recorded time bounds',
  cyclic_draft_order_or_containment: 'The proposed ordering or containment forms a cycle',
  dangling_draft_reference: 'The linked record is unavailable',
  target_candidate_unavailable: 'The linked candidate is unavailable',
  invalid_link_appearance: 'A relationship requires review',
  linked_candidate_held: 'A linked proposal is held for review',
  required_candidate_held: 'A prerequisite proposal is held for review',
  joint_group_held: 'A joint review group contains a held proposal',
  unresolved_proposal_dependency: 'A prerequisite could not be verified',
  non_link_content_or_structure: 'The proposal content or structure requires review',
  authorized_context_not_valid: 'The current saved relationship structure requires review',
  unresolved_graph_invariant: 'The relationship structure could not be fully verified',
  unresolved_projection_invariant: 'The provisional relationship structure could not be fully verified',
  graph_check_limit_reached: 'The relationship check reached its verification limit',
}

function reasonLabel(reason: GraphReason) {
  const code = typeof reason === 'string' ? reason : reason.code
  const label = reasonLabels[code] || code.replaceAll('_', ' ')
  const detail = typeof reason === 'string' ? undefined : reason.contract_error
  return detail && detail !== code ? `${label} · ${reasonLabels[detail] || detail.replaceAll('_', ' ')}` : label
}

function kindLabel(kind: string, domain: string) {
  const time = domain === 'world' ? 'World time' : domain === 'presentation' ? 'Presentation order' : 'Time or order unspecified'
  return `${kind.replaceAll('_', ' ')} · ${time}`
}

function relationshipLabel(link: GraphLink | null) {
  return typeof link?.relation === 'string' ? link.relation.replaceAll('_', ' ') : 'Unverified relationship'
}

const uuidPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/

function exactAnchor(evidence: GraphEvidence): evidence is ExactGraphEvidence {
  return typeof evidence.id === 'string' && /^[0-9a-f]{64}$/.test(evidence.id) &&
    typeof evidence.source_id === 'string' && uuidPattern.test(evidence.source_id) && typeof evidence.quote === 'string' && !!evidence.quote &&
    typeof evidence.start === 'number' && Number.isSafeInteger(evidence.start) && evidence.start >= 0 &&
    typeof evidence.end === 'number' && Number.isSafeInteger(evidence.end) && evidence.end > evidence.start
}

function passageHref(evidence: GraphEvidence) {
  if (!exactAnchor(evidence) || !evidence.source_session_id || !uuidPattern.test(evidence.source_session_id) ||
      !evidence.source_id || !uuidPattern.test(evidence.source_id)) return undefined
  return '/authoring/?' + new URLSearchParams({ session: evidence.source_session_id, source: evidence.source_id,
    start: String(evidence.start), end: String(evidence.end) }).toString()
}

function RootEvidence({ root, selected, disabled, toggle }: {
  root: GraphRoot; selected: string[]; disabled: boolean; toggle: (evidenceId: string, checked: boolean) => void
}) {
  const anchors = [...new Map(root.evidence.filter(exactAnchor).map(evidence => [evidence.id, evidence])).values()]
  return <details><summary>Original evidence ({anchors.length})</summary>
    {anchors.length === 0 && <p className="muted">No exact original source anchors are available for selecting support.</p>}
    {anchors.map((evidence, index) => {
      const label = evidence.source_label || 'Original source'
      const location = `${label} · Characters ${evidence.start}–${evidence.end}`
      const href = passageHref(evidence)
      return <blockquote key={`${evidence.id}:${index}`}>
        <strong>{label}</strong> · Characters {evidence.start}–{evidence.end}{evidence.relation && ` · ${evidence.relation.replaceAll('_', ' ')}`}
        <p>{evidence.quote}</p>
        {href && <a href={href}>Open original passage</a>}
        <label className="authoring-check"><input type="checkbox" checked={selected.includes(evidence.id)} disabled={disabled}
          aria-label={`Use supporting evidence for ${root.title} — ${location}`} onChange={event => toggle(evidence.id, event.target.checked)} />Use this evidence as support</label>
      </blockquote>
    })}
  </details>
}

export function GraphRepairPanel({ revisionKey, load, focusProposal, beginSupport, busy, report }: {
  revisionKey: string | number; load: (signal?: AbortSignal) => Promise<GraphReview>; focusProposal: (id: string) => void
  beginSupport: (snapshotToken: string, support: SupportSelection[]) => void; busy: boolean; report: (error: unknown) => void
}) {
  const [requested, setRequested] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [snapshot, setSnapshot] = useState<{ revisionKey: string | number; value: GraphReview }>()
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<{ [proposalId: string]: string[] }>({})
  const loadRef = useRef(load), reportRef = useRef(report), latestRevision = useRef(revisionKey)
  loadRef.current = load; reportRef.current = report; latestRevision.current = revisionKey
  useEffect(() => {
    if (!requested) return
    const controller = new AbortController()
    setLoading(true); setFailed(false); setSnapshot(undefined); setSelected({})
    void Promise.resolve().then(() => loadRef.current(controller.signal)).then(value => {
      if (!controller.signal.aborted && latestRevision.current === revisionKey) {
        setSnapshot({ revisionKey, value }); setLoading(false)
      }
    }, error => {
      if (!controller.signal.aborted && latestRevision.current === revisionKey) {
        setFailed(true); setLoading(false); reportRef.current(error)
      }
    })
    return () => controller.abort()
  }, [requested, revisionKey, refresh])

  const review = snapshot?.revisionKey === revisionKey ? snapshot.value : undefined
  const rootOwners = new Set(review?.roots.map(root => root.proposal_id) || [])
  const dependentHolds = review?.held.filter(row => !rootOwners.has(row.proposal_id)) || []
  const support = new Map<string, SupportSelection>()
  for (const root of review?.roots || []) {
    const ids = root.evidence.filter(exactAnchor).map(anchor => anchor.id).filter(id => selected[root.proposal_id]?.includes(id))
    if (!ids.length) continue
    const previous = support.get(root.proposal_id)
    support.set(root.proposal_id, { proposal_id: root.proposal_id, review_revision: root.review_revision,
      evidence_ids: [...new Set([...(previous?.evidence_ids || []), ...ids])] })
  }
  const supportCount = new Set([...support.values()].flatMap(row => row.evidence_ids)).size
  const recheck = () => {
    if (!requested) setRequested(true)
    else { setSnapshot(undefined); setSelected({}); setRefresh(value => value + 1) }
  }
  return <section className="authoring-fields" aria-label="Relationship structure review">
    <div className="authoring-heading"><h3>Relationship structure</h3>
      <button type="button" className="button secondary" disabled={busy || loading} onClick={recheck}>
        {requested ? 'Recheck relationship structure' : 'Check relationship structure'}</button></div>
    {requested && (loading || !review && !failed) && <p role="status">Checking current relationship structure…</p>}
    {failed && <p role="status" className="muted">The relationship check is unavailable. Recheck to try again.</p>}
    {review && <>
      <p role="status"><strong>{review.root_count} root issues · {review.held_count} held proposals · {review.admissible_count} structurally admissible proposals</strong></p>
      <p className="muted">Checked {review.candidate_count} proposals against {review.existing_count} saved records. Structurally admissible proposals are an analysis result and still require normal author review and save checks.</p>
      {review.issue && <p className="error-message" role="alert">{reasonLabel(review.issue)}</p>}
      {!!review.order_questions?.length && <><h4>Ordering questions ({review.order_questions.length})</h4>
        <p>An open relationship question shares distinct source evidence with both ends of a proposed ordering. Inspect the excerpts before deciding whether the order is established.</p>
        {review.order_questions.map(item => <div className="authoring-proposal" key={`${item.proposal_id}:${item.link_index}:${item.question.id}`}>
          <strong>{item.title} · {item.link && relationshipLabel(item.link)} → {item.target?.title}</strong>
          <p>Open question · {item.question.title}</p>
          <p>{item.review_again.length} previously approved or open proposals would return to pending if this proposal is edited without changing its joint group.</p>
          {!!item.review_again.length && <details><summary>Dependent reviews to revisit ({item.review_again.length})</summary><ul>
            {item.review_again.map(dependent => <li key={dependent.proposal_id}>
              <button type="button" className="button secondary" disabled={busy || loading}
                onClick={() => focusProposal(dependent.proposal_id)}>{dependent.title}</button>
            </li>)}
          </ul></details>}
          <div className="authoring-actions">
            <button type="button" className="button secondary" disabled={busy || loading} onClick={() => focusProposal(item.proposal_id)}>Review ordering</button>
            {item.question.proposal_id && <button type="button" className="button secondary" disabled={busy || loading}
              onClick={() => focusProposal(item.question.proposal_id!)}>Review open question</button>}
            {item.target?.proposal_id && <button type="button" className="button secondary" disabled={busy || loading}
              onClick={() => focusProposal(item.target!.proposal_id!)}>Review linked proposal</button>}
          </div>
          {[[item.title, item.evidence], [item.target?.title, item.target_evidence], [item.question.title, item.question_evidence]].map(([title, evidence], index) =>
            <details key={index}><summary>Evidence · {title as string}</summary>
              {(evidence as GraphEvidence[]).filter(exactAnchor).map((anchor, i) => <blockquote key={i}>
                <p>{anchor.quote}</p>{passageHref(anchor) && <a href={passageHref(anchor)}>Open original passage</a>}
              </blockquote>)}
            </details>)}
        </div>)}
      </>}
      {review.roots.length > 0 && <><h4>Root issues ({review.roots.length})</h4>
        {review.roots.map((root, index) => <div className="authoring-proposal" role="group" aria-label={`Root issue — ${root.title || 'Untitled proposal'}${root.link ? ` — ${relationshipLabel(root.link)}` : ''}`}
          key={`${root.proposal_id}:${root.link_index ?? 'content'}:${index}`}>
          <div className="authoring-heading"><div><h4>{root.title || 'Untitled proposal'}</h4><p className="muted">{kindLabel(root.kind, root.domain)}</p></div>
            <button type="button" className="button secondary" disabled={busy || loading} onClick={() => focusProposal(root.proposal_id)}>Review proposal</button></div>
          {root.link && <p><strong>{relationshipLabel(root.link)}</strong> → {root.target?.title || 'Unavailable target'}
            {root.target?.kind && ` · ${kindLabel(root.target.kind, root.target.domain)}`}{typeof root.link.role === 'string' && root.link.role && ` · ${root.link.role}`}
            {typeof root.link.qualifier === 'string' && root.link.qualifier && ` · ${root.link.qualifier}`}</p>}
          <ul>{[...new Set(root.reason_codes)].map(code => <li key={code}>{reasonLabel(code)}</li>)}</ul>
          <RootEvidence root={root} selected={selected[root.proposal_id] || []} disabled={busy || loading} toggle={(id, checked) => setSelected(old => {
            const previous = old[root.proposal_id] || []
            return { ...old, [root.proposal_id]: checked ? [...new Set([...previous, id])] : previous.filter(item => item !== id) }
          })} />
        </div>)}
        <div className="authoring-actions"><p className="muted">{supportCount} exact anchors selected as support.</p>
          <button type="button" className="button secondary" disabled={busy || loading || !supportCount}
            onClick={() => beginSupport(review.snapshot_token, [...support.values()])}>Add supporting proposal</button></div>
      </>}
      {dependentHolds.length > 0 && <details><summary>Dependent or other held proposals ({dependentHolds.length})</summary><ul>
        {dependentHolds.map(row => <li key={row.proposal_id}><strong>{row.title || 'Untitled proposal'}</strong> · {[...new Set(row.reasons.map(reasonLabel))].join(' · ')}
          <button type="button" className="button secondary" disabled={busy || loading} onClick={() => focusProposal(row.proposal_id)}>Review proposal</button></li>)}
      </ul></details>}
    </>}
  </section>
}
