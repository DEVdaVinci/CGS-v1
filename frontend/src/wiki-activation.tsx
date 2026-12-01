import { useState } from 'react'
import { isWikiActor, previewWikiActivation, type WikiActivationPreview, type WikiEntry, type WikiField, type WikiRuleRevision } from './wiki-api'
import { Actions, EntryPicker, TimeInput, type FormActions } from './wiki-forms'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { ComposedActivationForm } from './wiki-action-composition'

export function ActivationRuleForm({ ability, entries, fields, at, revision, ...actions }: FormActions & {
  ability: WikiEntry
  entries: WikiEntry[]
  at: number | null
  fields: WikiField[]
  revision?: WikiRuleRevision
}) {
  const [family] = useState(() => crypto.randomUUID())
  const [clauses] = useState(() => Array.from({ length: 4 }, () => crypto.randomUUID()))
  const [composed, setComposed] = useState(Boolean(revision))
  if (composed) return <ComposedActivationForm {...actions} ability={ability} entries={entries} fields={fields} at={at} revision={revision} />
  return <form className="wiki-form" aria-label="New activation rule" onSubmit={event => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const resource = String(values.get('resource'))
    const status = String(values.get('status'))
    const ref = (kind: string, id: string) => ({ kind: 'const', value: { kind: 'ref', ref: { kind, id } } })
    const quantity = (decimal: string, unit: string) => ({ kind: 'const', value: { kind: 'quantity', decimal, unit } })
    actions.onSave({
      op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict',
      definition: {
        family, entry: ability.id, purpose: 'use', roles: { holder: 'character', destination: 'place' },
        result_domain: 'proposed_effects', source: [], registry: '00000000-0000-4000-8000-000000000019',
        effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: Number(values.get('start')), inclusive: true }] },
        expression: { kind: 'call', operator: 'O23', clause: clauses[0], bindings: {}, args: [
          { kind: 'call', operator: 'O16', clause: clauses[1], args: [], bindings: {
            resource: ref('resource', resource), amount: quantity(String(values.get('amount')), resource),
          } },
          { kind: 'call', operator: 'O21', clause: clauses[2], args: [], bindings: {
            destination: { kind: 'role', name: 'destination' },
          } },
          { kind: 'call', operator: 'O22', clause: clauses[3], args: [], bindings: {
            status: ref('status_def', status), duration: quantity(String(Number(values.get('duration'))), 'tick'),
          } },
        ] },
      },
    })
  }}>
    <h2>New activation rule</h2>
    <p>{ability.name}</p>
    <button type="button" className="button secondary" onClick={() => setComposed(true)}>Compose custom effects</button>
    <TimeInput name="start" label="Effective from" day={at ?? 0} />
    <fieldset>
      <legend>1. Reserve the cost</legend>
      <EntryPicker name="resource" label="Resource" entries={entries.filter(entry => entry.kind === 'resource')} />
      <label className="field">Cost amount<input name="amount" inputMode="decimal" required pattern="(0|[1-9][0-9]{0,14})(\.[0-9]{1,9})?" /></label>
    </fieldset>
    <fieldset>
      <legend>2. Move the holder</legend>
      <p>Choose the destination when previewing activation.</p>
    </fieldset>
    <fieldset>
      <legend>3. Apply a timed status</legend>
      <EntryPicker name="status" label="Status" entries={entries.filter(entry => entry.kind === 'status_def')} />
      <label className="field">Duration in ticks<input name="duration" type="number" min="1" max={Number.MAX_SAFE_INTEGER} step="1" required /></label>
    </fieldset>
    <Actions {...actions} submit="Save activation rule" />
  </form>
}

const previewStatus: Record<string, string> = {
  ACTIVATION_READY: 'The proposed ordered effects are eligible for this activation.',
  GRANT_REQUIRED: 'The holder needs an eligible grant for this ability at the selected time.',
  GRANT_UNRESOLVED: 'The grant needs evidence before activation can be determined.',
  BALANCE_UNRESOLVED: 'The resource balance is missing or has conflicting values.',
  INSUFFICIENT_RESOURCE: 'The holder has too little of the required resource.',
  ORIGIN_UNRESOLVED: 'The holder’s starting location is missing or has conflicting values.',
  STATUS_END_OUT_OF_RANGE: 'The status would end outside the supported clock range.',
  AMBIGUOUS_WORKING_WRITE: 'More than one same-frame assignment targets the same slot.',
  CONDITIONAL_BRANCHES_UNRESOLVED: 'The condition is unresolved. Both possible branches remain open.',
  PAYMENT_AUTHORITY_REQUIRED: 'Payment authority for the selected payer needs evidence.',
  RESOURCE_BALANCE_POLICY_REQUIRED: 'The resource needs an authored policy before a negative balance can be proposed.',
  STATUS_STACKING_POLICY_REQUIRED: 'Overlapping applications of this status need an authored stacking mechanism.',
  INVALID_OPERATION_VALUE: 'A proposed value violates its field type, precision or bounds.',
  DUPLICATE_ACTIVE_LINK: 'That relationship is already active.',
  ACTIVE_LINK_CONFLICT: 'End the current relationship before adding another value to this slot.',
  RELATIONSHIP_CYCLE: 'The proposed relationship creates a cycle.',
  ABSENT_LINK: 'The relationship to end is absent from the confirmed history.',
  RELATIONSHIP_HISTORY_UNRESOLVED: 'The relationship history needs evidence.',
}

