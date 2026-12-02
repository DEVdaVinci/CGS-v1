import { effectiveIntervalText, type WikiEntry, type WikiTemporalEnd, type WikiTemporalEvidence, type WikiTemporalPoint } from './wiki-api'

export function TemporalEvidence({ capture, entries, entryHref, onOccurrence }: {
  capture: WikiTemporalEvidence; entries: WikiEntry[]; entryHref: (id: string, at: number | null) => string
  onOccurrence?: (id: string) => void
}) {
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
  </section>
}
