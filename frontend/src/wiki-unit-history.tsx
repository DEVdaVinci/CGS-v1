import { useEffect, useId, useState, type FormEvent } from 'react'
import {
  getWikiUnitHistory, type WikiCommand, type WikiEntry, type WikiEvent, type WikiRateTime,
  type WikiUnitHistory, type WikiUnitRate, type WikiUnitRevision,
} from './wiki-api'

export type UnitWorkspace = { worldId: string; sourceEdit: number }

const nameOf = (entries: WikiEntry[], id: string) => entries.find(entry => entry.id === id)?.name ?? 'Archived entry'
const dateOf = (time: WikiRateTime, events: WikiEvent[]) => time.kind === 'tick' ? String(time.tick)
  : events.find(event => event.id === time.event_id)?.name ?? 'Recorded occurrence'

function versionLabel(unit: WikiUnitRevision) {
  const start = unit.from_tick === null ? 'at an occurrence' : 'from time ' + unit.from_tick
  return unit.label + ' · version ' + unit.revision + ' · ' + start + (unit.source ? ' · ' + unit.source : '')
}

export function useUnitHistory({ worldId, sourceEdit }: UnitWorkspace, entryId: string) {
  const [history, setHistory] = useState<WikiUnitHistory>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    if (!entryId) return
    const controller = new AbortController()
    setLoading(true)
    getWikiUnitHistory(worldId, entryId, sourceEdit, controller.signal)
      .then(page => { if (!controller.signal.aborted) setHistory(page) })
      .catch(() => { if (!controller.signal.aborted) setError('Could not open unit history.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [worldId, sourceEdit, entryId])
  const more = async (kind: 'units' | 'rates') => {
    const cursor = kind === 'units' ? history?.next_unit : history?.next_rate
    if (!cursor || loading) return
    setLoading(true)
    try {
      const page = await getWikiUnitHistory(worldId, entryId, sourceEdit, new AbortController().signal,
        kind === 'units' ? { after: cursor } : { rates_after: cursor })
      setHistory(previous => previous && (kind === 'units'
        ? { ...previous, units: [...previous.units, ...page.units], next_unit: page.next_unit }
        : { ...previous, rates: [...previous.rates, ...page.rates], next_rate: page.next_rate }))
    } catch {
      setError('Could not load older records.')
    } finally {
      setLoading(false)
    }
  }
  return { history, error, loading, more }
}

export function UnitVersionSelect({ workspace, entryId, value, onChange, label }: {
  workspace: UnitWorkspace; entryId: string; value: string; onChange: (value: string) => void; label: string
}) {
  const { history, error, loading, more } = useUnitHistory(workspace, entryId)
  const [selected, setSelected] = useState<WikiUnitRevision>()
  const hasValue = Boolean(history?.units.some(unit => unit.id === value))
  useEffect(() => {
    if (!entryId || !value || hasValue) return
    const controller = new AbortController()
    getWikiUnitHistory(workspace.worldId, entryId, workspace.sourceEdit, controller.signal, { focus: value })
      .then(page => { if (!controller.signal.aborted) setSelected(page.units[0]) })
      .catch(() => undefined)
    return () => controller.abort()
  }, [workspace.worldId, workspace.sourceEdit, entryId, value, hasValue])
  return <>
    <label className="field">{label}
      <select required value={value} disabled={!entryId} onChange={event => onChange(event.currentTarget.value)}>
        <option value="">Choose a declaration version</option>
        {value && !hasValue && <option value={value}>{selected?.id === value ? versionLabel(selected) : 'Recorded declaration version'}</option>}
        {history?.units.map(unit => <option value={unit.id} key={unit.id}>{versionLabel(unit)}</option>)}
      </select>
    </label>
    {error && <p role="alert">{error}</p>}
    {history?.next_unit && <button type="button" className="button secondary" disabled={loading}
      onClick={() => void more('units')}>Load older unit versions</button>}
  </>
}

function RateTime({ label, value, events, onChange }: {
  label: string; value: WikiRateTime; events: WikiEvent[]; onChange: (value: WikiRateTime) => void
}) {
  const eventsId = useId()
  return <div className="wiki-form-row">
    <label className="field">{label}
      <select value={value.kind} onChange={event => onChange(event.currentTarget.value === 'event'
        ? { kind: 'event', event_id: '' } : { kind: 'tick', tick: 0 })}>
        <option value="tick">Exact time</option><option value="event">Occurrence</option>
      </select>
    </label>
    {value.kind === 'tick'
      ? <label className="field">{label} time<input required min="0" step="1" type="number" value={value.tick}
          onChange={event => onChange({ kind: 'tick', tick: Number(event.currentTarget.value) })} /></label>
      : <label className="field">{label} occurrence<input required list={eventsId} value={value.event_id}
          onChange={event => onChange({ kind: 'event', event_id: event.currentTarget.value })} /></label>}
    {value.kind === 'event' && <datalist id={eventsId}>{events.map(event => <option key={event.id} value={event.id}>{event.name}</option>)}</datalist>}
  </div>
}

function RateForm({ workspace, entry, entries, events, rate, onSave }: {
  workspace: UnitWorkspace; entry: WikiEntry; entries: WikiEntry[]; events: WikiEvent[]
  rate?: WikiUnitRate; onSave: (command: WikiCommand) => void
}) {
  const [from, setFrom] = useState(rate?.from_unit.id ?? '')
  const [target, setTarget] = useState(rate?.to_entry_id ?? entry.id)
  const [to, setTo] = useState(rate?.to_unit.id ?? '')
  const [start, setStart] = useState<WikiRateTime>(rate?.effective.from ?? { kind: 'tick', tick: 0 })
  const [end, setEnd] = useState<WikiRateTime | null>(rate?.effective.until ?? null)
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    if (!from || !to) return
    onSave({ op: 'save_unit_conversion', from_unit_id: from, to_unit_id: to, from_time: start,
      ...(end ? { until_time: end } : {}), ...(rate ? { supersedes: rate.id } : {}),
      source_id: String(data.get('source')), context_ids: rate?.context_ids ?? data.getAll('context').map(String),
      numerator: String(data.get('numerator')), denominator: String(data.get('denominator')) })
  }
  return <form className="wiki-form" aria-label={rate ? "Correct conversion" : "Record conversion"} onSubmit={submit}>
    <h3>{rate ? 'Correct conversion' : 'Record conversion'}</h3>
    {rate ? <p>{versionLabel(rate.from_unit)} → {versionLabel(rate.to_unit)}</p> : <>
      <UnitVersionSelect workspace={workspace} entryId={entry.id} value={from} onChange={setFrom} label="From declaration" />
      <label className="field">Target Resource or Trait<select value={target} required
        onChange={event => { setTarget(event.currentTarget.value); setTo('') }}>
        {entries.filter(choice => ['resource', 'trait'].includes(choice.kind)).map(choice =>
          <option value={choice.id} key={choice.id}>{choice.name}</option>)}
      </select></label>
      <UnitVersionSelect key={target} workspace={workspace} entryId={target} value={to} onChange={setTo} label="To declaration" />
      <label className="field">Named conversion context<select name="context" multiple size={3}>
        {entries.map(choice => <option value={choice.id} key={choice.id}>{choice.name}</option>)}
      </select></label>
    </>}
    <label className="field">Multiplier numerator<input name="numerator" required inputMode="numeric" pattern="[1-9][0-9]{0,49}"
      defaultValue={rate?.numerator ?? '1'} /></label>
    <label className="field">Multiplier denominator<input name="denominator" required inputMode="numeric" pattern="[1-9][0-9]{0,49}"
      defaultValue={rate?.denominator ?? '1'} /></label>
    <label className="field">Source<select name="source" required defaultValue={rate?.source_id ?? ''}>
      <option value="">Choose a source</option>
      {entries.filter(choice => choice.kind === 'source').map(choice => <option value={choice.id} key={choice.id}>{choice.name}</option>)}
    </select></label>
    <RateTime label="Effective start" value={start} events={events} onChange={setStart} />
    <label className="wiki-checkbox"><input type="checkbox" checked={end !== null}
      onChange={event => setEnd(event.currentTarget.checked ? { kind: 'tick', tick: 1 } : null)} /> Set an expiry</label>
    {end && <RateTime label="Expiry" value={end} events={events} onChange={setEnd} />}
    <button className="button" type="submit">Save conversion</button>
  </form>
}

export function UnitHistoryPanel({ workspace, entry, entries, events, onSave, busy }: {
  workspace: UnitWorkspace; entry: WikiEntry; entries: WikiEntry[]; events: WikiEvent[]
  onSave?: (command: WikiCommand) => void; busy: boolean
}) {
  const { history, error, loading, more } = useUnitHistory(workspace, entry.id)
  const [editing, setEditing] = useState<WikiUnitRate | 'new'>()
  return <section className="wiki-block" aria-label="Unit declarations and conversions">
    <div className="wiki-card-heading"><h2>Unit declarations and conversions</h2>
      {onSave && <button className="button secondary" type="button" disabled={busy}
        onClick={() => setEditing('new')}>Record conversion</button>}
    </div>
    {error && <p role="alert">{error}</p>}
    {loading && <p role="status">Reading unit history…</p>}
    {history && <>
      {history.units.length === 0 && <p className="muted">No unit declarations are recorded.</p>}
      {history.units.map(unit => <p key={unit.id}>{versionLabel(unit)}{unit.citation_id ? ' · ' + nameOf(entries, unit.citation_id) : ''}</p>)}
      {history.next_unit && <button className="button secondary" type="button" onClick={() => void more('units')}>Load older unit versions</button>}
      {history.rates.map(rate => <div key={rate.id} className="wiki-card-heading">
        <p>{versionLabel(rate.from_unit)} → {versionLabel(rate.to_unit)} · × {rate.numerator}/{rate.denominator}
          {' · '}{rate.source_name}{' · from '}{dateOf(rate.effective.from, events)}
          {rate.effective.until && ' until ' + dateOf(rate.effective.until, events)}
          {rate.context_ids.length > 0 && ' · ' + rate.context_ids.map(id => nameOf(entries, id)).join(', ')}
          {rate.replaced && ' · superseded'}</p>
        {onSave && !rate.replaced && <button className="button secondary" type="button" disabled={busy}
          onClick={() => setEditing(rate)}>Correct conversion</button>}
      </div>)}
      {history.next_rate && <button className="button secondary" type="button" onClick={() => void more('rates')}>Load older conversions</button>}
    </>}
    {onSave && editing && <fieldset disabled={busy}>
      <RateForm key={editing === 'new' ? 'new' : editing.id} workspace={workspace} entry={entry} entries={entries}
        events={events} rate={editing === 'new' ? undefined : editing} onSave={onSave} />
      <button type="button" className="button secondary" onClick={() => setEditing(undefined)}>Close conversion editor</button>
    </fieldset>}
  </section>
}
