import { useEffect, useState } from 'react'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { Actions, kindLabel, type FormActions } from './wiki-forms'
import { ExpressionEditor, type Expr } from './wiki-operational-rules'
import { OlderChecks, useEvaluationHistory } from './wiki-history'
import { getWikiResponseHistory, previewWikiResponse, type WikiEntry, type WikiLibraryPurpose, type WikiPropertyRecord, type WikiResponseHistory, type WikiResponseHistoryPage,
  type WikiResponseResource, type WikiRuleRevision, type WikiPreviewWork, type WikiPropertyModifier,
  getWikiPropertyModifierHistory, type WikiHistoryPage, type WikiPropertyModifierHistoryEntry,
  getWikiResponseTemporalHistory, type WikiResponseTemporalHistory, getWikiResponsePreviewByKey } from './wiki-api'
import { ApiError } from './api'
import { RuleFrame, useRuleFrame } from './wiki-rule-frame'

type Atom = { kind?: string; value?: string | boolean; decimal?: string; unit?: string; ref?: { id: string; kind: string }; members?: Atom[] }
type Node = { kind: string; operator?: string; clause?: string; args?: Node[]; bindings?: Record<string, Node>; value?: Atom; name?: string }
const lit = (kind: string, values: Omit<Atom, 'kind'>): Node => ({ kind: 'const', value: { kind, ...values } })
const text = (value: string) => lit('text', { value })
const ref = (id: string, kind: string) => lit('ref', { ref: { id, kind } })
const qty = (decimal: string, unit: string) => lit('quantity', { decimal, unit })
const call = (operator: string, args: Node[] = [], bindings: Record<string, Node> = {}, clause: string = crypto.randomUUID()) =>
  ({ kind: 'call' as const, operator, clause, args, bindings })
export function libraryMeta(revision: WikiRuleRevision | undefined, key: string): Atom {
  return (revision?.definition.expression.bindings[key] as Node | undefined)?.value ?? {}
}
const profile = (library: WikiRuleRevision[], entry: string) => library.find(row => row.definition.entry === entry)
const choices = (event: React.ChangeEvent<HTMLSelectElement>) => [...event.currentTarget.selectedOptions].map(option => option.value)
const propertyLinks = {
  species: 'Species',
  character_class: 'Class',
  extra_class: 'Additional classes',
  inherits_from: 'Parent definitions',
}
const modifierLabels = { add: 'Add', multiply: 'Multiply by', replace: 'Replace with' }
function isLinearFormula(node: Node | undefined) {
  const conversion = node?.args?.[0], scale = node?.args?.[1], read = scale?.args?.[0], factor = scale?.args?.[1]
  return node?.operator === 'O11' && conversion?.operator === 'O08' && conversion.args?.[0]?.name === 'delivered'
    && scale?.operator === 'O11' && read?.operator === 'O02' && read.bindings?.subject?.name === 'receiver'
    && read.bindings?.field?.value?.value === 'property' && read.bindings?.qualifier?.value?.ref?.kind === 'property'
    && factor?.kind === 'const' && factor.value?.kind === 'quantity' && factor.value.unit === 'scalar'
}

const modelPolicies = {
  prefer_baseline: 'Use the baseline prediction',
  prefer_detailed: 'Use the detailed prediction',
  require_agreement: 'Require both predictions to agree',
}

