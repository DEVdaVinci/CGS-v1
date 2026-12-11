import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  getHistoryEvidence, previewWikiState, wikiHref,
  type WikiCanonicalCommand, type WikiCommand, type WikiEntry, type WikiField, type WikiHistoryEvidence,
  type WikiHistoryKind, type WikiHistoryPosition, type WikiHistoryRecord, type WikiHistoryStep, type WikiOccurrenceOption,
  type WikiStateQuestion, type WikiStateResult, type WikiValue,
} from './wiki-api'
import { EntryPicker, ValueInput, formatFieldValue, readValue } from './wiki-forms'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { PositionLessonForm } from './wiki-position-knowledge'

type Props = {
  worldId: string; accountId: string; token: string; sourceEdit: number; entries: WikiEntry[]; fields: WikiField[];
  event?: WikiOccurrenceOption; subject?: WikiEntry; events?: WikiOccurrenceOption[]; policy: 'strict' | 'flag';
  onSave?: (command: WikiCommand) => void; busy: boolean
}
type Draft = { source: number; key: string; question: WikiStateQuestion; label: string }
type Reviewed = { command: WikiCanonicalCommand; summary: string[] }
const text = (values: FormData, key: string) => String(values.get(key) ?? '')
const nameOf = (entries: WikiEntry[], id?: string | null) => entries.find(row => row.id === id)?.name ?? 'Recorded entry'
const valueText = (fields: WikiField[], entries: WikiEntry[], field: string | undefined, value?: WikiValue) => {
  const definition = fields.find(row => row.key === field)
  return definition?.value_kind === 'reference' ? nameOf(entries, String(value)) : String(value === undefined ? '' : formatFieldValue(definition, value))
}
export function position(values: FormData, prefix: string): WikiHistoryPosition {
  if (text(values, prefix + '_kind') === 'tick') return { kind: 'tick', tick: Number(text(values, prefix + '_tick')) }
  const eventId = text(values, prefix + '_event'), stepId = text(values, prefix + '_event__step')
  return stepId ? { kind: 'event_step', event_id: eventId, step_id: stepId } : { kind: 'event', event_id: eventId }
}
function positionText(values: FormData, prefix: string) {
  if (text(values, prefix + '_kind') === 'tick') return 'time ' + text(values, prefix + '_tick')
  return occurrenceText(text(values, prefix + '_event__label') || 'selected occurrence', text(values, prefix + '_event__step__label'))
}
const occurrenceText = (event: string, step?: string | null) => step ? event + ' · ' + step : event

export function OccurrenceInput({ worldId, label, name, initial, events = [], withStep, initialStep }: {
  worldId: string; label: string; name: string; initial?: string; events?: WikiOccurrenceOption[];
  withStep?: boolean; initialStep?: string
}) {
  const [query, setQuery] = useState(''), [selected, setSelected] = useState(initial ?? '')
  const [rows, setRows] = useState<WikiOccurrenceOption[]>(events.filter(row => row.id === initial))
  const [more, setMore] = useState(false), [offset, setOffset] = useState(0), [error, setError] = useState('')
  const request = useRef<AbortController | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController(); request.current?.abort(); request.current = controller
    const timer = window.setTimeout(() => {
      void getHistoryEvidence<WikiOccurrenceOption>(worldId, 'occurrences', { q: query }, controller.signal).then(page => {
        if (!controller.signal.aborted) {
          setRows(current => [...new Map([...current.filter(row => row.id === selected), ...page.items].map(row => [row.id, row])).values()])
          setMore(page.more); setOffset(page.next_offset); setError('')
        }
      }).catch(failure => { if (!controller.signal.aborted) setError(String(failure)) })
    }, 150)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [worldId, query]) // Selected identity remains an option while searching.
  async function loadMore() {
    const controller = new AbortController(); request.current?.abort(); request.current = controller
    try {
      const page = await getHistoryEvidence<WikiOccurrenceOption>(worldId, 'occurrences', { q: query, offset }, controller.signal)
      if (!controller.signal.aborted) { setRows(current => [...current, ...page.items]); setMore(page.more); setOffset(page.next_offset) }
    } catch (failure) { if (!controller.signal.aborted) setError(String(failure)) }
  }
  return <div className="wiki-picker">
    <input className="wiki-picker-filter" type="search" aria-label={'Find occurrences for ' + label} placeholder="Find an occurrence" value={query} onChange={event => setQuery(event.currentTarget.value)} />
    <label className="field">{label}<select name={name} value={selected} required onChange={event => setSelected(event.currentTarget.value)}>
      <option value="">Choose an occurrence</option>{rows.map(row => <option key={row.id} value={row.id}>
        {row.name}{row.tick === null ? ' · date ' + (row.date_precision === 'bounded' ? 'bounded' : 'unknown') : ' · time ' + row.tick}
      </option>)}</select></label>
    <input type="hidden" name={name + '__label'} value={rows.find(row => row.id === selected)?.name ?? events.find(row => row.id === selected)?.name ?? ''} />
    {withStep && selected && <StepInput key={selected} worldId={worldId} eventId={selected} name={name + '__step'}
      label={label + ' position'} initial={selected === initial ? initialStep : undefined} />}
    {more && <button type="button" className="button secondary" onClick={() => void loadMore()}>More occurrences</button>}
    {error && <p role="alert">{error}</p>}
  </div>
}