export function ActivationPreview({ revision, worldId, token, edit, entries, fields, at, onCancel }: {
  revision: WikiRuleRevision; worldId: string; token: string; edit: number
  entries: WikiEntry[]; at: number | null; onCancel: () => void
  fields: WikiField[]
}) {
  const preview = usePreviewWork<WikiActivationPreview>(worldId)
  const { result, error, busy } = preview
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Record'
  const describe = (value: unknown) => {
    const atom = value as { kind: string; decimal?: string; unit?: string; ref?: { id: string }; value?: string }
    return atom.kind === 'quantity' ? atom.decimal : atom.kind === 'ref' ? name(atom.ref?.id ?? '') : atom.value ?? 'See evidence'
  }

  return <form className="wiki-form" aria-label="Preview activation" onChange={preview.reset} onSubmit={async event => {
    event.preventDefault()
    const input = new FormData(event.currentTarget)
    const bindings = Object.fromEntries(Object.entries(revision.definition.roles).map(([name, kind]) => [name, { kind, id: String(input.get(name)) }]))
    await preview.run((key, signal) => previewWikiActivation(worldId, token, edit, revision.id,
      bindings, Number(input.get('tick')), { key, signal }))
  }}>
    <h2>Preview activation</h2>
    <fieldset disabled={busy}>
      <legend>Activation inputs</legend>
      {Object.entries(revision.definition.roles).map(([role, kind]) => <EntryPicker key={role} name={role}
        label={role.charAt(0).toUpperCase() + role.slice(1)} entries={entries.filter(entry => kind === 'character' ? isWikiActor(entry) : entry.kind === kind)} />)}
      <TimeInput name="tick" label="Use at time" day={at ?? 0} />
    </fieldset>
    <div className="form-actions">
      <button type="submit" className="button primary" disabled={busy || Boolean(preview.work)}>Run preview</button>
      <button type="button" className="button secondary" onClick={onCancel}>Close</button>
    </div>
    {error && <p role="alert">{error}</p>}
    <PreviewProgress work={preview.work} busy={busy} onContinue={() => preview.resume(token)} onRestart={preview.reset} />
    {result && <section aria-label="Proposed activation effects">
      <h3>Preview result</h3>
      <p>{result.applicability === 'outside' ? 'This activation rule is outside its effective time.'
        : previewStatus[result.reasons[0]?.code] ?? 'CGS cannot evaluate this activation.'}</p>
      {result.effects.length > 0 && <ol>
        {result.effects.map(({ operator, source_clause, arguments: args }, index) => {
          const refName = (key: string) => args[key]?.kind === 'ref' ? name(args[key].ref.id) : ''
          const amount = (key: string) => args[key]?.kind === 'quantity' ? args[key].decimal : ''
          const key = source_clause ?? index
          const display = (key: string) => args[key]?.kind === 'ref' ? refName(key) : args[key]?.kind === 'quantity' ? amount(key) : String(args[key]?.value ?? '')
          if (operator === 'O17' || operator === 'O18') return <li key={key}>{refName('resource') || fields.find(field => field.key === display('field'))?.label || display('field')}: {display('before')} → {display('after')}</li>
          if (operator === 'O19' || operator === 'O20') return <li key={key}>{operator === 'O19' ? 'Add' : 'End'} {display('relation')}: {refName('source')} → {refName('target')}</li>
          if (operator === 'O21') return <li key={key}>Move from {refName('origin')} to {refName('destination')}</li>
          return <li key={key}>Apply {refName('status')} from time {amount('start')} until time {amount('end')} (exclusive)</li>
        })}
      </ol>}
      {result.reasons.filter(reason => ['PROVISIONAL_STEP', 'POSSIBLE_BRANCH'].includes(reason.code)).map((reason, index) => <p key={index}>
        {reason.code === 'PROVISIONAL_STEP' ? 'Provisional preceding step; excluded from the effects bundle.' : 'Possible branch; unresolved condition.'}
        {Boolean(reason.actual) && <><br /><span>{(() => {
          const value = reason.actual as { kind: string; members?: { kind: string; value?: string; decimal?: string; ref?: { id: string } }[] }
          return value.members?.flatMap((atom, index, members) => {
            if (index % 2) return []
            const next = members[index + 1]
            const label = atom.value?.replaceAll('_', ' ')
            const display = next?.kind === 'ref' ? name(next.ref?.id ?? '') : next?.kind === 'quantity' ? next.decimal : next?.value
            return `${label}: ${display ?? ''}`
          }).join(' · ')
        })()}</span></>}
      </p>)}
      {Boolean(result.reasons[0]?.actual) && <p>Actual: {describe(result.reasons[0].actual)}
        {Boolean(result.reasons[0]?.expected) && <> · Required: {describe(result.reasons[0].expected)}</>}</p>}
      <p className="muted">Preview only. No resources spent or state changes saved.</p>
    </section>}
  </form>
}
