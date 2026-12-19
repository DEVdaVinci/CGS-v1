import { type FormEvent, useEffect, useState } from 'react'
import {
  assertionIntervalText, canPerformEvent, causalPhases, eventSignificances, formatTimeWindow, getWiki, isWikiActor,
  type CausalPhase, type EventDatePrecision, type EventSignificance,
  type WikiArticleSection, type WikiAssertion, type WikiCausalAccount, type WikiClaim, type WikiCommand, type WikiDiscovery, type WikiEntry, type WikiEvent, type WikiEventRuleEdit,
  type WikiEntryTemplate, type WikiEventReport, type WikiField, type WikiKind, type WikiLearnedAbility, type WikiObservation, type WikiProposition, type WikiRuleRevision, type WikiValue,
} from './wiki-api'
import { DistributionInput, formatDistribution } from './wiki-distribution'

export const kindLabel: Record<WikiKind, string> = {
  person: 'Character', place: 'Place', group: 'Group', class: 'Class', ability: 'Ability', item: 'Item',
  species: 'Species', organism: 'Organism', culture: 'Culture', role: 'Role or title',
  resource: 'Resource', body_part: 'Body part', trait: 'Trait', goal: 'Goal',
  image: 'Image', model_3d: '3D model', texture: 'Texture', animation: 'Animation',
  map: 'Map', territory: 'Territory', era: 'Era',
  source: 'Source', process: 'Mental process', skill: 'Skill', milestone: 'Goal milestone',
  requirement: 'Requirement', method: 'Method', status_def: 'Status definition',
  context: 'Capability context', relation_def: 'Relationship type', relation: 'Relationship',
  method_step: 'Method step',
  body_fn: 'Body function', resource_mv: 'Resource movement',
  value_def: 'Value', preference: 'Preference', motivation: 'Motivation',
  behavior: 'Behavior', rel_term: 'Term set', health_case: 'Health record',
  property: 'Property definition', stimulus: 'Stimulus definition', response: 'Shared response',
}

export function formatFieldValue(field: WikiField | undefined, value: WikiValue) {
  switch (field?.value_kind) {
    case 'distribution': return formatDistribution(value)
    case 'time_window': return formatTimeWindow(value)
    case 'probability_range': return String(value).replace(':', ' to ')
    case 'entry_kind': return kindLabel[value as WikiKind] ?? value
    default: return value
  }
}

export function fieldName(field: WikiField, kind: WikiKind) {
  if (field.key === 'actual_rating' && (kind === 'class' || kind === 'species')) return 'Power rating default'
  return field.label
}

export type ArticleEdit =
  | { kind: 'fact'; field?: string; qualifierId?: string }
  | { kind: 'claim' | 'event' }
  | { kind: 'rename' | 'overview' | 'sections' }
  | { kind: 'variant-origin'; originId?: string }
  | { kind: 'learn'; learned?: WikiLearnedAbility }
  | { kind: 'ability-assignment'; learned: WikiLearnedAbility }
  | { kind: 'quest-award' }
  | { kind: 'discovery'; discovery?: WikiDiscovery }
  | { kind: 'edit-event'; event: WikiEvent }
  | { kind: 'correct'; fact: WikiAssertion }
  | { kind: 'correct-claim'; claim: WikiClaim }
  | { kind: 'correct-date'; event: WikiEvent }
  | { kind: 'observe'; source: WikiAssertion | WikiClaim; sourceKind: 'assertion' | 'claim'; privateSource?: boolean }
  | { kind: 'proposition'; record?: WikiProposition }
  | { kind: 'belief-change'; record: WikiProposition }
  | { kind: 'causal-account'; account?: WikiCausalAccount }
  | { kind: 'event-report'; event: WikiEvent; report?: WikiEventReport }

export type FormActions = { onSave: (command: WikiCommand) => void; onCancel: () => void; busy: boolean }
export type DefinitionActions = FormActions & { onDraft?: (definition: WikiRuleRevision['definition']) => void }

export function submitDefinition(event: FormEvent<HTMLFormElement>, actions: DefinitionActions,
  command: Extract<WikiCommand, { op: 'save_definition_revision' }> & { definition: WikiRuleRevision['definition'] }) {
  const button = (event.nativeEvent as SubmitEvent).submitter
  if (button?.getAttribute('name') === 'preview-draft') actions.onDraft?.(command.definition)
  else actions.onSave(command)
}
type EntryFormProps = FormActions & {
  entry: WikiEntry; fields: WikiField[]; entries: WikiEntry[]; at: number | null
  observations?: WikiObservation[]; relatedEvents?: WikiEvent[]
  ruleOptions?: WikiRuleRevision[]
}

export function Actions({ busy, onCancel, submit, onDraft }: Pick<DefinitionActions, 'busy' | 'onCancel' | 'onDraft'> & { submit: string }) {
  return (
    <div className="form-actions">
      <button className="button primary" type="submit" disabled={busy}>{busy ? 'Saving…' : submit}</button>
      {onDraft && <button className="button secondary" type="submit" name="preview-draft" disabled={busy}>Preview draft</button>}
      <button className="button secondary" type="button" onClick={onCancel} disabled={busy}>Cancel</button>
    </div>
  )
}

const dimensions = ['height_cm', 'width_cm', 'length_cm', 'mass_kg']
const definitionDefaults = ['appearance', ...dimensions, 'inherits_from', 'typical_ability', 'typical_item']
const definitionTerms = [
  'role_duty', 'declared_authority', 'declared_limitation',
  'acquire_requirement', 'retain_requirement', 'declared_capability', 'authority_scope',
]
const biography = [
  'alias', 'epithet', 'birth_tick', 'birth_window', 'death_tick', 'death_window', 'birthplace', 'origin', 'species',
  'nationality', 'parent', 'sibling',
]
const entryTemplates: WikiEntryTemplate[] = [...Object.keys(kindLabel) as WikiKind[], 'vehicle']
const initialKeys: Partial<Record<WikiKind, string[]>> = {
  person: [...biography, 'character_class', 'appearance', 'background', ...dimensions],
  organism: [...biography, 'character_class', 'appearance', 'background', ...dimensions],
  class: definitionDefaults,
  species: definitionDefaults,
  place: ['place_type', 'located_in', 'place_purpose', 'appearance'],
  item: ['item_type', 'creation_tick', 'creation_window', 'destruction_tick', 'destruction_window', 'appearance', ...dimensions],
  group: ['group_type'],
  role: ['role_category', 'definition_issuer', 'parent_role', ...definitionTerms],
  status_def: ['definition_issuer', 'status_duration', ...definitionTerms],
  ability: ['ability_type'],
  territory: ['landscape'],
  era: ['era_start', 'era_end'],
  image: ['asset_location'],
  model_3d: ['asset_location'],
  texture: ['asset_location'],
  animation: ['asset_location'],
  map: ['asset_location'],
  resource: ['unit'],
  trait: ['unit'],
  goal: ['goal_owner', 'parent_goal', 'goal_subject', 'goal_mode', 'goal_order', 'priority', 'requirement_mode', 'status'],
  milestone: ['milestone_goal', 'goal_mode', 'milestone_order', 'requirement_mode', 'status'],
  method: ['method_requirement', 'method_order', 'status'],
  method_step: ['step_method', 'step_order', 'step_subject', 'status'],
  resource_mv: ['movement_sender', 'movement_recipient'],
  body_part: ['part_parent', 'body_function'],
  preference: ['preference_holder', 'preferred_entry', 'avoided_entry'],
  motivation: ['motivation_subject', 'motivation_value', 'motivation_preference'],
  behavior: ['behavior_capability', 'behavior_target', 'behavior_context', 'behavior_grant', 'behavior_goal'],
  context: ['context_actor', 'context_capability', 'context_circumstance', 'context_probability'],
  relation_def: [
    'relationship_direction', 'first_party_role', 'second_party_role', 'allowed_first_party_kind', 'allowed_second_party_kind',
    'first_party_limit', 'second_party_limit', 'role_duty',
  ],
  relation: ['relationship_type', 'first_party', 'second_party', 'first_party_role', 'second_party_role'],
  rel_term: ['term_for', 'term_party', 'acquire_requirement', 'retain_requirement', 'declared_capability', 'authority_scope'],
  health_case: ['health_subject', 'health_part', 'health_course'],
  source: ['source_medium', 'source_tick', 'source_creator', 'source_custodian', 'source_person', 'source_locator', 'source_excerpt'],
}