function StepInput({ worldId, eventId, name, initial, label }: {
  worldId: string; eventId: string; name: string; initial?: string; label: string
}) {
  const [rows, setRows] = useState<WikiHistoryStep[]>([])
  const [selected, setSelected] = useState(initial ?? '')
  const [loading, setLoading] = useState(true), [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    void getHistoryEvidence<WikiHistoryStep>(worldId, 'steps', { event: eventId }, controller.signal).then(page => {
      if (!controller.signal.aborted) { setRows(page.items); setLoading(false) }
    }).catch(failure => {
      if (!controller.signal.aborted) { setError(String(failure)); setLoading(false) }
    })
    return () => controller.abort()
  }, [worldId, eventId])
  const selectedLabel = rows.find(row => row.id === selected)?.name
  return <>
    <label className="field">{label}<select name={name} value={selected} disabled={loading || Boolean(error)}
      onChange={event => setSelected(event.currentTarget.value)}>
      <option value="">Occurrence boundary</option>
      {selected && !selectedLabel && <option value={selected}>Recorded position</option>}
      {rows.map(row => <option key={row.id} value={row.id}>{row.ordinal}. {row.name}</option>)}
    </select></label>
    {(loading || error) && <input type="hidden" name={name} value={selected} />}
    <input type="hidden" name={name + '__label'} value={selectedLabel ?? (selected ? 'recorded position' : '')} />
    {error && <p role="alert">{error}</p>}
  </>
}


function PositionInput({ label, prefix, initial, ...props }: { label: string; prefix: string; initial?: WikiHistoryPosition } &
  Pick<Props, 'worldId' | 'events'>) {
  const [kind, setKind] = useState(initial?.kind === 'tick' ? 'tick' : 'event')
  return <fieldset><legend>{label}</legend>
    <label className="field">{label} boundary<select name={prefix + '_kind'} value={kind} onChange={event => setKind(event.currentTarget.value as 'tick' | 'event')}>
      <option value="event">Named occurrence</option><option value="tick">Exact time</option></select></label>
    {kind === 'event' ? <OccurrenceInput {...props} label={label + ' occurrence'} name={prefix + '_event'}
        initial={initial?.kind !== 'tick' ? initial?.event_id : undefined}
        withStep initialStep={initial?.kind === 'event_step' ? initial.step_id : undefined} />
      : <label className="field">{label} time<input name={prefix + '_tick'} type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} required
        defaultValue={initial?.kind === 'tick' ? initial.tick : undefined} /></label>}
  </fieldset>
}

function useSlot(props: Props, initial?: WikiHistoryRecord) {
  const [subject, setSubject] = useState(initial?.entry_id ?? props.subject?.id ?? '')
  const [fieldKey, setField] = useState(initial?.field ?? 'status'), [qualifier, setQualifier] = useState(initial?.qualifier_id ?? '')
  const entry = props.entries.find(row => row.id === subject)
  const choices = props.fields.filter(row => entry && row.kinds.includes(entry.kind))
  const field: WikiField | undefined = choices.find(row => row.key === fieldKey) ?? choices[0]
  const controls = <>
    <EntryPicker name="entry_id" label="History subject" entries={props.entries} initial={subject} onChange={id => { setSubject(id); setQualifier('') }} />
    <label className="field">History field<select name="field" required value={field?.key ?? ''} onChange={event => { setField(event.currentTarget.value); setQualifier('') }}>
      <option value="">Choose a field</option>{choices.map(row => <option key={row.key} value={row.key}>{row.label}</option>)}</select></label>
    {field?.qualifier_kind ? <EntryPicker key={subject + field.key} name="qualifier_id" label="Slot qualifier" initial={qualifier}
      required={field.qualifier_required} entries={props.entries.filter(row => row.kind === field.qualifier_kind)} onChange={setQualifier} />
      : <input name="qualifier_id" type="hidden" value="" />}
  </>
  return { subject, field, qualifier, controls }
}

