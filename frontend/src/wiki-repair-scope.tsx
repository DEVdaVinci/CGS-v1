import { wikiHref, type WikiRepairEdit, type WikiSourceEventScope } from './wiki-api'

function occurrence(event: WikiSourceEventScope) {
  return event.name + (event.date_precision === 'exact' ? ` at time ${event.tick}`
    : event.date_precision === 'bounded' ? ` between times ${event.start_tick} and ${event.end_tick}` : ' with an unknown date')
}

export function RepairEditScope({ edit, worldId, at, ownerName }: { edit: WikiRepairEdit; worldId: string; at: number; ownerName?: string }) {
  const scope = edit.effective
  if (scope.kind !== 'source_record') return <>{scope.terms.map(term =>
    `${term.kind === 'lower' ? 'from' : term.kind === 'upper' ? 'until' : 'at'} time ${term.tick}${term.kind === 'upper' && !term.inclusive ? ' exclusive' : ''}`).join(', ')}</>
  return <div aria-label="Original record scope">
    <p>Original record owner: {ownerName ?? edit.subject.kind}.</p>
    <p>Correct the named original record throughout its existing scope. Dates and occurrence boundaries are retained.
      This can affect history outside the selected continuing interval.</p>
    <p>Recorded value {scope.value}{edit.value?.decimal !== undefined && <> → proposed {edit.value.decimal}</>}</p>
    <p>{scope.from_tick === null ? 'No numeric start date is declared.' : `Declared start: time ${scope.from_tick}.`}
      {' '}{scope.until_tick === null ? 'No numeric end date is declared.' : `Declared end: time ${scope.until_tick} exclusive.`}</p>
    {scope.opened_by && <p>Opening occurrence: {occurrence(scope.opened_by)}.</p>}
    {scope.closed_by && <p>Closing occurrence: {occurrence(scope.closed_by)}.</p>}
    {scope.canonical_anchor && <p>Standing declaration · revision {scope.canonical_anchor.source_edit}.
      {' '}Continued truth depends on its supplied history evidence.</p>}
    {scope.boundaries.length > 0 && <ul aria-label="Recorded boundary history">{scope.boundaries.map(boundary => <li key={boundary.id}>
      Recorded end: {occurrence(boundary.event)} · revision {boundary.source_edit}
      {boundary.supersedes_id && ' · updates an earlier boundary'}{!boundary.active && ' · withdrawn'}
    </li>)}</ul>}
    {scope.applied_end && <p>Boundary tied to a later record: {occurrence(scope.applied_end.applied_event)}.
      {' '}Review the source history for its current applicability.</p>}
    <p><a href={wikiHref(worldId, { entryId: edit.subject.id, at, history: true }, '#wiki-record-' + scope.record.id)}
      target="_blank" rel="noreferrer">Review original source record in a new tab</a></p>
  </div>
}
