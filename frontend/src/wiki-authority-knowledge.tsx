import { useEffect, useRef, useState } from 'react'
import { getWikiAuthorityCatalog, getWikiAuthorityHistory, previewAuthorityDisclosure,
  type WikiAuthorityDisclosure, type WikiAuthorityRevision, type WikiEntry, type WikiRuleValue } from './wiki-api'

export type AuthorityLessonFields = { source_id: string; disclosure_digest: string }

export function AuthorityLessonPicker({ worldId, token, sourceEdit, entries, onChange }: {
  worldId: string; token: string; sourceEdit: number; entries: WikiEntry[];
  onChange: (fields: AuthorityLessonFields | undefined) => void
}) {
  const [owner, setOwner] = useState(''), [selected, setSelected] = useState('')
  const [rows, setRows] = useState<WikiAuthorityRevision[]>([]), [next, setNext] = useState<string | null>(null)
  const [before, setBefore] = useState<number | null | undefined>(), [family, setFamily] = useState('')
  const [review, setReview] = useState<WikiAuthorityDisclosure>(), [confirmed, setConfirmed] = useState(false)
  const [reading, setReading] = useState(false), [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  const revision = rows.find(row => row.id === selected)
  function merge(additions: WikiAuthorityRevision[]) {
    setRows(current => [...new Map([...current, ...additions].map(row => [row.id, row])).values()])
  }
  useEffect(() => {
    active.current?.abort()
    setRows([]); setSelected(''); setNext(null); setBefore(undefined); setFamily(''); setReview(undefined); setConfirmed(false); onChange(undefined)
    if (!owner) return
    const controller = new AbortController(); active.current = controller
    setReading(true); setError('')
    void getWikiAuthorityCatalog(worldId, sourceEdit, controller.signal, undefined, owner).then(page => {
      if (!controller.signal.aborted) { setRows(page.definitions); setNext(page.next) }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not read authority definitions.') })
      .finally(() => { if (!controller.signal.aborted) setReading(false) })
    return () => controller.abort()
  }, [worldId, owner, sourceEdit, onChange])
  useEffect(() => () => active.current?.abort(), [])
  async function readMore(history: boolean) {
    if (history ? !revision || before === null : !next) return
    const controller = new AbortController(); active.current?.abort(); active.current = controller
    setReading(true); setError('')
    try {
      if (history && revision) {
        const page = await getWikiAuthorityHistory(worldId, sourceEdit, revision.definition.family, controller.signal,
          family === revision.definition.family ? before ?? undefined : undefined)
        if (!controller.signal.aborted) { merge(page.revisions); setBefore(page.next); setFamily(revision.definition.family) }
      } else {
        const page = await getWikiAuthorityCatalog(worldId, sourceEdit, controller.signal, next!, owner)
        if (!controller.signal.aborted) { merge(page.definitions); setNext(page.next) }
      }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not read more authority revisions.') }
    finally { if (!controller.signal.aborted) setReading(false) }
  }
  async function prepare() {
    const controller = new AbortController(); active.current?.abort(); active.current = controller
    setReading(true); setError(''); setConfirmed(false); setReview(undefined); onChange(undefined)
    try {
      const packet = await previewAuthorityDisclosure(worldId, token, selected, controller.signal)
      if (!controller.signal.aborted) setReview(packet)
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not review this authority disclosure.') }
    finally { if (!controller.signal.aborted) setReading(false) }
  }
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? id
  const definition = review?.disclosure.definition
  const metadata = definition?.expression.bindings as Record<string, { value?: WikiRuleValue }> | undefined
  const labels: Record<string, string> = { issuer: 'Issuer', recipient: 'Recipient', operation: 'Operation or phase', permission: 'Permission',
    jurisdiction: 'Jurisdiction or domain', authority: 'Independent issuing family', target: 'Target revision', clause: 'Target clause',
    issued_at: 'Issued at', chain_policy: 'Issuing chain policy', preferred: 'Preferred revision', preferred_clause: 'Preferred clause',
    governing_basis: 'Governing source', scope_field: 'Class relationship', scope_class: 'Governing Class', enacted_by: 'Acting lawmaker',
    adoption_target: 'Earlier governing revision', adoption_authority: 'Lawmaking power', adopted_at: 'Adopted at', adoption_policy: 'Lawmaking authority continuity' }
  function valueText(value?: WikiRuleValue) {
    return value?.kind === 'ref' ? name(value.ref!.id) : value?.kind === 'quantity' ? `${value.decimal} ${value.unit}`
      : value?.value !== undefined ? String(value.value) : 'See exact saved expression'
  }
  return <fieldset disabled={reading}>
    <legend>Authority definition lesson</legend>
    <label className="field">Definition article<select required value={owner} onChange={event => { onChange(undefined); setOwner(event.currentTarget.value) }}>
      <option value="">Choose an article</option>{entries.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
    <label className="field">Captured authority revision<select required value={selected} onChange={event => {
      onChange(undefined); setSelected(event.currentTarget.value); setReview(undefined); setConfirmed(false)
      const row = rows.find(item => item.id === event.currentTarget.value)
      if (row?.definition.family !== family) { setFamily(''); setBefore(undefined) }
    }}><option value="">Choose a saved revision</option>{rows.map(row => <option key={row.id} value={row.id}>
      {row.definition.purpose} · revision {row.revision}</option>)}</select></label>
    {next && <button type="button" className="button secondary" onClick={() => void readMore(false)}>Load more authority definitions</button>}
    {revision && (family !== revision.definition.family || before !== null) && <button type="button" className="button secondary" onClick={() => void readMore(true)}>Load earlier family revisions</button>}
    <button type="button" className="button secondary" disabled={!revision} onClick={() => void prepare()}>Review authority disclosure</button>
    {definition && review && <section aria-label="Authority lesson disclosure">
      <h3>{name(definition.entry)} · {definition.purpose}</h3>
      <p>This lesson discloses family revision {review.disclosure.lineage.revision} and its exact saved definition.</p>
      <p>{review.disclosure.lineage.supersedes ? 'Prior revision reference: ' + review.disclosure.lineage.supersedes : 'Initial recorded revision.'}</p>
      {definition.revision_intent?.kind === 'amendment' && <p>Recorded intent: amendment.</p>}
      {!definition.revision_intent && review.disclosure.lineage.revision > 1 && <p>No named amendment or correction intent was stored for this earlier revision.</p>}
      {definition.revision_intent?.kind === 'correction' && <p>Correction of recorded revision {definition.revision_intent.corrects}. The erroneous account is replaced.</p>}
      <dl>{Object.entries(metadata ?? {}).map(([key, node]) => <div key={key}><dt>{labels[key] ?? key}</dt><dd>{
        key === 'governing_basis' && node.value?.value === 'world_law' ? 'World law' : key === 'scope_field' && node.value?.value === 'character_class'
          ? 'Primary Class' : key === 'scope_field' && node.value?.value === 'extra_class' ? 'Additional Class' : valueText(node.value)
      }</dd></div>)}</dl>
      <p>Effective: {definition.effective.terms.map(term => term.kind === 'relative' ? `${term.order} occurrence ${term.event}`
        : term.kind === 'exact' ? `at ${term.tick}` : `${term.kind === 'lower' ? term.inclusive ? 'from' : 'after' : term.inclusive ? 'through' : 'before'} ${term.tick}`).join('; ')}.</p>
      {definition.enactment && <p>Displacement scope: {definition.enactment.kind === 'universal_scope' ? 'all beneficiaries under independent scope'
        : Object.entries(definition.enactment.bindings).map(([role, ref]) => `${role}: ${name(ref.id)}`).join(', ')}.</p>}
      <p>Supporting facts, occurrence timing and grant ownership need their separate evidence. Provenance links appear only when independently known.</p>
      <details><summary>Exact saved expression</summary><pre>{JSON.stringify(definition.expression, null, 2)}</pre></details>
      <label><input type="checkbox" checked={confirmed} onChange={event => {
        setConfirmed(event.currentTarget.checked)
        onChange(event.currentTarget.checked ? { source_id: review.disclosure.revision, disclosure_digest: review.digest } : undefined)
      }} /> Teach this exact definition and lineage</label>
    </section>}
    {error && <p role="alert">{error}</p>}
  </fieldset>
}
