import { useLayoutEffect, useState } from 'react'
import { isWikiActor, previewWikiActivation, previewWikiMechanism, type WikiActivationPreview, type WikiEntry, type WikiField, type WikiRuleRevision, type WikiRuleValue } from './wiki-api'
import { Actions, EntryPicker, TimeInput, submitDefinition, type DefinitionActions } from './wiki-forms'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { ComposedActivationForm } from './wiki-action-composition'
import { ExpressionEditor } from './wiki-operational-rules'
import { WorkingHistory } from './wiki-working-history'
import { getWikiPreview, type WikiArticle } from './wiki-api'

export function ActivationRuleForm({ ability, entries, fields, at, revision, mechanisms = [], ...actions }: DefinitionActions & {
  ability: WikiEntry
  entries: WikiEntry[]
  at: number | null
  fields: WikiField[]
  revision?: WikiRuleRevision
  mechanisms?: WikiRuleRevision[]
}) {
  const [family] = useState(() => crypto.randomUUID())
  const [clauses] = useState(() => Array.from({ length: 4 }, () => crypto.randomUUID()))
  const [composed, setComposed] = useState(Boolean(revision))
  if (composed) return <ComposedActivationForm {...actions} ability={ability} entries={entries} fields={fields} at={at} revision={revision} mechanisms={mechanisms} />
  return <form className="wiki-form" aria-label="New activation rule" onSubmit={event => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const resource = String(values.get('resource'))
    const status = String(values.get('status'))
    const ref = (kind: string, id: string) => ({ kind: 'const', value: { kind: 'ref', ref: { kind, id } } })
    const quantity = (decimal: string, unit: string) => ({ kind: 'const', value: { kind: 'quantity', decimal, unit } })
    submitDefinition(event, actions, {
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
  POSITION_UNRESOLVED: 'The departure waypoint needs current position evidence at this time.',
  POSITION_OCCURRENCE_CHANGED: 'The latest position cites an occurrence that no longer has the recorded time. Review the position source before previewing this movement.',
  POSITION_MISMATCH: 'The recorded position does not match the departure waypoint.',
  CONNECTION_MISMATCH: 'The route does not join the selected places in this direction.',
  CONNECTION_ONE_WAY: 'This connection does not allow reverse travel.',
  CONNECTION_INACTIVE: 'This connection is inactive at the preview time.',
  ENDPOINT_UNRESOLVED: 'A measured endpoint is missing at the preview time.',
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
  MECHANISM_READY: 'The named mechanism outputs are ready.',
  MECHANISM_OUTPUT_UNRESOLVED: 'A named mechanism output needs evidence.',
  MECHANISM_CONDITION_UNRESOLVED: 'The mechanism readiness predicate needs evidence.',
  ACTIVATION_NOT_READY: 'The activation is ineligible in every captured history.',
  SHARED_HISTORY_PROPOSAL_UNRESOLVED: 'The complete proposal is unresolved across the captured histories.',
  CANONICAL_HISTORY_CONFLICT: 'The captured history constraints conflict. Resolve the evidence before proposing effects.',
  MECHANISM_CONDITION_FAILED: 'The mechanism readiness predicate is not met.',
  AMBIGUOUS_PARALLEL_WRITE: 'Concurrent stages write the same slot. Declare their order or combination.',
}

function StatusProjection({ effects, name, initial }: {
  effects: WikiActivationPreview['effects']; name: (id: string) => string; initial: string
}) {
  const [time, setTime] = useState(initial)
  const tick = Number(time)
  const valid = time !== '' && Number.isSafeInteger(tick) && tick >= 0
  const groups = new Map<string, { subject: string; status: string; items: string[] }>()
  for (const { operator, arguments: args } of effects) {
    const { subject, status, contributor, combination, start, end } = args
    if (operator !== 'O22' || combination?.kind !== 'text' || combination.value !== 'any_active'
      || subject.kind !== 'ref' || status.kind !== 'ref' || contributor.kind !== 'ref'
      || start.kind !== 'quantity' || end.kind !== 'quantity') continue
    const key = subject.ref.id + '/' + status.ref.id
    const group = groups.get(key) ?? { subject: subject.ref.id, status: status.ref.id, items: [] as string[] }
    if (Number(start.decimal) <= tick && tick < Number(end.decimal)) group.items.push(contributor.ref.id)
    groups.set(key, group)
  }
  if (!groups.size) return null
  return <section aria-label="Projected statuses">
    <h4>Projected statuses</h4>
    <label className="field">Inspect status at time<input type="number" min="0" step="1" value={time}
      onChange={event => setTime(event.currentTarget.value)} /></label>
    {valid ? <ul>{Array.from(groups, ([key, group]) => <li key={key}>
      {name(group.subject)} · {name(group.status)} · {group.items.length
        ? 'Active from ' + group.items.map(name).join(', ') : 'No active contribution'}
    </li>)}</ul> : <p>Enter a whole, nonnegative time.</p>}
  </section>
}

export function ActivationPreview({ revision, worldId, token, edit, entries, fields, at, onCancel, recent, onStale }: {
  onStale?: () => void
  recent?: WikiArticle['recent_proposals']
  revision: import('./wiki-api').PreviewDefinition; worldId: string; token: string; edit: number
  entries: WikiEntry[]; at: number | null; onCancel: (invalid?: boolean) => void
  fields: WikiField[]
}) {
  const preview = usePreviewWork<WikiActivationPreview>(worldId, undefined, false, onStale)
  const resetDraft = preview.reset
  useLayoutEffect(() => { if (onStale) resetDraft() }, [edit, onStale, resetDraft])
  const [useTime, setUseTime] = useState('0')
  const [historicalEdit, setHistoricalEdit] = useState<number>()
  const saved = recent?.filter(row => row.revision === revision.id)
  const [collections, setCollections] = useState<Record<string, WikiRuleValue>>({})
  const [unresolved, setUnresolved] = useState<Record<string, boolean>>({})
  const mechanism = revision.definition.purpose === 'mechanism'
  const { result, error, busy } = preview
  const conditionalValues = result?.reasons.filter(reason => reason.code === 'CONDITIONAL_VALUE_ALTERNATIVES') ?? []
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Record'
  const describe = (value: unknown) => {
    const atom = value as { kind: string; decimal?: string; unit?: string; ref?: { id: string }; value?: string }
    return atom.kind === 'quantity' ? atom.decimal : atom.kind === 'ref' ? name(atom.ref?.id ?? '') : atom.value ?? 'See evidence'
  }

  const displayValue = (value: WikiRuleValue): string => value.kind === 'quantity' ? `${value.decimal} ${entries.find(entry => entry.id === value.unit)?.name ?? value.unit ?? ''}`
    : value.kind === 'ref' ? name(value.ref?.id ?? '') : value.kind === 'collection' ? `[${(value.members ?? []).map(displayValue).join(', ')}]`
      : value.kind === 'unknown' ? 'Unresolved' : String(value.value ?? '')
  const pairs = (value?: WikiRuleValue) => Object.fromEntries((value?.members ?? []).flatMap((atom, index, members) => index % 2 ? [] : [[String(atom.value), members[index + 1]]])) as Record<string, WikiRuleValue>
  return <form className="wiki-form" aria-label={mechanism ? 'Preview mechanism' : 'Preview activation'} onSubmit={async event => {
    event.preventDefault()
    const input = new FormData(event.currentTarget)
    const bindings: Record<string, { kind: string; id: string }> = {}
    const inputs: Record<string, WikiRuleValue> = {}
    for (const [name, domain] of Object.entries(revision.definition.roles)) {
      if (input.get('unresolved.' + name)) inputs[name] = { kind: 'unknown', reason: 'This required input is unresolved in the author preview.' }
      else if (domain.startsWith('quantity:')) inputs[name] = { kind: 'quantity', decimal: String(input.get(name)), unit: domain.slice(9) }
      else if (domain === 'boolean') inputs[name] = { kind: 'boolean', value: input.get(name) === 'true' }
      else if (domain === 'text') inputs[name] = { kind: 'text', value: String(input.get(name)) }
      else if (domain.startsWith('many:')) inputs[name] = collections[name] ?? { kind: 'collection', members: [] }
      else bindings[name] = { kind: domain.replace(/^ref:/, ''), id: String(input.get(name)) }
    }
    setHistoricalEdit(undefined)
    setUseTime(String(input.get('tick')))
    await preview.run((key, signal) => mechanism ? previewWikiMechanism(worldId, token, edit, revision,
      { id: revision.definition.entry, kind: entries.find(entry => entry.id === revision.definition.entry)?.kind ?? 'process' }, bindings, inputs, Number(input.get('tick')), { key, signal })
      : previewWikiActivation(worldId, token, edit, revision, bindings, Number(input.get('tick')), { key, signal }, inputs))
  }}>
    <h2>{mechanism ? 'Preview mechanism' : 'Preview activation'}</h2>
    {Boolean(saved?.length) && <details>
      <summary>Recent saved previews of this revision</summary>
      <p>Up to ten of your completed previews, newest first. Reopening one leaves the current inputs unchanged.</p>
      <ul>{saved?.map(row => <li key={row.id}><button type="button" className="button secondary" disabled={busy || Boolean(preview.work)}
        onClick={() => {
          preview.reset()
          setHistoricalEdit(row.edit)
          setUseTime(String(row.tick))
          void preview.run((_, signal) => getWikiPreview<WikiActivationPreview>(worldId, row.id, signal, true))
        }}>Reopen time {row.tick} · edit {row.edit}</button></li>)}</ul>
    </details>}
    <fieldset disabled={busy} onChange={preview.reset}>
      <legend>Activation inputs</legend>
      {Object.entries(revision.definition.roles).map(([role, domain]) => {
        const label = role.charAt(0).toUpperCase() + role.slice(1)
        return <div key={role}>{unresolved[role] ? <p>{label} is unresolved.</p> : domain.startsWith('quantity:') ? <label className="field">{label} · {domain.slice(9)}<input required name={role} inputMode="decimal" defaultValue="0" /></label>
          : domain === 'boolean' ? <label className="field">{label}<select name={role}><option value="true">True</option><option value="false">False</option></select></label>
            : domain === 'text' ? <label className="field">{label}<input name={role} defaultValue="" /></label>
              : domain.startsWith('many:') ? <ExpressionEditor entries={entries} fields={fields} subjectKind="character" label={label}
                node={{ kind: 'const', value: collections[role] ?? { kind: 'collection', members: [] } }} onChange={next => { preview.reset(); if (next.kind === 'const') setCollections({ ...collections, [role]: next.value }) }} />
                : <EntryPicker name={role} label={label} entries={entries.filter(entry => domain.replace(/^ref:/, '') === 'character' ? isWikiActor(entry) : entry.kind === domain.replace(/^ref:/, ''))} />}
          {role !== 'holder' && <label><input type="checkbox" name={'unresolved.' + role} checked={Boolean(unresolved[role])}
            onChange={event => setUnresolved({ ...unresolved, [role]: event.currentTarget.checked })} />{label} unresolved</label>}
        </div>
      })}
      <TimeInput name="tick" label="Use at time" day={at ?? 0} />
    </fieldset>
    <div className="form-actions">
      <button type="submit" className="button primary" disabled={busy || Boolean(preview.work)}>Run preview</button>
      <button type="button" className="button secondary" onClick={() => { preview.reset(); onCancel(Boolean(error) || result?.computation === 'unsupported') }}>{revision.id ? 'Close' : 'Back to draft'}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    <PreviewProgress work={preview.work} busy={busy} onContinue={() => preview.resume(token)} onRestart={preview.reset} />
    {result && <section aria-label="Proposed activation effects">
      <h3>{historicalEdit === undefined ? 'Preview result' : 'Historical preview · time ' + useTime + ' · edit ' + historicalEdit}</h3>
      {result.coverage === 'partial' && <p role="status">Preview incomplete. {(result.outstanding ?? []).join(' ')}</p>}
      {result.computation === 'unsupported' && <p role="status">A required calculation cannot be completed. No complete effects bundle is available.</p>}
      <p>{result.applicability === 'outside' ? 'This activation rule is outside its effective time.'
        : previewStatus[result.reasons[0]?.code] ?? 'CGS cannot evaluate this activation.'}</p>
      {result.effects.length > 0 && <ol>
        {result.effects.map(({ operator, source_clause, arguments: args }, index) => {
          const refName = (key: string) => args[key]?.kind === 'ref' ? name(args[key].ref.id) : ''
          const amount = (key: string) => args[key]?.kind === 'quantity' ? args[key].decimal : ''
          const key = (source_clause ?? '') + '/' + index
          const display = (key: string) => args[key]?.kind === 'unknown' ? 'Unresolved' : args[key]?.kind === 'ref' ? refName(key) : args[key]?.kind === 'quantity' ? amount(key) : String(args[key]?.value ?? '')
          if (operator === 'O17' || operator === 'O18') return <li key={key}>{refName('resource') || fields.find(field => field.key === display('field'))?.label || display('field')}: {display('before')} → {display('after')}</li>
          if (operator === 'O19' || operator === 'O20') return <li key={key}>{operator === 'O19' ? 'Add' : 'End'} {display('relation')}: {refName('source')} → {refName('target')}</li>
          if (operator === 'O21') return <li key={key}>Move from {display('origin')} to {refName('destination')}
            {args.connection && <><p>{display('connection_name')} · {display('reverse') === 'true' ? 'Reverse' : 'Forward'} · {display('bidirectional') === 'true' ? 'Two-way' : 'One-way'}
              {args.length_cm && <> · {amount('length_cm')} cm</>}</p>
              {['departure', 'arrival'].map(side => <p key={side}>{side === 'departure' ? 'Departure' : 'Arrival'} · {display(side + '_name')} at ({amount(side + '_x')}, {amount(side + '_y')}) cm
                {' · '}Frame from {amount(side + '_frame')} · {amount(side + '_width')} × {amount(side + '_height')} cm starting at ({amount(side + '_left')}, {amount(side + '_top')}) cm</p>)}
            </>}</li>
          return <li key={key}>Apply {refName('status')} from time {amount('start')} until time {amount('end')} (exclusive)
            {args.contributor && <> · Supplied by {refName('contributor')}</>}</li>
        })}
      </ol>}
      <StatusProjection key={useTime} effects={result.effects} name={name} initial={useTime} />
      {result.reasons.some(reason => reason.code === 'CONDITIONAL_PROPOSAL_BUNDLES') && <p>Eligibility is known, but the complete proposed operations depend on the history. No unconditional effects bundle is available.</p>}
      {result.reasons.filter(reason => reason.code === 'CAPTURED_WORKING_HISTORIES').map(reason => {
        const value = reason.actual as WikiRuleValue | null
        return value?.kind === 'text' ? <WorkingHistory key={String(value.value)} worldId={worldId} captureId={String(value.value)} display={displayValue} /> : null
      })}
      {result.reasons.some(reason => reason.code.startsWith('STAGE_')) && <section aria-label="Stage results"><h4>Stage results</h4>
        <ul>{result.reasons.filter(reason => reason.code.startsWith('STAGE_')).map((reason, index) => {
          const data = pairs(reason.actual as WikiRuleValue | undefined)
          if (reason.code === 'STAGE_JOIN_IMPOSSIBLE' || reason.code === 'STAGE_JOIN_ANALYSIS_LIMIT') {
            return <li key={index}><strong>{data.stage_name?.value ?? 'Stage'}</strong> · {
              reason.code === 'STAGE_JOIN_IMPOSSIBLE'
                ? 'The required branches cannot complete together under these conditions.'
                : 'This preview could not establish whether the required branches can complete together.'
            }</li>
          }
          if (reason.code === 'STAGE_JOIN_ONE_ENTRY_IN_EVERY_BINDING' || reason.code === 'STAGE_JOIN_ENTRY_GUARANTEED') {
            return <li key={index}><strong>{data.stage_name?.value ?? 'Stage'}</strong> · {
              reason.code === 'STAGE_JOIN_ONE_ENTRY_IN_EVERY_BINDING'
                ? 'Exactly one branch can enter for each possible Boolean binding. Completion still needs evidence.'
                : 'The branch entry threshold holds for every possible Boolean binding. Completion still needs evidence.'
            }</li>
          }
          return <li key={index}><strong>{data.stage_name?.value ?? 'Stage'}</strong> · {reason.code.slice(6).toLowerCase()}
            <ul>{Object.entries(pairs(data.outputs)).map(([name, value]) => <li key={name}>{name}: {displayValue(value)}</li>)}</ul>
          </li>
        })}</ul>
      </section>}
      {result.outcome?.type === 'mechanism_outputs' && <section aria-label="Mechanism outputs"><h4>Mechanism outputs</h4>
        <ul>{Object.entries(pairs(result.outcome.value)).map(([name, value]) => <li key={name}>{name}: {displayValue(value)}</li>)}</ul>
      </section>}
      {result.reasons.filter(reason => reason.code === 'NAMED_OUTPUTS').map((reason, index) => <section key={index} aria-label="Composition outputs"><h4>Composition outputs</h4>
        <ul>{Object.entries(pairs(reason.actual as WikiRuleValue)).map(([name, value]) => <li key={name}>{name}: {displayValue(value)}</li>)}</ul>
      </section>)}
      {conditionalValues.length > 0 && <section aria-label="Possible conditional values">
        <h4>Possible conditional values</h4>
        {conditionalValues.map((reason, index) => {
          const arms = pairs(reason.actual as WikiRuleValue)
          return <dl key={index}>
            {(['when_true', 'when_false'] as const).map(arm => {
              const value = arms[arm]
              return <div key={arm}><dt>{arm === 'when_true' ? 'If the condition is true' : 'If the condition is false'}</dt>
                <dd>{value?.kind === 'unknown' ? value.reason : value && displayValue(value)}</dd></div>
            })}
          </dl>
        })}
      </section>}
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