export function WikiEntryForm({ fixedTemplate, chooser, entries, fields, ownerId, ...actions }: FormActions & {
  fixedTemplate?: WikiEntryTemplate; entries: WikiEntry[]; fields: WikiField[]; ownerId?: string
  chooser?: { label: string; types: WikiEntryTemplate[] }
}) {
  const [template, setTemplate] = useState<WikiEntryTemplate>(fixedTemplate ?? chooser?.types[0] ?? 'person')
  const [dateError, setDateError] = useState(false)
  const kind = template === 'vehicle' ? 'item' : template
  const title = fixedTemplate === 'map' ? 'Add map reference'
    : fixedTemplate === 'vehicle' ? 'New vehicle'
      : fixedTemplate ? 'New ' + kindLabel[fixedTemplate].toLowerCase() : chooser?.label ?? 'New entry'
  const keys = (initialKeys[kind] ?? []).filter((key) => template !== 'vehicle' || key !== 'item_type')
  const initialFields = keys.map((key) => fields.find((field) => field.key === key)).filter((field) => field !== undefined)
  const linkedFields = initialFields.filter((field) => field.many && field.target_kinds.length)

  function initialLabel(field: WikiField) {
    if (field.key === 'located_in' && kind === 'place') return 'Parent place'
    if (field.key === 'parent') return 'Parents'
    if (field.key === 'sibling') return 'Siblings'
    if (field.key === 'inherits_from') return 'Parent definitions'
    return field.label
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const authorOnly = values.has('author_only')
    const variantOrigin = String(values.get('variant_of_id') ?? '')
    const initialValues = initialFields.flatMap((field) => values.getAll(field.key).filter((value) => String(value).trim())
      .map((value) => ({ field: field.key, value: readValue(value, field), author_only: authorOnly })))
    const date = optionalTime(values, 'initial_at')
    if (initialValues.length && date === null) {
      setDateError(true)
      event.currentTarget.querySelector<HTMLInputElement>('[name="initial_at"]')?.focus()
      return
    }
    setDateError(false)
    actions.onSave({
      op: 'create_entry', name: String(values.get('name')), kind,
      author_only: authorOnly, overview: String(values.get('overview') ?? ''),
      ...(template === 'vehicle' ? { catalog_type: 'vehicle' } : {}),
      ...(variantOrigin ? { variant_of_id: variantOrigin } : {}),
      ...(initialValues.length && date !== null ? { initial_at: date, initial_values: initialValues } : {}),
    })
  }
  return (
    <form className="wiki-form" aria-label={title} onSubmit={submit}>
      <h2>{title}</h2>
      <label className="field">Entry name<input name="name" maxLength={100} required /></label>
      {!fixedTemplate && <label className="field">Entry type
        <select name="kind" value={template} onChange={(event) => {
          setTemplate(event.target.value as WikiEntryTemplate)
          setDateError(false)
        }}>
          {(chooser?.types ?? entryTemplates).map((item) => (
            <option key={item} value={item}>{item === 'map' ? 'Map reference' : item === 'vehicle' ? 'Vehicle' : kindLabel[item]}</option>
          ))}
        </select>
      </label>}
      <label className="field">Overview<textarea name="overview" rows={4} maxLength={1500} /></label>
      {(kind === 'person' || kind === 'organism') && <EntryPicker key={template + '-variant'} name="variant_of_id"
        label="Variant of" entries={entries.filter(isWikiActor)} required={false} />}
      {template === 'map' && <p className="muted">Link an existing map through its asset location. Measured room layouts are edited from Places.</p>}
      {initialFields.length > 0 && <fieldset className="wiki-change-fields" key={template}>
        <legend>Initial facts</legend>
        <TimeInput name="initial_at" label={kind === 'health_case' ? 'Condition start time' : 'Initial facts start at time'}
          optional={kind !== 'health_case'} />
        {dateError && <p className="error-message" role="alert">Choose when the initial facts apply.</p>}
        {initialFields.filter((field) => !linkedFields.includes(field)).map((field) => (
          <ValueInput
            key={field.key} field={field} entries={entries} entryId="" name={field.key}
            label={initialLabel(field)}
            initial={['goal_owner', 'term_for', 'health_subject'].includes(field.key) ? ownerId : undefined}
            required={field.key === 'health_subject'}
          />
        ))}
        {linkedFields.length > 0 && <details className="wiki-event-options">
          <summary>{kind === 'person' || kind === 'organism' ? 'Family and nationality' : 'Linked entries'}</summary>
          <div className="wiki-event-links">{linkedFields.map((field) => (
            <EntryChoices key={field.key} label={initialLabel(field)} name={field.key} initial={[]}
              entries={entries.filter((entry) => field.target_kinds.includes(entry.kind)
                && (field.key !== 'inherits_from' || entry.kind === kind))} />
          ))}</div>
        </details>}
      </fieldset>}
      <label className="wiki-checkbox"><input type="checkbox" name="author_only" /> Author only</label>
      <Actions {...actions} submit="Save entry" />
    </form>
  )
}

export function TimeInput({ label, name, day, optional = false }: { label: string; name: string; day?: number | null; optional?: boolean }) {
  return (
    <label className="field">{label}
      <input name={name} type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} defaultValue={day ?? undefined} required={!optional} />
    </label>
  )
}

export function EntryPicker({
  name, label, entries, initial, required = true, onChange,
}: {
  name?: string; label: string; entries: Pick<WikiEntry, 'id' | 'name'>[]; initial?: string
  required?: boolean; onChange?: (id: string) => void
}) {
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState(initial ?? '')
  const query = filter.trim().toLowerCase()
  return (
    <div className="wiki-picker">
      {entries.length > 0 && (
        <input
          className="wiki-picker-filter" type="search" value={filter}
          aria-label={'Filter choices for ' + (label === 'Value' ? 'linked entry' : label)}
          placeholder="Filter by name" onChange={(event) => setFilter(event.target.value)}
        />
      )}
      <label className="field">{label}
        <select
          name={name} value={selected} required={required} onChange={(event) => {
            setSelected(event.target.value)
            onChange?.(event.target.value)
          }}
        >
          <option value="">{required ? 'Select an entry' : 'Choose later'}</option>
          {entries.filter((entry) => entry.id === selected || entry.name.toLowerCase().includes(query)).map((entry) => (
            <option key={entry.id} value={entry.id}>{entry.name}</option>
          ))}
        </select>
      </label>
    </div>
  )
}

export function ValueInput({
  field, entries, entryId, name, initial, label = 'Value', required = true,
}: {
  field: WikiField; entries: WikiEntry[]; entryId: string; name: string; initial?: WikiValue; label?: string; required?: boolean
}) {
  if (field.target_kinds.length) {
    const selectedKind = entries.find((entry) => entry.id === entryId)?.kind
    return (
      <EntryPicker name={name} label={label} initial={initial?.toString()} required={required}
        entries={entries.filter((entry) => field.target_kinds.includes(entry.kind) && entry.id !== entryId
          && (field.key !== 'inherits_from' || entry.kind === selectedKind))} />
    )
  }
  if (field.value_kind === 'distribution') {
    return <DistributionInput name={name} label={label} initial={initial} required={required} />
  }
  if (field.value_kind === 'time_window') {
    return <DateWindowInput name={name} label={label} initial={initial} required={required} />
  }
  if (field.value_kind === 'probability_range') {
    return <ProbabilityRangeInput name={name} label={label} initial={initial} required={required} />
  }
  return (
    <label className="field">{label}
      {field.choices.length ? (
        <select name={name} defaultValue={initial ?? ''} required={required}>
          <option value="">{required ? 'Choose a value' : 'Choose later'}</option>
          {field.choices.map((choice) => <option key={choice} value={choice}>{formatFieldValue(field, choice)}</option>)}
        </select>
      ) : field.value_kind === 'integer' ? (
        <input name={name} type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} defaultValue={initial} required={required} />
      ) : field.value_kind === 'decimal' ? (
        <input name={name} inputMode="decimal" pattern={String.raw`-?\d{1,15}(\.\d{1,9})?`} defaultValue={initial} required={required} />
      ) : ['description', 'appearance', 'background', 'source_excerpt'].includes(field.key) ? (
        <textarea name={name} rows={3} maxLength={500} defaultValue={initial} required={required} />
      ) : (
        <input name={name} maxLength={500} defaultValue={initial} required={required} />
      )}
    </label>
  )
}

function ProbabilityRangeInput({ name, label, initial, required }: {
  name: string; label: string; initial?: WikiValue; required: boolean
}) {
  const [initialLower, initialUpper] = String(initial ?? '').split(':')
  const [lower, setLower] = useState(initialLower)
  const [upper, setUpper] = useState(initialUpper ?? '')
  return <fieldset className="wiki-change-fields">
    <legend>{label}</legend>
    <input type="hidden" name={name} value={lower || upper ? lower + ':' + upper : ''} />
    <div className="wiki-form-row">
      <label className="field">Lower probability<input value={lower} type="number" min={0} max={1}
        step="any" onChange={(event) => setLower(event.target.value)} required={required || Boolean(upper)} /></label>
      <label className="field">Upper probability<input value={upper} type="number" min={0} max={1}
        step="any" onChange={(event) => setUpper(event.target.value)} required={required || Boolean(lower)} /></label>
    </div>
  </fieldset>
}

function DateWindowInput({ name, label, initial, required }: {
  name: string; label: string; initial?: WikiValue; required: boolean
}) {
  const [initialStart, initialEnd] = String(initial ?? '').split(':')
  const [precision, setPrecision] = useState(initial === 'unknown' ? 'unknown' : initialEnd || required ? 'bounded' : '')
  const [earliest, setEarliest] = useState(initialEnd ? initialStart : '')
  const [latest, setLatest] = useState(initialEnd ?? '')
  const value = precision === 'bounded' && earliest && latest ? earliest + ':' + latest : precision === 'unknown' ? 'unknown' : ''
  return <fieldset className="wiki-change-fields">
    <legend>{label}</legend>
    <input type="hidden" name={name} value={value} />
    <label className="field">Date precision<select value={precision} onChange={(event) => setPrecision(event.target.value)}>
      {!required && <option value="">Unspecified</option>}
      <option value="bounded">Bounded date</option>
      <option value="unknown">Unknown date</option>
    </select></label>
    {precision === 'bounded' && <div className="wiki-form-row">
      <label className="field">Earliest possible time<input type="number" min={0} max={Number.MAX_SAFE_INTEGER}
        step={1} required value={earliest} onChange={(event) => setEarliest(event.target.value)} /></label>
      <label className="field">Latest possible time<input type="number" min={0} max={Number.MAX_SAFE_INTEGER}
        step={1} required value={latest} onChange={(event) => setLatest(event.target.value)} /></label>
    </div>}
  </fieldset>
}

export function readValue(value: FormDataEntryValue | null, field: WikiField): WikiValue {
  const text = String(value ?? '')
  return field.value_kind === 'integer' ? Number(text) : text
}

