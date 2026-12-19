import { useState } from 'react'
import { effectiveIntervalText, type WikiEntry, type WikiRuleValue, type WikiTemporalEnd, type WikiTemporalEvidence, type WikiTemporalPoint } from './wiki-api'
import { reasonOperands } from './wiki-authority-result'

export function TemporalEvidence({ capture, entries, entryHref, onOccurrence }: {
  capture: WikiTemporalEvidence; entries: WikiEntry[]; entryHref: (id: string, at: number | null) => string
  onOccurrence?: (id: string) => void
}) {
  const [caseLimit, setCaseLimit] = useState(8)
  const inventories = capture.reads.flatMap(read => read.snapshot.captures)
  const events = new Map([...capture.positions.flatMap(position => position.events),
    ...inventories.flatMap(inventory => inventory.events ?? [])].map(event => [event.id, event]))
  const declarations = new Map(inventories.flatMap(inventory => inventory.declarations ?? []).map(row => [row.id, row]))
  const boundaries = new Map(inventories.flatMap(inventory => inventory.boundaries ?? []).filter(row => row.active)
    .map(row => [row.assertion_id, row]))
  const applied = new Map(inventories.flatMap(inventory => inventory.applied_ends ?? []).map(row => [row.assertion_id, row]))
  const orders = new Map(inventories.flatMap(inventory => inventory.orders ?? []).filter(row => row.active).map(row => [row.id, row]))
  const coverage = new Map(inventories.flatMap(inventory => inventory.coverages ?? []).filter(row => row.active).map(row => [row.id, row]))
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Captured entry'
  const eventName = (id: string) => events.get(id)?.name ?? 'Captured occurrence'
  const source = (id: string) => <a href={entryHref(id, null)}>Source · {name(id)}</a>
  function valueText(value: WikiRuleValue | null): string {
    if (!value) return '—'
    if (value.kind === 'quantity') return `${value.decimal} ${value.unit === 'rating_level' ? 'rating levels' : entries.find(entry => entry.id === value.unit)?.name ?? value.unit}`
    if (value.kind === 'ref') return name(value.ref?.id ?? '')
    if (value.kind === 'unknown') return value.reason ?? 'Unresolved'
    if (value.kind === 'collection') return '[' + (value.members ?? []).map(valueText).join(', ') + ']'
    return String(value.value)
  }
  return <section aria-label="Captured temporal evidence">
    <p>{capture.regions.length} feasible temporal {capture.regions.length === 1 ? 'case' : 'cases'} retained.
      {' '}The capture preserves its original declarations and evidence.</p>
    <ul>{[...events.values()].map(event => <li key={event.id}>
      {onOccurrence ? <button type="button" className="wiki-reference" onClick={() => onOccurrence(event.id)}>{event.name}</button> : event.name}
      {' · '}{event.date_precision === 'unknown' ? 'Date unknown' : `Captured ${event.date_precision} date`}
    </li>)}</ul>
    <ul aria-label="Captured temporal facts">{[...declarations.values()].map(row => {
      const boundary = boundaries.get(row.id)
      const start: WikiTemporalPoint | undefined = row.from_tick !== null ? { kind: 'tick', tick: row.from_tick }
        : row.opened_by_id ? { kind: 'occurrence', id: row.opened_by_id, name: eventName(row.opened_by_id) } : undefined
      let end: WikiTemporalEnd = boundary ? { kind: 'occurrence', id: boundary.event_id, name: eventName(boundary.event_id),
        ...(row.until_tick !== null ? { same_declared_tick: row.until_tick } : {}) }
        : row.until_tick !== null ? { kind: 'tick', tick: row.until_tick } : { kind: 'unbounded' }
      const cap = applied.get(row.id)
      if (!boundary && cap && cap.state !== 'unbounded') {
        const captured = cap.boundary
        const limit: WikiTemporalPoint | { kind: 'unresolved'; message: string } = cap.state === 'selected' && captured?.kind === 'tick'
          ? { kind: 'tick', tick: captured.tick } : cap.state === 'selected' && captured?.kind === 'event'
            ? { kind: 'occurrence', id: captured.event_id, name: eventName(captured.event_id) }
            : { kind: 'unresolved', message: 'The next recorded change is unresolved.' }
        end = row.until_tick === null ? limit : { kind: 'earlier_of', bounds: [{ kind: 'tick', tick: row.until_tick }, limit] }
      }
      return <li key={row.id}>
        <a href={entryHref(row.entry_id, null) + '#wiki-record-' + row.id}>Captured fact · {name(row.entry_id)}</a>
        {' · '}{row.field.replaceAll('_', ' ')} · {typeof row.value === 'string' ? entries.find(entry => entry.id === row.value)?.name ?? row.value : String(row.value)}
        {row.qualifier_id && <> · {name(row.qualifier_id)}</>}
        {' · '}{start ? effectiveIntervalText({ start, end, start_inclusive: true, end_inclusive: false }) : 'Captured start unavailable'}
        {boundary && <> · {source(boundary.source_id)}</>}
      </li>
    })}</ul>
    <ul aria-label="Captured temporal proof">
      {[...orders.values()].map(row => <li key={row.id}>{eventName(row.before_id)} before {eventName(row.after_id)} · {source(row.source_id)}</li>)}
      {[...coverage.values()].map(row => <li key={row.id}>Complete producer history · {name(row.entry_id)} · {row.field.replaceAll('_', ' ')}
        {row.selection === 'collection' ? ' · Whole collection' : ' · Selected field or member'}
        {row.initial_state_complete && ' · Initial state accounted for'} · {source(row.source_id)}</li>)}
    </ul>
    {capture.version === 2 && <>
      {!!capture.fixed_reads?.length && <ul aria-label="Captured exact-time reads">{capture.fixed_reads.map(row => <li key={row.key}>
        {name(row.dependency.subject.id)} · {row.dependency.field.replaceAll('_', ' ')} · time {row.dependency.tick}
        {' · '}{row.values.length ? row.values.map(valueText).join(', ') : 'No matching recorded value'}
        {row.evidence.map(fact => <span key={fact.id}>{' · '}<a href={entryHref(fact.entry_id, row.dependency.tick) + '#wiki-record-' + fact.id}>Captured source</a></span>)}
      </li>)}</ul>}
      {!!capture.diagnostics?.length && <details open aria-label="Captured condition results"><summary>Checks in the captured histories</summary>
        <p>Showing {Math.min(caseLimit, capture.diagnostics.length)} of {capture.diagnostics.length} captured cases.</p>
        {capture.diagnostics.slice(0, caseLimit).map((row, index) => <section key={index} aria-label={'Captured case ' + (index + 1)}>
          <h4>Captured case {index + 1}</h4>
          <ul>{row.reasons.filter(reason => reason.actual || reason.expected).map(reason => <li key={reason.id}>
            {reason.code === 'CONDITION_MET' ? 'Condition met' : reason.code === 'CONDITION_UNMET' ? 'Condition not met' : 'Needs evidence'}
            {' · '}{reasonOperands(reason, valueText)}
          </li>)}</ul>
          {!!row.lookups?.length && <ul aria-label="Captured lookup scope">{row.lookups.map((lookup, position) => <li key={position}>
            {name(lookup.subject.id)} · {lookup.field.replaceAll('_', ' ')} · Target {valueText(lookup.target)} · time {lookup.query.tick}
            {' · '}{lookup.search_disposition === 'matching' ? 'Link established' : lookup.search_disposition === 'searched_no_match' ? 'No matching link' : 'Matching candidates unresolved'}
            {lookup.coverage_evaluated && <> · Scoped completeness: {valueText(lookup.coverage?.value ?? null)}</>}
          </li>)}</ul>}
        </section>)}
        {caseLimit < capture.diagnostics.length && <button type="button" className="button secondary" onClick={() => setCaseLimit(current => current + 8)}>Show more captured cases</button>}
      </details>}
    </>}
  </section>
}
