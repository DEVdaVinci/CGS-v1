import { useEffect, useRef, useState } from 'react'
import { getTemporalDisclosures, previewTemporalDisclosure, type WikiArtifactKnowledge, type WikiDisclosureAssessment,
  type WikiDisclosedPosition, type WikiEntry, type WikiField, type WikiTemporalAssessment, type WikiTemporalDisclosure } from './wiki-api'
import { fieldName } from './wiki-forms'

export type TemporalLessonFields = { source_kind: 'temporal_assessment'; source_id: string; temporal_snapshot_id: string;
  temporal_question_id: string; disclosed_order_ids: string[]; disclosed_coverage_ids: string[]; disclosure_digest: string; supersedes: string | null }

export function temporalFieldLabel(field: string, subject: string, entries: WikiEntry[], fields: WikiField[]) {
  const descriptor = fields.find(item => item.key === field), entry = entries.find(item => item.id === subject)
  return descriptor ? entry ? fieldName(descriptor, entry.kind) : descriptor.label : field.replaceAll('_', ' ')
}

export function TemporalConclusion({ assessment, entries, fields }: { assessment: WikiTemporalAssessment; entries: WikiEntry[]; fields: WikiField[] }) {
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'
  const value = assessment.value
  const conclusion = assessment.state === 'value' && value
    ? value.kind === 'ref' ? name(value.ref!.id) : value.kind === 'quantity' ? value.decimal + ' ' + (value.unit_label ?? (value.unit === 'rating_level'
      ? 'rating levels' : entries.find(item => item.id === value.unit)?.name ?? value.unit)) : String(value.value)
    : assessment.state === 'absent' ? 'Established absent for this exact question'
      : assessment.state === 'conflict' ? 'Conflicting evidence' : assessment.state === 'conditional_conflict'
        ? 'Conflicting in some possible histories' : 'Not determined'
  return <div>
    <p>{name(assessment.subject.id)} · {temporalFieldLabel(assessment.field, assessment.subject.id, entries, fields)}
      {assessment.qualifier_id && <> · {name(assessment.qualifier_id)}</>}
      {assessment.member_value !== null && <> · {typeof assessment.member_value === 'string' && entries.some(item => item.id === assessment.member_value)
        ? name(assessment.member_value) : String(assessment.member_value)}</>}
      {' · At '}{assessment.query.name}{assessment.query.step_name && <> · {assessment.query.step_name}</>}</p>
    <p>Captured conclusion: <strong>{conclusion}</strong></p>
  </div>
}

export function TemporalEvidence({ orders, coverages, occurrences, positions = [], entries, fields }: {
  orders: WikiTemporalDisclosure['disclosure']['orders']; coverages: WikiTemporalDisclosure['disclosure']['coverages'];
  occurrences: WikiTemporalDisclosure['disclosure']['occurrences']; positions?: WikiDisclosedPosition[]; entries: WikiEntry[]; fields: WikiField[]
}) {
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'
  const occurrence = (id: string | null, stepId?: string | null) => {
    const event = occurrences.find(item => item.id === id)?.name ?? 'Recorded occurrence'
    const step = positions.find(position => position.event_id === id && position.step_id === stepId)
    return step ? event + ' · ' + step.name : event
  }
  return <div aria-label="Disclosed temporal support">
    {!orders.length && !coverages.length ? <p>No ordering or coverage support disclosed.</p> : <>
      <ul>{orders.map(row => <li key={row.id}>{occurrence(row.before_id)} before {occurrence(row.after_id)} · Source {name(row.source_id)}</li>)}</ul>
      <ul>{coverages.map(row => <li key={row.id}>Complete producer history · {name(row.entry_id)}
        {' · '}{temporalFieldLabel(row.field, row.entry_id, entries, fields)}
        {row.qualifier_id && <> · {name(row.qualifier_id)}</>}
        {row.selection === 'collection' ? ' · Whole collection' : row.member_value === null ? ' · This slot'
          : ' · Member ' + (entries.some(item => item.id === row.member_value) ? name(String(row.member_value)) : String(row.member_value))}
        {' · From '}{row.from_tick === null ? occurrence(row.from_event_id, row.from_step_id) : 'time ' + row.from_tick}
        {' through '}{row.through_tick === null ? occurrence(row.through_event_id, row.through_step_id) : 'time ' + row.through_tick}
        {' · Initial state '}{row.initial_state_complete ? 'accounted for' : 'not certified'} · Source {name(row.source_id)}</li>)}</ul>
      <p className="muted">A history scope does not supply undisclosed initial members or producers.</p>
    </>}
  </div>
}

