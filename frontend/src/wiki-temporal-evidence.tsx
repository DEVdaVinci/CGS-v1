import { type WikiEntry, type WikiTemporalEvidence } from './wiki-api'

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
      const start = row.from_tick === null && row.opened_by_id ? eventName(row.opened_by_id) : 'time ' + row.from_tick
      const end = boundary ? eventName(boundary.event_id) : row.until_tick !== null ? 'time ' + row.until_tick : null
      return <li key={row.id}>
        <a href={entryHref(row.entry_id, null) + '#wiki-record-' + row.id}>Captured fact · {name(row.entry_id)}</a>
        {' · '}{row.field.replaceAll('_', ' ')} · {typeof row.value === 'string' ? entries.find(entry => entry.id === row.value)?.name ?? row.value : String(row.value)}
        {' · From '}{start}{end && <> until {end}</>}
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