function PersonSelect({ name, label, entries, optional = false }: { name: string; label: string; entries: WikiEntry[]; optional?: boolean }) {
  return <EntryPicker name={name} label={label} entries={entries.filter(isWikiActor)} required={!optional} />
}

export function CitationInput({ entries, initial, name = 'citation_id', label = 'Source article' }: {
  entries: WikiEntry[]; initial?: string | null; name?: string; label?: string
}) {
  return <EntryPicker name={name} label={label} entries={entries.filter((entry) => entry.kind === 'source')}
    initial={initial ?? undefined} required={false} />
}

export function QualifierInput({ field, entries, name, initial }: {
  field: WikiField; entries: WikiEntry[]; name: string; initial?: string | null
}) {
  if (!field.qualifier_kind) return null
  return <EntryPicker name={name} label={field.qualifier_kind === 'group' ? 'In group (optional)' : kindLabel[field.qualifier_kind]}
    required={field.qualifier_required} entries={entries.filter((entry) => entry.kind === field.qualifier_kind)}
    initial={initial ?? undefined} />
}

export function optionalTime(values: FormData, name: string) {
  const value = values.get(name)
  return value ? Number(value) : null
}

function CanonicalForm({ mode, fact, claim, initialField, initialQualifier, entry, fields, entries, at, relatedEvents, ...actions }: EntryFormProps & {
  mode: 'fact' | 'claim' | 'correct' | 'correct-claim'; fact?: WikiAssertion; claim?: WikiClaim; initialField?: string
  initialQualifier?: string
}) {
  const record = fact ?? claim
  const isStatement = mode === 'claim' || mode === 'correct-claim'
  const [precision, setPrecision] = useState<EventDatePrecision>(claim?.date_precision ?? 'exact')
  const validFields = fields.filter((field) => field.kinds.includes(entry.kind) && (mode !== 'fact' || !field.initial_only))
  const [fieldKey, setFieldKey] = useState(record?.field ?? initialField ?? validFields[0].key)
  const field = validFields.find((item) => item.key === fieldKey)!
  const title = fact ? 'Correct value' : claim ? 'Correct claim' : isStatement ? 'Record claim' : 'Record fact'
  const standaloneHealthFact = fact && !fact.event_id && field.kinds.length === 1 && field.kinds[0] === 'health_case'
  const subjectEvents = fact?.field === 'health_subject' ? relatedEvents?.filter((event) => (
    event.changes.some((change) => change.entry_id === entry.id) &&
    event.changes.some((change) => change.entry_id === fact.value)
  )) ?? [] : []

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const value = readValue(values.get('value'), field)
    const source = String(values.get('source') ?? '')
    const citation_id = String(values.get('citation_id') ?? '') || null
    const author_only = values.has('author_only')
    const details = { value, author_only, source, citation_id }
    const unit = values.has('bind_unit') ? { bind_unit: true } : {}
    if (fact) {
      const start = standaloneHealthFact ? Number(values.get('corrected_start')) : fact.declared_interval.from_tick
      return actions.onSave({ op: 'correct_fact', assertion_id: fact.id, ...details, ...unit,
        ...(start !== null && start !== fact.declared_interval.from_tick ? { from_tick: start } : {}) })
    }
    const dates = {
      date_precision: precision, tick: optionalTime(values, 'tick'),
      start_tick: optionalTime(values, 'statement_start'), end_tick: optionalTime(values, 'statement_end'),
    }
    const supporting = isStatement ? {
      additional_citation_ids: values.getAll('additional_citations').map(String),
      anchor_event_id: String(values.get('anchor_event_id') ?? '') || null,
    } : {}
    if (claim) return actions.onSave({ op: 'correct_claim', claim_id: claim.id, ...details, ...dates, ...unit, ...supporting })
    const qualifier = String(values.get('qualifier_id') ?? '')
    const change = {
      entry_id: entry.id, field: field.key, ...details,
      ...(qualifier ? { qualifier_id: qualifier } : {}),
    }
    actions.onSave(isStatement
      ? { ...change, ...dates, ...supporting, op: 'record_claim', speaker_id: String(values.get('speaker_id') ?? '') || null }
      : {
          ...change, op: 'record_fact', from_tick: Number(values.get('from_tick')),
          until_tick: optionalTime(values, 'until_tick'),
        })
  }
  return (
    <form className="wiki-form" aria-label={title} onSubmit={submit}>
      <h2>{title}</h2>
      {record ? <p className="muted">{fieldName(field, entry.kind)}{fact && ' · ' + assertionIntervalText(fact)}</p> : (
        <label className="field">Field
          <select value={fieldKey} onChange={(event) => setFieldKey(event.target.value)}>
            {validFields.map((item) => <option key={item.key} value={item.key}>
              {item.key === 'located_in' && entry.kind === 'place' ? 'Parent place' : fieldName(item, entry.kind)}
            </option>)}
          </select>
        </label>
      )}
      {fact?.field === 'health_subject' && <div className="notice">
        <p>The affected individual applies from the condition start. Timeline effects keep their saved targets.</p>
        {subjectEvents.length > 0 && <p>Review these events after changing the individual: {subjectEvents.map((item) => item.name).join(', ')}.</p>}
      </div>}
      {standaloneHealthFact && <TimeInput name="corrected_start"
        label={field.initial_only ? 'Condition start time' : 'Effective from'} day={fact.declared_interval.from_tick} />}
      <ValueInput key={fieldKey} field={field} entries={entries} entryId={entry.id} name="value" initial={record?.value} />
      {!record && <QualifierInput key={'qualifier-' + fieldKey} field={field} entries={entries} name="qualifier_id"
        initial={fieldKey === initialField ? initialQualifier : undefined} />}
      {record?.qualifier_id && <p className="muted">{entries.find((item) => item.id === record.qualifier_id)?.name}</p>}
      {field.uses_unit && (record ? <>
        <p className="muted">{record.unit ? 'Recorded unit is ' + record.unit + '.' : 'This measurement has no recorded unit.'}</p>
        {(!isStatement || precision === 'exact') && <label className="wiki-checkbox">
          <input type="checkbox" name="bind_unit" /> Use the definition’s unit at the record’s date
        </label>}
      </> : <p className="muted">An exact date records the unit from the selected definition.</p>)}
      {mode === 'claim' && <PersonSelect name="speaker_id" label="Speaker" entries={entries} optional />}
      {isStatement && <>
        <label className="field">Related event<select name="anchor_event_id" defaultValue={claim?.anchor_event_id ?? ''}>
          <option value="">No related event</option>
          {relatedEvents?.filter((event) => event.node_kind !== 'group').map((event) => (
            <option key={event.id} value={event.id}>{event.name}</option>
          ))}
        </select></label>
        <label className="field">Statement date precision<select value={precision} onChange={(change) => setPrecision(change.target.value as EventDatePrecision)}>
          <option value="exact">Exact time</option><option value="bounded">Approximate range</option><option value="unknown">Unknown</option>
        </select></label>
        {precision === 'exact' && <TimeInput name="tick" label="Statement time" day={claim ? claim.tick : at} />}
        {precision === 'bounded' && <div className="wiki-form-row">
          <TimeInput name="statement_start" label="Earliest statement time" day={claim?.start_tick} />
          <TimeInput name="statement_end" label="Latest statement time" day={claim?.end_tick} />
        </div>}
      </>}
      {!record && !isStatement && <div className="wiki-form-row">
        <TimeInput name="from_tick" label="Effective from" day={at} />
        <TimeInput name="until_tick" label="Effective until (optional)" optional />
      </div>}
      {mode === 'claim' && <p className="muted">Choose a speaker or cite a source article.</p>}
      <CitationInput entries={entries} initial={record?.citation_id} />
      {isStatement && <EntryChoices label="Additional source articles" name="additional_citations"
        entries={entries.filter((candidate) => candidate.kind === 'source')} initial={claim?.additional_citation_ids ?? []} />}
      <label className="field">Source (optional)<input name="source" maxLength={500} defaultValue={record?.source} /></label>
      <label className="wiki-checkbox"><input type="checkbox" name="author_only" defaultChecked={record?.author_only} /> Author only</label>
      <Actions {...actions} submit={record ? 'Save correction' : isStatement ? 'Save claim' : 'Save fact'} />
    </form>
  )
}

export function EntryChoices({ label, name, entries, initial }: {
  label: string; name: string; entries: Pick<WikiEntry, 'id' | 'name'>[]; initial: string[]
}) {
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState(initial)
  const query = filter.trim().toLowerCase()
  const options = entries.filter((entry) => selected.includes(entry.id) || entry.name.toLowerCase().includes(query))
  return (
    <fieldset className="wiki-change-fields wiki-link-choices">
      <legend>{label}</legend>
      {entries.length > 0 && <input type="search" aria-label={'Find ' + label.toLowerCase()}
        value={filter} placeholder="Filter by name" onChange={(event) => setFilter(event.target.value)} />}
      <div className="wiki-option-list">
        {options.map((entry) => (
          <label key={entry.id} className="wiki-checkbox">
            <input
              type="checkbox" name={name} value={entry.id} checked={selected.includes(entry.id)}
              onChange={(event) => setSelected((ids) => event.target.checked ? [...ids, entry.id] : ids.filter((id) => id !== entry.id))}
            /> {entry.name}
          </label>
        ))}
        {options.length === 0 && <p className="muted">{entries.length ? 'No matches.' : 'No entries of this type yet.'}</p>}
      </div>
    </fieldset>
  )
}

export function readEventContext(values: FormData) {
  return {
    summary: String(values.get('summary') ?? ''), method: String(values.get('method') ?? ''),
    significance: (values.get('significance') ?? '') as EventSignificance | '',
    cause_event_ids: values.getAll('cause_events').map(String),
    cause_assertion_ids: values.getAll('cause_assertions').map(String),
    purpose_ids: values.getAll('purposes').map(String), backstory_ids: values.getAll('backstories').map(String),
    fulfillment_ids: values.getAll('fulfillments').map(String),
    behavior_ids: values.getAll('behaviors').map(String),
    era_ids: values.getAll('eras').map(String),
  }
}

