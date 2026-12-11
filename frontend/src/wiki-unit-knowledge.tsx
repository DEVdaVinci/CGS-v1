import { useEffect, useRef, useState } from 'react'
import { ApiError } from './api'
import {
  checkOrderedRate, reviewOrderedRate,
  type WikiArtifactKnowledge, type WikiEntry, type WikiOrderedRateResult, type WikiOrderedRateReview, type WikiUnitRate,
} from './wiki-api'
import { useUnitHistory, type UnitWorkspace } from './wiki-unit-history'

export type UnitRateLessonFields = { source_id: string; unit_position_lesson_id?: string; disclosure_digest?: string }

type LessonScope = { actorId: string; token: string; lessons: WikiArtifactKnowledge[] }
type Selection = {
  onChange: (fields?: UnitRateLessonFields) => void
  onProtectionChange: (protectedLesson: boolean) => void
}
type AuthorScope = LessonScope & { learnedAt: string; authorOnly: boolean }

const numericRate = (rate: WikiUnitRate) => rate.effective.from.kind === 'tick'
  && (rate.effective.until === null || rate.effective.until.kind === 'tick')
const orderedRate = (rate: WikiUnitRate) => rate.effective.from.kind === 'event_step' || rate.effective.until?.kind === 'event_step'
const clock = (item: string) => item !== '' && Number.isSafeInteger(Number(item)) && Number(item) >= 0
const positionLessons = (lessons: WikiArtifactKnowledge[], through: string) => clock(through)
  ? lessons.filter(lesson => lesson.kind === 'temporal_assessment' && lesson.profile === 'cgs.captured-temporal-state-lesson.v2'
    && !lesson.author_only && lesson.learned_at <= Number(through))
  : []
function positionLessonLabel(item: WikiArtifactKnowledge) {
  const query = item.assessment?.query
  const step = query && 'step_name' in query && typeof query.step_name === 'string' ? ' · ' + query.step_name : ''
  return (query?.name ?? 'Named occurrence position') + step + ' · learned at ' + item.learned_at
}

