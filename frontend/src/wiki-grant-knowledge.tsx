import { useEffect, useRef, useState } from 'react'
import { getDisclosureGrants, isWikiActor, previewGrantDisclosure, type WikiArtifactKnowledge, type WikiDisclosureGrant,
  type WikiEntry, type WikiGrantDisclosure } from './wiki-api'

export type GrantLessonFields = { source_kind: 'grant_assessment'; source_id: string; assessment_tick: number;
  disclosure_digest: string; supersedes: string | null }

export const assessmentStatus = (status?: string) => status === 'outside' ? 'no applicable requirement recorded' : status ?? 'unresolved'
export function assessmentExplanation(reason?: string) {
  return ({ GRANT_NOT_YET_EFFECTIVE: 'The grant has not yet taken effect at this assessment time.',
    ACCESS_ENDED: 'Access has ended at this assessment time.', GRANT_ASSESSMENT_FAILED: 'The recorded qualification assessment failed.',
    GRANT_ASSESSMENT_UNRESOLVED: 'The recorded qualification assessment is unresolved.',
    GRANT_ASSESSMENT_PASSED: 'The recorded qualification assessment permits this dated check.' } as Record<string, string>)[reason ?? ''] ?? ''
}

export function GrantAssessmentFields({ worldId, token, observer, entries, lessons, at, onChange }: {
  worldId: string; token: string; observer: string; entries: WikiEntry[]; lessons: WikiArtifactKnowledge[]; at: number;
  onChange: (fields: GrantLessonFields | undefined) => void
}) {
  const [holder, setHolder] = useState(observer), [grant, setGrant] = useState(''), [tick, setTick] = useState(String(at))
  const [grants, setGrants] = useState<WikiDisclosureGrant[]>([]), [more, setMore] = useState(false), [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(false), [error, setError] = useState(''), [review, setReview] = useState<WikiGrantDisclosure>()
  const [reviewing, setReviewing] = useState(false), [supersedes, setSupersedes] = useState('')
  const listRequest = useRef<AbortController | undefined>(undefined), reviewRequest = useRef<AbortController | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller
    setLoading(true); setError(''); setGrant(''); setGrants([]); setReview(undefined); setSupersedes('')
    void getDisclosureGrants(worldId, holder, 0, controller.signal).then(page => {
      if (!controller.signal.aborted) { setGrants(page.grants); setMore(page.more); setOffset(page.next_offset) }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load grants.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); reviewRequest.current?.abort() }
  }, [worldId, holder])
  useEffect(() => {
    onChange(review ? { source_kind: 'grant_assessment', source_id: grant, assessment_tick: Number(tick),
      disclosure_digest: review.digest, supersedes: supersedes || null } : undefined)
  }, [review, grant, tick, supersedes, onChange])
  useEffect(() => () => { listRequest.current?.abort(); reviewRequest.current?.abort() }, [])
  function invalidate() { reviewRequest.current?.abort(); setReview(undefined); setReviewing(false); setSupersedes(''); setError(''); onChange(undefined) }
  async function loadMore() {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller
    setLoading(true); setError('')
    try {
      const page = await getDisclosureGrants(worldId, holder, offset, controller.signal)
      if (!controller.signal.aborted) { setGrants(current => [...current, ...page.grants]); setMore(page.more); setOffset(page.next_offset) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load more grants.') }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }
  async function inspect() {
    const controller = new AbortController()
    reviewRequest.current?.abort(); reviewRequest.current = controller
    setReviewing(true); setError(''); setReview(undefined)
    try {
      const next = await previewGrantDisclosure(worldId, token, grant, Number(tick), controller.signal)
      if (!controller.signal.aborted) setReview(next)
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not review the assessment.') }
    finally { if (!controller.signal.aborted) setReviewing(false) }
  }
  const previous = lessons.filter(item => item.kind === 'grant_assessment' && item.grant === grant && item.assessment_tick === Number(tick))
  return <fieldset><legend>Grant and dated assessment</legend>
    <p>Review the grant and qualification conclusion being disclosed. Supporting private facts and awards stay undisclosed.</p>
    <label className="field">Grant holder<select value={holder} onChange={event => { invalidate(); setHolder(event.currentTarget.value) }}>
      {entries.filter(isWikiActor).map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
    <label className="field">Grant to disclose<select required value={grant} disabled={loading} onChange={event => { invalidate(); setGrant(event.currentTarget.value) }}>
      <option value="">{loading ? 'Loading grants…' : 'Choose a grant'}</option>{grants.map(item => <option key={item.id} value={item.id}>
        {item.ability_name} · acquired at {item.acquired_at}{item.ended_at === null ? '' : ` · ended at ${item.ended_at}`}</option>)}</select></label>
    {more && <button type="button" className="button secondary" disabled={loading} onClick={() => void loadMore()}>Load more grants</button>}
    <label className="field">Assessment time<input type="number" required min="0" max={Number.MAX_SAFE_INTEGER} value={tick}
      onChange={event => { invalidate(); setTick(event.currentTarget.value) }} /></label>
    <button type="button" className="button secondary" disabled={!grant || loading || reviewing || tick === '' || !Number.isSafeInteger(Number(tick)) || Number(tick) < 0}
      onClick={() => void inspect()}>{reviewing ? 'Reviewing assessment…' : 'Review disclosure'}</button>
    {review && <section aria-label="Grant disclosure review"><h4>What this lesson will disclose</h4>
      <p>{grants.find(item => item.id === grant)?.ability_name} · acquired at {review.disclosure.acquired_at}
        {review.disclosure.ended_at === null ? '' : ` · ended at ${review.disclosure.ended_at}`}</p>
      <p>Assessment at time {review.disclosure.assessment_tick}: {review.disclosure.status}.</p>
      <p>Acquisition: {assessmentStatus(review.disclosure.acquisition)}. Continuing eligibility: {assessmentStatus(review.disclosure.retention)}.</p>
      <p>{assessmentExplanation(review.disclosure.reason)}</p>
      <p>This dated conclusion does not disclose its private supporting evidence or establish qualification at other times.</p>
      <label className="field">Replaces earlier assessment<select value={supersedes} onChange={event => setSupersedes(event.currentTarget.value)}>
        <option value="">Keep as independent evidence</option>{previous.map(item => <option key={item.id} value={item.id}>
          {item.status} · learned at {item.learned_at}{item.author_only ? ' · Author only' : ''}</option>)}</select></label>
    </section>}
    {error && <p role="alert">{error}</p>}
  </fieldset>
}
