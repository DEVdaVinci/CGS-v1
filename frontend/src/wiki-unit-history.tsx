import { useEffect, useState, type FormEvent } from 'react'
import { OccurrenceInput, position } from './wiki-history-authoring'
import {
  getWikiUnitHistory, type WikiCommand, type WikiEntry, type WikiEvent, type WikiRateTime,
  type WikiUnitHistory, type WikiUnitRate, type WikiUnitRevision,
} from './wiki-api'

export type UnitWorkspace = { worldId: string; sourceEdit: number }

const nameOf = (entries: WikiEntry[], id: string) => entries.find(entry => entry.id === id)?.name ?? 'Archived entry'
const dateOf = (time: WikiRateTime, events: WikiEvent[], history: WikiUnitHistory) => {
  if (time.kind === 'tick') return String(time.tick)
  const occurrence = history.rate_events?.[time.event_id] ?? events.find(event => event.id === time.event_id)?.name ?? 'Recorded occurrence'
  return time.kind === 'event_step' ? occurrence + ' · ' + (history.rate_steps?.[time.step_id] ?? 'Recorded position') : occurrence
}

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
        : { ...previous, rates: [...previous.rates, ...page.rates], next_rate: page.next_rate,
            rate_steps: { ...previous.rate_steps, ...page.rate_steps }, rate_events: { ...previous.rate_events, ...page.rate_events } }))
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

function RateTime({ label, name, initial, events, worldId }: {
  label: string; name: string; initial: WikiRateTime; events: WikiEvent[]; worldId: string
}) {
  const [numeric, setNumeric] = useState(initial.kind === 'tick')
  return <div className="wiki-form-row">
    <label className="field">{label}
      <select name={name + '_kind'} value={numeric ? 'tick' : 'event'}
        onChange={event => setNumeric(event.currentTarget.value === 'tick')}>
        <option value="tick">Exact time</option><option value="event">Occurrence or named position</option>
      </select>
    </label>
    {numeric
      ? <label className="field">{label} time<input name={name + '_tick'} required min="0" step="1" type="number"
          defaultValue={initial.kind === 'tick' ? initial.tick : 0} /></label>
      : <OccurrenceInput worldId={worldId} label={label + ' occurrence'} name={name + '_event'}
          initial={initial.kind === 'tick' ? undefined : initial.event_id}
          initialStep={initial.kind === 'event_step' ? initial.step_id : undefined} events={events} withStep />}
  </div>
}

function RateForm({ workspace, entry, entries, events, rate, onSave }: {
  workspace: UnitWorkspace; entry: WikiEntry; entries: WikiEntry[]; events: WikiEvent[]
  rate?: WikiUnitRate; onSave: (command: WikiCommand) => void
}) {
  const [from, setFrom] = useState(rate?.from_unit.id ?? '')
  const [target, setTarget] = useState(rate?.to_entry_id ?? entry.id)
  const [to, setTo] = useState(rate?.to_unit.id ?? '')
  const [expiry, setExpiry] = useState(Boolean(rate?.effective.until))
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    if (!from || !to) return
    onSave({ op: 'save_unit_conversion', from_unit_id: from, to_unit_id: to, from_time: position(data, 'rate_from'),
      ...(expiry ? { until_time: position(data, 'rate_until') } : {}), ...(rate ? { supersedes: rate.id } : {}),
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
    <RateTime label="Effective start" name="rate_from" initial={rate?.effective.from ?? { kind: 'tick', tick: 0 }}
      events={events} worldId={workspace.worldId} />
    <label className="wiki-checkbox"><input type="checkbox" checked={expiry}
      onChange={event => setExpiry(event.currentTarget.checked)} /> Set an expiry</label>
    {expiry && <RateTime label="Expiry" name="rate_until" initial={rate?.effective.until ?? { kind: 'tick', tick: 1 }}
      events={events} worldId={workspace.worldId} />}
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
          {' · '}{rate.source_name}{' · from '}{dateOf(rate.effective.from, events, history)}
          {rate.effective.until && ' until ' + dateOf(rate.effective.until, events, history)}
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
