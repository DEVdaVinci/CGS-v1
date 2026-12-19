import { useEffect, useRef, useState } from 'react'
import { getWikiAuthorityFindingEvidence, type WikiAuthorityCase, type WikiAuthorityDefinition, type WikiAuthorityPreviewEvidence, type WikiEntry } from './wiki-api'
import { AuthorityConclusion } from './wiki-authority-result'

export function AuthorityFindingEvidence({ worldId, evaluationId, entries }: { worldId: string; evaluationId: string; entries: WikiEntry[] }) {
  const [packet, setPacket] = useState<WikiAuthorityPreviewEvidence>(), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => active.current?.abort(), [evaluationId])
  async function open(section: WikiAuthorityPreviewEvidence['section'] = 'cases', offset = 0) {
    active.current?.abort()
    const controller = new AbortController(); active.current = controller
    setBusy(true); setError('')
    try {
      const result = await getWikiAuthorityFindingEvidence(worldId, evaluationId, section, offset, controller.signal)
      if (!controller.signal.aborted) setPacket(result)
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not open the captured authority finding.') }
    finally { if (!controller.signal.aborted) setBusy(false) }
  }
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Captured reference'
  const point = (id: string) => id === '@clock-origin' ? 'time 0' : id.startsWith('@query-position:') ? 'time ' + id.slice('@query-position:'.length)
    : packet?.events.find(event => event.id === id)?.name ?? (id.startsWith('@') ? 'Question position' : 'Captured occurrence ' + id.slice(0, 8))
  const ref = (definition: WikiAuthorityDefinition, key: string) => (definition.expression.bindings[key] as { value?: { ref?: { id: string } } } | undefined)?.value?.ref?.id ?? ''
  return <section aria-label="Captured authority finding">
    {!packet && <button type="button" className="button secondary" disabled={busy} onClick={() => void open()}>{busy ? 'Opening captured authority…' : 'Show captured authority finding'}</button>}
    {error && <p role="alert">{error}</p>}
    {packet && <>
      <h4>Captured authority finding · source revision {packet.source_edit}</h4>
      <p>Subjects: {Object.entries(packet.question.bindings).map(([role, subject]) => `${role}: ${name(subject.id)}`).join(', ')}. This opens the saved evidence without recomputing it.</p>
      <p>Computation: {packet.result.computation}. {packet.result.outstanding?.join(' ')}</p>
      {(['cases', 'revisions'] as const).map(section => <button key={section} type="button" className="button secondary" disabled={busy} onClick={() => void open(section)}>Captured {section}</button>)}
      <p>Showing {packet.items.length ? packet.offset + 1 : 0}–{packet.offset + packet.items.length} of {packet.total} {packet.section}.</p>
      {packet.section === 'cases' ? (packet.items as WikiAuthorityCase[]).map((item, index) => <details key={index} open><summary>Saved case {packet.offset + index + 1} · {item.state}</summary>
        {!!item.conditions.length && <ul aria-label="Saved case boundaries">{item.conditions.map((term, condition) => <li key={condition}>
          {term.upper === -1 ? `${point(term.left)} before ${point(term.right)}` : term.upper === 0 ? `${point(term.left)} at or before ${point(term.right)}`
            : `${point(term.left)} − ${point(term.right)} ≤ ${term.upper} ticks`}
        </li>)}</ul>}
        {item.details && <AuthorityConclusion entries={entries} conclusion={{ outcome: item.details.result.outcome, reasons: item.details.result.reasons,
          revisions: item.details.result.revisions ?? [], precedence: item.details.precedence }} status={item.details.result.applicability === 'outside' ? 'outside' : undefined} />}
      </details>) : packet.section === 'revisions' ? (packet.items as { id: string; revision: number; definition: WikiAuthorityDefinition }[]).map(row => <section key={row.id}>
        <h5>{name(row.definition.entry)} · captured revision {row.revision}</h5>
        <p>{row.definition.purpose} · Issuer: {name(ref(row.definition, 'issuer'))} · Jurisdiction or domain: {name(ref(row.definition, 'jurisdiction'))}</p>
        <p>Source: {row.definition.source.map(source => name((source as { id: string }).id)).join(', ')}</p>
        <p>Effective: {row.definition.effective.terms.map(term => term.kind === 'relative' ? `${term.order} ${point(term.event)}`
          : term.kind === 'exact' ? `at ${term.tick}` : `${term.kind === 'lower' ? term.inclusive ? 'from' : 'after' : term.inclusive ? 'through' : 'before'} ${term.tick}`).join('; ')}</p>
      </section>) : null}
      {packet.next_offset !== null && <button type="button" className="button secondary" disabled={busy} onClick={() => void open(packet.section, packet.next_offset!)}>Next saved {packet.section}</button>}
    </>}
  </section>
}