function OrderedRateReview({ workspace, rate, actorId, token, lessons, learnedAt, authorOnly, onChange }: AuthorScope & {
  workspace: UnitWorkspace; rate: WikiUnitRate; onChange: Selection['onChange']
}) {
  const [chosen, setChosen] = useState('')
  const [review, setReview] = useState<WikiOrderedRateReview>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const request = useRef<AbortController | undefined>(undefined)
  const positions = positionLessons(lessons, learnedAt)
  useEffect(() => {
    request.current?.abort()
    setReview(undefined); setError(''); setBusy(false); onChange(undefined)
    return () => request.current?.abort()
  }, [chosen, learnedAt, authorOnly, workspace.sourceEdit, rate.id, onChange])

  async function inspect() {
    if (!positions.some(lesson => lesson.id === chosen)) return
    const controller = new AbortController()
    request.current?.abort()
    request.current = controller
    setBusy(true); setError('')
    try {
      const prepared = await reviewOrderedRate(workspace.worldId, actorId, token, {
        source_id: rate.id, unit_position_lesson_id: chosen, learned_at: Number(learnedAt),
        author_only: authorOnly, expected_edit: workspace.sourceEdit,
      }, controller.signal)
      if (controller.signal.aborted) return
      if (prepared.kind !== 'ordered_unit_rate_review' || prepared.version !== 1 || prepared.position.lesson_id !== chosen) {
        throw new Error('Open a compatible review for this exact position.')
      }
      setReview(prepared)
      onChange({ source_id: rate.id, unit_position_lesson_id: chosen, disclosure_digest: prepared.digest })
    } catch (failure) {
      if (!controller.signal.aborted) {
        setReview(undefined); onChange(undefined)
        setError(failure instanceof ApiError && failure.fieldErrors.length
          ? failure.fieldErrors.map(item => item.message).join(' ')
          : failure instanceof Error ? failure.message : 'The rate cannot be established at this position.')
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return <>
    <label className="field">Taught position<select value={chosen} onChange={event => setChosen(event.currentTarget.value)}>
      <option value="">Choose a separately taught position</option>
      {positions.map(item => <option key={item.id} value={item.id}>{positionLessonLabel(item)}</option>)}
    </select></label>
    {positions.length === 0 && <p>No independently taught named position is available at this learning time.</p>}
    <button type="button" className="button secondary" disabled={busy || !positions.some(item => item.id === chosen)
      || rate.requires_author_only && !authorOnly} onClick={() => void inspect()}>Review rate at taught position</button>
    {review && <p role="status">Reviewed {review.position.event_name} · {review.position.step_name} · {review.rate.from_label} → {review.rate.to_label}
      {' · × '}{review.rate.numerator}/{review.rate.denominator}</p>}
    {error && <p role="alert">{error}</p>}
  </>
}

function RateChoices({ workspace, entryId, entries, onChange, onProtectionChange, ...scope }: Selection & AuthorScope & {
  workspace: UnitWorkspace; entryId: string; entries: WikiEntry[]
}) {
  const { history, loading, error, more } = useUnitHistory(workspace, entryId)
  const [selected, setSelected] = useState('')
  const rates = history?.rates ?? []
  const rate = rates.find(row => row.id === selected)
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'

  return <>
    <label className="field">Conversion revision<select value={selected} required disabled={loading} onChange={event => {
      const candidate = rates.find(item => item.id === event.currentTarget.value)
      setSelected(event.currentTarget.value)
      onChange(candidate && numericRate(candidate) ? { source_id: candidate.id } : undefined)
      onProtectionChange(Boolean(candidate?.requires_author_only))
    }}>
      <option value="">{loading ? 'Loading rates…' : 'Choose an exact rate revision'}</option>
      {rates.map(item => <option key={item.id} value={item.id} disabled={!numericRate(item) && !orderedRate(item)}>
        {item.from_unit.label} → {item.to_unit.label} · × {item.numerator}/{item.denominator} · {item.source_name}
        {item.replaced ? ' · superseded' : ''}{!numericRate(item) ? ' · requires a reviewed named position' : ''}
      </option>)}
    </select></label>
    {!loading && !rates.length && <p>No saved conversions from this unit article.</p>}
    {rate && <p className="wiki-field-context">
      Declaration versions {rate.from_unit.revision} and {rate.to_unit.revision}
      {rate.effective.from.kind === 'tick' && ' · Effective from ' + rate.effective.from.tick}
      {rate.effective.until?.kind === 'tick' && ' until ' + rate.effective.until.tick}
      {rate.context_ids.length > 0 && ' · ' + rate.context_ids.map(name).join(', ')}
      {rate.requires_author_only && ' · Choose Author only to record this protected rate.'}
    </p>}
    {rate && orderedRate(rate) && <OrderedRateReview key={rate.id} {...scope} workspace={workspace} rate={rate} onChange={onChange} />}
    {history?.next_rate && <button type="button" className="button secondary" disabled={loading}
      onClick={() => void more('rates')}>Load older conversion revisions</button>}
    {error && <p role="alert">{error}</p>}
  </>
}

export function UnitRateLessonPicker({ worldId, sourceEdit, entries, onChange, onProtectionChange, ...scope }: Selection & AuthorScope & {
  worldId: string; sourceEdit: number; entries: WikiEntry[]
}) {
  const [entryId, setEntryId] = useState('')
  useEffect(() => { onChange(undefined); onProtectionChange(false) }, [sourceEdit, onChange, onProtectionChange])
  return <>
    <label className="field">From unit article<select required value={entryId} onChange={event => {
      setEntryId(event.currentTarget.value)
      onChange(undefined)
      onProtectionChange(false)
    }}>
      <option value="">Choose a Resource or Trait</option>
      {entries.filter(item => item.kind === 'resource' || item.kind === 'trait').map(item => (
        <option key={item.id} value={item.id}>{item.name}</option>
      ))}
    </select></label>
    {entryId && <RateChoices key={entryId + ':' + sourceEdit} workspace={{ worldId, sourceEdit }} entryId={entryId}
      entries={entries} {...scope} onChange={onChange} onProtectionChange={onProtectionChange} />}
  </>
}

const rateStates = {
  unresolved: 'The permitted lessons do not establish a conversion at this position.',
  conflict: 'More than one independently taught conversion applies at this position.',
  unsupported: 'This conversion has no result in the exact quantity profile.',
  superseded: 'A later revision of this rate was taught by this learning time.',
}

export function OrderedRateCheck({ worldId, actorId, token, rateLesson, lessons, initialTime }: LessonScope & {
  worldId: string; rateLesson: WikiArtifactKnowledge; initialTime: number
}) {
  const [open, setOpen] = useState(false)
  const [amount, setAmount] = useState('')
  const [learned, setLearned] = useState(String(initialTime))
  const [chosen, setChosen] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<WikiOrderedRateResult>()
  const [error, setError] = useState('')
  const request = useRef<AbortController | undefined>(undefined)
  const options = positionLessons(lessons, learned)
  useEffect(() => {
    request.current?.abort()
    setResult(undefined); setError(''); setBusy(false)
    return () => request.current?.abort()
  }, [amount, learned, chosen, open])

  async function check() {
    if (!clock(learned) || !options.some(item => item.id === chosen)) return
    const controller = new AbortController()
    request.current?.abort()
    request.current = controller
    setBusy(true)
    try {
      const next = await checkOrderedRate(worldId, actorId, token, {
        amount, learned_by: Number(learned), rate_lesson_id: rateLesson.id, position_lesson_id: chosen,
      }, controller.signal)
      if (controller.signal.aborted) return
      if (next.kind !== 'actor_ordered_unit_rate' || next.version !== 1) {
        throw new Error('Open a compatible conversion check.')
      }
      setResult(next)
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'The rate check could not open.')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return <>
    <button type="button" className="button secondary" onClick={() => setOpen(!open)}>
      {open ? 'Close conversion check' : 'Check taught conversion'}
    </button>
    {open && <form aria-label="Check taught conversion" className="wiki-form" onSubmit={event => { event.preventDefault(); void check() }}>
      <label className="field">Knowledge as of time<input type="number" min="0" step="1" required value={learned}
        onChange={event => setLearned(event.currentTarget.value)} /></label>
      <label className="field">Named position<select required value={chosen} onChange={event => setChosen(event.currentTarget.value)}>
        <option value="">Choose a taught position</option>{options.map(item => (
          <option key={item.id} value={item.id}>{positionLessonLabel(item)}</option>
        ))}
      </select></label>
      <label className="field">Amount in {rateLesson.rate?.from_label}<input required inputMode="decimal"
        pattern="-?(0|[1-9][0-9]{0,49})([.][0-9]{1,50})?" value={amount} onChange={event => setAmount(event.currentTarget.value)} /></label>
      <button className="button primary" disabled={busy || !amount || !options.some(item => item.id === chosen)}>Convert amount</button>
      {result && <p role="status">{result.state === 'value'
        ? [result.amount + ' ' + result.unit_label, result.position?.event_name, result.position?.step_name].join(' · ')
        : rateStates[result.state]}</p>}
      {error && <p role="alert">{error}</p>}
    </form>}
  </>
}