function ReviewSave({ props, children, build, source }: {
  props: Props; children: ReactNode; build: (values: FormData) => Reviewed; source?: string
}) {
  const [review, setReview] = useState<Reviewed>(), [error, setError] = useState('')
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (review) { props.onSave?.(review.command); return }
    try { setReview(build(new FormData(event.currentTarget))); setError('') }
    catch (failure) { setError(failure instanceof Error ? failure.message : 'Review the selected records.') }
  }
  return <form className="wiki-form" onSubmit={submit} onChangeCapture={() => setReview(undefined)}>
    {children}
    <EntryPicker name="source_id" label="Canonical source" entries={props.entries.filter(row => row.kind === 'source')} initial={source} />
    <label className="field">Save policy<select name="policy" defaultValue={props.policy}>
      <option value="strict">Block contradictions</option><option value="flag">Save and flag</option></select></label>
    <label><input name="canonical_acknowledged" type="checkbox" required /> I am recording a canonical account, independently of reports or claims.</label>
    {review && <section aria-label="Canonical history review"><h5>Review this declaration</h5><ul>{review.summary.map((line, index) => <li key={index}>{line}</li>)}</ul>
      <p>Source: {nameOf(props.entries, review.command.source_id)} · {review.command.policy === 'strict' ? 'Block contradictions' : 'Save and flag'}</p></section>}
    {error && <p role="alert">{error}</p>}
    <button type="submit" className="button primary" disabled={props.busy}>{review ? 'Save canonical evidence' : 'Review canonical evidence'}</button>
  </form>
}
function basis(values: FormData) {
  return { basis: 'world_authored_canon' as const, source_id: text(values, 'source_id'), policy: text(values, 'policy') as 'strict' | 'flag' }
}

