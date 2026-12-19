
import { useEffect, useRef, useState } from 'react'
import { checkNamedPositionLesson, getArtifactKnowledge, isWikiActor, reviewNamedPositionLesson,
  type WikiActorNamedPosition, type WikiArtifactKnowledge, type WikiCommand, type WikiEntry, type WikiField,
  type WikiPositionDisclosure } from './wiki-api'
import { TemporalConclusion, TemporalEvidence } from './wiki-temporal-knowledge'

export function PositionLessonForm({ worldId, token, workId, entries, fields, busy, onSave, onClose }: {
  worldId: string; token: string; workId: string; entries: WikiEntry[]; fields: WikiField[]; busy: boolean
  onSave: (command: WikiCommand) => void; onClose: () => void
}) {
  const [actor, setActor] = useState(''), [orders, setOrders] = useState<string[]>([]), [coverages, setCoverages] = useState<string[]>([])
  const [review, setReview] = useState<WikiPositionDisclosure>(), [options, setOptions] = useState<WikiPositionDisclosure['support_options']>()
  const [loading, setLoading] = useState(false), [error, setError] = useState(''), [confirmed, setConfirmed] = useState(false)
  const [lessons, setLessons] = useState<WikiArtifactKnowledge[]>([]), [replaces, setReplaces] = useState('')
  const controller = useRef<AbortController | undefined>(undefined)

  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => {
    if (!actor) return
    const actorRequest = new AbortController()
    void getArtifactKnowledge(worldId, actor, null, undefined, 0, actorRequest.signal)
      .then(data => { if (!actorRequest.signal.aborted) setLessons(data.lessons) })
      .catch(() => { if (!actorRequest.signal.aborted) setLessons([]) })
    return () => actorRequest.abort()
  }, [actor, worldId])

  async function inspect() {
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    setLoading(true); setReview(undefined); setError(''); setConfirmed(false)
    try {
      const result = await reviewNamedPositionLesson(worldId, token, workId, orders, coverages, current.signal)
      if (!current.signal.aborted) { setReview(result); setOptions(result.support_options) }
    } catch (failure) {
      if (!current.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not review this captured position.')
    } finally {
      if (!current.signal.aborted) setLoading(false)
    }
  }
  const toggle = (id: string, selected: string[], change: (value: string[]) => void) => {
    controller.current?.abort(); setLoading(false); setReview(undefined); setConfirmed(false)
    change(selected.includes(id) ? selected.filter(value => value !== id) : [...selected, id])
  }
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Recorded entry'
  const boundary = (time: number | null, id: string | null, stepId?: string | null) => {
    if (time !== null) return 'time ' + time
    const event = options?.occurrences.find(occurrence => occurrence.id === id)?.name ?? 'Recorded occurrence'
    const step = options?.positions.find(position => position.event_id === id && position.step_id === stepId)
    return step ? event + ' · ' + step.name : event
  }
  const current = review?.disclosure.assessment
  const previous = lessons.filter(item => item.assessment && current && item.assessment.query.step_id === current.query.step_id
    && item.assessment.query.id === current.query.id && item.assessment.subject.id === current.subject.id
    && item.assessment.field === current.field && item.assessment.qualifier_id === current.qualifier_id
    && JSON.stringify(item.assessment.member_value) === JSON.stringify(current.member_value))

  return <form className="wiki-form" aria-label="Review named position lesson" onSubmit={event => {
    event.preventDefault()
    if (!review || !confirmed || !actor) return
    const form = new FormData(event.currentTarget)
    onSave({ op: 'record_artifact_observation', source_kind: 'named_position_assessment', observer_id: actor, source_id: workId,
      position_question: 0, disclosed_order_ids: orders, disclosed_coverage_ids: coverages, disclosure_digest: review.digest,
      supersedes: replaces || null, learned_at: Number(form.get('learned_at')), learning_source_id: null,
      learning_note: String(form.get('learning_note') ?? ''), author_only: review.requires_author_only || form.has('author_only') })
  }}>
    <h5>Review named-position lesson</h5>
    <button type="button" className="button secondary" onClick={() => void inspect()} disabled={loading || busy}>Review captured disclosure</button>
    <button type="button" className="button secondary" onClick={onClose} disabled={busy}>Close lesson review</button>
    {options && <fieldset disabled={busy || loading}>
      <legend>Optional captured support</legend>
      {options.orders.map(row => <label key={row.id}><input type="checkbox" checked={orders.includes(row.id)}
        onChange={() => toggle(row.id, orders, setOrders)} />{boundary(null, row.before_id)} before {boundary(null, row.after_id)} · {name(row.source_id)}</label>)}
      {options.coverages.map(row => <label key={row.id}><input type="checkbox" checked={coverages.includes(row.id)}
        onChange={() => toggle(row.id, coverages, setCoverages)} />Complete history · {name(row.entry_id)} · {row.field}
        {' · From '}{boundary(row.from_tick, row.from_event_id, row.from_step_id)}
        {' through '}{boundary(row.through_tick, row.through_event_id, row.through_step_id)} · {name(row.source_id)}</label>)}
      {!options.orders.length && !options.coverages.length && <p>No supporting records available.</p>}
    </fieldset>}
    {review && <section aria-label="Reviewed named position">
      <TemporalConclusion assessment={review.disclosure.assessment} entries={entries} fields={fields} />
      <TemporalEvidence {...review.disclosure} entries={entries} fields={fields} />
      <label className="field">Actor<select required value={actor} onChange={event => {
        setActor(event.currentTarget.value); setLessons([]); setReplaces('')
      }}><option value="">Choose an actor</option>{entries.filter(isWikiActor).map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
      <label className="field">Learned at time<input name="learned_at" type="number" min="0" max="9007199254740991" required /></label>
      <label className="field">How they learned it<input name="learning_note" maxLength={500} /></label>
      {previous.length > 0 && <label className="field">Replaces lesson<select value={replaces} onChange={event => setReplaces(event.currentTarget.value)}>
        <option value="">Keep as an independent lesson</option>
        {previous.map(item => <option key={item.id} value={item.id}>Learned at time {item.learned_at} · {item.learning_note || 'Recorded conclusion'}</option>)}
      </select></label>}
      <div className="wiki-repair-actions">
        <label><input type="checkbox" name="author_only" key={String(review.requires_author_only)}
          defaultChecked={review.requires_author_only} disabled={review.requires_author_only} />Author only</label>
        <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.currentTarget.checked)} />Teach this reviewed conclusion</label>
        <button type="submit" className="button primary" disabled={busy || loading || !confirmed}>Save position lesson</button>
      </div>
    </section>}
    {error && <p role="alert">{error}</p>}
  </form>
}

