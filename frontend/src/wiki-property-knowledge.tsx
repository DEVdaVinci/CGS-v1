import { useEffect, useRef, useState } from 'react'
import { getDisclosureProperties, previewPropertyReading, type WikiDisclosureProperty, type WikiEntry, type WikiPropertyReadingDisclosure } from './wiki-api'

export type PropertyLessonFields = { source_kind: 'property_value'; source_id: string; about_tick: number; disclosure_digest: string }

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
