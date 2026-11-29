import { useState } from 'react'
import { ApiError } from './api'
import { isWikiActor, previewWikiActivation, type WikiActivationPreview, type WikiEntry, type WikiRuleRevision } from './wiki-api'
import { Actions, EntryPicker, TimeInput, type FormActions } from './wiki-forms'

export function ActivationRuleForm({ ability, entries, at, ...actions }: FormActions & {
  ability: WikiEntry
  entries: WikiEntry[]
  at: number | null
}) {
  const [family] = useState(() => crypto.randomUUID())
  const [clauses] = useState(() => Array.from({ length: 4 }, () => crypto.randomUUID()))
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
  ACTIVATION_READY: 'The selected destination is eligible for this activation.',
  GRANT_REQUIRED: 'The holder needs an eligible grant for this ability at the selected time.',
  GRANT_UNRESOLVED: 'The grant needs evidence before activation can be determined.',
  BALANCE_UNRESOLVED: 'The resource balance is missing or has conflicting values.',
  INSUFFICIENT_RESOURCE: 'The holder has too little of the required resource.',
  ORIGIN_UNRESOLVED: 'The holder’s starting location is missing or has conflicting values.',
  STATUS_END_OUT_OF_RANGE: 'The status would end outside the supported clock range.',
}

export function ActivationPreview({ revision, worldId, token, edit, entries, at, onCancel }: {
  revision: WikiRuleRevision; worldId: string; token: string; edit: number
  entries: WikiEntry[]; at: number | null; onCancel: () => void
}) {
  const [result, setResult] = useState<WikiActivationPreview | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Record'

  return <form className="wiki-form" aria-label="Preview activation" onChange={() => { setResult(null); setError('') }} onSubmit={async event => {
    event.preventDefault()
    const input = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    setResult(null)
    try {
      setResult(await previewWikiActivation(worldId, token, edit, revision.id,
        String(input.get('holder')), String(input.get('destination')), Number(input.get('tick'))))
    } catch (failure) {
      setError(failure instanceof ApiError && failure.code === 'STALE_WIKI'
        ? 'The Wiki has changed. Reopen the article before previewing again.'
        : 'CGS could not preview this activation.')
    } finally {
      setBusy(false)
    }
  }}>
    <h2>Preview activation</h2>
    <fieldset disabled={busy}>
      <legend>Activation inputs</legend>
      <EntryPicker name="holder" label="Holder" entries={entries.filter(isWikiActor)} />
      <EntryPicker name="destination" label="Destination" entries={entries.filter(entry => entry.kind === 'place')} />
      <TimeInput name="tick" label="Use at time" day={at ?? 0} />
    </fieldset>
    <div className="form-actions">
      <button type="submit" className="button primary" disabled={busy}>Run preview</button>
      <button type="button" className="button secondary" onClick={onCancel}>Close</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {result && <section aria-label="Proposed activation effects">
      <h3>Preview result</h3>
      <p>{result.applicability === 'outside' ? 'This activation rule is outside its effective time.'
        : previewStatus[result.reasons[0]?.code] ?? 'CGS cannot evaluate this activation.'}</p>
      {result.effects.length > 0 && <ol>
        {result.effects.map(({ operator, arguments: args }) => {
          const refName = (key: string) => args[key]?.kind === 'ref' ? name(args[key].ref.id) : ''
          const amount = (key: string) => args[key]?.kind === 'quantity' ? args[key].decimal : ''
          if (operator === 'O18') return <li key={operator}>{refName('resource')}: {amount('before')} → {amount('after')}</li>
          if (operator === 'O21') return <li key={operator}>Move from {refName('origin')} to {refName('destination')}</li>
          return <li key={operator}>Apply {refName('status')} from time {amount('start')} until time {amount('end')} (exclusive)</li>
        })}
      </ol>}
      <p className="muted">Preview only. No resources spent or state changes saved.</p>
    </section>}
  </form>
}