export function EventSignificanceField({ initial }: { initial?: EventSignificance }) {
  return <label className="field">Significance
    <select name="significance" defaultValue={initial ?? ''}>
      <option value="">Unclassified</option>
      {Object.entries(eventSignificances).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select>
  </label>
}

export type EventContextProps = {
  worldId: string; entries: WikiEntry[]; fields: WikiField[]; at: number | null; event?: WikiEvent; events?: WikiEvent[]
}

export function EventContextFields({ worldId, entries, fields, at, event, events }: EventContextProps) {
  const [open, setOpen] = useState(false)
  const [timeline, setTimeline] = useState<WikiEvent[]>([])
  const [timelineError, setTimelineError] = useState(false)
  const [subject, setSubject] = useState('')
  const [source, setSource] = useState<{ subject: string; facts: WikiAssertion[]; failed?: boolean }>()
  const [candidate, setCandidate] = useState('')
  const [causes, setCauses] = useState(event?.cause_state ?? [])

  useEffect(() => {
    if (events || !open) return
    const controller = new AbortController()
    void getWiki(worldId, { section: 'timeline', at, viewAs: '', entryId: '' }, controller.signal).then((view) => {
      setTimeline(view.timeline ?? [])
      setTimelineError(false)
    }).catch(() => { if (!controller.signal.aborted) setTimelineError(true) })
    return () => controller.abort()
  }, [worldId, at, events, open])

  useEffect(() => {
    if (!subject) return
    const controller = new AbortController()
    void getWiki(worldId, { at, viewAs: '', entryId: subject }, controller.signal).then((view) => {
      setSource({ subject, facts: view.article?.assertions ?? [] })
    }).catch(() => {
      if (!controller.signal.aborted) setSource({ subject, facts: [], failed: true })
    })
    return () => controller.abort()
  }, [worldId, at, subject])

  const storedCauseEvents = event?.cause_event_ids ?? []
  const eventOptions = (events ?? timeline).filter((item) => item.id !== event?.id)
  const missingEventOptions = storedCauseEvents.filter((id) => !eventOptions.some((item) => item.id === id))
  const sourceOptions = source?.subject === subject
    ? source.facts.filter((fact) => fact.event_id !== event?.id && !causes.some((item) => item.id === fact.id)) : []
  const causeCandidate = sourceOptions.find((fact) => fact.id === candidate)
  const linked = (role: 'purpose' | 'backstory' | 'era' | 'fulfillment' | 'behavior') =>
    event?.links.filter((link) => link.role === role).map((link) => link.entry_id) ?? []
  const hasContext = Boolean(storedCauseEvents.length || causes.length || linked('purpose').length
    || linked('backstory').length || linked('era').length || linked('fulfillment').length || linked('behavior').length)

  function factLabel(fact: WikiAssertion) {
    const definition = fields.find((field) => field.key === fact.field)
    const name = entries.find((item) => item.id === fact.value)?.name
    const qualifier = entries.find((item) => item.id === fact.qualifier_id)?.name
    const value = name ?? formatFieldValue(definition, fact.value)
    return [definition?.label ?? fact.field, qualifier, value, assertionIntervalText(fact)].filter((part) => part != null).join(' · ')
  }

  return (
    <>
      <label className="field">Summary<input name="summary" maxLength={500} defaultValue={event?.summary} /></label>
      <label className="field">How<textarea name="method" rows={2} maxLength={1500} defaultValue={event?.method} /></label>
      <details className="wiki-event-options" open={hasContext} onToggle={(toggle) => setOpen(toggle.currentTarget.open)}>
        <summary>Cause, purpose, and context</summary>
        {timelineError && <p className="muted">Cause events could not load. Close and reopen these details to retry.</p>}
        <EntryChoices label="Cause events" name="cause_events" initial={storedCauseEvents}
          entries={[...eventOptions, ...missingEventOptions.map((id) => ({ id, name: 'Saved cause event' }))]} />
        <fieldset className="wiki-change-fields">
          <legend>Cause state</legend>
          <EntryPicker label="Cause state subject" entries={entries} required={false} onChange={(id) => {
            setSubject(id)
            setCandidate('')
          }} />
          {subject && source?.subject !== subject && <p className="muted">Loading dated facts…</p>}
          {subject && source?.subject === subject && source.failed && <p className="muted">Could not load facts for this entry.</p>}
          {subject && source?.subject === subject && !source.failed && (
            <div className="wiki-form-row">
              <label className="field">State fact<select value={candidate} onChange={(change) => setCandidate(change.target.value)}>
                <option value="">{sourceOptions.length ? 'Choose a fact' : 'No other facts available'}</option>
                {sourceOptions.map((fact) => <option key={fact.id} value={fact.id}>{factLabel(fact)}</option>)}
              </select></label>
              <button className="button secondary" type="button" disabled={!causeCandidate || causes.length >= 40}
                onClick={() => {
                  if (causeCandidate) setCauses((items) => [...items, { ...causeCandidate, entry_id: subject }])
                  setCandidate('')
                }}>Add cause state</button>
            </div>
          )}
          {causes.length > 0 && <ul className="wiki-records">{causes.map((fact) => (
            <li className="wiki-record" key={fact.id}>
              <input type="hidden" name="cause_assertions" value={fact.id} />
              <span>{entries.find((item) => item.id === fact.entry_id)?.name} · {factLabel(fact)}</span>
              <button className="button secondary" type="button"
                onClick={() => setCauses((items) => items.filter((item) => item.id !== fact.id))}>Remove cause state</button>
            </li>
          ))}</ul>}
        </fieldset>
        <div className="wiki-event-links">
          <EntryChoices label="Purpose goals" name="purposes" entries={entries.filter((entry) => entry.kind === 'goal')} initial={linked('purpose')} />
          <EntryChoices label="Fulfillment evidence" name="fulfillments" initial={linked('fulfillment')}
            entries={entries.filter((entry) => entry.kind === 'requirement' || entry.kind === 'method_step')} />
          <EntryChoices label="Recorded behaviors" name="behaviors" initial={linked('behavior')}
            entries={entries.filter((entry) => entry.kind === 'behavior')} />
          <EntryChoices label="Backstory of" name="backstories" entries={entries} initial={linked('backstory')} />
          <EntryChoices label="Eras" name="eras" entries={entries.filter((entry) => entry.kind === 'era')} initial={linked('era')} />
        </div>
      </details>
    </>
  )
}

export function WikiEventForm({ worldId, entry, fields, entries, at, event, events, parents = [], parentId, action, ruleOptions = [], ...actions }: Omit<EntryFormProps, 'entry'> & {
  worldId: string; events?: WikiEvent[]
  entry?: WikiEntry; event?: WikiEvent; parents?: WikiEvent[]; parentId?: string; action?: boolean
}) {
  const fieldsFor = (id: string) => fields.filter((field) => {
    const kind = entries.find((item) => item.id === id)?.kind
    return kind !== undefined && field.kinds.includes(kind) && !field.initial_only
  })
  const initialFields = entry ? fieldsFor(entry.id) : []
  const preferredField = entry?.kind === 'health_case' ? 'health_course' : 'status'
  const defaultField = initialFields.find((field) => field.key === preferredField)?.key ?? initialFields[0]?.key ?? ''
  const [rows, setRows] = useState(entry && defaultField ? [{ id: 0, entryId: entry.id, field: defaultField }] : [])
  const [nextId, setNextId] = useState(1)
  const [ability, setAbility] = useState(event?.ability_use?.ability_id ?? '')
  const [precision, setPrecision] = useState<EventDatePrecision>(event?.date_precision ?? 'exact')
  const savedRules = event?.rule_discovery?.associations ?? []
  const [ruleEdits, setRuleEdits] = useState<Record<string, WikiEventRuleEdit>>({})
  const availableRules = ruleOptions.filter(rule => Object.values(rule.definition.roles).every(domain =>
    !domain.startsWith('many:') && !domain.startsWith('quantity:') && domain !== 'boolean' && domain !== 'text'))
  function updateRuleEdit(key: string, next?: WikiEventRuleEdit) {
    setRuleEdits(current => {
      const updated = { ...current }
      if (next) updated[key] = next
      else delete updated[key]
      return updated
    })
  }
  function boundChoices(domain: string) {
    const kind = domain.replace(/^ref:/, '')
    return kind === 'occurrence' ? (events ?? []).filter(item => item.node_kind !== 'group')
      : entries.filter(item => kind === 'character' ? isWikiActor(item) : item.kind === kind)
  }
  const canChangePrecision = !entry && !event?.changes.some(change => change.intent !== 'canonical_history')
  const title = event ? 'Edit event details' : entry ? 'Record dated change' : action ? 'Record action' : 'New event'
  function submit(submission: FormEvent<HTMLFormElement>) {
    submission.preventDefault()
    const values = new FormData(submission.currentTarget)
    const edits = Object.values(ruleEdits).filter(edit => {
      if (edit.mode !== 'edit') return true
      const saved = savedRules.find(row => row.id === edit.association_id)
      return Object.entries(edit.bindings).some(([role, id]) => saved?.bindings[role]?.id !== id)
    })
    const details = {
      ...(edits.length ? { rule_association_edits: edits } : {}),
      ...readEventContext(values), name: String(values.get('name')), source: String(values.get('source') ?? ''),
      citation_id: String(values.get('citation_id') ?? '') || null,
      description: String(values.get('description') ?? ''),
      participant_ids: values.getAll('participants').map(String),
      performer_ids: values.getAll('performers').map(String),
      target_ids: values.getAll('targets').map(String),
      place_ids: values.getAll('places').map(String), item_ids: values.getAll('items').map(String),
      ability_use: ability ? { ability_id: ability, actor_id: String(values.get('actor_id')) } : null,
      start_tick: optionalTime(values, 'start_tick'), end_tick: optionalTime(values, 'end_tick'),
    }
    const date = { tick: precision === 'exact' ? optionalTime(values, 'tick') : null, date_precision: precision }
    if (event) {
      actions.onSave({ ...details, ...(canChangePrecision ? date : {}), op: 'edit_event', event_id: event.id })
    } else {
      const changes = rows.map((row) => {
        const qualifier = String(values.get('qualifier-' + row.id) ?? '')
        const mode = String(values.get('mode-' + row.id)) as 'set' | 'add' | 'end'
        return {
          entry_id: row.entryId, field: row.field,
          value: readValue(values.get('value-' + row.id), fields.find((field) => field.key === row.field)!),
          author_only: values.has('author-only-' + row.id), mode,
          ...(qualifier ? { qualifier_id: qualifier } : {}),
        }
      })
      const parent = parents.length ? String(values.get('parent_id') ?? '') : parentId
      actions.onSave({
        ...details, ...date, op: 'record_event', changes,
        ...(parent ? { parent_id: parent } : {}), ...(action ? { node_kind: 'action' } : {}),
      })
    }
  }
  return (
    <form className="wiki-form wiki-event-form" aria-label={title} onSubmit={submit}>
      <h2>{title}</h2>
      <div className="wiki-form-row">
        <label className="field">Event name<input name="name" maxLength={120} defaultValue={event?.name} required /></label>
        <EventSignificanceField initial={event?.significance} />
        {canChangePrecision && <label className="field">Date precision
          <select value={precision} disabled={rows.length > 0} onChange={(change) => setPrecision(change.target.value as EventDatePrecision)}>
            <option value="exact">Exact time</option><option value="bounded">Approximate range</option><option value="unknown">Unknown</option>
          </select>
        </label>}
      </div>
      {precision === 'exact' && (event && !canChangePrecision
        ? <p className="muted">Effective at time {event.tick}</p>
        : <TimeInput name="tick" label="Event time" day={event ? event.tick : at} />)}
      {!event && parents.length > 0 && <EntryPicker name="parent_id" label="Parent event (optional)"
        entries={parents} initial={parentId} required={false} />}
      {precision === 'exact' && <details className="wiki-event-options" open={event?.date_precision === 'exact' && (event.start_tick !== null || event.end_tick !== null)}>
        <summary>Event duration</summary>
        <div className="wiki-form-row">
          <TimeInput name="start_tick" label="Start time (optional)" day={event?.date_precision === 'exact' ? event.start_tick : null} optional />
          <TimeInput name="end_tick" label="End time (optional)" day={event?.date_precision === 'exact' ? event.end_tick : null} optional />
        </div>
      </details>}
      {precision === 'bounded' && <div className="wiki-form-row">
        <TimeInput name="start_tick" label="Earliest possible time" day={event?.date_precision === 'bounded' ? event.start_tick : null} />
        <TimeInput name="end_tick" label="Latest possible time" day={event?.date_precision === 'bounded' ? event.end_tick : null} />
      </div>}
      {precision !== 'exact' && <p className="muted">Applying a dated state change requires an exact effective time.</p>}
      <label className="field">What happened<textarea name="description" rows={3} maxLength={1500} defaultValue={event?.description} /></label>
      <EventContextFields worldId={worldId} entries={entries} fields={fields} at={at} event={event} events={events} />
      <details className="wiki-event-options" open={!entry || Boolean(event)}>
        <summary>Performers, participants, places, and items</summary>
        <EntryChoices label="Performed by" name="performers" entries={entries.filter(canPerformEvent)}
          initial={event?.links.filter((link) => link.role === 'performer').map((link) => link.entry_id) ?? []} />
        <EntryChoices label="Targets" name="targets" entries={entries}
          initial={event?.links.filter((link) => link.role === 'target').map((link) => link.entry_id) ?? []} />
        <div className="wiki-event-links">
          <EntryChoices label="Participants" name="participants" entries={entries.filter((e) => isWikiActor(e) || e.kind === 'group')}
            initial={event?.links.filter((link) => link.role === 'participant').map((link) => link.entry_id) ?? []} />
          <EntryChoices label="Places" name="places" entries={entries.filter((e) => e.kind === 'place')}
            initial={event?.links.filter((link) => link.role === 'place').map((link) => link.entry_id) ?? []} />
          <EntryChoices label="Items" name="items" entries={entries.filter((e) => e.kind === 'item')}
            initial={event?.links.filter((link) => link.role === 'item').map((link) => link.entry_id) ?? []} />
        </div>
      </details>
      {(savedRules.length > 0 || availableRules.length > 0) && <details className="wiki-event-options" open={savedRules.length > 0}>
        <summary>Rule applications</summary>
        {savedRules.map(row => {
          const edit = ruleEdits[row.id]
          const revision = ruleOptions.find(rule => rule.id === row.revision_id)
          const name = entries.find(item => item.id === (row.rule_entry_id ?? revision?.definition.entry))?.name ?? 'Saved rule'
          return <fieldset key={row.id} disabled={actions.busy}>
            <legend>{name} · {row.revision_number ? `revision ${row.revision_number}` : row.revision_id}</legend>
            {Object.entries(row.bindings).map(([role, bound]) => {
              const choices = boundChoices(bound.kind)
              const previous = choices.find(item => item.id === bound.id)?.name ?? bound.id
              return edit?.mode === 'edit' ? <label className="field" key={role}>{role} · saved as {previous}
                <select required value={edit.bindings[role]} onChange={change => updateRuleEdit(row.id,
                  { ...edit, bindings: { ...edit.bindings, [role]: change.currentTarget.value } })}>
                  {!choices.some(item => item.id === bound.id) && <option value={bound.id}>{previous}</option>}
                  {choices.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
              </label> : <p key={role}>{role} · {previous}</p>
            })}
            {!!row.inputs && <p>Saved typed inputs for {Object.keys(row.inputs).join(', ')} are kept with this application.</p>}
            {edit?.mode === 'remove' && <p role="status">This application will be removed when you save the event.</p>}
            {edit ? <button type="button" className="button secondary" onClick={() => updateRuleEdit(row.id)}>Undo application change</button>
              : <div className="form-actions">
                <button type="button" className="button secondary" onClick={() => updateRuleEdit(row.id,
                  { mode: 'edit', association_id: row.id, revision_id: row.revision_id,
                    bindings: Object.fromEntries(Object.entries(row.bindings).map(([role, bound]) => [role, bound.id])) })}>Edit bindings</button>
                <button type="button" className="button secondary" onClick={() => updateRuleEdit(row.id,
                  { mode: 'remove', association_id: row.id })}>Remove application</button>
              </div>}
          </fieldset>
        })}
        {Object.entries(ruleEdits).map(([key, edit]) => edit.mode === 'add' && <fieldset key={key} disabled={actions.busy}>
          <legend>New rule application</legend>
          <label className="field">Rule revision<select required value={edit.revision_id} onChange={change => {
            const selected = availableRules.find(rule => rule.id === change.currentTarget.value)
            updateRuleEdit(key, { mode: 'add', revision_id: selected?.id ?? '',
              bindings: Object.fromEntries(Object.keys(selected?.definition.roles ?? {}).map(role => [role, ''])) })
          }}>
            <option value="">Choose a rule</option>
            {availableRules.map(rule => <option key={rule.id} value={rule.id}>
              {entries.find(item => item.id === rule.definition.entry)?.name ?? rule.definition.purpose} · revision {rule.revision}
            </option>)}
          </select></label>
          {Object.entries(availableRules.find(rule => rule.id === edit.revision_id)?.definition.roles ?? {}).map(([role, domain]) =>
            <label className="field" key={role}>{role}<select required value={edit.bindings[role]}
              onChange={change => updateRuleEdit(key, { ...edit, bindings: { ...edit.bindings, [role]: change.currentTarget.value } })}>
              <option value="">Choose a record</option>{boundChoices(domain).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select></label>)}
          <button type="button" className="button secondary" onClick={() => updateRuleEdit(key)}>Cancel new application</button>
        </fieldset>)}
        {availableRules.length > 0 && <button type="button" className="button secondary"
          disabled={actions.busy || Object.keys(ruleEdits).length >= 40}
          onClick={() => updateRuleEdit(crypto.randomUUID(), { mode: 'add', revision_id: '', bindings: {} })}>Add rule application</button>}
      </details>}
      {entries.some((item) => item.kind === 'ability') && (
        <details className="wiki-event-options" open={Boolean(event?.ability_use)}>
          <summary>Ability used</summary>
          <div className="wiki-form-row">
            <EntryPicker label="Ability definition" entries={entries.filter((e) => e.kind === 'ability')}
              initial={ability} required={false} onChange={setAbility} />
            {ability && <EntryPicker name="actor_id" label="Used by" entries={entries.filter(isWikiActor)}
              initial={event?.ability_use?.actor_id} />}
          </div>
        </details>
      )}
      {!event && rows.map((row, index) => (
        <fieldset key={row.id} className="wiki-change-fields">
          <legend>Change {index + 1}</legend>
          {!entry && (
            <EntryPicker label="Affected entry" entries={entries} initial={row.entryId} onChange={(id) => {
              setRows((current) => current.map((candidate) => candidate.id === row.id
                ? { ...candidate, entryId: id, field: fieldsFor(id)[0]?.key ?? '' } : candidate))
            }} />
          )}
          {row.entryId && <>
          <label className="field">Field
            <select value={row.field} onChange={(event) => setRows((current) => current.map(
              (candidate) => candidate.id === row.id ? { ...candidate, field: event.target.value } : candidate,
            ))}>
              {fieldsFor(row.entryId).map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
            </select>
          </label>
          <ValueInput
            key={row.entryId + ':' + row.field} entryId={row.entryId} entries={entries} name={'value-' + row.id}
            field={fields.find((item) => item.key === row.field)!}
          />
          <QualifierInput key={'qualifier-' + row.entryId + ':' + row.field} field={fields.find((item) => item.key === row.field)!}
            entries={entries} name={'qualifier-' + row.id} />
          <label className="field">Change type
            <select key={row.field} name={'mode-' + row.id} defaultValue={fields.find((item) => item.key === row.field)?.many ? 'add' : 'set'}>
              <option value="set">Set value</option>
              <option value="add">Add value or relationship</option>
              <option value="end">End value or relationship</option>
            </select>
          </label>
          <label className="wiki-checkbox"><input type="checkbox" name={'author-only-' + row.id} /> Author only</label>
          </>}
          <button className="button secondary" type="button" onClick={() => setRows((all) => all.filter((item) => item.id !== row.id))}>
            Remove change
          </button>
        </fieldset>
      ))}
      {!event && precision === 'exact' && entries.length > 0 && rows.length < 40 && (
        <button className="button secondary wiki-add-change" type="button" onClick={() => {
          const available = entry && fieldsFor(entry.id).find((field) => !rows.some((row) => row.field === field.key))
          setRows([...rows, { id: nextId, entryId: entry?.id ?? '', field: available?.key ?? defaultField }])
          setNextId(nextId + 1)
        }}>{rows.length ? 'Add another change' : 'Add a state change'}</button>
      )}
      <CitationInput entries={entries} initial={event?.citation_id} />
      <label className="field">Source (optional)<input name="source" maxLength={500} defaultValue={event?.source} /></label>
      <Actions {...actions} submit={event ? 'Save event details' : entry ? 'Save dated change' : action ? 'Save action' : 'Save event'} />
    </form>
  )
}

export function WikiEvidenceForm({ edit, entries, at, ...actions }: FormActions & {
  edit: Extract<ArticleEdit, { kind: 'correct-date' | 'observe' }>; entries: WikiEntry[]; at: number | null
}) {
  const date = edit.kind === 'correct-date'
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const tick = Number(values.get('tick'))
    const learningSource = String(values.get('learning_source_id') ?? '')
    actions.onSave(edit.kind === 'correct-date'
      ? { op: 'correct_event_date', event_id: edit.event.id, tick }
      : {
          op: 'record_observation', observer_id: String(values.get('observer_id')), source_id: edit.source.id,
          source_kind: edit.sourceKind, learned_at: tick, learning_note: String(values.get('learning_note') ?? ''),
          author_only: values.has('author_only'),
          ...(learningSource ? { learning_source_id: learningSource } : {}),
          ...(optionalTime(values, 'about_tick') === null ? {} : { about_tick: Number(values.get('about_tick')) }),
        })
  }
  const title = date ? 'Correct event date' : 'Record observation'
  return (
    <form className="wiki-form" aria-label={title} onSubmit={submit}>
      <h2>{title}</h2>
      {edit.kind === 'correct-date' ? <p className="muted">{edit.event.name}</p> : (
        <PersonSelect name="observer_id" label="Observer" entries={entries} />
      )}
      <TimeInput
        name="tick" label={date ? 'Corrected event time' : 'Learned at'}
        day={edit.kind === 'correct-date' ? edit.event.tick : at === null ? null
          : Math.max(at, 'declared_interval' in edit.source ? edit.source.declared_interval.from_tick ?? at : edit.source.tick ?? edit.source.start_tick ?? 0)}
      />
      {edit.kind === 'observe' && <>
        <TimeInput name="about_tick" label="About time (optional)" optional />
        <label className="field">How they learned it (optional)<textarea name="learning_note" rows={3} maxLength={500} /></label>
        <CitationInput entries={entries} name="learning_source_id" label="Learning source (optional)" />
        <label className="wiki-checkbox">
          <input type="checkbox" name="author_only" defaultChecked={edit.privateSource || edit.source.author_only} /> Author only
        </label>
      </>}
      <Actions {...actions} submit={date ? 'Save corrected date' : 'Save observation'} />
    </form>
  )
}

export function WikiEditForm({ edit, overview, sections, propositions, ...props }: EntryFormProps & {
  edit: ArticleEdit; worldId: string; overview?: string; sections?: WikiArticleSection[]; propositions?: WikiProposition[]
}) {
  if (edit.kind === 'event') return <WikiEventForm {...props} />
  if (edit.kind === 'edit-event') return <WikiEventForm {...props} entry={undefined} event={edit.event} />
  if (edit.kind === 'correct-date' || edit.kind === 'observe') return <WikiEvidenceForm {...props} edit={edit} />
  if (edit.kind === 'rename') return <RenameForm {...props} />
  if (edit.kind === 'variant-origin') return <VariantOriginForm {...props} originId={edit.originId} />
  if (edit.kind === 'overview') return <OverviewForm {...props} overview={overview} />
  if (edit.kind === 'sections') return <ArticleSectionsForm {...props} initial={sections ?? []} />
  if (edit.kind === 'learn') return <LearnAbilityForm {...props} learned={edit.learned} />
  if (edit.kind === 'ability-assignment') return <AbilityAssignmentForm {...props} learned={edit.learned} />
  if (edit.kind === 'quest-award') return <QuestAwardForm {...props} />
  if (edit.kind === 'discovery') return <DiscoveryForm {...props} discovery={edit.discovery} />
  if (edit.kind === 'correct') return <CanonicalForm {...props} mode="correct" fact={edit.fact} />
  if (edit.kind === 'correct-claim') return <CanonicalForm {...props} mode="correct-claim" claim={edit.claim} />
  if (edit.kind === 'proposition') return <PropositionForm {...props} record={edit.record} />
  if (edit.kind === 'belief-change') return <PropositionForm {...props} previous={edit.record} />
  if (edit.kind === 'causal-account') return <CausalAccountForm {...props} account={edit.account} propositions={propositions ?? []} />
  if (edit.kind === 'event-report') return <WikiEventReportForm {...props} event={edit.event} report={edit.report} />
  if (edit.kind === 'fact') return <CanonicalForm {...props} mode="fact" initialField={edit.field} initialQualifier={edit.qualifierId} />
  return <CanonicalForm {...props} mode={edit.kind} />
}

function DiscoveryForm({ entry, entries, discovery, ...actions }: EntryFormProps & { discovery?: WikiDiscovery }) {
  const title = discovery ? 'Edit discovery' : 'Record discovery'
  return (
    <form className="wiki-form" aria-label={title} onSubmit={(event) => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      actions.onSave({
        op: 'set_discovery', entry_id: entry.id,
        observer_id: discovery?.observer_id ?? String(values.get('observer_id')),
        learned_at: Number(values.get('learned_at')), source: String(values.get('source') ?? ''),
      })
    }}>
      <h2>{title}</h2>
      <p className="muted">Record when a character learned that {entry.name} exists.</p>
      {discovery
        ? <p>{entries.find((item) => item.id === discovery.observer_id)?.name}</p>
        : <EntryPicker name="observer_id" label="Observer" entries={entries.filter((item) => item.id !== entry.id && isWikiActor(item))} />}
      <TimeInput name="learned_at" label="Learned at" day={discovery?.learned_at} />
      <label className="field">Source (optional)<input name="source" maxLength={500} defaultValue={discovery?.source} /></label>
      <Actions {...actions} submit="Save discovery" />
      {discovery && <button className="button secondary" type="button" disabled={actions.busy}
        onClick={() => actions.onSave({
          op: 'set_discovery', entry_id: entry.id, observer_id: discovery.observer_id, learned_at: null, source: '',
        })}>Remove explicit discovery</button>}
    </form>
  )
}

function PropositionForm({ entry, entries, fields, observations = [], record, previous, at, ...actions }: EntryFormProps & {
  record?: WikiProposition; previous?: WikiProposition
}) {
  const original = previous ?? record
  const [subjectId, setSubject] = useState(original?.subject_id ?? '')
  const [fieldKey, setField] = useState(original?.field ?? 'status')
  const subject = entries.find((item) => item.id === subjectId)
  const eligible = subject ? fields.filter((field) => field.kinds.includes(subject.kind)) : []
  const field = eligible.find((item) => item.key === fieldKey)
  const holder = entries.find((item) => item.id === original?.holder_id) ?? entry
  const goal = holder.kind === 'goal' || holder.kind === 'milestone'
  const evidence = observations.filter((observation) => observation.observer_id === holder.id)
  const observationLabels = evidence.map((observation) => {
    const subject = entries.find((candidate) => candidate.id === observation.entry_id)?.name ?? 'Record'
    const measure = fields.find((candidate) => candidate.key === observation.field)?.label ?? observation.field
    return {
      id: observation.id,
      name: subject + ' · ' + measure + ' · Learned at ' + observation.learned_at + (observation.author_only ? ' · Author only' : ''),
    }
  })
  const noun = goal ? 'desired state' : 'belief'
  const title = previous ? 'Record belief change' : (record ? 'Correct ' : 'Record ') + noun

  return (
    <form className="wiki-form" aria-label={title} onSubmit={(event) => {
      event.preventDefault()
      if (!field) return
      const data = new FormData(event.currentTarget)
      const qualifier = previous?.qualifier_id ?? String(data.get('qualifier') ?? '')
      const details = {
        holder_id: holder.id, entry_id: subjectId, field: field.key, value: readValue(data.get('value'), field),
        from_tick: Number(data.get('from_tick')), until_tick: optionalTime(data, 'until_tick'),
        about_tick: optionalTime(data, 'about_tick'), source: String(data.get('source') ?? ''),
        evidence_id: String(data.get('evidence') ?? '') || null, author_only: data.has('author_only'),
        ...(!goal && {
          additional_evidence_ids: data.getAll('additional_evidence').map(String),
          confidence: String(data.get('confidence') ?? '').trim() || null,
        }),
        ...(qualifier ? { qualifier_id: qualifier } : {}),
      }
      actions.onSave(previous ? { ...details, op: 'change_belief', previous_belief_id: previous.id } : record
        ? { ...details, op: 'correct_proposition', proposition_id: record.id }
        : { ...details, op: 'record_proposition' })
    }}>
      <h2>{title}</h2>
      <p className="muted">{holder.name}</p>
      {previous ? <>
        <p>{[subject?.name, field?.label, entries.find((item) => item.id === previous.qualifier_id)?.name].filter(Boolean).join(' · ')}</p>
        <p className="muted">The earlier belief ends at the new effective time. Its value and evidence stay in History.</p>
      </> : <EntryPicker label="Subject" entries={entries} initial={subjectId}
        onChange={(id) => { setSubject(id); setField('status') }} />}
      {field && <>
        {!previous && <label className="field">Field<select value={fieldKey} onChange={(event) => setField(event.target.value)}>
          {eligible.map((option) => <option key={option.key} value={option.key}>{option.label}</option>)}
        </select></label>}
        <ValueInput key={subjectId + ':' + fieldKey} name="value" field={field} entries={entries} entryId={subjectId}
          initial={record?.subject_id === subjectId && record.field === fieldKey ? record.value : undefined} />
        {!previous && <QualifierInput key={'qualifier-' + fieldKey} name="qualifier" field={field} entries={entries} initial={record?.qualifier_id} />}
      </>}
      <div className="wiki-form-row">
        <TimeInput name="from_tick" label="Effective from" day={previous ? undefined : record?.from_tick ?? at} />
        <TimeInput name="until_tick" label="Effective until (optional)" day={original?.until_tick ?? undefined} optional />
        <TimeInput name="about_tick" label="About time (optional)" day={record?.about_tick ?? undefined} optional />
      </div>
      {!goal && <>
        <label className="field">Confidence (0–1, optional)
          <input name="confidence" type="number" step="any" min={0} max={1} defaultValue={record?.confidence} />
        </label>
        <label className="field">Evidence (optional)
          <select name="evidence" defaultValue={record?.evidence_id ?? ''}>
            <option value="">No recorded evidence</option>
            {observationLabels.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <EntryChoices name="additional_evidence" label="Additional observations" initial={record?.additional_evidence_ids ?? []}
          entries={observationLabels} />
      </>}
      <label className="field">Source (optional)<input name="source" maxLength={500} defaultValue={record?.source} /></label>
      <label className="wiki-checkbox"><input type="checkbox" name="author_only" defaultChecked={original?.author_only} /> Author only</label>
      <Actions {...actions} submit={previous ? 'Save belief change' : 'Save ' + noun} />
    </form>
  )
}

function CausalAccountForm({ entry, entries, fields, at, account, propositions, ...actions }: EntryFormProps & {
  account?: WikiCausalAccount; propositions: WikiProposition[]
}) {
  const title = account ? 'Correct causal account' : 'Record causal account'
  const choices = new Map([
    ...propositions.filter((belief) => belief.kind === 'belief' && belief.holder_id === entry.id),
    ...(account?.terms.map((term) => term.belief) ?? []),
  ].map((belief) => [belief.id, belief]))
  const [terms, setTerms] = useState(() => (account?.terms ?? []).map((term) => ({
    phase: term.phase, belief_id: term.belief.id,
  })))
  const [phase, setPhase] = useState<CausalPhase>('cause')
  const [candidate, setCandidate] = useState('')
  const [missingTerms, setMissingTerms] = useState(false)
  const canAdd = candidate && terms.length < 40 && !terms.some((term) => term.phase === phase && term.belief_id === candidate)

  function label(belief: WikiProposition) {
    const entryName = (id: string) => entries.find((item) => item.id === id)?.name ?? id
    const field = fields.find((item) => item.key === belief.field)
    const value = field?.target_kinds.length ? entryName(String(belief.value)) : formatFieldValue(field, belief.value)
    return [entryName(belief.subject_id), field?.label ?? belief.field, value, 'from time ' + belief.from_tick].join(' · ')
  }

  function move(index: number, offset: number) {
    setTerms((current) => {
      const updated = [...current]
      const [term] = updated.splice(index, 1)
      updated.splice(index + offset, 0, term)
      return updated
    })
  }

  return <form className="wiki-form" aria-label={title} onSubmit={(event) => {
    event.preventDefault()
    if (!terms.length) { setMissingTerms(true); return }
    const data = new FormData(event.currentTarget)
    const details = {
      holder_id: entry.id, title: String(data.get('title')), applicability: String(data.get('applicability') ?? ''),
      citation_id: String(data.get('citation_id') ?? '') || null, from_tick: Number(data.get('from_tick')),
      until_tick: optionalTime(data, 'until_tick'), author_only: data.has('author_only'), terms,
    }
    actions.onSave(account
      ? { ...details, op: 'correct_causal_account', account_id: account.id }
      : { ...details, op: 'record_causal_account' })
  }}>
    <h2>{title}</h2>
    <label className="field">Account title<input name="title" maxLength={100} defaultValue={account?.title} required /></label>
    <label className="field">Applicability<textarea name="applicability" rows={2} maxLength={500} defaultValue={account?.applicability} /></label>
    <div className="wiki-form-row">
      <TimeInput name="from_tick" label="Held from time" day={account?.from_tick ?? at} />
      <TimeInput name="until_tick" label="Held until time (optional)" day={account?.until_tick} optional />
    </div>
    <EntryPicker name="citation_id" label="Source article" entries={entries.filter((candidate) => candidate.kind === 'source')}
      initial={account?.citation_id ?? undefined} required={false} />
    <fieldset className="wiki-change-fields">
      <legend>Beliefs in this account</legend>
      <p className="muted">Use beliefs already recorded for {entry.name}.</p>
      <div className="wiki-form-row">
        <label className="field">Phase<select value={phase} onChange={(event) => setPhase(event.target.value as CausalPhase)}>
          {Object.entries(causalPhases).map(([value, text]) => <option value={value} key={value}>{text}</option>)}
        </select></label>
        <EntryPicker label="Belief" entries={Array.from(choices.values(), (belief) => ({ id: belief.id, name: label(belief) }))}
          required={false} onChange={setCandidate} />
        <button type="button" className="button secondary" disabled={!canAdd} onClick={() => {
          setTerms((current) => [...current, { phase, belief_id: candidate }])
          setMissingTerms(false)
        }}>Add belief</button>
      </div>
      {missingTerms && <p role="alert" className="error-message">Add at least one belief.</p>}
      <ol className="wiki-records">{terms.map((term, index) => (
        <li className="wiki-record" key={term.phase + term.belief_id}>
          <span>{causalPhases[term.phase]} · {choices.has(term.belief_id) ? label(choices.get(term.belief_id)!) : 'Unavailable belief'}</span>
          <div className="form-actions">
            <button type="button" className="button secondary" disabled={index === 0} onClick={() => move(index, -1)}>Move up</button>
            <button type="button" className="button secondary" disabled={index === terms.length - 1} onClick={() => move(index, 1)}>Move down</button>
            <button type="button" className="button secondary" onClick={() => setTerms((current) => current.filter((_, i) => i !== index))}>Remove belief</button>
          </div>
        </li>
      ))}</ol>
    </fieldset>
    <label className="wiki-checkbox"><input type="checkbox" name="author_only" defaultChecked={account?.author_only} /> Author only</label>
    <Actions {...actions} submit="Save causal account" />
  </form>
}

export function WikiEventReportForm({ event, report, entries, at, ...actions }: FormActions & {
  event: WikiEvent; report?: WikiEventReport; entries: WikiEntry[]; at: number | null
}) {
  const title = report ? 'Correct character report' : 'Record character report'
  const [precision, setPrecision] = useState<EventDatePrecision>(
    report?.reported_tick != null ? 'exact' : report?.earliest_tick != null ? 'bounded' : 'unknown',
  )
  return <form className="wiki-form" aria-label={title} onSubmit={(submission) => {
    submission.preventDefault()
    const values = new FormData(submission.currentTarget)
    const details = {
      event_id: event.id, observer_id: String(values.get('observer')),
      title: String(values.get('title')), account: String(values.get('account') ?? ''), source: String(values.get('source') ?? ''),
      learned_at: Number(values.get('learned_at')), author_only: values.has('author_only'),
      reported_tick: optionalTime(values, 'reported_tick'),
      earliest_tick: optionalTime(values, 'earliest_tick'), latest_tick: optionalTime(values, 'latest_tick'),
      known_entry_ids: values.getAll('known_entries').map(String),
    }
    actions.onSave(report
      ? { ...details, op: 'correct_event_report', report_id: report.id }
      : { ...details, op: 'record_event_report' })
  }}>
    <h2>{title}</h2>
    <p className="muted">Source event {event.name}</p>
    <EntryPicker label="Character" name="observer" entries={entries.filter(isWikiActor)} initial={report?.observer_id} />
    <label className="field">Report title<input name="title" maxLength={120} defaultValue={report?.title} required /></label>
    <label className="field">What they learned<textarea name="account" maxLength={1500} rows={4} defaultValue={report?.account} /></label>
    <label className="field">How they learned it<input name="source" maxLength={500} defaultValue={report?.source} /></label>
    <TimeInput name="learned_at" label="Learned at" day={report?.learned_at ?? at} />
    <label className="field">Reported date precision
      <select value={precision} onChange={(update) => setPrecision(update.target.value as EventDatePrecision)}>
        <option value="unknown">Unknown date</option><option value="exact">Exact date</option><option value="bounded">Bounded date</option>
      </select>
    </label>
    {precision === 'exact' && <TimeInput name="reported_tick" label="Reported time" day={report?.reported_tick} />}
    {precision === 'bounded' && <div className="wiki-form-row">
      <TimeInput name="earliest_tick" label="Earliest reported time" day={report?.earliest_tick} />
      <TimeInput name="latest_tick" label="Latest reported time" day={report?.latest_tick} />
    </div>}
    <EntryChoices label="Articles explicitly disclosed" name="known_entries" initial={report?.known_entry_ids ?? []}
      entries={entries.map((entry) => ({ id: entry.id, name: entry.name + (entry.author_only ? ' (author only)' : '') }))} />
    <label className="wiki-checkbox"><input type="checkbox" name="author_only" defaultChecked={report?.author_only} />
      Withhold from character view
    </label>
    {entries.some((entry) => entry.author_only) && <p className="muted">Withhold reports that link to author-only articles.</p>}
    <Actions {...actions} submit="Save character report" />
  </form>
}

export function WikiCalendarForm({ daysPerYear, ...actions }: FormActions & { daysPerYear: number | null }) {
  return (
    <form className="wiki-form" aria-label="Calendar settings" onSubmit={(event) => {
      event.preventDefault()
      actions.onSave({ op: 'set_calendar', days_per_year: optionalTime(new FormData(event.currentTarget), 'days') })
    }}>
      <h2>Calendar settings</h2>
      <p className="muted">Set the number of world days in a year for age calculations.</p>
      <label className="field">Days per year<input name="days" type="number" min={1} max={1000000} step={1}
        defaultValue={daysPerYear ?? undefined} /></label>
      <Actions {...actions} submit="Save calendar" />
    </form>
  )
}

function RenameForm({ entry, ...actions }: FormActions & { entry: WikiEntry }) {
  return (
    <form className="wiki-form" aria-label="Rename entry" onSubmit={(event) => {
      event.preventDefault()
      const name = String(new FormData(event.currentTarget).get('name'))
      actions.onSave({ op: 'rename_entry', entry_id: entry.id, name })
    }}>
      <h2>Rename entry</h2>
      <label className="field">Entry name<input name="name" defaultValue={entry.name} maxLength={100} required /></label>
      <Actions {...actions} submit="Save name" />
    </form>
  )
}

function VariantOriginForm({ entry, entries, originId, ...actions }: EntryFormProps & { originId?: string }) {
  return (
    <form className="wiki-form" aria-label="Edit variant relationship" onSubmit={(event) => {
      event.preventDefault()
      const origin = new FormData(event.currentTarget).get('variant_of_id')
      actions.onSave({ op: 'set_variant_origin', entry_id: entry.id, variant_of_id: String(origin ?? '') || null })
    }}>
      <h2>Edit variant relationship</h2>
      <p className="muted">{entry.name} keeps its own article, facts and event history.</p>
      <EntryPicker name="variant_of_id" label="Variant of" initial={originId} required={false}
        entries={entries.filter((candidate) => isWikiActor(candidate) && candidate.id !== entry.id)} />
      <Actions {...actions} submit="Save variant relationship" />
    </form>
  )
}

function OverviewForm({ entry, overview, ...actions }: FormActions & { entry: WikiEntry; overview?: string }) {
  return (
    <form className="wiki-form" aria-label="Edit overview" onSubmit={(event) => {
      event.preventDefault()
      actions.onSave({
        op: 'update_overview', entry_id: entry.id, overview: String(new FormData(event.currentTarget).get('overview') ?? ''),
      })
    }}>
      <h2>Edit overview</h2>
      <label className="field">Overview<textarea name="overview" rows={5} maxLength={1500} defaultValue={overview} /></label>
      <Actions {...actions} submit="Save overview" />
    </form>
  )
}

function ArticleSectionsForm({ entry, initial, ...actions }: FormActions & { entry: WikiEntry; initial: WikiArticleSection[] }) {
  const [sections, setSections] = useState(initial)

  function update(id: string, field: 'heading' | 'body', value: string) {
    setSections((current) => current.map((section) => section.id === id ? { ...section, [field]: value } : section))
  }

  function move(from: number, to: number) {
    setSections((current) => {
      const next = [...current]
      const [section] = next.splice(from, 1)
      next.splice(to, 0, section)
      return next
    })
  }

  return (
    <form className="wiki-form" aria-label="Edit article sections" onSubmit={(event) => {
      event.preventDefault()
      if (!actions.busy) actions.onSave({ op: 'update_article_sections', entry_id: entry.id, sections })
    }}>
      <h2>Edit article sections</h2>
      <p className="muted">Use sections for the article’s prose. Use History to record dated facts and events.</p>
      {sections.map((section, index) => (
        <fieldset className="wiki-change-fields" key={section.id} disabled={actions.busy}>
          <legend>Section {index + 1}</legend>
          <label className="field">Section heading
            <input required maxLength={120} value={section.heading} onChange={(event) => update(section.id, 'heading', event.target.value)} />
          </label>
          <label className="field">Section text
            <textarea rows={5} maxLength={8000} value={section.body} onChange={(event) => update(section.id, 'body', event.target.value)} />
          </label>
          <div className="form-actions">
            <button type="button" className="button secondary" disabled={index === 0}
              aria-label={'Move section ' + (index + 1) + ' up'} onClick={() => move(index, index - 1)}>Move up</button>
            <button type="button" className="button secondary" disabled={index === sections.length - 1}
              aria-label={'Move section ' + (index + 1) + ' down'} onClick={() => move(index, index + 1)}>Move down</button>
            <button type="button" className="button secondary" aria-label={'Remove section ' + (index + 1)}
              onClick={() => setSections((current) => current.filter((item) => item.id !== section.id))}>Remove</button>
          </div>
        </fieldset>
      ))}
      <button type="button" className="button secondary" disabled={actions.busy || sections.length >= 20}
        onClick={() => setSections((current) => [...current, { id: crypto.randomUUID(), heading: '', body: '' }])}>Add section</button>
      <Actions {...actions} submit="Save sections" />
    </form>
  )
}

function QuestAwardForm({ entry, entries, at, ...actions }: EntryFormProps) {
  return <form className="wiki-form" aria-label="Record quest award" onSubmit={event => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const until = String(form.get('until_tick') ?? '')
    actions.onSave({
      op: 'record_quest_award', holder_id: entry.id,
      ability_id: String(form.get('ability_id')), issuer_id: String(form.get('issuer_id')),
      source_id: String(form.get('source_id')), from_tick: Number(form.get('from_tick')),
      until_tick: until === '' ? null : Number(until),
    })
  }}>
    <h2>Record quest award</h2>
    <EntryPicker name="ability_id" label="Awarded ability" entries={entries.filter(item => item.kind === 'ability')} />
    <EntryPicker name="issuer_id" label="Award issuer" entries={entries.filter(item => isWikiActor(item) || item.kind === 'group')} />
    <EntryPicker name="source_id" label="Award evidence" entries={entries.filter(item => item.kind === 'source')} />
    <TimeInput name="from_tick" label="Effective from" day={at ?? 0} />
    <TimeInput name="until_tick" label="Effective until (optional)" optional />
    <Actions {...actions} submit="Save quest award" />
  </form>
}

function AbilityAssignmentForm({ learned, at, ...actions }: EntryFormProps & { learned: WikiLearnedAbility }) {
  return <form className="wiki-form" aria-label="Record planned assignment" onSubmit={event => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    actions.onSave({
      op: 'record_ability_assignment', grant_id: learned.id,
      name: String(values.get('name')), tick: Number(values.get('tick')), required: values.has('required'),
    })
  }}>
    <h2>Record planned assignment</h2>
    <label className="field">Assignment name<input name="name" required maxLength={120} /></label>
    <TimeInput name="tick" label="Assignment time" day={Math.max(at ?? 0, learned.learned_at)} />
    <label><input name="required" type="checkbox" /> This assignment must be fulfilled</label>
    <Actions {...actions} submit="Save planned assignment" />
  </form>
}

function LearnAbilityForm({ entry, entries, at, learned, ...actions }: EntryFormProps & { learned?: WikiLearnedAbility }) {
  const title = learned ? 'Correct ability record' : 'Record learned ability'
  return (
    <form className="wiki-form" aria-label={title} onSubmit={(event) => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      const learned_at = Number(values.get('learned_at'))
      const source = String(values.get('source') ?? '')
      const policy = values.has('flag') ? { policy: 'flag' as const } : {}
      actions.onSave(learned
        ? { op: 'correct_learned_ability', learned_ability_id: learned.id, learned_at, source, ...policy }
        : { op: 'record_learned_ability', character_id: entry.id, ability_id: String(values.get('ability_id')), learned_at, source, ...policy })
    }}>
      <h2>{title}</h2>
      {learned ? <p>{entries.find((candidate) => candidate.id === learned.ability_id)?.name}</p> : (
        <EntryPicker name="ability_id" label="Ability definition" entries={entries.filter((candidate) => candidate.kind === 'ability')} />
      )}
      <TimeInput name="learned_at" label="Learned at" day={learned?.learned_at ?? at} />
      <label className="field">Source (optional)<input name="source" maxLength={500} defaultValue={learned?.source} /></label>
      <label><input name="flag" type="checkbox" /> Save with a flag if requirements fail or need evidence</label>
      <Actions {...actions} submit={learned ? 'Save ability correction' : 'Save learned ability'} />
    </form>
  )
}
