// Review sets are navigation aids. They do not create joint review groups or
// change any proposal's decision, dependencies, or save eligibility.
type Span = { source: string; start: number; end: number }
export type ReviewProposal = {
  id: string; record_id: string; kind: string; group: string; decision: string
  dependencies: readonly string[]
  payload: { title: string; links: readonly { relation: string; target: string }[] }
  evidence: readonly { source_id?: string; start?: number; end?: number; quote?: string }[]
}
type LinkedContext = { from: string; title: string; relation: string; target: string; targetTitle: string }
export type ReviewGroup = {
  id: string; proposalIds: string[]; jointGroup: string | null; title: string; pendingCount: number
  sources: string[]; sharedAnchorCount: number; linkedContext: LinkedContext[]
}

const GROUP_LIMIT = 8
const compare = (a: string, b: string) => a < b ? -1 : a > b ? 1 : 0

function exactSpans(proposal: ReviewProposal): Span[] {
  const unique = new Map<string, Span>()
  for (const item of proposal.evidence) {
    if (!item.source_id || item.start === undefined || item.end === undefined || !item.quote ||
        !Number.isSafeInteger(item.start) || !Number.isSafeInteger(item.end) || item.start < 0 || item.end <= item.start) continue
    const span = { source: item.source_id, start: item.start, end: item.end }
    unique.set(JSON.stringify(span), span)
  }
  return [...unique.values()].sort((a, b) => compare(a.source, b.source) || a.start - b.start || a.end - b.end)
}

function overlap(left: Span[], right: Span[]) {
  // Exact matching source IDs and coordinates only. Adjacent passages,
  // identical words elsewhere, and destination names do not imply a match.
  let highest = 0
  for (const a of left) for (const b of right) {
    if (a.source !== b.source) continue
    const length = Math.min(a.end, b.end) - Math.max(a.start, b.start)
    if (length > 0) highest = Math.max(highest, length / Math.max(a.end - a.start, b.end - b.start))
  }
  return highest
}

export function buildReviewGroups(proposals: readonly ReviewProposal[]): ReviewGroup[] {
  const byRecord = new Map(proposals.map(proposal => [proposal.record_id, proposal]))
  const spans = new Map(proposals.map(proposal => [proposal.id, exactSpans(proposal)]))
  const linked = new Map<string, Set<string>>()
  const edges = new Map<string, LinkedContext[]>()
  for (const proposal of proposals) {
    const connections: LinkedContext[] = []
    const targets = new Set(proposal.payload.links.map(link => link.target))
    const outgoing = [...proposal.payload.links, ...proposal.dependencies.filter(target => !targets.has(target))
      .map(target => ({ relation: 'requires', target }))]
    for (const { relation, target } of outgoing) {
      const other = byRecord.get(target)
      if (!other || other.id === proposal.id) continue
      if (!linked.has(proposal.id)) linked.set(proposal.id, new Set())
      if (!linked.has(other.id)) linked.set(other.id, new Set())
      linked.get(proposal.id)!.add(other.id)
      linked.get(other.id)!.add(proposal.id)
      connections.push({ from: proposal.id, title: proposal.payload.title, relation, target: other.id, targetTitle: other.payload.title })
    }
    edges.set(proposal.id, connections)
  }
  const ordered = [...proposals].sort((a, b) => {
    const first = spans.get(a.id)![0], second = spans.get(b.id)![0]
    if (first && second) return compare(first.source, second.source) || first.start - second.start || first.end - second.end || compare(a.id, b.id)
    return Number(!first) - Number(!second) || compare(a.id, b.id)
  })
  const explicit = new Map<string, ReviewProposal[]>()
  const remaining = new Map<string, ReviewProposal>()
  for (const proposal of ordered) {
    if (proposal.group) {
      if (!explicit.has(proposal.group)) explicit.set(proposal.group, [])
      explicit.get(proposal.group)!.push(proposal)
    } else remaining.set(proposal.id, proposal)
  }
  const result: ReviewGroup[] = []
  function add(members: ReviewProposal[], jointGroup: string | null) {
    const ids = members.map(member => member.id)
    const sourceIds = new Set<string>()
    const anchors = new Map<string, number>()
    for (const member of members) for (const span of spans.get(member.id)!) {
      sourceIds.add(span.source)
      const key = JSON.stringify(span)
      anchors.set(key, (anchors.get(key) || 0) + 1)
    }
    const memberIds = new Set(ids)
    const context = members.flatMap(member => edges.get(member.id) || [])
    for (const member of members) for (const related of linked.get(member.id) || []) {
      if (memberIds.has(related)) continue
      context.push(...(edges.get(related) || []).filter(edge => edge.target === member.id))
    }
    result.push({
      id: jointGroup ? 'joint:' + jointGroup : 'review:' + [...ids].sort(compare).join(','),
      proposalIds: ids, jointGroup, title: members[0].payload.title,
      pendingCount: members.filter(member => member.decision === 'pending').length,
      sources: [...sourceIds].sort(compare),
      sharedAnchorCount: [...anchors.values()].filter(count => count > 1).length,
      linkedContext: context,
    })
  }
  for (const [group, members] of explicit) add(members, group)
  while (remaining.size) {
    const seed = remaining.values().next().value!
    const members = [seed]
    remaining.delete(seed.id)
    // Update a candidate's best affinity once per newly added member. A
    // popular source or transitive chain cannot grow a set beyond the limit.
    const scores = new Map<string, number>()
    while (members.length < GROUP_LIMIT && remaining.size) {
      const latest = members[members.length - 1]
      let best: ReviewProposal | undefined
      let bestScore = 0
      for (const candidate of remaining.values()) {
        const shared = overlap(spans.get(latest.id)!, spans.get(candidate.id)!)
        const affinity = (linked.get(latest.id)?.has(candidate.id) ? 2 : 0) + shared
        const score = Math.max(scores.get(candidate.id) || 0, affinity)
        scores.set(candidate.id, score)
        if (score > bestScore) { best = candidate; bestScore = score }
      }
      if (!best) break
      members.push(best)
      remaining.delete(best.id)
    }
    add(members, null)
  }
  return result
}

