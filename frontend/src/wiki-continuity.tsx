import { useState } from 'react'
import type { WikiContinuity, WikiEntry, WikiEvent, WikiRuleRevision, WikiView } from './wiki-api'
import { useAuthorityCatalogue } from './wiki-authority'
import { Actions, type FormActions } from './wiki-forms'

const roles = { subject: 'character', derived_subject: 'character', origin: 'place', destination: 'place',
  old_body: 'embodiment', new_body: 'embodiment', source: 'source' }
const lawLabels = { identity_law: 'Does the original subject continue?', inheritance_law: 'May a distinct subject inherit access?',
  destination_law: 'Does the destination permit use?' }
const lawKeys = Object.keys(lawLabels) as (keyof typeof lawLabels)[]
const entryName = (entries: WikiEntry[], id: string) => entries.find(entry => entry.id === id)?.name ?? id
const answer = (value: boolean | null) => value === null ? 'unresolved' : value ? 'yes' : 'no'
function caption(row: WikiRuleRevision, entries: WikiEntry[]) {
  const binding = row.definition.expression.bindings.transition as { value: { value: string } }
  return entryName(entries, row.definition.entry) + ' · ' + binding.value.value + ' · ' + row.id.slice(0, 8)
}

export function ContinuityRecord({ record, entries }: { record: WikiContinuity; entries: WikiEntry[] }) {
  const name = (id: string) => entryName(entries, id)
  return <section className="wiki-block" aria-label="Subject continuity finding">
    <h4>{name(record.ability)} · {record.transition} · {record.decision.identity} identity</h4>
    <p>{name(record.bindings.origin.id)} → {name(record.bindings.destination.id)} · {record.tick === null ? 'Date unresolved' : 'time ' + record.tick}
      {' · Evidence '}{name(record.bindings.source.id)}</p>
    {[record.original_grant, record.distinct_grant].map(grant => grant && <p key={grant.id}>
      {name(grant.holder)} learned at {grant.learned_at} · acquisition {grant.acquisition === 'outside' ? 'outside rule scope' : grant.acquisition}
      {' · '}{grant.retention === 'outside' ? 'No applicable retention condition' : 'retention ' + grant.retention}
      {grant.ended_at !== null && ' · ended at ' + grant.ended_at}</p>)}
    {record.decision.alternatives.map(item => <div key={item.identity} className="wiki-block">
      <strong>{item.identity === 'continuing' ? 'Same subject' : 'Distinct subject'} · {name(item.subject)}</strong>
      {item.derived_from && <p>Derived from {name(item.derived_from)}. The original grant stays with its holder.</p>}
      <p>{item.ends_body ? 'The prior embodiment ends.' : 'The original and copy coexist.'} New embodiment at {name(item.destination)}.</p>
      <p>Direct access {answer(item.direct_access)} · inherited access {answer(item.inherited_access)}
        {' · '}{record.destination_law ? 'Destination permits use ' + answer(item.destination_permitted) : 'No destination restriction selected'}</p>
      <strong>Use at destination · {answer(item.use)}</strong>
    </div>)}
    <p>{record.register_complete ? 'Complete grant register cited from ' + name(record.bindings.register_source.id) : 'Register coverage incomplete'}</p>
    <details><summary>Governing evidence and identities</summary>
      {lawKeys.map(key => {
        const law = record[key]
        return <p key={key}>{lawLabels[key]} {law ? <>{answer(law.answer)} · {law.applicability}
          {law.reasons.includes('LAW_ADOPTION_REJECTED') && ' · Adoption rejected. The prior law remains in force.'}
          {law.reasons.includes('LAW_ADOPTION_UNRESOLVED') && ' · Adoption depends on unresolved evidence.'}
          {law.reasons.includes('LAW_POWER_NOT_YET_ISSUED') && ' · The lawmaking power had yet to be issued.'}
          <br />Governing revisions {law.governing.join(', ') || 'unresolved or outside scope'}
          <br />Reviewed revisions {law.revisions.join(', ')}</> : 'No law selected'}</p>
      })}
      <p>Earlier embodiment {record.bindings.old_body.id}<br />New embodiment {record.bindings.new_body.id}</p>
      {[record.original_grant, record.distinct_grant].map(grant => grant && <p key={grant.id}>{name(grant.holder)} · grant {grant.id}</p>)}
    </details>
  </section>
}

export function ContinuityBuilder({ worldId, view, ...actions }: FormActions & { worldId: string; view: WikiView }) {
  const [editing, setEditing] = useState(false)
  return <section className="wiki-block" aria-label="Subject continuity">
    <h2>Subject continuity</h2>
    <p>Choose which sourced feasibility laws decide identity, inheritance and use at the destination. Assess a saved question from Timeline.</p>
    {view.continuity_questions?.map(row => <p key={row.id}>{caption(row, view.entries)}</p>)}
    {view.can_edit && (editing ? <ContinuityForm worldId={worldId} view={view} {...actions} onCancel={() => setEditing(false)} />
      : <button type="button" className="button secondary" disabled={actions.busy} onClick={() => setEditing(true)}>Define continuity question</button>)}
  </section>
}