export function LibraryDefinitionForm({ entry, purpose, revision, library, entries, at, propertyPolicies, responseModels, ...actions }: FormActions & {
  entry: WikiEntry; purpose: WikiLibraryPurpose; revision?: WikiRuleRevision; library: WikiRuleRevision[]; entries: WikiEntry[]; at: number | null
  propertyPolicies?: boolean
  responseModels?: boolean
}) {
  const ruleFrame = useRuleFrame(revision?.definition, at)
  const savedTerms = revision?.definition.effective.terms
  const savedSources = revision?.definition.source as { id: string; kind: string }[] | undefined
  const describeTerms = (terms: typeof ruleFrame.terms) => terms.map(term => {
    if (term.kind === 'exact') return `at ${term.tick}`
    return `${term.kind === 'lower' ? (term.inclusive ? 'from' : 'after') : (term.inclusive ? 'through' : 'before')} ${term.tick}`
  }).join(', ')
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const [rootClause] = useState(() => revision?.definition.expression.clause ?? crypto.randomUUID())
  const [stage] = useState(() => libraryMeta(revision, 'stage').ref?.id ?? crypto.randomUUID())
  const [scalar, setScalar] = useState(libraryMeta(revision, 'unit').value === 'scalar')
  const [subjectKinds, setSubjectKinds] = useState(() => libraryMeta(revision, 'kinds').members?.map(member => String(member.value)) ?? ['item', 'organism', 'person'])
  const [inheritance, setInheritance] = useState(String(libraryMeta(revision, 'inheritance').value ?? 'none'))
  const [inheritanceFields, setInheritanceFields] = useState(() => libraryMeta(revision, 'inheritance_fields').members?.map(member => String(member.value)) ?? [])
  const [modifiers, setModifiers] = useState(String(libraryMeta(revision, 'modifiers').value ?? 'none'))
  const propertyPolicy = purpose === 'property' && (inheritance !== 'none' || modifiers !== 'none' || revision?.definition.format_version === 5)
  const [stimulus, setStimulus] = useState(libraryMeta(revision, 'stimulus').ref?.id ?? '')
  const [response, setResponse] = useState(libraryMeta(revision, 'response').ref?.id ?? '')
  const [distribution, setDistribution] = useState(String(libraryMeta(revision, 'distribution').value ?? 'contacts'))
  const [contacts, setContacts] = useState(() => libraryMeta(revision, 'contacts').members?.map(member => member.ref?.id ?? '') ?? [])
  const expression = revision?.definition.expression as Node | undefined
  const formula = expression?.args?.[0]
  const [coefficient, setCoefficient] = useState(formula?.args?.[1]?.args?.[0]?.bindings?.qualifier?.value?.ref?.id ?? '')
  const [output, setOutput] = useState(libraryMeta(revision, 'output').ref?.id ?? '')
  const [paired, setPaired] = useState(revision?.definition.format_version === 7)
  const [baseline, setBaseline] = useState(libraryMeta(revision, 'baseline').ref?.id ?? '')
  const baselines = library.filter(row => row.definition.purpose === 'response' && row.definition.entry !== entry.id
    && row.definition.format_version !== 7 && libraryMeta(row, 'stimulus').ref?.id === stimulus
    && libraryMeta(row, 'output').ref?.id === output)
  const [factor, setFactor] = useState(formula?.args?.[1]?.args?.[1]?.value?.decimal ?? '1')
  const [customFormula, setCustomFormula] = useState<Expr | null>(() => formula && !isLinearFormula(formula) ? formula as unknown as Expr : null)
  const title = `${revision ? 'Edit' : 'New'} ${{ property: 'property declaration', stimulus: 'stimulus declaration', response: 'shared response', emission: 'emission', interception: 'interception' }[purpose]}`
  const properties = library.filter(row => row.definition.purpose === 'property')
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Record'
  const entrySelect = (label: string, value: string, update: (value: string) => void, list: WikiEntry[]) => <label className="field">{label}
    <select required value={value} disabled={actions.busy} onChange={event => update(event.currentTarget.value)}>
      <option value="">Choose an entry</option>{list.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const string = (key: string) => String(values.get(key) ?? '')
    let node: ReturnType<typeof call>
    if (purpose === 'property') node = call('O01', [], { unit: text(scalar ? 'scalar' : entry.id), unit_label: text(string('unit_label')),
      inheritance: text(inheritance), kinds: lit('collection', { members: subjectKinds.map(value => ({ kind: 'text', value })) }),
      ...(propertyPolicy ? {
        inheritance_fields: lit('collection', { members: (inheritance === 'none' ? [] : inheritanceFields).map(value => ({ kind: 'text', value })) }),
        source_precedence: text('own_then_peers'), modifiers: text(modifiers),
      } : {}) }, rootClause)
    else if (purpose === 'stimulus') node = call('O01', [], { unit: text(entry.id), unit_label: text(string('unit_label')), allocation: text('per_contact') }, rootClause)
    else if (purpose === 'response') {
      const old = revision?.definition.expression as Node | undefined
      const conversion = call('O08', [{ kind: 'role', name: 'delivered' }], { unit: text(String(libraryMeta(profile(library, output), 'unit').value)) }, old?.args?.[0]?.args?.[0]?.clause)
      const read = call('O02', [], { subject: { kind: 'role', name: 'receiver' }, field: text('property'), qualifier: ref(coefficient, 'property') }, old?.args?.[0]?.args?.[1]?.args?.[0]?.clause)
      const scale = call('O11', [read, qty(factor, 'scalar')], {}, old?.args?.[0]?.args?.[1]?.clause)
      node = call('O18', [customFormula as Node ?? call('O11', [conversion, scale], {}, old?.args?.[0]?.clause)], {
        stimulus: ref(stimulus, 'stimulus'), output: ref(output, 'property'),
        ...(paired ? { baseline: ref(baseline, 'response'), reconciliation: text(string('reconciliation')) } : {}),
      }, rootClause)
    } else if (purpose === 'emission') node = call('O24', [], {
      stimulus: ref(stimulus, 'stimulus'), response: ref(response, 'response'), amount: qty(string('amount'), stimulus), distribution: text(distribution),
      contacts: lit('collection', { members: contacts.map(id => ({ kind: 'ref', ref: { id, kind: entries.find(item => item.id === id)!.kind } })) }),
      ...(distribution === 'zone' ? { zone: ref(string('zone'), 'place') } : {}), coverage: lit('boolean', { value: values.has('coverage') }), stage: ref(stage, 'stage'),
    }, rootClause)
    else node = call('O24', [], { emitter: ref(string('emitter'), 'ability'), stimulus: ref(stimulus, 'stimulus'),
      receiver: ref(string('receiver'), entries.find(item => item.id === string('receiver'))!.kind), amount: qty(string('amount'), stimulus),
      order: qty(string('order'), 'scalar'), profile: text('one_hop') }, rootClause)
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null,
      policy: string('policy') as 'strict' | 'flag', definition: {
        family, entry: entry.id, purpose, result_domain: purpose, expression: node,
        ...(propertyPolicy ? { format_version: 5 as const } : {}),
        ...(paired ? { format_version: 7 as const } : {}),
        roles: purpose === 'response' ? { receiver: 'entity', delivered: 'quantity' } : {},
        registry: '00000000-0000-4000-8000-000000000019', ...ruleFrame.fields,
      } })
  }}>
    <h2>{title}</h2><p>{entry.name}</p>
    <fieldset disabled={actions.busy}>
      <legend>Definition inputs</legend>
      {['property', 'stimulus'].includes(purpose) && <label className="field">Unit label<input required name="unit_label"
        defaultValue={String(libraryMeta(revision, 'unit_label').value ?? (purpose === 'stimulus' ? 'exposure marks' : 'marks'))} /></label>}
      {purpose === 'property' && <>
        <label className="field">Quantity profile<select value={scalar ? 'scalar' : 'counter'} onChange={event => setScalar(event.currentTarget.value === 'scalar')}>
          <option value="counter">World-defined counter</option><option value="scalar">Dimensionless scalar</option></select></label>
        <label className="field">Compatible subject types<select multiple required value={subjectKinds} onChange={event => setSubjectKinds(choices(event))}>
          {Object.entries(kindLabel).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
        </select></label>
        {propertyPolicies ? <>
          <label className="field">Property value sources<select value={inheritance} onChange={event => setInheritance(event.currentTarget.value)}>
            <option value="none">Explicit values only</option>
            <option value="linked_sources_v1">Use linked values when no direct value is recorded</option>
          </select></label>
          {inheritance !== 'none' && <>
            <label className="field">Linked sources<select multiple required value={inheritanceFields} onChange={event => setInheritanceFields(choices(event))}>
              {Object.entries(propertyLinks).map(([field, label]) => <option key={field} value={field}>{label}</option>)}
            </select></label>
            <p>Direct values take precedence. Selected linked sources must agree and have evidence.</p>
          </>}
          <label className="field">Property modifiers<select value={modifiers} onChange={event => setModifiers(event.currentTarget.value)}>
            <option value="none">No modifiers</option><option value="ordered_v1">Apply in authored order</option>
          </select></label>
        </> : <p>Property values are recorded explicitly.</p>}
      </>}
      {['response', 'emission', 'interception'].includes(purpose) && entrySelect('Stimulus', stimulus, setStimulus, entries.filter(item => item.kind === 'stimulus'))}
      {purpose === 'response' && <>
        {entrySelect('Output property', output, setOutput, entries.filter(item => properties.some(row => row.definition.entry === item.id)))}
        {(responseModels || paired) && <fieldset><legend>Model comparison</legend>
          <label><input type="checkbox" checked={paired} disabled={actions.busy || revision?.definition.format_version === 7}
            onChange={event => setPaired(event.currentTarget.checked)} /> Use this formula as a detailed model</label>
          {paired && <>
            <p>Both formulas use the same exposure and output property. Each receiver gets at most one proposed change.</p>
            {entrySelect('Baseline response', baselines.some(row => row.definition.entry === baseline) ? baseline : '', setBaseline,
              entries.filter(item => baselines.some(row => row.definition.entry === item.id)))}
            {!baselines.length && <p>Choose a stimulus and output with an existing independent response.</p>}
            <label className="field">Reconciliation policy<select required name="reconciliation"
              defaultValue={String(libraryMeta(revision, 'reconciliation').value ?? '')}>
              <option value="">Choose how to reconcile the predictions</option>
              {Object.entries(modelPolicies).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
          </>}
        </fieldset>}
        {customFormula ? <ExpressionEditor node={customFormula} onChange={setCustomFormula} entries={entries} subjectKind="entity"
          label="Response formula" roles={[{ name: 'receiver', label: 'Exposed receiver' }, { name: 'delivered', label: 'Delivered exposure' }]}
          fields={[{ key: 'property', label: 'World property', kinds: [], value_kind: 'decimal', target_kind: null, choices: [],
            section: 'Properties', target_kinds: [], qualifier_kind: 'property', qualifier_required: true, many: false }]}
          unitChoices={[{ value: 'scalar', label: 'Dimensionless scalar' },
            ...library.filter(row => row.definition.purpose === 'stimulus' || row.definition.purpose === 'property' && libraryMeta(row, 'unit').value !== 'scalar')
              .map(row => ({ value: String(libraryMeta(row, 'unit').value), label: `${name(row.definition.entry)} · ${String(libraryMeta(row, 'unit_label').value)}` }))]} /> : <>
        {entrySelect('Sensitivity property', coefficient, setCoefficient, entries.filter(item => properties.some(row => row.definition.entry === item.id && libraryMeta(row, 'unit').value === 'scalar')))}
        <label className="field">Output marks per exposure mark at sensitivity 1<input required name="factor" inputMode="decimal"
          value={factor} onChange={event => setFactor(event.currentTarget.value)} /></label>
        <p>Increment = delivered exposure × the receiver’s sensitivity × this authored conversion. The increment uses the output property's unit.</p>
        <button type="button" className="button secondary" disabled={!stimulus || !output || !coefficient} onClick={() => setCustomFormula(call('O11', [
          call('O08', [{ kind: 'role', name: 'delivered' }], { unit: text(String(libraryMeta(profile(library, output), 'unit').value)) }),
          call('O11', [call('O02', [], { subject: { kind: 'role', name: 'receiver' }, field: text('property'), qualifier: ref(coefficient, 'property') }), qty(factor, 'scalar')]),
        ]) as Expr)}>Edit formula</button>
        </>}
      </>}
      {purpose === 'emission' && <>
        {entrySelect('Shared response', response, setResponse, entries.filter(item => item.kind === 'response' &&
          libraryMeta(profile(library, item.id), 'stimulus').ref?.id === stimulus))}
        <label className="field">Exposure per contact<input name="amount" required inputMode="decimal" defaultValue={libraryMeta(revision, 'amount').decimal ?? ''} /></label>
        <label className="field">Exposure profile<select value={distribution} onChange={event => setDistribution(event.currentTarget.value)}>
          <option value="contacts">Explicit authored contact set</option><option value="zone">Dated zone membership</option></select></label>
        {distribution === 'zone' ? <label className="field">Zone<select name="zone" required defaultValue={libraryMeta(revision, 'zone').ref?.id ?? ''}>
          <option value="">Choose a place</option>{entries.filter(item => item.kind === 'place').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label> : <label className="field">Authored contacts<select multiple required value={contacts} onChange={event => setContacts(choices(event))}>
          {entries.filter(item => ['person', 'organism', 'item', 'place', 'group'].includes(item.kind)).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>}
        <label><input type="checkbox" name="coverage" defaultChecked={libraryMeta(revision, 'coverage').value === true} /> The authored exposure set is complete</label>
        <p>Intended targets are selected in preview. They do not limit actual exposure.</p>
      </>}
      {purpose === 'interception' && <>
        <label className="field">Emitting ability<select name="emitter" required defaultValue={libraryMeta(revision, 'emitter').ref?.id ?? ''}>
          <option value="">Choose an ability</option>{entries.filter(item => item.kind === 'ability').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="field">Protected receiver<select name="receiver" required defaultValue={libraryMeta(revision, 'receiver').ref?.id ?? ''}>
          <option value="">Choose a receiver</option>{entries.filter(item => item.id !== entry.id).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="field">Maximum exposure redirected per contact<input required name="amount" inputMode="decimal" defaultValue={libraryMeta(revision, 'amount').decimal ?? ''} /></label>
        <label className="field">Interception order<input name="order" type="number" min="0" step="1" required defaultValue={libraryMeta(revision, 'order').decimal ?? '0'} /></label>
        <p>This declared profile redirects once per direct contact. {entry.name} receives the redirected exposure and may also be directly exposed.</p>
      </>}
      {purpose === 'stimulus' && <p>The quantity is defined per eligible contact. A shared total requires a separate allocation profile.</p>}
      <RuleFrame frame={ruleFrame} entries={entries} sourceLabel="Definition source" repeatedTerms />
      {savedTerms && JSON.stringify(savedTerms) !== JSON.stringify(ruleFrame.terms) &&
        <p>Effective dates change from [{describeTerms(savedTerms)}] to [{describeTerms(ruleFrame.terms)}].</p>}
      {savedSources && JSON.stringify(savedSources) !== JSON.stringify(ruleFrame.fields.source) &&
        <p>Sources change from {savedSources.map(item => name(item.id)).join(', ') || 'none'} to {ruleFrame.fields.source.map(item => name(item.id)).join(', ') || 'none'}.</p>}
      <label className="field">Save policy<select name="policy"><option value="strict">Block unresolved dependent checks</option><option value="flag">Save and flag</option></select></label>
    </fieldset>
    <Actions {...actions} submit="Save declaration" />
    {revision && <p className="muted">This appends a revision. Prior definitions and preview evidence remain in History.</p>}
    {output && purpose === 'response' && <p>Output: {name(output)}</p>}
  </form>
}

export function PropertyValueForm({ entry, record, library, entries, at, ...actions }: FormActions & {
  entry: WikiEntry; record?: WikiPropertyRecord; library: WikiRuleRevision[]; entries: WikiEntry[]; at: number | null
}) {
  const [property, setProperty] = useState(record?.property_id ?? '')
  const compatible = library.filter(row => row.definition.purpose === 'property' && libraryMeta(row, 'kinds').members?.some(member => member.value === entry.kind))
  return <form className="wiki-form" aria-label={record ? 'Correct property value' : 'Record property value'} onSubmit={event => {
    event.preventDefault(); const values = new FormData(event.currentTarget)
    actions.onSave({ op: 'record_property_value', subject_id: entry.id, property_id: property,
      value: { kind: 'quantity', decimal: String(values.get('amount')), unit: String(libraryMeta(profile(library, property), 'unit').value) },
      from_tick: Number(values.get('start')), until_tick: values.get('end') ? Number(values.get('end')) : null,
      source_id: String(values.get('source')), author_only: values.has('private'), supersedes: record?.id ?? null })
  }}><h2>{record ? 'Correct property value' : 'Record property value'}</h2><p>{entry.name}</p>
    <fieldset disabled={actions.busy}><legend>Property and evidence</legend>
      <label className="field">Property<select value={property} required disabled={!!record} onChange={event => setProperty(event.currentTarget.value)}>
        <option value="">Choose a property</option>{compatible.map(row => <option key={row.id} value={row.definition.entry}>{entries.find(item => item.id === row.definition.entry)?.name}</option>)}
      </select></label>
      <label className="field">Value<input name="amount" required inputMode="decimal" defaultValue={record?.value.decimal ?? ''} /></label>
      {property && <p>Unit: {String(libraryMeta(profile(library, property), 'unit_label').value)}</p>}
      <label className="field">Effective from<input name="start" type="number" min="0" max={Number.MAX_SAFE_INTEGER} required defaultValue={record?.from_tick ?? at ?? ''} /></label>
      <label className="field">Effective until (exclusive)<input name="end" type="number" min="0" max={Number.MAX_SAFE_INTEGER} defaultValue={record?.until_tick ?? ''} /></label>
      <label className="field">Property source<select name="source" required defaultValue={record?.source_id ?? ''}>
        <option value="">Choose evidence</option>{entries.filter(item => item.kind === 'source').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label><input type="checkbox" name="private" defaultChecked={record?.author_only} /> Author-only property value</label>
    </fieldset><Actions {...actions} submit="Save property value" />
  </form>
}

export function ResponseTrace({ resource, entries, href }: { resource: WikiResponseResource; entries: WikiEntry[]; href: (id: string, at: number | null) => string }) {
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Record'
  return <section aria-label="Shared response result"><h3>{resource.ability_name ?? 'Emission'} preview</h3>
    <p>Coverage: {resource.result.coverage} · Computation: {resource.result.computation} · {resource.contact_basis}</p>
    {resource.result.outstanding?.map(text => <p key={text} role="status">{text}</p>)}
    {resource.emitted_known && <p>Known emitted: {resource.emitted_known.decimal} · Known delivered: {resource.delivered_known?.decimal} {resource.unit_label}</p>}
    {resource.temporal_history?.conditional && <p role="status">The captured histories give different exposure or response bundles. No unconditional effects bundle is available.</p>}
    <h4>Exposure ledger</h4><ul>{resource.contacts.map(contact => <li key={contact.id}>
      <strong>{name(contact.receiver.id)}</strong> · {contact.intended ? 'Intended' : contact.kind === 'redirected' ? 'Interceptor' : 'Exposed bystander'}
      {' · '}{contact.kind === 'redirected' ? `Redirected from ${name(resource.contacts.find(item => item.id === contact.parent)?.receiver.id ?? '')}` : 'Direct contact'}
      {' · Incoming '}{contact.incoming.decimal}{' · Delivered '}{contact.delivered?.decimal ?? 'Unresolved'} {resource.unit_label}
      {contact.routes.map((route, index) => <p key={index}>Redirect {route.amount.decimal} to {name(route.interceptor.id)}</p>)}
    </li>)}</ul>
    {(resource.possible_contacts?.length ?? 0) > 0 && <section aria-label="Possible exposure"><h4>Possible exposure</h4><ul>
      {resource.possible_contacts!.map(row => <li key={row.contact.id}><strong>{name(row.contact.receiver.id)}</strong> · {row.contact.intended ? 'Intended target' : 'Possible bystander'}
        {' · '}{row.contact.kind === 'redirected' ? 'Possible redirected contribution' : 'Possible direct contact'} · Compare captured histories.</li>)}
    </ul></section>}
    {resource.position_assessments?.some(row => row.state === 'absent') && <section aria-label="Excluded direct zone contacts"><h4>Excluded direct zone contacts</h4><ul>
      {resource.position_assessments.filter(row => row.state === 'absent').map(row => <li key={row.subject.id}>{name(row.subject.id)} · Direct zone membership is proven absent.
        {resource.contacts.some(contact => contact.receiver.id === row.subject.id && contact.kind === 'redirected') && ' A separate redirected contribution still reaches this subject.'}</li>)}
    </ul></section>}
    <h4>Response proposals</h4>{resource.receivers.map((row, index) => <div key={index} role="region" aria-label={'Response for ' + name(row.subject.id)}>
      <p><strong>{name(row.subject.id)}</strong>{row.response_id && <> · <a href={href(row.response_id, null)}>{row.response_name ?? name(row.response_id)}</a> · Response revision {row.response_version}</>}
        {' · '}{row.state === 'ready' ? 'Ready' : row.state === 'comparison' ? 'Comparison only' : row.state === 'conditional' ? 'Conditional response' : row.state === 'conflict' ? 'Conflicting evidence or responses' : row.state === 'unresolved' ? 'Needs evidence' : 'Unsupported response'}</p>
      {row.model && <p>{row.model.role === 'baseline' ? 'Baseline model' : 'Detailed model'} · {modelPolicies[row.model.policy]}
        {row.model.agreement !== null && <> · {row.model.agreement ? 'Predictions agree' : 'Predictions differ'}</>}
        {row.state !== 'ready' && row.delta && <> · Predicted increment {row.delta.decimal} {row.output_label}</>}</p>}
      {row.state === 'ready' ? <p>Proposed increment +{row.delta?.decimal} {row.output_label} · {row.before?.decimal} → {row.after?.decimal}</p> : <p>{row.reason}</p>}
      <ul>{row.properties?.map(read => <li key={read.property_id}>
        {read.property_name ?? name(read.property_id)} · {read.state === 'value' ? `${read.value?.decimal} ${read.unit_label}` : read.state}
        {read.property_sources && <details><summary>Property sources and effective values</summary>
          <ul>{read.property_sources.map(source => <li key={source.subject}>
            <a href={href(source.subject, null)}>{name(source.subject)}</a>
            {' · Raw '}{source.raw.value?.decimal ?? source.raw.state}
            {' · Effective '}{source.effective.value?.decimal ?? source.effective.state}
            {source.parents.length > 0 && <> · Linked sources {source.parents.map((id, index) =>
              <span key={id}>{index > 0 && ', '}<a href={href(id, null)}>{name(id)}</a></span>)}</>}
          </li>)}</ul>
        </details>}
        {read.property_issue === 'PROPERTY_MODIFIER_ORDER_CONFLICT' && <p>Active modifiers share a position in the authored order.</p>}
        {read.modifier_evidence && read.modifier_evidence.length > 0 && <ul>{read.modifier_evidence.map(modifier =>
          <li key={modifier.id}>{modifier.position}. {modifierLabels[modifier.operation]} {modifier.operand.decimal}
            {' · '}<a href={href(modifier.source_id, null)}>{modifier.source_name}</a>
            {modifier.support && <><p>{modifier.support.combination === 'any_active' ? 'Any active contributor' : 'Independent contribution'}
              {' · '}{modifier.support_state === 'active' ? 'Supported' : modifier.support_state === 'inactive' ? 'Inactive' : 'Support needs evidence'}</p>
              <ul>{modifier.conditions?.map(check => <li key={check.field}>
                <a href={href(check.subject, null)}>{name(check.subject)}</a> · {supportLabels[check.field]}{' '}
                <a href={href(check.target, null)}>{name(check.target)}</a> · {check.state}
              </li>)}</ul></>}
          </li>)}</ul>}
        <ul>{read.evidence.map(evidence => <li key={evidence.id}>Captured {evidence.value.decimal}{' · '}
          <a href={href(evidence.source_id, null)}>{evidence.source_name ?? name(evidence.source_id)}</a></li>)}</ul>
      </li>)}</ul>
    </div>)}
    {resource.temporal_history && <ResponseHistoryCases history={resource.temporal_history} entries={entries} href={href} />}
    <p className="muted">These are proposed changes. Warmth, resources and actual events are unchanged.</p>
  </section>
}

function ResponseHistoryCases({ history, entries, href }: { history: NonNullable<WikiResponseResource['temporal_history']>; entries: WikiEntry[]; href: (id: string, at: number | null) => string }) {
  const [data, setData] = useState<WikiResponseTemporalHistory>(), [busy, setBusy] = useState(false), [error, setError] = useState(''), [past, setPast] = useState(false)
  useEffect(() => { setData(undefined); setError(''); setPast(false) }, [history.id, history.world])
  async function load(offset = 0, historical = past) {
    setBusy(true); setError('')
    try {
      const page = await getWikiResponseTemporalHistory(history, historical, offset)
      setData(previous => offset && previous ? { ...page, cases: [...previous.cases, ...page.cases] } : page)
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'STALE_WIKI') { setPast(true); setError('The Wiki changed. These cases retain their earlier captured source.') }
      else setError('The captured response histories could not be read.')
    } finally { setBusy(false) }
  }
  const position = (point: string) => point === '@clock-origin' ? 'time 0' : point === '@query-position' ? `query time ${data?.tick}`
    : data?.events.find(row => row.id === point)?.name ?? 'captured occurrence'
  return <section aria-label="Captured response histories"><h4>Captured response histories</h4>
    <p>Each case keeps exposure, redirection and the complete response together. No case assigns an unknown occurrence a date.</p>
    {!data && <button type="button" className="button secondary" disabled={busy} onClick={() => void load()}>
      {busy ? 'Reading captured histories…' : past ? 'Read earlier response histories' : 'Show captured response histories'}</button>}
    {error && <p role="status">{error}</p>}
    {data && <>
      <p>Captured source {data.source_edit} · query time {data.tick} · {data.cases.length} of {data.total_cases} cases{data.historical ? ' · historical' : ''}</p>
      <ol>{data.cases.map((row, index) => <li key={index}><strong>Case {index + 1}</strong>
        <ul>{row.conditions.map((term, termIndex) => <li key={termIndex}>{position(term.left)} {term.upper === 0 ? 'is at or before' : term.upper === -1 ? 'is before' : `is no later than ${term.upper} ticks after`} {position(term.right)}</li>)}</ul>
        {row.resource ? <ResponseTrace resource={row.resource} entries={entries} href={href} /> : <p>{row.state}</p>}
      </li>)}</ol>
      {data.next_offset !== null && <button type="button" className="button secondary" disabled={busy} onClick={() => void load(data.next_offset!)}>{busy ? 'Reading more cases…' : 'Show more response cases'}</button>}
    </>}
  </section>
}

const responseProvider = 'cgs.author-response-shared-history.v1'
type ResponseDraft = { edit: number; targets: string[]; tick: string; invocation: string; key: string; work?: WikiPreviewWork; provider?: string }
function responseDraft(storageKey: string): ResponseDraft | undefined {
  try {
    const draft = JSON.parse(sessionStorage.getItem(storageKey) ?? 'null') as ResponseDraft | null
    if (!draft || !Number.isSafeInteger(draft.edit) || draft.edit < 0 || !Array.isArray(draft.targets) || draft.targets.length > 128
      || !draft.targets.every(id => typeof id === 'string' && id.length === 36)
      || typeof draft.tick !== 'string' || !Number.isSafeInteger(Number(draft.tick))
      || typeof draft.invocation !== 'string' || draft.invocation.length !== 36 || typeof draft.key !== 'string' || draft.key.length !== 36) return
    if (draft.work && (draft.work.kind !== 'work_status' || draft.work.source_edit !== draft.edit
      || typeof draft.work.id !== 'string' || !Array.isArray(draft.work.outstanding))) draft.work = undefined
    return draft
  } catch { return }
}

export function SharedResponsePreview({ emission, worldId, accountId, token, edit, entries, at, href, canSave = true, ...actions }: FormActions & {
  emission: WikiRuleRevision; worldId: string; accountId: string; token: string; edit: number; entries: WikiEntry[]; at: number | null; href: (id: string, at: number | null) => string
  canSave?: boolean
}) {
  const storageKey = `cgs.wiki-preview.${accountId}.${worldId}.${emission.id}`
  const [savedDraft] = useState(() => responseDraft(storageKey))
  const draft = savedDraft?.provider === responseProvider && savedDraft.edit === edit ? savedDraft : undefined
  const [earlier] = useState(() => savedDraft && !draft ? savedDraft : responseDraft(storageKey + '.earlier'))
  const [targets, setTargets] = useState<string[]>(savedDraft?.targets ?? []), [tick, setTick] = useState(savedDraft?.tick ?? String(at ?? 0))
  const [invocation, setInvocation] = useState(draft?.invocation ?? crypto.randomUUID())
  const [key, setKey] = useState(draft?.key ?? crypto.randomUUID())
  const preview = usePreviewWork<WikiResponseResource>(worldId, draft?.work)
  const older = usePreviewWork<WikiResponseResource>(worldId, undefined, true)
  const { result: resource, error, busy: pending } = preview
  const clear = () => { preview.reset(); setInvocation(crypto.randomUUID()); setKey(crypto.randomUUID()) }
  useEffect(() => {
    try {
      if (savedDraft && !draft) {
        sessionStorage.setItem(storageKey + '.earlier.' + savedDraft.key, JSON.stringify(savedDraft))
        sessionStorage.setItem(storageKey + '.earlier', JSON.stringify(savedDraft))
      }
      sessionStorage.setItem(storageKey, JSON.stringify({ edit, targets, tick, invocation, key, work: preview.work, provider: responseProvider }))
    } catch { /* Inputs remain in this form. */ }
  }, [storageKey, edit, targets, tick, invocation, key, preview.work])
  const input = { emission_revision: emission.id, targets, tick: Number(tick), expected_edit: edit, invocation_id: invocation }
  return <form className="wiki-form" aria-label="Preview shared response" onSubmit={async event => {
    event.preventDefault()
    await preview.run((_requestKey, signal) => previewWikiResponse(worldId, token, input, { key, signal }), key)
  }}><h2>Preview shared response</h2>
    <fieldset disabled={pending || actions.busy}><legend>Preview context</legend>
      <label className="field">Intended targets<select multiple value={targets} onChange={event => { setTargets(choices(event)); clear() }}>
        {entries.filter(item => ['item', 'organism', 'person', 'place', 'group'].includes(item.kind)).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="field">Preview at time<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER} value={tick}
        onChange={event => { setTick(event.currentTarget.value); clear() }} /></label>
    </fieldset>
    <div className="form-actions"><button type="submit" className="button primary" disabled={pending || actions.busy || Boolean(preview.work)}>Run response preview</button>
      <button type="button" className="button secondary" onClick={actions.onCancel} disabled={pending || actions.busy}>Close preview</button>
      {canSave && <button type="button" className="button secondary" disabled={!resource || pending || actions.busy}
        onClick={() => { try { sessionStorage.removeItem(storageKey) } catch { /* The save keeps its own request identity. */ }
          actions.onSave({ op: 'record_response_evidence', ...input }) }}>Save preview evidence</button>}</div>
    <PreviewProgress work={preview.work} busy={pending} onContinue={() => preview.resume(token)} onRestart={clear} />
    {error && <p role="alert">{error}</p>}
    {resource && <ResponseTrace resource={resource} entries={entries} href={href} />}
    {earlier && <section aria-label="Earlier response preview"><h3>Earlier response preview</h3>
      <p>The earlier source or checker is preserved. New previews use the current context; this earlier result is historical.</p>
      <button type="button" className="button secondary" disabled={older.busy} onClick={() => void older.run((_key, signal) => getWikiResponsePreviewByKey(worldId, earlier.key, signal), earlier.key)}>Open earlier response preview</button>
      {older.work && <><p role="status">{older.work.outstanding.join(' ')}</p><button type="button" className="button secondary" disabled={older.busy || !older.work.continuation_available} onClick={() => older.resume(token)}>Continue earlier response preview</button></>}
      {older.error && <p role="alert">{older.error}</p>}
      {older.result && <ResponseTrace resource={older.result} entries={entries} href={href} />}
    </section>}
  </form>
}

function SharedResponseHistory({ worldId, entryId, history, page, entries, href }: {
  worldId: string; entryId: string; history: WikiResponseHistory[]; page?: Omit<WikiResponseHistoryPage, 'history'>;
  entries: WikiEntry[]; href: (id: string, at: number | null) => string
}) {
  const projected = useEvaluationHistory(worldId + '.' + entryId, history, page,
    (base, after, signal, focus) => getWikiResponseHistory(worldId, entryId, base, after, signal, focus), 'wiki-response-history-')
  const seen = new Set<string>()
  return <section className="wiki-block" aria-label="Shared response history"><h2>Shared response history</h2>
    {projected.rows.map(row => { const archived = row.archived ?? seen.has(row.check_id); seen.add(row.check_id); return <details key={row.id} open={!archived} id={'wiki-response-history-' + row.id}>
      <summary>{archived ? 'Earlier preview' : 'Saved preview'} · time {row.tick} · review revision {row.source_edit}</summary>
      <ResponseTrace resource={row.resource} entries={entries} href={href} />
    </details> })}
    <OlderChecks label="Load older previews" history={projected} />
  </section>
}

const allowsModifiers = (library: WikiRuleRevision[], kind: string) => library.filter(row =>
  row.definition.purpose === 'property' && libraryMeta(row, 'modifiers').value === 'ordered_v1'
    && libraryMeta(row, 'kinds').members?.some(member => member.value === kind))

const supportLabels: Record<string, string> = { equipped_by: 'Equipped by', worn_by: 'Worn by', carried_by: 'Carried by', assigned_status: 'Has status' }

export function PropertyModifierForm({ entry, record, library, entries, at, supportEnabled, ...actions }: FormActions & {
  entry: WikiEntry; record?: WikiPropertyModifier; library: WikiRuleRevision[]; entries: WikiEntry[]; at: number | null
  supportEnabled?: boolean
}) {
  const title = record ? 'Correct property modifier' : 'Record property modifier'
  const [property, setProperty] = useState(record?.property_id ?? '')
  const [operation, setOperation] = useState<WikiPropertyModifier['operation']>(record?.operation ?? 'add')
  const [item, setItem] = useState(record?.support?.item ?? '')
  const [status, setStatus] = useState(record?.support?.status ?? '')
  const [conditional, setConditional] = useState(Boolean(record?.support))
  type Support = NonNullable<WikiPropertyModifier['support']>
  const declaration = profile(library, property)
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const until = String(data.get('until') ?? '')
    actions.onSave({ op: 'record_property_modifier', subject_id: entry.id, property_id: property, operation,
      ...(conditional ? { support: { ...(item ? { item, relationship: String(data.get('relationship')) as Support['relationship'] } : {}),
        ...(status ? { status } : {}), combination: String(data.get('combination')) as Support['combination'] } } : {}),
      operand: { kind: 'quantity', decimal: String(data.get('operand')), unit: operation === 'multiply' ? 'scalar' : String(libraryMeta(declaration, 'unit').value) },
      position: Number(data.get('position')), from_tick: Number(data.get('from')), until_tick: until ? Number(until) : null,
      source_id: String(data.get('source')), author_only: data.has('private'), supersedes: record?.id ?? null })
  }}>
    <h2>{title}</h2><p>{entry.name}</p>
    <fieldset disabled={actions.busy}><legend>Modifier</legend>
      <label className="field">Property<select value={property} required disabled={!!record} onChange={event => setProperty(event.currentTarget.value)}>
        <option value="">Choose a property</option>
        {allowsModifiers(library, entry.kind).map(row => <option key={row.id} value={row.definition.entry}>
          {entries.find(item => item.id === row.definition.entry)?.name}</option>)}
      </select></label>
      <label className="field">Operation<select value={operation} onChange={event => setOperation(event.currentTarget.value as typeof operation)}>
        {Object.entries(modifierLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label className="field">Operand<input name="operand" required inputMode="decimal" defaultValue={record?.operand.decimal ?? ''} /></label>
      <label className="field">Position in order<input type="number" name="position" min="0" max="1000000" required defaultValue={record?.position ?? ''} /></label>
      <p>Lower positions apply first. A shared position requires identical contributions with the any-active policy.</p>
      <label className="field">Effective from<input name="from" type="number" min="0" max={Number.MAX_SAFE_INTEGER} required defaultValue={record?.from_tick ?? at ?? ''} /></label>
      <label className="field">Effective until (exclusive)<input name="until" type="number" min="0" max={Number.MAX_SAFE_INTEGER} defaultValue={record?.until_tick ?? ''} /></label>
      <label className="field">Modifier source<select name="source" required defaultValue={record?.source_id ?? ''}>
        <option value="">Choose evidence</option>
        {entries.filter(item => item.kind === 'source').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label><input type="checkbox" name="private" defaultChecked={record?.author_only} /> Author-only modifier</label>
    </fieldset>
    {(supportEnabled || record?.support) && <fieldset disabled={actions.busy}><legend>Ongoing support</legend>
      <label><input type="checkbox" checked={conditional} onChange={event => setConditional(event.currentTarget.checked)} /> Require an item or status</label>
      {conditional && <>
        <label className="field">Supporting item<select value={item} onChange={event => setItem(event.currentTarget.value)}>
          <option value="">Use a status on {entry.name}</option>
          {entries.filter(row => row.kind === 'item' && row.id !== entry.id).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
        {item && <label className="field">Required relationship to {entry.name}<select required name="relationship" defaultValue={record?.support?.relationship ?? ''}>
          <option value="">Choose a relationship</option>
          {['equipped_by', 'worn_by', 'carried_by'].filter(field => entry.kind !== 'item' || field !== 'worn_by')
            .map(field => <option key={field} value={field}>{supportLabels[field]}</option>)}
        </select></label>}
        <label className="field">Required status on {item ? 'the item' : entry.name}<select required={!item} value={status} onChange={event => setStatus(event.currentTarget.value)}>
          <option value="">{item ? 'No additional status' : 'Choose a status'}</option>
          {entries.filter(row => row.kind === 'status_def').map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
        <label className="field">Combine contributors<select required name="combination" defaultValue={record?.support?.combination ?? ''}>
          <option value="">Choose a policy</option><option value="independent">Apply independently in order</option>
          <option value="any_active">Apply once while any contributor is active</option>
        </select></label>
        <p>To share one effect, use the same position, operation and amount. Each contributor keeps its own dates and conditions.</p>
      </>}
    </fieldset>}
    <Actions {...actions} submit="Save property modifier" />
  </form>
}

function PropertyModifierDetails({ modifier, entry, name, href }: {
  modifier: WikiPropertyModifier; entry: WikiEntry; name: (id: string) => string; href: (id: string, at: number | null) => string
}) {
  return <>
    <p>{name(modifier.property_id)} · {modifier.position}. {modifierLabels[modifier.operation]} {modifier.operand.decimal}
      {' · From time '}{modifier.from_tick}{modifier.until_tick !== null ? ` until ${modifier.until_tick} (exclusive)` : ''}
      {modifier.replaced ? ' · Superseded' : ''}{modifier.author_only ? ' · Author only' : ''}
      {' · '}<a href={href(modifier.source_id, null)}>{modifier.source_name}</a></p>
    {modifier.support && <p>{modifier.support.item && modifier.support.relationship && <><a href={href(modifier.support.item, null)}>{name(modifier.support.item)}</a>
      {' · '}{supportLabels[modifier.support.relationship]} {entry.name} · </>}
      {modifier.support.status && <>Requires <a href={href(modifier.support.status, null)}>{name(modifier.support.status)}</a> · </>}
      {modifier.support.combination === 'any_active' ? 'Any active contributor' : 'Independent contribution'}</p>}
  </>
}

function PropertyModifierArchive({ worldId, entry, page, name, href }: {
  worldId: string; entry: WikiEntry; page: WikiHistoryPage<WikiPropertyModifierHistoryEntry>;
  name: (id: string) => string; href: (id: string, at: number | null) => string
}) {
  const history = useEvaluationHistory(worldId + '.' + entry.id, page.history, page,
    (base, after, signal, focus) => getWikiPropertyModifierHistory(worldId, entry.id, base, after, signal, focus),
    'wiki-property-modifier-')
  return <section aria-label="Modifier history"><h3>Modifier history</h3>
    {history.rows.map(row => <details key={row.id} id={'wiki-property-modifier-' + row.id}>
      <summary>{name(row.property_id)} · Review revision {row.source_edit}</summary>
      <PropertyModifierDetails modifier={row} entry={entry} name={name} href={href} />
    </details>)}
    <OlderChecks label="Load older modifiers" history={history} />
  </section>
}

export function SharedLibraryPanel({ worldId, entry, library, values, modifiers, modifierHistory, history, historyPage, entries, href, onDefine, onValue, onModifier, onPreview }: {
  worldId: string; historyPage?: Omit<WikiResponseHistoryPage, 'history'>;
  entry: WikiEntry; library: WikiRuleRevision[]; values: WikiPropertyRecord[]; history: WikiResponseHistory[]; entries: WikiEntry[];
  href: (id: string, at: number | null) => string; onDefine?: (purpose: WikiLibraryPurpose, revision?: WikiRuleRevision) => void;
  modifiers: WikiPropertyModifier[]; modifierHistory?: WikiHistoryPage<WikiPropertyModifierHistoryEntry>;
  onValue?: (record?: WikiPropertyRecord) => void;
  onModifier?: (record?: WikiPropertyModifier) => void; onPreview?: (emission: WikiRuleRevision) => void
}) {
  const own = library.filter(row => row.definition.entry === entry.id)
  const currentModifiers = modifierHistory ? modifiers.filter(modifier => !modifier.replaced) : modifiers
  const native = ['property', 'stimulus', 'response'].includes(entry.kind) ? entry.kind as WikiLibraryPurpose : undefined
  const purpose = native ?? (entry.kind === 'ability' ? 'emission' : undefined)
  const current = own.find(row => row.definition.purpose === purpose)
  const canHaveValues = library.some(row => row.definition.purpose === 'property' && libraryMeta(row, 'kinds').members?.some(member => member.value === entry.kind))
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Record'
  return <>
    {purpose && <section className="wiki-block" aria-label="Shared library definition"><h2>{native ? kindLabel[entry.kind] : 'Emission and shared responses'}</h2>
      {current ? <>
        <p>Declaration revision {current.revision}</p>
        {purpose === 'emission' && <p>Stimulus: {name(libraryMeta(current, 'stimulus').ref?.id ?? '')}{' · '}
          <a href={href(libraryMeta(current, 'response').ref?.id ?? '', null)}>{name(libraryMeta(current, 'response').ref?.id ?? '')}</a>
          {' · Latest response revision '}{profile(library, libraryMeta(current, 'response').ref?.id ?? '')?.revision}</p>}
        {purpose === 'property' && <p>{String(libraryMeta(current, 'unit_label').value)} · {libraryMeta(current, 'inheritance').value === 'linked_sources_v1'
          ? libraryMeta(current, 'inheritance_fields').members?.map(member => propertyLinks[member.value as keyof typeof propertyLinks]).join(', ')
          : 'Explicit values only'}{libraryMeta(current, 'modifiers').value === 'ordered_v1' && ' · Ordered modifiers'}</p>}
        {purpose === 'stimulus' && <p>{String(libraryMeta(current, 'unit_label').value)} per eligible contact</p>}
        {purpose === 'response' && <p>Accepts {name(libraryMeta(current, 'stimulus').ref?.id ?? '')} and proposes {name(libraryMeta(current, 'output').ref?.id ?? '')} changes.</p>}
      </> : <p>No declaration recorded.</p>}
      {onDefine && <button className="button secondary" type="button" onClick={() => onDefine(purpose, current)}>{current ? 'Edit' : 'New'} {purpose === 'response' ? 'shared response' : purpose === 'emission' ? 'emission' : purpose + ' declaration'}</button>}
      {purpose === 'emission' && current && onPreview && <button className="button secondary" type="button" onClick={() => onPreview(current)}>Preview shared response</button>}
    </section>}
    {(currentModifiers.length > 0 || (modifierHistory?.history.length ?? 0) > 0 || !!onModifier && allowsModifiers(library, entry.kind).length > 0) &&
      <section className="wiki-block" aria-label="Property modifiers"><div className="wiki-card-heading"><h2>Property modifiers</h2>
        {onModifier && <button className="button secondary" type="button" onClick={() => onModifier()}>Record property modifier</button>}</div>
        {currentModifiers.map(modifier => <div key={modifier.id} id={'wiki-property-modifier-' + modifier.id}>
          <PropertyModifierDetails modifier={modifier} entry={entry} name={name} href={href} />
          {!modifier.replaced && onModifier && <button className="button secondary" type="button" onClick={() => onModifier(modifier)}>Correct property modifier</button>}
        </div>)}
        {modifierHistory && modifierHistory.history.length > 0 &&
          <PropertyModifierArchive worldId={worldId} entry={entry} page={modifierHistory} name={name} href={href} />}
      </section>}
    {canHaveValues && <section className="wiki-block" aria-label="World properties"><div className="wiki-card-heading"><h2>World properties</h2>
      {onValue && <button type="button" className="button secondary" onClick={() => onValue()}>Record property value</button>}</div>
      {values.length === 0 && <p>No property values recorded.</p>}{values.map(value => <div key={value.id} id={'wiki-property-value-' + value.id}>
        <p>{name(value.property_id)} · {value.value.decimal} {String(libraryMeta(profile(library, value.property_id), 'unit_label').value)}
          {' · From time '}{value.from_tick}{value.until_tick !== null ? ` until ${value.until_tick} (exclusive)` : ''}{value.replaced ? ' · Superseded' : ''}{value.author_only ? ' · Author only' : ''}
          {' · '}<a href={href(value.source_id, null)}>Source</a></p>
        {!value.replaced && onValue && <button className="button secondary" type="button" onClick={() => onValue(value)}>Correct property value</button>}
      </div>)}
    </section>}
    {['item', 'place', 'organism', 'person', 'group'].includes(entry.kind) && onDefine && <section className="wiki-block" aria-label="Exposure interception"><h2>Exposure interception</h2>
      {own.filter(row => row.definition.purpose === 'interception').map(row => <div key={row.id}><p>Interception revision {row.revision}</p>
        <button className="button secondary" type="button" onClick={() => onDefine('interception', row)}>Edit interception</button></div>)}
      <button className="button secondary" type="button" onClick={() => onDefine('interception')}>New interception</button>
    </section>}
    {history.length > 0 && <SharedResponseHistory worldId={worldId} entryId={entry.id} history={history} page={historyPage} entries={entries} href={href} />}
  </>
}
