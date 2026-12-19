import { useState } from 'react'
import { isWikiActor, type SignalTransport, type WikiArticle, type WikiCommand, type WikiEntry, type WikiField, type WikiValue } from './wiki-api'
import { EntryPicker, formatFieldValue, QualifierInput, readValue, TimeInput, ValueInput } from './wiki-forms'

export function SignalHistory({ article, entries, fields, at, busy, onSave, href }: {
  article: WikiArticle; entries: WikiEntry[]; fields: WikiField[]; at: number | null; busy: boolean
  onSave?: (command: WikiCommand) => void; href: (id: string) => string
}) {
  const [kind, setKind] = useState<'assertion' | 'claim' | 'sample'>('assertion')
  const [fieldKey, setFieldKey] = useState('')
  const field = fields.find(item => item.key === fieldKey)
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? id
  const describe = (row: { field: string; value: WikiValue; unit?: string | null; qualifier_id?: string | null }) => {
    const descriptor = fields.find(item => item.key === row.field)
    const value = descriptor?.target_kinds.length ? name(String(row.value)) : formatFieldValue(descriptor, row.value)
    return [descriptor?.label, row.qualifier_id && name(row.qualifier_id), value, row.unit].filter(item => item != null).join(' · ')
  }
  if (!article.signals) return null
  const { captures, links } = article.signals
  return <section className="wiki-block" aria-label="Sensor history">
    <h2>Sensor history</h2>
    {onSave && <details><summary>Capture a sensor reading</summary>
      <p>Capture saves evidence. Only an explicit delivery teaches a viewer.</p>
      <form className="wiki-form" aria-label="Capture a sensor reading" onSubmit={event => {
        event.preventDefault()
        const data = new FormData(event.currentTarget)
        onSave({ op: 'capture_signal', sensor_id: String(data.get('sensor')), about_tick: Number(data.get('about')),
          source_kind: kind, source_id: String(data.get('source')),
          ...(kind === 'sample' && field ? { sample: { entry_id: article.entry.id, field: field.key,
            qualifier_id: data.get('qualifier') ? String(data.get('qualifier')) : undefined,
            value: readValue(data.get('value'), field), author_only: data.has('private') } } : {}) })
      }}>
        <EntryPicker label="Recording sensor" name="sensor" entries={entries} />
        <TimeInput label="Capture time" name="about" day={at} />
        <label className="field">Reading source<select value={kind} onChange={event => setKind(event.currentTarget.value as typeof kind)}>
          <option value="assertion">Recorded fact</option><option value="claim">Claim</option><option value="sample">Attributed sample</option>
        </select></label>
        {kind === 'sample' ? <>
          <p>This reading stays separate from canonical facts.</p>
          <EntryPicker key="citation" name="source" label="Sample source" entries={entries.filter(entry => entry.kind === 'source')} />
          <label className="field">Sample field<select required value={fieldKey} onChange={event => setFieldKey(event.currentTarget.value)}>
            <option value="">Choose a field</option>
            {fields.filter(item => item.kinds.includes(article.entry.kind)).map(item => <option key={item.key} value={item.key}>{item.label}</option>)}
          </select></label>
          {field && <div key={field.key}>
            <QualifierInput field={field} entries={entries} name="qualifier" />
            <ValueInput field={field} entries={entries} entryId={article.entry.id} name="value" label="Sample value" />
          </div>}
          <label><input type="checkbox" name="private" /> Author only</label>
        </> : <label className="field">Captured record<select key={kind} required name="source" defaultValue="">
          <option value="">Choose a record</option>
          {kind === 'assertion' ? article.assertions?.map(row => <option key={row.id} value={row.id}>
            {describe(row)} · from {row.declared_interval.from_tick ?? 'event'} · {row.id.slice(0, 8)}</option>)
            : article.claims?.map(row => <option key={row.id} value={row.id}>
              {describe(row)} · {row.tick ?? 'uncertain date'} · {row.id.slice(0, 8)}</option>)}
        </select></label>}
        <button className="button" disabled={busy}>Save capture</button>
      </form>
    </details>}
    {captures.map(capture => {
      const choices = links.filter(link => link.sensor_id === capture.sensor_id)
      return <article className="wiki-record" key={capture.id}>
        <div><h3>{name(capture.subject_id)} · {describe(capture)}</h3>
          <p>Captured at {capture.about_tick} by <a href={href(capture.sensor_id)}>{name(capture.sensor_id)}</a> · {capture.source_kind} · edit {capture.edit}</p>
          {capture.source_kind === 'sample' && <p>Source <a href={href(capture.source_id)}>{name(capture.source_id)}</a></p>}
          {!capture.deliveries.length && <p>Not delivered</p>}
          {capture.deliveries.map(row => <p key={row.id}>Delivered via {name(row.carrier_id)} to {name(row.recipient_id)} ·
            {' '}<a href={href(row.observer_id)}>{name(row.observer_id)}</a> learned at {row.learned_at} ·
            {' '}{row.transport === 'at_dispatch' ? 'Link required at dispatch' : 'Link required through receipt'}</p>)}
          {capture.author_only ? <p>Protected evidence · author only</p> : onSave && (choices.length ? <details>
            <summary>Record delivery</summary>
            <form className="wiki-form" aria-label="Record delivery" onSubmit={event => {
              event.preventDefault()
              const data = new FormData(event.currentTarget)
              onSave({ op: 'deliver_signal', capture_id: capture.id, link_id: String(data.get('link')),
                observer_id: String(data.get('viewer')), learned_at: Number(data.get('learned')), transport: data.get('policy') as SignalTransport })
            }}>
              <label className="field">Directed link<select required name="link" defaultValue="">
                <option value="">Choose a link</option>{choices.map(row => <option key={row.id} value={row.id}>
                  {name(row.carrier_id)} → {name(row.recipient_id)} · from {row.from_tick ?? 'event'}{row.until_tick === null ? '' : ' until ' + row.until_tick}
                </option>)}
              </select></label>
              <label className="field">Transport rule<select name="policy" required defaultValue="">
                <option value="">Choose when the link is required</option><option value="at_dispatch">At dispatch only</option>
                <option value="through_receipt">Through receipt</option>
              </select></label>
              <EntryPicker label="Authorized viewer" entries={entries.filter(isWikiActor)} name="viewer" />
              <TimeInput label="Viewer learning time" name="learned" day={at ?? capture.about_tick} />
              <p>The viewer receives this dated reading. Sensor and link details stay private.</p>
              <button className="button" disabled={busy}>Deliver reading</button>
            </form>
          </details> : <p>Record a Signal recipient fact on the sensor with a relationship as the carrier.</p>)}
        </div>
      </article>
    })}
  </section>
}