function ContinuityForm({ worldId, view, ...actions }: FormActions & { worldId: string; view: WikiView }) {
  const [transition, setTransition] = useState('relocation')
  const catalog = useAuthorityCatalogue(worldId, view.edit_counter!)
  const select = (name: string, label: string, kind: string) => <label className="field">{label}<select name={name} required>
    <option value="">Choose…</option>{view.entries.filter(row => row.kind === kind).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
  </select></label>
  return <form className="wiki-form" onSubmit={event => {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const bindings: Record<string, unknown> = { transition: { kind: 'const', value: { kind: 'text', value: transition } } }
    for (const key of lawKeys) if (data.get(key)) bindings[key] = { kind: 'const', value: { kind: 'ref', ref: { kind: 'definition_family', id: data.get(key) } } }
    actions.onSave({ op: 'save_definition_revision', version: 1, policy: 'strict', supersedes: null, definition: {
      family: crypto.randomUUID(), entry: String(data.get('ability')), purpose: 'feasibility', roles, result_domain: 'feasibility',
      registry: '00000000-0000-4000-8000-000000000022', source: [{ kind: 'source', id: data.get('source') }],
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: { kind: 'call', clause: crypto.randomUUID(), operator: 'O14.continuity', args: [], bindings },
    } })
  }}>
    {select('ability', 'Ability to assess', 'ability')}{select('source', 'Source for the transition', 'source')}
    <label className="field">Transition<select value={transition} onChange={event => setTransition(event.currentTarget.value)}>
      <option value="relocation">Destructive relocation</option><option value="restoration">Restoration</option><option value="clone">Coexisting copy</option>
    </select></label>
    <p>{transition === 'clone' ? 'A coexisting copy is distinct.' : 'A yes keeps the subject. A no creates a distinct subject. A missing or inconclusive law keeps both alternatives.'}</p>
    {lawKeys.map(key => key === 'identity_law' && transition === 'clone' ? null : <label className="field" key={key}>{lawLabels[key]}
      <select name={key}><option value="">{key === 'identity_law' ? 'Unresolved identity' : key === 'inheritance_law' ? 'No inherited route' : 'No additional restriction'}</option>
        {catalog.rows.filter(row => row.definition.format_version === 6 && row.definition.purpose === 'feasibility'
          && (key === 'destination_law' ? row.definition.roles.subject === 'place' : ['person', 'organism', 'character'].includes(row.definition.roles.subject)))
          .map(row => <option key={row.id} value={row.definition.family}>{entryName(view.entries, row.definition.entry)} · revision {row.revision}</option>)}
      </select></label>)}
    {catalog.error && <p role="alert">{catalog.error}</p>}
    {catalog.next && <button type="button" disabled={catalog.busy} onClick={catalog.more}>Load more sourced laws</button>}
    <Actions {...actions} busy={actions.busy || catalog.busy} submit="Save continuity question" />
  </form>
}

export function ContinuityAtEvent({ view, event, ...actions }: FormActions & { view: WikiView; event: WikiEvent }) {
  const [editing, setEditing] = useState(false)
  const [bodyIds] = useState(() => ({ old_body: crypto.randomUUID(), new_body: crypto.randomUUID() }))
  const rows = view.continuity_assessments?.filter(row => row.snapshot.occurrence === event.id) ?? []
  return <section aria-label="Continuity at occurrence" className="wiki-block">
    {rows.map(row => <ContinuityRecord key={row.id} record={row.snapshot} entries={view.entries} />)}
    {view.can_edit && Boolean(view.continuity_questions?.length) && (editing ? <form className="wiki-form" onSubmit={submit => {
      submit.preventDefault()
      const data = new FormData(submit.currentTarget)
      const bindings: Record<string, { id: string; kind: string }> = {}
      for (const [key, kind] of Object.entries(roles)) bindings[key] = { id: String(data.get(key)), kind }
      if (data.get('register_source')) bindings.register_source = { id: String(data.get('register_source')), kind: 'source' }
      actions.onSave({ op: 'record_rule_evaluation', occurrence_id: event.id, revision_id: String(data.get('revision')),
        subject_id: bindings.subject.id, bindings, policy: data.get('policy') === 'strict' ? 'strict' : 'flag' })
    }}>
      <h3>Assess subject continuity</h3>
      <label className="field">Continuity question<select name="revision" required><option value="">Choose…</option>
        {view.continuity_questions?.map(row => <option key={row.id} value={row.id}>{caption(row, view.entries)}</option>)}
      </select></label>
      {Object.entries({ subject: 'Original subject', derived_subject: 'Distinct subject candidate', origin: 'Origin', destination: 'Destination',
        source: 'Occurrence evidence', register_source: 'Complete grant register at this occurrence' }).map(([key, label]) => {
        const kind = key === 'register_source' ? 'source' : roles[key as keyof typeof roles]
        return <label className="field" key={key}>{label}<select name={key} required={key !== 'register_source'}>
          <option value="">{key === 'register_source' ? 'Coverage unknown' : 'Choose…'}</option>
          {view.entries.filter(row => kind === 'character' ? ['person', 'organism'].includes(row.kind) : row.kind === kind)
            .map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
      })}
      <p>Use separate embodiment references. Reuse an earlier reference when describing the same body.</p>
      {Object.entries(bodyIds).map(([key, id]) => <label className="field" key={key}>{key === 'old_body' ? 'Earlier embodiment' : 'New embodiment'}
        <input required name={key} defaultValue={id} /></label>)}
      <label className="field">Save policy<select name="policy" defaultValue={view.rule_policy}>
        <option value="flag">Save and flag</option><option value="strict">Block contradictions</option>
      </select></label>
      <Actions {...actions} onCancel={() => setEditing(false)} submit="Save continuity assessment" />
    </form> : <button type="button" className="button secondary" disabled={actions.busy} onClick={() => setEditing(true)}>Assess subject continuity</button>)}
  </section>
}