export function ReviewGroups({ groups, proposals, sources, selectedGroup, selectGroup }: {
  groups: readonly ReviewGroup[]; proposals: readonly ReviewProposal[]
  sources: readonly { id: string; label: string }[]; selectedGroup: string | null; selectGroup: (id: string | null) => void
}) {
  const current = groups.find(group => group.id === selectedGroup)
  const start = current ? groups.indexOf(current) + 1 : 0
  const next = [...groups.slice(start), ...groups.slice(0, start)].find(group => group !== current && group.pendingCount > 0)
  const names = new Map(sources.map(source => [source.id, source.label]))
  if (!groups.length) return null
  return <section className="authoring-fields" aria-label="Review sets">
    <h3>Review sets</h3>
    <p className="muted">Browse related material together. Each proposal retains its own meaning, evidence and review decision.</p>
    <label className="field">Review set<select value={current?.id || ''} onChange={event => selectGroup(event.target.value || null)}>
      <option value="">All proposals ({proposals.length})</option>
      {groups.map((group, index) => <option key={group.id} value={group.id}>
        {index + 1}. {group.jointGroup ? 'Joint review: ' : ''}{group.title} · {group.pendingCount} pending of {group.proposalIds.length}
      </option>)}
    </select></label>
    <button type="button" className="button secondary" disabled={!next} onClick={() => next && selectGroup(next.id)}>Next set with pending proposals</button>
    {current && <div aria-live="polite">
      <p>{current.proposalIds.length} proposals · {current.pendingCount} pending · {current.sharedAnchorCount} shared exact source spans</p>
      {current.jointGroup && <p>Existing joint review group: {current.jointGroup}. Its save requirements still apply.</p>}
      {!!current.sources.length && <p>Sources · {current.sources.map(id => names.get(id) || 'Original source').join(', ')}</p>}
      {!!current.linkedContext.length && <details><summary>Linked proposal context ({current.linkedContext.length})</summary>
        <ul>{current.linkedContext.map((link, index) => <li key={index}>{link.title} · {link.relation.replaceAll('_', ' ')} → {link.targetTitle}</li>)}</ul>
      </details>}
    </div>}
  </section>
}
