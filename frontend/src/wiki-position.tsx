import type { WikiArticle, WikiCommand, WikiEntry } from './wiki-api'

export function PositionHistory({ article, at, entries, href, busy, onSave }: {
  article: WikiArticle; at: number; entries: WikiEntry[]; href: (id: string) => string
  busy: boolean; onSave?: (command: WikiCommand) => void
}) {
  const history = article.position_history
  if (!history) return null
  const { frame, records } = history
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? id
  const occurrences = article.events?.filter(event => event.tick === at && event.node_kind !== 'group' && event.date_precision === 'exact') ?? []
  return <section className="wiki-block" aria-label="Waypoint position">
    <h2>Waypoint position at time {at}</h2>
    <p>Each observation applies at its recorded time. Previews use the latest observation when its evidence still agrees.</p>
    {records.length > 0 && <ol className="wiki-records">{records.map(({ id, point, source, occurrence, occurrence_changed, edit }, index) =>
      <li key={id} className="wiki-record"><strong>{index ? 'Earlier' : 'Latest'} · {point.name}</strong>
        <p><a href={href(point.place_id)}>{name(point.place_id)}</a> · ({point.x_cm}, {point.y_cm}) cm · Frame from {point.from_tick}</p>
        <p>Source <a href={href(source)}>{name(source)}</a> · Edit {edit}
          {occurrence && <> · {article.events?.find(event => event.id === occurrence)?.name ?? occurrence}</>}</p>
        {occurrence_changed && <p className="notice">The related occurrence changed. Review the position source before using this observation in a new preview.</p>}
      </li>)}</ol>}
    {onSave && (frame?.points.length ? <form className="wiki-form" onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      const occurrence = String(data.get('occurrence') ?? '')
      onSave({ op: 'record_position', tick: at, subject_id: article.entry.id, place_id: frame.place_id,
        point_id: String(data.get('waypoint')), source_id: String(data.get('source')), ...(occurrence ? { occurrence_id: occurrence } : {}) })
    }}>
      <p>Measured layout of <a href={href(frame.place_id)}>{name(frame.place_id)}</a> · {frame.name}</p>
      <label className="field">Observed waypoint<select name="waypoint" required defaultValue="">
        <option value="">Choose a waypoint</option>
        {frame.points.map(point => <option key={point.id} value={point.id}>{point.name} · ({point.x_cm}, {point.y_cm}) cm</option>)}
      </select></label>
      <label className="field">Position source<select name="source" required defaultValue="">
        <option value="">Choose a source</option>
        {entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
      </select></label>
      {occurrences.length > 0 && <label className="field">Related occurrence<select name="occurrence">
        <option value="">No occurrence</option>
        {occurrences.map(event => <option key={event.id} value={event.id}>{event.name}</option>)}
      </select></label>}
      <button type="submit" className="button" disabled={busy}>Record waypoint position</button>
    </form> : <p>A confirmed place with a measured waypoint is required to record a position.</p>)}
  </section>
}