function StatementForm({ props }: { props: Props }) {
  const slot = useSlot(props), [ending, setEnding] = useState(false), [predecessor, setPredecessor] = useState('')
  const [persistence, setPersistence] = useState<'standing' | 'instant'>('standing')
  const instant = !ending && persistence === 'instant'
  const [rows, setRows] = useState<WikiHistoryRecord[]>([]), [more, setMore] = useState(false), [offset, setOffset] = useState(0), [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController(); setRows([]); setPredecessor('')
    if (slot.subject && slot.field && (!slot.field.qualifier_required || slot.qualifier)) {
      void getHistoryEvidence(props.worldId, 'assertions', { subject: slot.subject, field: slot.field.key, qualifier: slot.qualifier || undefined }, controller.signal)
        .then(page => { if (!controller.signal.aborted) { setRows(page.items); setMore(page.more); setOffset(page.next_offset); setError('') } })
        .catch(failure => { if (!controller.signal.aborted) setError(String(failure)) })
    }
    return () => controller.abort()
  }, [props.worldId, slot.subject, slot.field?.key, slot.qualifier])
  const prior = rows.find(row => row.id === predecessor)
  async function loadMore() {
    if (!slot.field) return
    try {
      const page = await getHistoryEvidence(props.worldId, 'assertions', { subject: slot.subject, field: slot.field.key, qualifier: slot.qualifier || undefined, offset })
      setRows(current => [...current, ...page.items]); setMore(page.more); setOffset(page.next_offset)
    } catch (failure) { setError(String(failure)) }
  }
  return <ReviewSave props={props} build={values => {
    if (!slot.field) throw new Error('Choose the subject and field.')
    const eventId = props.event?.id ?? text(values, 'declaration_event')
    const stepId = text(values, 'declaration_event__step')
    const eventLabel = occurrenceText(props.event?.name ?? text(values, 'declaration_event__label'),
      text(values, 'declaration_event__step__label'))
    if (!eventId) throw new Error('Choose the occurrence being declared.')
    const value = ending ? prior?.value : readValue(values.get('value'), slot.field)
    if (value === undefined) throw new Error('Choose the exact predecessor to end.')
    return { command: { ...basis(values), op: 'record_canonical_history', intent: 'canonical_history',
      event_id: eventId, ...(stepId ? { step_id: stepId } : {}), entry_id: slot.subject, field: slot.field.key, qualifier_id: slot.qualifier || null,
      value, declaration: ending ? 'end' : slot.field.many ? 'member' : 'value', persistence: ending ? 'standing' : persistence,
      end_assertion_id: predecessor || null, ...(prior?.until_tick != null ? { end_relation: 'same_boundary' as const } : {}),
      author_only: values.get('author_only') === 'on', source_note: text(values, 'source_note') },
      summary: [nameOf(props.entries, slot.subject) + ' · ' + slot.field.label + ' · ' + valueText(props.fields, props.entries, slot.field.key, value),
        (ending ? 'Ends the selected recorded value at ' : instant ? 'Applies only at ' : 'Standing from ') + eventLabel,
        predecessor ? 'Ends the exact selected predecessor: ' + valueText(props.fields, props.entries, prior?.field, prior?.value) : 'Independent positive history; no predecessor is ended.',
        ...(prior?.until_tick != null ? ['The occurrence is explicitly the same recorded ending as time ' + prior.until_tick + '.'] : [])] }
  }}>
    <h5>Record canonical history{props.event ? ' at ' + props.event.name : ''}</h5><p>This declares sourced history. It does not apply the dated-change operation or establish complete producer coverage.</p>
    {props.event ? <StepInput worldId={props.worldId} eventId={props.event.id} name="declaration_event__step" label="Declaration position" />
      : <OccurrenceInput {...props} label="Declaration occurrence" name="declaration_event" withStep />}
    {slot.controls}
    <label className="field">Declaration<select value={ending ? 'end' : 'value'} onChange={event => { setEnding(event.currentTarget.value === 'end'); setPredecessor('') }}>
      <option value="value">{slot.field?.many ? 'Record membership' : 'Record value'}</option><option value="end">End a recorded value</option></select></label>
    {!ending && <label className="field">Persistence<select value={persistence} onChange={event => {
      setPersistence(event.currentTarget.value === 'instant' ? 'instant' : 'standing')
      setPredecessor('')
    }}>
      <option value="standing">Standing until an explicit end</option><option value="instant">At this position only</option>
    </select></label>}
    {!ending && slot.field && <ValueInput key={slot.subject + slot.field.key + slot.qualifier} field={slot.field} entries={props.entries} entryId={slot.subject} name="value" />}
    {!instant && (!slot.field?.many || ending) && <label className="field">Recorded predecessor<select value={predecessor} required={ending} onChange={event => setPredecessor(event.currentTarget.value)}>
      <option value="">{ending ? 'Choose the exact record to end' : 'Declare independently'}</option>
      {rows.filter(row => row.persistence !== 'instant').map(row => <option key={row.id} value={row.id}>{valueText(props.fields, props.entries, row.field, row.value)} · {row.from_tick === null ? 'named occurrence' : 'from ' + row.from_tick} · {row.id.slice(0, 8)}</option>)}</select></label>}
    {more && <button type="button" className="button secondary" onClick={() => void loadMore()}>Load more predecessors</button>}
    {prior?.until_tick != null && <label><input type="checkbox" required /> This occurrence is the same recorded ending as time {prior.until_tick}; the expiry is preserved.</label>}
    <label className="field">History note<input name="source_note" maxLength={500} /></label>
    <label><input type="checkbox" name="author_only" /> Author only</label>
    {error && <p role="alert">{error}</p>}
  </ReviewSave>
}

function StepForm({ props }: { props: Props }) {
  return <ReviewSave props={props} build={values => {
    const eventId = props.event?.id ?? text(values, 'step_event')
    const name = text(values, 'step_name')
    const ordinal = Number(text(values, 'step_ordinal'))
    return { command: { ...basis(values), op: 'record_event_step', event_id: eventId, name, ordinal },
      summary: [(props.event?.name ?? text(values, 'step_event__label')) + ' · Position ' + ordinal + ' · ' + name] }
  }}>
    <h5>Add an ordered position</h5>
    {!props.event && <OccurrenceInput {...props} name="step_event" label="Position occurrence" />}
    <label className="field">Position name<input name="step_name" required maxLength={100} /></label>
    <label className="field">Order within occurrence<input name="step_ordinal" type="number" min={1} max={64} step={1} required /></label>
  </ReviewSave>
}