export function ActorPositionLesson({ worldId, actor, learnedBy, lesson, entries, fields }: {
  worldId: string; actor: string; learnedBy: number; lesson: WikiArtifactKnowledge; entries: WikiEntry[]; fields: WikiField[]
}) {
  const [time, setTime] = useState(String(learnedBy)), [loading, setLoading] = useState(false)
  const [result, setResult] = useState<WikiActorNamedPosition>(), [error, setError] = useState('')
  const request = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => request.current?.abort(), [])

  return <form className="wiki-form" aria-label="Check taught position" onSubmit={async event => {
    event.preventDefault()
    request.current?.abort()
    const current = new AbortController()
    request.current = current
    setLoading(true); setError(''); setResult(undefined)
    try {
      const reply = await checkNamedPositionLesson(worldId, actor, lesson.id, Number(time), current.signal)
      if (!current.signal.aborted) setResult(reply)
    } catch (failure) {
      if (!current.signal.aborted) setError(failure instanceof Error ? failure.message : 'This lesson is unavailable at the selected learning time.')
    } finally {
      if (!current.signal.aborted) setLoading(false)
    }
  }}>
    <label className="field">Knowledge as of time<input type="number" min="0" max="9007199254740991" required value={time}
      onChange={event => {
        request.current?.abort()
        setLoading(false); setTime(event.currentTarget.value); setResult(undefined); setError('')
      }} /></label>
    <button type="submit" className="button secondary" disabled={loading}>Check taught position</button>
    {error && <p role="alert">{error}</p>}
    {result && <section aria-label="Permitted named position result">
      <TemporalConclusion assessment={result.assessment} entries={entries} fields={fields} />
      {result.coverage === 'partial' && <p role="status">More applicable lessons exist than this check could review.</p>}
      {result.evidence.length > 0 && <ul>{result.evidence.map(item =>
        <li key={item.id}><a className="wiki-reference" href={'#wiki-record-' + item.id}>View permitted lesson</a></li>)}</ul>}
    </section>}
  </form>
}