export function TemporalAssessmentFields({ worldId, token, observer, entries, fields, lessons, onChange, onProtectionChange }: {
  worldId: string; token: string; observer: string; entries: WikiEntry[]; fields: WikiField[]; lessons: WikiArtifactKnowledge[];
  onChange: (value: TemporalLessonFields | undefined) => void; onProtectionChange: (value: boolean) => void
}) {
  const [subject, setSubject] = useState(observer), [selection, setSelection] = useState('')
  const [rows, setRows] = useState<WikiDisclosureAssessment[]>([]), [more, setMore] = useState(false), [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(false), [reviewing, setReviewing] = useState(false), [error, setError] = useState('')
  const [review, setReview] = useState<WikiTemporalDisclosure>(), [options, setOptions] = useState<WikiTemporalDisclosure['support_options']>()
  const [orders, setOrders] = useState<string[]>([]), [coverages, setCoverages] = useState<string[]>([]), [supersedes, setSupersedes] = useState('')
  const listRequest = useRef<AbortController | undefined>(undefined), reviewRequest = useRef<AbortController | undefined>(undefined)
  const choices = rows.flatMap(row => row.snapshots.flatMap(snapshot => snapshot.questions.map(question => ({
    key: [row.id, snapshot.id, question.id].join(':'), evaluation: row.id, snapshot: snapshot.id, question,
    source: row.source_edit, status: row.status,
  }))))
  const chosen = choices.find(item => item.key === selection)
  function invalidate() { reviewRequest.current?.abort(); setReview(undefined); setReviewing(false); setError(''); onChange(undefined); onProtectionChange(false) }
  useEffect(() => {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller
    reviewRequest.current?.abort(); setReview(undefined); setOptions(undefined); setOrders([]); setCoverages([]); setSupersedes('')
    setSelection(''); setRows([]); setLoading(true); setError(''); setReviewing(false); onChange(undefined); onProtectionChange(false)
    void getTemporalDisclosures(worldId, subject, 0, controller.signal).then(page => {
      if (!controller.signal.aborted) { setRows(page.assessments); setMore(page.more); setOffset(page.next_offset) }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load saved assessments.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); reviewRequest.current?.abort() }
  }, [worldId, subject, onChange, onProtectionChange])
  useEffect(() => {
    onChange(review && chosen ? { source_kind: 'temporal_assessment', source_id: chosen.evaluation,
      temporal_snapshot_id: chosen.snapshot, temporal_question_id: chosen.question.id,
      disclosed_order_ids: orders, disclosed_coverage_ids: coverages, disclosure_digest: review.digest, supersedes: supersedes || null } : undefined)
    onProtectionChange(Boolean(review?.requires_author_only))
  }, [review, selection, rows, orders, coverages, supersedes, onChange, onProtectionChange])
  async function loadMore() {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller; setLoading(true); setError('')
    try {
      const page = await getTemporalDisclosures(worldId, subject, offset, controller.signal)
      if (!controller.signal.aborted) { setRows(current => [...current, ...page.assessments]); setMore(page.more); setOffset(page.next_offset) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load more assessments.') }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }
  async function inspect() {
    if (!chosen) return
    const controller = new AbortController()
    reviewRequest.current?.abort(); reviewRequest.current = controller; setReviewing(true); setReview(undefined); setError('')
    try {
      const next = await previewTemporalDisclosure(worldId, token, chosen.evaluation, chosen.snapshot, chosen.question.id, orders, coverages, controller.signal)
      if (!controller.signal.aborted) { setReview(next); setOptions(next.support_options) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not review the temporal assessment.') }
    finally { if (!controller.signal.aborted) setReviewing(false) }
  }
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'
  const eventName = (id: string | null) => options?.occurrences.find(item => item.id === id)?.name ?? 'Recorded occurrence'
  const previous = lessons.filter(item => item.kind === 'temporal_assessment' && chosen && item.assessment
    && item.assessment.subject.id === chosen.question.subject.id && item.assessment.field === chosen.question.field
    && item.assessment.qualifier_id === chosen.question.qualifier_id && item.assessment.member_value === chosen.question.member_value
    && item.assessment.query.id === chosen.question.query.id)
  function toggle(identity: string, selected: string[], change: (value: string[]) => void) {
    invalidate(); change(selected.includes(identity) ? selected.filter(item => item !== identity) : [...selected, identity])
  }
  return <fieldset><legend>Temporal state assessment</legend>
    <p>Choose an exact saved state question. Its conclusion will be copied as a lesson with a separate learning time.</p>
    <label className="field">Assessment subject<select value={subject} onChange={event => setSubject(event.currentTarget.value)}>
      {entries.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    <label className="field">Saved state question<select required value={selection} disabled={loading} onChange={event => {
      invalidate(); setOptions(undefined); setOrders([]); setCoverages([]); setSupersedes(''); setSelection(event.currentTarget.value)
    }}><option value="">{loading ? 'Loading assessments…' : 'Choose a captured question'}</option>
      {choices.map(item => <option key={item.key} value={item.key}>
        {temporalFieldLabel(item.question.field, item.question.subject.id, entries, fields)} · {item.question.query.name}
        {' · Saved source '}{item.source}{' · '}{item.status}{' · '}{item.evaluation.slice(0, 8)}</option>)}</select></label>
    {more && <button type="button" className="button secondary" disabled={loading} onClick={() => void loadMore()}>Load more assessments</button>}
    {options && <fieldset className="wiki-temporal-support"><legend>Supporting evidence to disclose</legend>
      <p>No supporting evidence is selected automatically. Changing a selection requires another disclosure review.</p>
      {options.orders.map(row => <label key={row.id}><input type="checkbox" checked={orders.includes(row.id)}
        disabled={!orders.includes(row.id) && orders.length >= 32} onChange={() => toggle(row.id, orders, setOrders)} />
        {eventName(row.before_id)} before {eventName(row.after_id)} · Source {name(row.source_id)}</label>)}
      {options.coverages.map(row => <label key={row.id}><input type="checkbox" checked={coverages.includes(row.id)}
        disabled={!coverages.includes(row.id) && coverages.length >= 32} onChange={() => toggle(row.id, coverages, setCoverages)} />
        Complete producer history · {name(row.entry_id)} · {temporalFieldLabel(row.field, row.entry_id, entries, fields)}
        {row.qualifier_id && <> · {name(row.qualifier_id)}</>}
        {' · '}{row.selection === 'collection' ? 'Whole collection' : row.member_value === null ? 'This slot' : 'Member ' +
          (entries.some(item => item.id === row.member_value) ? name(String(row.member_value)) : String(row.member_value))}
        {' · From '}{row.from_tick === null ? eventName(row.from_event_id) : 'time ' + row.from_tick}
        {' through '}{row.through_tick === null ? eventName(row.through_event_id) : 'time ' + row.through_tick}
        {' · Initial state '}{row.initial_state_complete ? 'accounted for' : 'not certified'} · Source {name(row.source_id)}</label>)}
      {!options.orders.length && !options.coverages.length && <p>No ordering or coverage records were captured for selection.</p>}
    </fieldset>}
    <button type="button" className="button secondary" disabled={!chosen || loading || reviewing} onClick={() => void inspect()}>
      {reviewing ? 'Reviewing disclosure…' : 'Review temporal disclosure'}</button>
    {review && <section aria-label="Temporal disclosure review"><h4>What this lesson will disclose</h4>
      <TemporalConclusion assessment={review.disclosure.assessment} entries={entries} fields={fields} />
      <p>{review.disclosure.orders.length} ordering records and {review.disclosure.coverages.length} coverage records selected.</p>
      <TemporalEvidence {...review.disclosure} entries={entries} fields={fields} />
      <p>This exact occurrence conclusion does not supply a date, undisclosed supporting facts or conclusions at other times.</p>
      {review.requires_author_only && <p>This selection includes protected identities. Mark the lesson Author only to save it.</p>}
      <label className="field">Replaces earlier temporal assessment<select value={supersedes} onChange={event => setSupersedes(event.currentTarget.value)}>
        <option value="">Keep as independent evidence</option>{previous.map(item => <option key={item.id} value={item.id}>
          {item.assessment?.state} · learned at {item.learned_at}{item.author_only ? ' · Author only' : ''}</option>)}</select></label>
    </section>}
    {error && <p role="alert">{error}</p>}
  </fieldset>
}