function OrderForm({ props, record }: { props: Props; record?: WikiHistoryRecord }) {
  return <ReviewSave props={props} source={record?.source_id} build={values => ({
    command: { ...basis(values), op: 'record_event_order', before_id: text(values, 'before'), after_id: text(values, 'after'),
      ...(record ? { revision_id: record.id } : {}), active: values.get('active') === 'on' },
    summary: [text(values, 'before__label') + ' before ' + text(values, 'after__label'), values.get('active') === 'on' ? 'Retain this order.' : 'Retract this order; prior captures remain.'],
  })}>
    <h5>{record ? 'Correct ordering evidence' : 'Record ordering evidence'}</h5>
    <OccurrenceInput {...props} label="Before occurrence" name="before" initial={record?.before_id ?? props.event?.id} />
    <OccurrenceInput {...props} label="After occurrence" name="after" initial={record?.after_id} />
    <label><input type="checkbox" name="active" defaultChecked={record?.active ?? true} /> Retain this order</label>
  </ReviewSave>
}

function recordedPosition(tick?: number | null, eventId?: string | null, stepId?: string | null): WikiHistoryPosition {
  if (!eventId) return { kind: 'tick', tick: tick! }
  return stepId ? { kind: 'event_step', event_id: eventId, step_id: stepId } : { kind: 'event', event_id: eventId }
}

function CoverageForm({ props, record }: { props: Props; record?: WikiHistoryRecord }) {
  const slot = useSlot(props, record), [collection, setCollection] = useState(record?.selection === 'collection')
  const from: WikiHistoryPosition | undefined = record ? recordedPosition(record.from_tick, record.from_event_id, record.from_step_id)
    : props.event ? { kind: 'event', event_id: props.event.id } : undefined
  const through = record && recordedPosition(record.through_tick, record.through_event_id, record.through_step_id)
  return <ReviewSave props={props} source={record?.source_id} build={values => {
    if (!slot.field) throw new Error('Choose a complete-history slot.')
    const whole = Boolean(slot.field.many && collection)
    const member = slot.field.many && !whole ? readValue(values.get('member'), slot.field) : null
    return { command: { ...basis(values), op: 'record_history_coverage', entry_id: slot.subject, field: slot.field.key,
      qualifier_id: slot.qualifier || null, member_value: member, selection: whole ? 'collection' : 'slot', scope: 'all_producers',
      initial_state_complete: values.get('initial') === 'on', from: position(values, 'from'), through: position(values, 'through'),
      ...(record ? { revision_id: record.id } : {}), active: values.get('active') === 'on' },
      summary: [nameOf(props.entries, slot.subject) + ' · ' + slot.field.label + (whole ? ' · Whole collection' : member !== null ? ' · Member ' + valueText(props.fields, props.entries, slot.field.key, member) : ' · This slot'),
        'All relevant producers and changes from ' + positionText(values, 'from') + ' through ' + positionText(values, 'through') + ', inclusive.',
        values.get('initial') === 'on' ? 'Initial inventory is explicitly accounted for.' : 'This does not certify an empty or complete initial inventory.',
        values.get('active') === 'on' ? 'Retain this coverage.' : 'Retract this coverage.'] }
  }}>
    <h5>{record ? 'Correct complete-history evidence' : 'Record complete-history evidence'}</h5>
    {slot.controls}
    {slot.field?.many && <label className="field">Coverage selection<select value={collection ? 'collection' : 'slot'} onChange={event => setCollection(event.currentTarget.value === 'collection')}>
      <option value="slot">One exact member</option><option value="collection">Whole collection</option></select></label>}
    {slot.field?.many && !collection && <ValueInput key={slot.subject + slot.field.key + slot.qualifier} field={slot.field} entries={props.entries} entryId={slot.subject} name="member" label="Covered member" initial={record?.member_value ?? undefined} />}
    <PositionInput {...props} prefix="from" label="Coverage from" initial={from} /><PositionInput {...props} prefix="through" label="Coverage through" initial={through} />
    <label><input name="initial" type="checkbox" defaultChecked={record?.initial_state_complete ?? false} /> The initial state is accounted for.</label>
    <label><input type="checkbox" required /> I account for all relevant producers and changes in this exact scope.</label>
    <label><input name="active" type="checkbox" defaultChecked={record?.active ?? true} /> Retain this coverage</label>
  </ReviewSave>
}

