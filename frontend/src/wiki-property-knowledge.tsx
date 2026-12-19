import { useEffect, useRef, useState } from 'react'
import { getDisclosureProperties, previewPropertyReading, previewEffectiveProperty, type EffectivePropertyDisclosure,
  type WikiDisclosureProperty, type WikiEntry, type WikiPropertyReadingDisclosure, type WikiRuleRevision } from './wiki-api'

export type PropertyLessonFields = { source_kind: 'property_value'; source_id: string; about_tick: number; disclosure_digest: string }
export type EffectivePropertyLessonFields = { source_kind: 'effective_property_assessment'; source_id: string;
  property_subject_id: string; about_tick: number; disclosure_digest: string }

export function EffectivePropertyFields({ worldId, token, observer, entries, declarations, at, sourceEdit, onChange, onProtectionChange }: {
  worldId: string; token: string; observer: string; entries: WikiEntry[]; declarations: WikiRuleRevision[]; at: number; sourceEdit: number;
  onChange: (fields: EffectivePropertyLessonFields | undefined) => void; onProtectionChange: (value: boolean) => void
}) {
  const [subject, setSubject] = useState(observer)
  const [property, setProperty] = useState('')
  const [tick, setTick] = useState(String(at))
  const [review, setReview] = useState<EffectivePropertyDisclosure>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => active.current?.abort(), [sourceEdit])
  useEffect(() => {
    const assessment = review?.source_edit === sourceEdit ? review : undefined
    onChange(assessment ? { source_kind: 'effective_property_assessment', source_id: property,
      property_subject_id: subject, about_tick: Number(tick), disclosure_digest: assessment.digest } : undefined)
    onProtectionChange(Boolean(assessment?.requires_author_only))
  }, [review, property, subject, tick, sourceEdit, onChange, onProtectionChange])
  function invalidate() {
    active.current?.abort()
    setReview(undefined); setBusy(false); setError('')
    onChange(undefined); onProtectionChange(false)
  }
  async function inspect() {
    invalidate()
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    try {
      const result = await previewEffectiveProperty(worldId, token, subject, property, Number(tick), sourceEdit, controller.signal)
      if (!controller.signal.aborted) setReview(result)
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not assess the effective property.')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Recorded entry'
  const selected = review?.source_edit === sourceEdit ? review.assessment : undefined
  const properties = [...new Set(declarations.filter(row => row.definition.purpose === 'property'
    && row.definition.format_version === 5).map(row => row.definition.entry))]
  return <fieldset><legend>Effective property assessment</legend>
    <label className="field">Assessment subject<select value={subject} onChange={event => { invalidate(); setSubject(event.currentTarget.value) }}>
      {entries.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
    </select></label>
    <label className="field">Assessed property<select required value={property} onChange={event => { invalidate(); setProperty(event.currentTarget.value) }}>
      <option value="">Choose a property</option>{properties.map(id => <option key={id} value={id}>{name(id)}</option>)}
    </select></label>
    <label className="field">Assessment time<input type="number" min="0" max={Number.MAX_SAFE_INTEGER} required value={tick}
      onChange={event => { invalidate(); setTick(event.currentTarget.value) }} /></label>
    <button type="button" className="button secondary" disabled={!property || busy || tick === '' || !Number.isSafeInteger(Number(tick)) || Number(tick) < 0}
      onClick={() => void inspect()}>{busy ? 'Assessing…' : 'Review effective property'}</button>
    {selected && <section aria-label="Reviewed effective property"><h4>Effective property at time {selected.about_tick}</h4>
      <p>{name(selected.subject.id)} · {name(selected.property)} · {selected.value?.decimal ?? selected.state}</p>
      <p>The lesson shares this conclusion for the specified time. Its supporting records stay private.</p>
      {review?.requires_author_only && <p>The subject or property requires an author-only lesson.</p>}
    </section>}
    {error && <p role="alert">{error}</p>}
  </fieldset>
}

export function PropertyReadingFields({ worldId, token, observer, entries, at, onChange, onProtectionChange }: {
  worldId: string; token: string; observer: string; entries: WikiEntry[]; at: number;
  onChange: (fields: PropertyLessonFields | undefined) => void; onProtectionChange: (value: boolean) => void
}) {
  const [subject, setSubject] = useState(observer), [identity, setIdentity] = useState(''), [tick, setTick] = useState(String(at))
  const [rows, setRows] = useState<WikiDisclosureProperty[]>([]), [more, setMore] = useState(false), [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(false), [reviewing, setReviewing] = useState(false), [error, setError] = useState('')
  const [review, setReview] = useState<WikiPropertyReadingDisclosure>()
  const listRequest = useRef<AbortController | undefined>(undefined), reviewRequest = useRef<AbortController | undefined>(undefined)
  function invalidate() { reviewRequest.current?.abort(); setReview(undefined); setReviewing(false); setError(''); onChange(undefined); onProtectionChange(false) }
  useEffect(() => {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller
    reviewRequest.current?.abort(); setReview(undefined); setIdentity(''); setRows([]); setLoading(true); setError(''); setReviewing(false)
    onChange(undefined); onProtectionChange(false)
    void getDisclosureProperties(worldId, subject, 0, controller.signal).then(page => {
      if (!controller.signal.aborted) { setRows(page.readings); setMore(page.more); setOffset(page.next_offset) }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load property records.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); reviewRequest.current?.abort() }
  }, [worldId, subject, onChange, onProtectionChange])
  useEffect(() => {
    onChange(review ? { source_kind: 'property_value', source_id: identity, about_tick: Number(tick), disclosure_digest: review.digest } : undefined)
    onProtectionChange(Boolean(review?.requires_author_only))
  }, [review, identity, tick, onChange, onProtectionChange])
  useEffect(() => () => { listRequest.current?.abort(); reviewRequest.current?.abort() }, [])
  async function loadMore() {
    const controller = new AbortController()
    listRequest.current?.abort(); listRequest.current = controller; setLoading(true); setError('')
    try {
      const page = await getDisclosureProperties(worldId, subject, offset, controller.signal)
      if (!controller.signal.aborted) { setRows(current => [...current, ...page.readings]); setMore(page.more); setOffset(page.next_offset) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load more records.') }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }
  async function inspect() {
    const controller = new AbortController()
    reviewRequest.current?.abort(); reviewRequest.current = controller; setReview(undefined); setReviewing(true); setError('')
    try {
      const next = await previewPropertyReading(worldId, token, identity, Number(tick), controller.signal)
      if (!controller.signal.aborted) setReview(next)
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not review the point reading.') }
    finally { if (!controller.signal.aborted) setReviewing(false) }
  }
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Recorded entry'
  return <fieldset><legend>Dated property reading</legend>
    <label className="field">Reading subject<select value={subject} onChange={event => { invalidate(); setSubject(event.currentTarget.value) }}>
      {entries.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
    </select></label>
    <label className="field">Property record<select required value={identity} disabled={loading} onChange={event => { invalidate(); setIdentity(event.currentTarget.value) }}>
      <option value="">{loading ? 'Loading records…' : 'Choose the exact property record'}</option>
      {rows.map(row => <option key={row.id} value={row.id}>{row.name} · from {row.from_tick}{row.until_tick === null ? '' : ' until ' + row.until_tick}{row.superseded ? ' · superseded' : ''}{row.author_only ? ' · protected record' : ''} · {row.id.slice(0, 8)}</option>)}
    </select></label>
    {more && <button type="button" className="button secondary" disabled={loading} onClick={() => void loadMore()}>More property records</button>}
    <label className="field">Reading time<input type="number" min="0" max="9007199254740991" required value={tick} onChange={event => { invalidate(); setTick(event.currentTarget.value) }} /></label>
    <button type="button" className="button secondary" disabled={!identity || loading || reviewing || tick === ''} onClick={() => void inspect()}>Review property reading</button>
    {reviewing && <p role="status">Reviewing the exact point reading…</p>}
    {review && <section aria-label="Review exact property reading"><h4>Review exact property reading</h4>
      <p>{name(review.disclosure.subject.id)} · {name(review.disclosure.property)} · reading at {review.disclosure.about_tick}</p>
      <p>Captured {review.disclosure.value.decimal} {name(review.disclosure.value.unit!) === 'Recorded entry' ? review.disclosure.value.unit : name(review.disclosure.value.unit!)}</p>
      <p>This records the disclosed value at that time. Later canonical corrections do not rewrite it.</p>
      {review.requires_author_only && <p>This protected record requires an author-only lesson.</p>}
    </section>}
    {error && <p role="alert">{error}</p>}
  </fieldset>
}