function EndingForm({ props, record }: { props: Props; record: WikiHistoryRecord }) {
  return <ReviewSave props={props} source={record.source_id} build={values => ({
    command: { ...basis(values), op: 'correct_event_boundary', intent: 'canonical_history', revision_id: record.id,
      event_id: text(values, 'ending'), active: values.get('active') === 'on',
      ...(text(values, 'ending__step') ? { step_id: text(values, 'ending__step') } : {}),
      ...(values.get('same_boundary') === 'on' ? { end_relation: 'same_boundary' as const } : {}) },
    summary: [valueText(props.fields, props.entries, record.assertion__field, record.assertion__value) + ' · ending at '
      + occurrenceText(text(values, 'ending__label'), text(values, 'ending__step__label')),
      values.get('active') === 'on' ? 'Correct the actual-end declaration.' : 'Retract this actual-end declaration. Do not transfer it to another assertion.'],
  })}>
    <h5>Review the independent actual end</h5>
    <OccurrenceInput {...props} name="ending" label="Ending occurrence" initial={record.event_id} withStep initialStep={record.step_id ?? undefined} />
    <label><input name="active" type="checkbox" defaultChecked={record.active} /> Retain this actual-end declaration</label>
    <label><input name="same_boundary" type="checkbox" /> If a finite numeric expiry is recorded, this is explicitly that same boundary.</label>
  </ReviewSave>
}

function StateForm({ props }: { props: Props }) {
  const slot = useSlot(props), preview = usePreviewWork<WikiStateResult>(props.worldId)
  const cacheKey = 'cgs.wiki-state.' + props.accountId + '.' + props.worldId
  const [last, setLast] = useState<Draft | undefined>(() => { try { return JSON.parse(sessionStorage.getItem(cacheKey) ?? 'null') ?? undefined } catch { return undefined } })
  const [label, setLabel] = useState('')
  const [teaching, setTeaching] = useState(false)
  const [storageError, setStorageError] = useState('')
  function run(draft: Draft) {
    setLabel(draft.label)
    setTeaching(false)
    void preview.run((key, signal) => previewWikiState(props.worldId, props.token, draft.source, [draft.question], key, signal), draft.key)
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!slot.field) return
    const values = new FormData(event.currentTarget), question: WikiStateQuestion = { entry_id: slot.subject, field: slot.field.key,
      qualifier_id: slot.qualifier || null, member_value: slot.field.many ? readValue(values.get('member'), slot.field) : null,
      query: position(values, 'assessment') }
    const draft: Draft = { source: props.sourceEdit, question,
      key: last?.source === props.sourceEdit && JSON.stringify(last.question) === JSON.stringify(question) ? last.key : crypto.randomUUID(),
      label: nameOf(props.entries, slot.subject) + ' · ' + slot.field.label + ' · ' + positionText(values, 'assessment') }
    try {
      sessionStorage.setItem(cacheKey, JSON.stringify(draft))
    } catch {
      preview.reset()
      setStorageError('Browser storage is unavailable. This assessment is unsent and your selections are still in this form. Keep it open, restore browser storage, then choose Assess state again.')
      return
    }
    setStorageError('')
    setLast(draft)
    run(draft)
  }
  function restart() {
    try {
      sessionStorage.removeItem(cacheKey)
    } catch {
      setStorageError('The browser could not clear the last saved assessment. Restore browser storage and try again.')
      return
    }
    preview.reset()
    setLast(undefined)
    setStorageError('')
  }
  return <><form className="wiki-form" onSubmit={submit} onChangeCapture={() => { setTeaching(false); preview.reset() }}>
    <h5>Assess canonical state</h5><p>This read-only assessment covers the selected slot. It does not apply a change, spend resources or teach an actor.</p>
    {slot.controls}
    {slot.field?.many && <ValueInput key={slot.subject + slot.field.key + slot.qualifier} field={slot.field} entries={props.entries} entryId={slot.subject} name="member" label="Assessed member" />}
    <PositionInput {...props} label="Assessment" prefix="assessment" initial={props.event ? { kind: 'event', event_id: props.event.id } : undefined} />
    <button type="submit" className="button secondary" disabled={preview.busy || props.busy}>Assess state</button>
    {storageError && <p role="alert">{storageError}</p>}
    {last && last.source === props.sourceEdit && <button type="button" className="button secondary" disabled={preview.busy || props.busy} onClick={() => run(last)}>Reopen last state assessment</button>}
    <PreviewProgress work={preview.work} busy={preview.busy} onContinue={() => preview.resume(props.token)} onRestart={restart} />
    {preview.error && <p role="alert">{preview.error}</p>}
    {preview.result && <section aria-label="State assessment result"><h5>{label}</h5>
      {preview.result.slots.map((row, index) => <p key={index}><strong>{row.state === 'value' ? String(row.value?.value) : ({
        absent: 'Established absent', conflict: 'Conflicting evidence', conditional_conflict: 'Conflicting in some possible histories',
        undetermined: 'Not determined',
      }[row.state] ?? row.state)}</strong></p>)}
      <p>Captured review {preview.result.source_edit} · Selected slot only. Earlier captures keep their original conclusions.</p>
      {preview.result.work_id && props.onSave && <button type="button" className="button secondary"
        onClick={() => setTeaching(true)} disabled={props.busy || teaching}>Review as actor lesson</button>}
    </section>}
  </form>
    {teaching && preview.result?.work_id && props.onSave && <PositionLessonForm key={preview.result.work_id}
      worldId={props.worldId} token={props.token} workId={preview.result.work_id} entries={props.entries} fields={props.fields}
      busy={props.busy} onSave={props.onSave} onClose={() => setTeaching(false)} />}
  </>
}

export function CanonicalHistoryPanel(props: Props) {
  const [kind, setKind] = useState<WikiHistoryKind>('assertions'), [page, setPage] = useState<WikiHistoryEvidence>()
  const [error, setError] = useState(''), [mode, setMode] = useState(''), [record, setRecord] = useState<WikiHistoryRecord>()
  const scope = props.event ? { event: props.event.id } : { subject: props.subject?.id }
  const [focus, setFocus] = useState(!props.event ? window.location.hash.match(/^#wiki-boundary-([0-9a-f-]{36})$/)?.[1] : undefined)
  useEffect(() => {
    const changed = () => setFocus(!props.event ? window.location.hash.match(/^#wiki-boundary-([0-9a-f-]{36})$/)?.[1] : undefined)
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [props.event?.id])
  useEffect(() => { if (focus) setKind('boundaries') }, [focus])
  useEffect(() => {
    const controller = new AbortController(); setPage(undefined); setError('')
    void getHistoryEvidence(props.worldId, kind, { ...scope, ...(kind === 'boundaries' && focus ? { boundary: focus } : {}) }, controller.signal)
      .then(next => { if (!controller.signal.aborted) setPage(next) })
      .catch(failure => { if (!controller.signal.aborted) setError(String(failure)) })
    return () => controller.abort()
  }, [props.worldId, props.sourceEdit, props.event?.id, props.subject?.id, kind, focus])
  const entries = [...new Map([...props.entries, ...(page?.references ?? [])].map(row => [row.id, row])).values()]
  const events = [...new Map([...(props.events ?? []), ...(page?.occurrences ?? []), ...(props.event ? [props.event] : [])].map(row => [row.id, row])).values()]
  const formProps = { ...props, entries, events }
  const eventName = (id?: string | null) => events.find(row => row.id === id)?.name ?? 'Recorded occurrence'
  const point = (tick?: number | null, event?: string | null, step?: string | null) => event
    ? occurrenceText(eventName(event), step) : 'time ' + tick
  function describe(row: WikiHistoryRecord) {
    if (row.kind === 'step') return row.ordinal + '. ' + row.name
    if (row.kind === 'assertion') return (props.fields.find(field => field.key === row.field)?.label ?? row.field) + ' · ' + valueText(props.fields, entries, row.field, row.value)
      + (row.persistence === 'instant' ? ' · At ' + point(row.from_tick, row.opened_by_id, row.step_name) + ' only'
        : ' · From ' + point(row.from_tick, row.opened_by_id, row.step_name) + (row.until_tick === null ? '' : ' until time ' + row.until_tick))
    if (row.kind === 'boundary') return valueText(props.fields, entries, row.assertion__field, row.assertion__value) + ' ends at ' + occurrenceText(eventName(row.event_id), row.step__name)
    if (row.kind === 'order') return eventName(row.before_id) + ' before ' + eventName(row.after_id)
    return (props.fields.find(field => field.key === row.field)?.label ?? row.field) + ' · ' + (row.selection === 'collection' ? 'Whole collection' : row.member_value != null ? 'Member ' + valueText(props.fields, entries, row.field, row.member_value) : 'This slot')
      + ' · From ' + point(row.from_tick, row.from_event_id, row.from_step__name)
      + ' through ' + point(row.through_tick, row.through_event_id, row.through_step__name)
      + ' · Initial state ' + (row.initial_state_complete ? 'accounted for' : 'not certified')
  }
  async function more() {
    if (!page) return
    try {
      const next = await getHistoryEvidence(props.worldId, kind, { ...scope, offset: page.next_offset })
      setPage({ ...next, items: [...page.items, ...next.items], references: [...page.references, ...next.references], occurrences: [...page.occurrences, ...next.occurrences] })
    } catch (failure) { setError(String(failure)) }
  }
  function open(next: string, item?: WikiHistoryRecord) { setMode(next); setRecord(item) }
  return <section className="wiki-block" aria-label="Canonical history">
    <h4>Canonical history</h4>
    <p>Declarations, actual ends, ordering and complete-history evidence have separate meanings.</p>
    <div className="form-actions">
      {props.onSave && <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('statement')}>Record canonical history</button>}
      {props.onSave && <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('step')}>Add position in occurrence</button>}
      {props.onSave && <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('order')}>Record ordering</button>}
      {props.onSave && <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('coverage')}>Record complete history</button>}
      <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('assess')}>Assess canonical state</button>
      {mode && <button type="button" className="button secondary" disabled={props.busy} onClick={() => open('')}>Close history form</button>}
    </div>
    {mode === 'statement' && <StatementForm key={'statement' + props.sourceEdit} props={formProps} />}
    {mode === 'step' && <StepForm props={formProps} />}
    {mode === 'order' && <OrderForm key={record?.id ?? 'new-order'} props={formProps} record={record} />}
    {mode === 'coverage' && <CoverageForm key={record?.id ?? 'new-coverage'} props={formProps} record={record} />}
    {mode === 'ending' && record && <EndingForm key={record.id} props={formProps} record={record} />}
    {mode === 'assess' && <StateForm props={formProps} />}
    <label className="field wiki-history-evidence">History evidence<select value={kind} onChange={event => setKind(event.currentTarget.value as WikiHistoryKind)}>
      <option value="assertions">Recorded values</option><option value="boundaries">Actual-end declarations</option>
      {props.event && <option value="steps">Positions within the occurrence</option>}
      <option value="orders">Ordering evidence</option><option value="coverages">Complete-history evidence</option></select></label>
    {focus && kind === 'boundaries' && <button type="button" className="button secondary" onClick={() => setFocus(undefined)}>Show all ending declarations</button>}
    {page && <ul className="wiki-records">{page.items.map(row => <li className="wiki-record" key={row.id} id={(row.kind === 'boundary' ? 'wiki-boundary-' : 'wiki-history-') + row.id}>
      <strong>{describe(row)}</strong>
      <p>{row.source_id || row.canonical_source_id || row.citation_id ? 'Source: ' + nameOf(entries, row.source_id ?? row.canonical_source_id ?? row.citation_id) : row.source ?? ''}
        {row.active !== undefined && (row.active ? ' · Active' : ' · Retracted')}{row.current === false && ' · Earlier revision'}</p>
      {props.onSave && row.current !== false && row.kind !== 'assertion' && row.kind !== 'step' && <button type="button" className="button secondary" disabled={props.busy}
        onClick={() => open(row.kind === 'boundary' ? 'ending' : row.kind, row)}>Review this {row.kind === 'boundary' ? 'ending' : row.kind}</button>}
      {(row.entry_id || row.assertion__entry_id) && <a className="wiki-reference" href={wikiHref(props.worldId, { at: null, viewAs: '', entryId: row.entry_id ?? row.assertion__entry_id!, history: true })
        + (row.kind === 'boundary' ? '#wiki-boundary-' + row.id : '')}>Open subject History</a>}
    </li>)}</ul>}
    {page && !page.items.length && <p>No records in this scope.</p>}
    {page?.more && <button type="button" className="button secondary" disabled={props.busy} onClick={() => void more()}>Load more history evidence</button>}
    {error && <p role="alert">{error}</p>}
  </section>
}
