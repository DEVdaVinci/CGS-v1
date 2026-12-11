import { useEffect, useLayoutEffect, useState } from 'react'
import { getWiki, getWikiOperationalRevision, type WikiEvent } from './wiki-api'
import { ruleDates } from './wiki-rating-rules'
import { RuleFrame, useRuleFrame } from './wiki-rule-frame'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { Actions, type FormActions, submitDefinition, type DefinitionActions } from './wiki-forms'
import { getWikiOperationalHistory, previewWikiOperational, type WikiHistoryPageInfo, type WikiEntry, type WikiField, type WikiOperationalCheck, type WikiRatingRule,
  type WikiRuleResult, type WikiRuleRevision, type WikiRuleValue, type WikiStage, type WikiOperationalFactSnapshot } from './wiki-api'
import { invokeNode } from './wiki-mechanism-types'
import { OlderChecks, useEvaluationHistory } from './wiki-history'
import { TemporalEvidence } from './wiki-temporal-evidence'
import { AuthorityFindingEvidence } from './wiki-authority-finding'
import { authorityReasonLabels, reasonOperands } from './wiki-authority-result'
import { SavedOperationalRepair } from './wiki-operational-repairs'
import { UnitVersionSelect, type UnitWorkspace } from './wiki-unit-history'

export type Expr = { kind: 'call'; operator: string; clause: string; args: Expr[]; bindings: Record<string, Expr> }
  | { kind: 'const'; value: WikiRuleValue } | { kind: 'role'; name: string }
  | { kind: 'stage_output'; stage: string; port: string }
  | { kind: 'stage_milestone'; stage: string; milestone: 'started' | 'qualified_output' | 'completed' | 'failed' | 'skipped' }
const constant = (value: WikiRuleValue): Expr => ({ kind: 'const', value })
const text = (value: string) => constant({ kind: 'text', value })
const quantity = () => constant({ kind: 'quantity', decimal: '0', unit: 'kg' })
const ref = (entry?: WikiEntry): Expr => constant({ kind: 'ref', ref: { id: entry?.id ?? '', kind: entry?.kind ?? 'source' } })
const call = (operator: string, args: Expr[] = [], bindings: Record<string, Expr> = {}): Expr =>
  ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
function fresh(operator: string, role = 'subject'): Expr {
  if (operator === 'quantity') return quantity()
  if (operator === 'text') return text('')
  if (operator === 'boolean') return constant({ kind: 'boolean', value: true })
  if (operator === 'ref') return ref()
  if (operator === 'collection') return constant({ kind: 'collection', members: [] })
  if (operator === 'subject') return { kind: 'role', name: 'subject' }
  if (operator.startsWith('role.')) return { kind: 'role', name: operator.slice(5) }
  if (operator === 'O02' || operator === 'O07') return call(operator, [], {
    subject: { kind: 'role', name: role }, field: text(''),
    ...(operator === 'O07' ? { target: ref(), coverage: call('O03.EQ', [
      call('O02', [], { subject: ref(), field: text('status') }), text('Complete'),
    ]) } : {}),
  })
  if (operator === 'O08.context') return call('O08', [fresh('O02', role)], { unit: text(''), unit_version: text('') })
  if (operator === 'O08') return call(operator, [quantity()], { unit: text('kg') })
  if (operator === 'O06') return call(operator, [fresh('boolean', role)])
  if (operator === 'O15') return call(operator, [fresh('boolean', role), quantity(), quantity()])
  return call(operator, operator.startsWith('O03.') ? [fresh('O02', role), quantity()]
    : operator === 'O04' || operator === 'O05' ? [fresh('O03.GE', role), fresh('O03.GE', role)] : [quantity(), quantity()])
}
const operators = [
  ['O03.GE', 'At least (≥)'], ['O03.LE', 'At most (≤)'], ['O03.EQ', 'Equals'], ['O03.NE', 'Does not equal'],
  ['O03.GT', 'Greater than'], ['O03.LT', 'Less than'], ['O04', 'All conditions'], ['O05', 'Any condition'],
  ['O06', 'Not'], ['O07', 'Has relationship'], ['O02', 'Read field'], ['O08', 'Convert unit'],
  ['O09', 'Add'], ['O10', 'Subtract'], ['O11', 'Scale'], ['O12', 'Divide by scalar'], ['O15', 'If / then / otherwise'],
  ['quantity', 'Quantity'], ['text', 'Text'], ['boolean', 'Boolean'], ['ref', 'Entry reference'], ['subject', 'Bound subject'],
]

export function ExpressionEditor({ node, onChange, entries, fields, subjectKind, depth = 0, label = 'Condition', disabled = false,
  roles = [{ name: 'subject', label: 'Bound subject' }], unitChoices, roleKinds, stages, mechanisms, governing = false, unitWorkspace }: {
  node: Expr; onChange: (node: Expr) => void; entries: WikiEntry[]; fields: WikiField[]; subjectKind: string; depth?: number; label?: string; disabled?: boolean
  roles?: { name: string; label: string }[]; unitChoices?: { value: string; label: string }[]
  roleKinds?: Record<string, string>
  stages?: WikiStage[]; mechanisms?: WikiRuleRevision[]
  governing?: boolean
  unitWorkspace?: UnitWorkspace
}) {
  const context = { entries, fields, subjectKind, disabled, roles, unitChoices, roleKinds, stages, mechanisms, governing, unitWorkspace, depth: depth + 1 }
  const authoredConversion = node.kind === 'call' && node.operator === 'O08' && Boolean(node.bindings.unit_version)
  const selected = node.kind === 'call' ? (authoredConversion ? 'O08.context' : node.operator) : node.kind === 'role' ? 'role.' + node.name : node.kind === 'const' ? node.value.kind : node.kind
  const unitControl = (value: string, update: (unit: string) => void) => unitChoices ? <select required value={value} onChange={event => update(event.currentTarget.value)}>
    <option value="">Choose a unit</option>{unitChoices.map(unit => <option key={unit.value} value={unit.value}>{unit.label}</option>)}
  </select> : <input required value={value} onChange={event => update(event.currentTarget.value)} />
  const binding = (key: string, value: Expr) => node.kind === 'call' && onChange({ ...node, bindings: { ...node.bindings, [key]: value } })
  const entrySelect = (value: Expr, update: (next: Expr) => void, name: string, choices = entries) => (
    <label className="field">{name}<select required value={value.kind === 'const' ? value.value.ref?.id ?? '' : ''}
      onChange={event => update(ref(choices.find(entry => entry.id === event.currentTarget.value)))}>
      <option value="">Choose an entry</option>{choices.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
    </select></label>
  )
  return <fieldset disabled={disabled}><legend>{label}</legend>
    <label className="field">Expression<select value={selected} onChange={event => {
      const choice = event.currentTarget.value
      if (choice === 'O14.requirement') onChange(call(choice, [fresh('boolean')], { when_waived: constant({ kind: 'boolean', value: true }) }))
      else if (choice === 'stage_output') onChange({ kind: 'stage_output', stage: stages?.[0]?.id ?? '', port: stages?.[0]?.outputs[0]?.name ?? '' })
      else if (choice === 'stage_milestone') onChange({ kind: 'stage_milestone', stage: stages?.[0]?.id ?? '', milestone: 'completed' })
      else if (choice === 'O04.at_least') onChange(call(choice, [{ kind: 'stage_milestone', stage: stages?.[0]?.id ?? '', milestone: 'completed' }], { count: constant({ kind: 'quantity', decimal: '1', unit: 'scalar' }) }))
      else if (choice === 'O01.available') onChange(call(choice, [{ kind: 'stage_output', stage: stages?.[0]?.id ?? '', port: stages?.[0]?.outputs[0]?.name ?? '' }]))
      else if (choice === 'O01.first_resolved') onChange(call(choice, [0, 1].map(index => ({ kind: 'stage_output', stage: stages?.[index]?.id ?? '', port: stages?.[index]?.outputs[0]?.name ?? '' }))))
      else if (choice === 'O24' && mechanisms?.[0]) onChange(invokeNode(mechanisms[0], roleKinds ?? {}, Object.keys(mechanisms[0].definition.outputs ?? {})[0] ?? ''))
      else onChange(fresh(choice, roles[0]?.name ?? 'subject'))
    }}>
      {operators.filter(([value]) => value !== 'subject').map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      {(unitWorkspace || authoredConversion) && <option value="O08.context">Convert using an authored rate</option>}
      {roles.map(role => <option key={role.name} value={'role.' + role.name}>{role.label}</option>)}
      {governing && <option value="O14.requirement">Requirement with an explicit waiver disposition</option>}
      {stages && <><option value="stage_output">Stage output</option><option value="stage_milestone">Stage milestone</option><option value="O01.available">Named output is available</option><option value="O01.first_resolved">Prefer first available stage output</option><option value="O04.at_least">At least K distinct stages</option></>}
      {mechanisms && <option value="O24">Shared mechanism output</option>}
      <option value="collection">Bounded collection</option>
    </select></label>
    {depth >= 32 ? <p>The expression has reached the supported nesting limit.</p> : node.kind === 'const' ? <>
      {node.value.kind === 'quantity' && <>
        <label className="field">Amount<input required inputMode="decimal" value={node.value.decimal ?? ''}
          onChange={event => onChange(constant({ ...node.value, decimal: event.currentTarget.value }))} /></label>
        {unitWorkspace && <label className="checkbox"><input type="checkbox" checked={node.value.unit_version !== undefined}
          onChange={event => {
            const { unit_version, ...amount } = node.value
            onChange(constant(event.currentTarget.checked ? { ...amount, unit: '', unit_version: '' } : { ...amount, unit: 'kg' }))
          }} /> Choose an authored denomination</label>}
        {unitWorkspace && node.value.unit_version !== undefined ? <>
          <label className="field">Resource or Trait<select required value={node.value.unit ?? ''}
            onChange={event => onChange(constant({ ...node.value, unit: event.currentTarget.value, unit_version: '' }))}>
            <option value="">Choose a Resource or Trait</option>
            {entries.filter(entry => ['resource', 'trait'].includes(entry.kind)).map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
          </select></label>
          <UnitVersionSelect key={node.value.unit} workspace={unitWorkspace} entryId={node.value.unit ?? ''}
            value={node.value.unit_version} onChange={unit_version => onChange(constant({ ...node.value, unit_version }))}
            label="Declaration version" />
        </> : <>
          <label className="field">Unit{unitControl(node.value.unit ?? '', unit => onChange(constant({ ...node.value, unit })))}</label>
          {!unitChoices && <p className="muted">Built-in units: g, kg, tonne for mass; cm, m for length; rating_level for rating levels; scalar for a dimensionless value.</p>}
        </>}
      </>}
      {node.value.kind === 'text' && <label className="field">Text value<input required value={String(node.value.value ?? '')}
        onChange={event => onChange(text(event.currentTarget.value))} /></label>}
      {node.value.kind === 'boolean' && <label className="field">Boolean value<select value={String(node.value.value)}
        onChange={event => onChange(constant({ kind: 'boolean', value: event.currentTarget.value === 'true' }))}>
        <option value="true">True</option><option value="false">False</option></select></label>}
      {node.value.kind === 'ref' && entrySelect(node, onChange, 'Referenced entry')}
      {node.value.kind === 'collection' && <>
        {(node.value.members ?? []).map((member, index) => <div key={index}>
          <ExpressionEditor {...context} label={`Member ${index + 1}`} node={{ kind: 'const', value: member }} onChange={next => {
            if (next.kind === 'const') onChange(constant({ ...node.value, members: node.value.members?.map((value, position) => position === index ? next.value : value) }))
          }} />
          <button type="button" className="button secondary" onClick={() => onChange(constant({ ...node.value, members: node.value.members?.filter((_, position) => position !== index) }))}>Remove member</button>
        </div>)}
        <button type="button" className="button secondary" onClick={() => onChange(constant({ ...node.value, members: [...node.value.members ?? [], { kind: 'quantity', decimal: '0', unit: 'scalar' }] }))}>Add member</button>
      </>}
    </> : node.kind === 'stage_output' || node.kind === 'stage_milestone' ? <>
      <label className="field">Referenced stage<select required value={node.stage} onChange={event => onChange(node.kind === 'stage_output'
        ? { ...node, stage: event.currentTarget.value, port: stages?.find(stage => stage.id === event.currentTarget.value)?.outputs[0]?.name ?? '' }
        : { ...node, stage: event.currentTarget.value })}><option value="">Choose a stage</option>
        {stages?.map((stage, index) => <option key={stage.id} value={stage.id}>{stage.name ?? `Stage ${index + 1}`}</option>)}</select></label>
      {node.kind === 'stage_output' ? <label className="field">Output port<select required value={node.port} onChange={event => onChange({ ...node, port: event.currentTarget.value })}>
        <option value="">Choose a port</option>{stages?.find(stage => stage.id === node.stage)?.outputs.map(port => <option key={port.name} value={port.name}>{port.name} · {port.domain} · {port.multiplicity}</option>)}
      </select></label> : <label className="field">Milestone<select value={node.milestone} onChange={event => onChange({ ...node, milestone: event.currentTarget.value as typeof node.milestone })}>
        {['started', 'qualified_output', 'completed', 'failed', 'skipped'].map(value => <option key={value} value={value}>{value.replaceAll('_', ' ')}</option>)}
      </select></label>}
    </> : node.kind === 'call' ? <>
      {node.operator === 'O14.requirement' && governing ? <>
        <ExpressionEditor {...context} label="Raw criterion" node={node.args[0]} onChange={next => onChange({ ...node, args: [next] })} />
        <label className="field">When this requirement is waived<select value={node.bindings.when_waived.kind === 'const' ? String(node.bindings.when_waived.value.value) : ''}
          onChange={event => binding('when_waived', constant({ kind: 'boolean', value: event.currentTarget.value === 'true' }))}>
          <option value="true">Count as satisfied</option><option value="false">Count as breached</option></select></label>
        <label className="checkbox"><input type="checkbox" checked={Boolean(node.bindings.when_displaced)} onChange={event => {
          const { when_displaced: _previous, ...remaining } = node.bindings
          onChange({ ...node, bindings: event.currentTarget.checked ? { ...remaining, when_displaced: constant({ kind: 'boolean', value: false }) } : remaining })
        }} />Declare what direct priority displacement means</label>
        {node.bindings.when_displaced && <label className="field">When displaced by direct priority<select
          value={node.bindings.when_displaced.kind === 'const' ? String(node.bindings.when_displaced.value.value) : ''}
          onChange={event => binding('when_displaced', constant({ kind: 'boolean', value: event.currentTarget.value === 'true' }))}>
          <option value="true">Count as satisfied</option><option value="false">Count as breached</option></select></label>}
      </> : node.operator === 'O24' ? <>
        <label className="field">Mechanism revision<select required value={node.bindings.definition.kind === 'const' ? node.bindings.definition.value.ref?.id ?? '' : ''}
          onChange={event => {
            const revision = mechanisms?.find(row => row.id === event.currentTarget.value)
            if (revision) onChange(invokeNode(revision, roleKinds ?? {}, Object.keys(revision.definition.outputs ?? {})[0] ?? ''))
          }}><option value="">Choose a mechanism</option>{mechanisms?.map(revision => <option key={revision.id} value={revision.id}>
            {entries.find(entry => entry.id === revision.definition.entry)?.name ?? 'Mechanism'} · revision {revision.revision}
          </option>)}</select></label>
        <label className="field">Named output<select required value={node.bindings.output?.kind === 'const' ? String(node.bindings.output.value.value) : ''}
          onChange={event => binding('output', text(event.currentTarget.value))}>
          <option value="">Choose an output</option>{Object.keys(mechanisms?.find(row => row.id === (node.bindings.definition.kind === 'const' ? node.bindings.definition.value.ref?.id : ''))?.definition.outputs ?? {})
            .map(name => <option key={name} value={name}>{name}</option>)}
        </select></label>
        {Object.entries(node.bindings).filter(([name]) => !['definition', 'output'].includes(name)).map(([name, value]) =>
          <ExpressionEditor {...context} key={name} label={`Input ${name}`} node={value} onChange={next => binding(name, next)} />)}
      </> : ['O02', 'O07'].includes(node.operator) ? <>
        <ExpressionEditor {...context} label="Read from" node={node.bindings.subject} onChange={next => binding('subject', next)} />
        <label className="field">Field<select required
          value={node.bindings.field.kind === 'const' ? String(node.bindings.field.value.value) : ''}
          onChange={event => {
            const { qualifier: _qualifier, ...remaining } = node.bindings
            onChange({ ...node, bindings: { ...remaining, field: text(event.currentTarget.value) } })
          }}>
          <option value="">Choose a field</option>
          {fields.filter(field => {
            const source = node.bindings.subject
            const kind = source.kind === 'role' ? roleKinds?.[source.name] ?? subjectKind : source.kind === 'const' ? source.value.ref?.kind : ''
            return kind === 'entity' ? true : kind === 'character' ? field.kinds.includes('person') && field.kinds.includes('organism')
              : field.kinds.some(value => value === kind)
          }).map(field => <option key={field.key} value={field.key}>{field.label}</option>)}
        </select></label>
        {(() => {
          const key = node.bindings.field.kind === 'const' ? node.bindings.field.value.value : ''
          const field = fields.find(item => item.key === key)
          return field?.qualifier_kind && <>
            {entrySelect(node.bindings.qualifier ?? ref(), next => binding('qualifier', next), 'Qualifier',
              entries.filter(entry => entry.kind === field.qualifier_kind))}
          </>
        })()}
        {node.operator === 'O07' && <>
          {entrySelect(node.bindings.target, next => binding('target', next), 'Required related entry')}
          <p>Absent relationships are unresolved unless the lookup coverage predicate is true. Cite a dated completeness record when closing a register.</p>
          <ExpressionEditor {...context} label="Lookup coverage" node={node.bindings.coverage} onChange={next => binding('coverage', next)} />
        </>}
      </> : <>
        {node.args.map((arg, index) => <ExpressionEditor key={index} {...context}
          label={node.operator === 'O15' ? ['If', 'Then', 'Otherwise'][index] : node.operator === 'O01.first_resolved' ? `Preference ${index + 1}` : `Operand ${index + 1}`}
          node={arg} onChange={next => onChange({ ...node, args: node.args.map((item, position) => position === index ? next : item) })} />)}
        {['O04', 'O05', 'O04.at_least'].includes(node.operator) && <button type="button" className="button secondary"
          onClick={() => onChange({ ...node, args: [...node.args, node.operator === 'O04.at_least'
            ? { kind: 'stage_milestone', stage: stages?.find(stage => !node.args.some(arg => arg.kind === 'stage_milestone' && arg.stage === stage.id))?.id ?? '', milestone: 'completed' }
            : fresh('O03.GE', roles[0]?.name ?? 'subject')] })}>Add condition</button>}
        {node.operator === 'O01.first_resolved' && <button type="button" className="button secondary" onClick={() => onChange({ ...node, args: [...node.args,
          { kind: 'stage_output', stage: '', port: '' }] })}>Add output preference</button>}
        {node.operator === 'O04.at_least' && <label className="field">Required distinct branches<input type="number" min="1" step="1"
          value={node.bindings.count.kind === 'const' ? node.bindings.count.value.decimal : ''}
          onChange={event => binding('count', constant({ kind: 'quantity', decimal: event.currentTarget.value, unit: 'scalar' }))} /></label>}
        {node.operator === 'O08' && !authoredConversion && <label className="field">Convert to unit{unitControl(
          node.bindings.unit.kind === 'const' ? String(node.bindings.unit.value.value) : '', unit => binding('unit', text(unit)))}</label>}
        {authoredConversion && unitWorkspace && (() => {
          const target = node.bindings.unit.kind === 'const' ? String(node.bindings.unit.value.value ?? '') : ''
          const version = node.bindings.unit_version.kind === 'const' ? String(node.bindings.unit_version.value.value ?? '') : ''
          const context = node.bindings.context
          const selectedIds = context?.kind === 'const' ? (context.value.members ?? [context.value]).flatMap(value => value.ref?.id ?? []) : []
          return <>
            <label className="field">Convert to a Resource or Trait<select required value={target} onChange={event =>
              onChange({ ...node, bindings: { ...node.bindings, unit: text(event.currentTarget.value), unit_version: text('') } })}>
              <option value="">Choose a Resource or Trait</option>
              {entries.filter(entry => ['resource', 'trait'].includes(entry.kind)).map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
            </select></label>
            <UnitVersionSelect key={target} workspace={unitWorkspace} entryId={target} value={version}
              onChange={version => binding('unit_version', text(version))} label="Target declaration version" />
            <label className="field">Named conversion context<select multiple size={3} value={selectedIds} onChange={event => {
              const ids = Array.from(event.currentTarget.selectedOptions, option => option.value)
              const members = entries.filter(entry => ids.includes(entry.id)).map(entry =>
                ({ kind: 'ref', ref: { id: entry.id, kind: entry.kind } }))
              binding('context', constant({ kind: 'collection', members }))
            }}>{entries.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
          </>
        })()}
      </>}
    </> : <p>Use the {roles.find(role => role.name === node.name)?.label.toLowerCase() ?? node.name} selected when this rule is evaluated.</p>}
  </fieldset>
}

export function OperationalRuleForm({ entries, fields, entry, revision, at, unitWorkspace, ...actions }: DefinitionActions & {
  entries: WikiEntry[]; fields: WikiField[]; entry?: WikiEntry; revision?: WikiRuleRevision; at: number | null; unitWorkspace?: UnitWorkspace
}) {
  const [owner, setOwner] = useState(revision?.definition.entry ?? entry?.id ?? '')
  const savedPurpose = revision?.definition.purpose
  const [purpose, setPurpose] = useState<'compliance' | 'feasibility' | 'classification' | 'formula' | 'progression'>(
    savedPurpose === 'compliance' || savedPurpose === 'classification' || savedPurpose === 'formula' || savedPurpose === 'progression'
      ? savedPurpose : 'feasibility',
  )
  const [subjectKind, setSubjectKind] = useState(revision?.definition.roles.subject ?? 'item')
  const savedExpression = revision?.definition.expression as unknown as Expr | undefined
  const savedScope = savedPurpose === 'progression' && savedExpression?.kind === 'call' ? savedExpression : undefined
  const [expression, setExpression] = useState<Expr>(() => savedScope?.args[0] ?? savedExpression ?? fresh('O03.LE'))
  const [qualification, setQualification] = useState<Expr>(() => savedScope?.bindings.qualification ?? fresh('boolean'))
  const [scopeClause] = useState(() => savedScope?.clause ?? crypto.randomUUID())
  const progression = purpose === 'progression'
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const frame = useRuleFrame(revision?.definition, at)
  const title = revision ? 'Edit operational rule' : 'New operational rule'
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    submitDefinition(event, actions, { op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null,
      policy: String(values.get('policy')) as 'strict' | 'flag', definition: {
        ...revision?.definition, ...frame.fields, family, entry: owner, purpose, result_domain: purpose === 'formula' ? 'quantity' : purpose,
        roles: progression ? { subject: subjectKind, occurrence: 'occurrence' } : { ...revision?.definition.roles, subject: subjectKind },
        expression: (progression ? { kind: 'call', operator: 'O13', clause: scopeClause, args: [expression],
          bindings: { occurrence: { kind: 'role', name: 'occurrence' }, qualification } } : expression) as WikiRatingRule['expression'],
        registry: progression ? '00000000-0000-4000-8000-000000000020' :
          revision?.definition.registry ?? '00000000-0000-4000-8000-000000000019',
      } })
  }}>
    <h2>{title}</h2>
    <label className="field">Rule belongs to<select required value={owner} disabled={!!revision || actions.busy}
      onChange={event => setOwner(event.currentTarget.value)}><option value="">Choose its owning article</option>
      {entries.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    <label className="field">Result meaning<select value={purpose} disabled={!!revision || actions.busy}
      onChange={event => setPurpose(event.currentTarget.value as typeof purpose)}>
      <option value="feasibility">Feasibility — possible under this constraint</option>
      <option value="compliance">Compliance — permitted under this rule</option>
      <option value="classification">Classification — named result for this subject</option>
      <option value="formula">Quantity formula</option>
      <option value="progression">Proficiency at a qualifying occurrence</option></select></label>
    <label className="field">Subject type<select value={subjectKind} disabled={actions.busy}
      onChange={event => setSubjectKind(event.currentTarget.value)}>
      {['character', ...new Set(entries.map(item => item.kind))].map(kind => <option key={kind} value={kind}>{kind}</option>)}
    </select></label>
    <RuleFrame frame={frame} entries={entries} disabled={actions.busy} />
    {progression && <ExpressionEditor node={qualification} onChange={setQualification} entries={entries}
      fields={fields} subjectKind={subjectKind} disabled={actions.busy} label="Qualifies when" unitWorkspace={unitWorkspace} />}
    <ExpressionEditor node={expression} onChange={setExpression} entries={entries} fields={fields} subjectKind={subjectKind}
      disabled={actions.busy} label={progression ? 'Proficiency result' : 'Condition'} unitWorkspace={unitWorkspace} />
    <label className="field">Save policy<select name="policy" disabled={actions.busy}><option value="strict">Block contradictions and incomplete validation</option>
      <option value="flag">Save and flag affected checks</option></select></label>
    <Actions {...actions} submit="Save operational rule" />
  </form>
}

export function OperationalRules({ rules, entries, onEdit, onPreview }: { rules: WikiRuleRevision[]; entries: WikiEntry[];
  onEdit?: (revision?: WikiRuleRevision) => void; onPreview?: (revision: WikiRuleRevision) => void }) {
  return <section className="wiki-block" aria-label="Operational rules"><div className="wiki-card-heading">
    <h2>Operational rules</h2>{onEdit && <button className="button secondary" type="button" onClick={() => onEdit()}>New operational rule</button>}
    </div>{rules.length === 0 && <p>No operational rules recorded.</p>}
    {rules.map(rule => <div key={rule.id}>
      <p><strong>{entries.find(item => item.id === rule.definition.entry)?.name}</strong> · {rule.definition.purpose} · Revision {rule.revision}</p>
      {onEdit && <button className="button secondary" type="button" onClick={() => onEdit(rule)}>Edit operational rule</button>}
      {onPreview && <button className="button secondary" type="button" onClick={() => onPreview(rule)}>Evaluate rule</button>}
    </div>)}
  </section>
}

const codes: Record<string, string> = {
  CONTINUITY_CONTINUING: 'Continuing subject',
  CONTINUITY_DISTINCT: 'Distinct subject derived from the original',
  CONDITION_MET: 'Condition met', CONDITION_UNMET: 'Condition unmet', INPUT_UNRESOLVED: 'Needs evidence',
  TEMPORAL_VALUE_PROVEN: 'Conclusion determined across captured histories',
  PROGRESSION_OUTSIDE: 'Progression does not apply at this time',
  TEMPORAL_VALUE_UNDETERMINED: 'Conclusion remains undetermined',
  TEMPORAL_INPUT_CONFLICT: 'Inconsistent temporal evidence',
  UNIT_CONVERSION_APPLIED: 'Authored conversion applied',
  UNIT_CONVERSION_CONFLICT: 'Competing authored rates',
  UNIT_CONVERSION_OUTSIDE: 'No rate applies at this time',
  UNIT_CONVERSION_MISSING: 'No sourced rate for this direction and context',
  UNIT_CONVERSION_UNRESOLVED: 'Rate applicability remains unresolved',
  TEMPORAL_CONDITIONAL_CONFLICT: 'Conflicting evidence in a possible history',
}
function showValue(value: WikiRuleValue | null, entries: WikiEntry[]): string {
  if (!value) return '—'
  if (value.kind === 'quantity') return `${value.decimal} ${value.unit_label ?? entries.find(entry => entry.id === value.unit)?.name ?? value.unit}`
  if (value.kind === 'collection') return '[' + (value.members ?? []).map(member => showValue(member, entries)).join(', ') + ']'
  if (value.kind === 'ref') return entries.find(item => item.id === value.ref?.id)?.name ?? 'Referenced entry'
  if (value.kind === 'unknown') return value.reason ?? 'Unresolved'
  return String(value.value)
}
export function RuleResult({ result, entries }: { result: WikiRuleResult; entries: WikiEntry[] }) {
  const [page, setPage] = useState({ result, start: 0 })
  const start = page.result === result ? page.start : 0
  const end = Math.min(start + 100, result.reasons.length)
  const unfinished: Record<string, string> = {
    pending: 'Calculation pending', unsupported: 'Unsupported calculation',
    exhausted: 'Calculation incomplete', error: 'Calculation failed',
  }
  return <div aria-label="Rule result" role="region">
    <p><strong>{unfinished[result.computation] ?? (result.applicability === 'outside' ? result.reasons.some(reason => reason.code === 'PROGRESSION_OUTSIDE')
      ? codes.PROGRESSION_OUTSIDE : result.reasons.some(reason => reason.code === 'LAW_SCOPE_OUTSIDE'
      || reason.code === 'LAW_CLASS_SCOPE_OUTSIDE') ? 'Outside governing scope'
      : result.outcome?.type === 'applicability' ? 'Outside authored scope' : 'Outside effective interval' : result.outcome?.value.kind === 'boolean'
      ? result.outcome.type === 'decision' ? result.outcome.value.value ? 'Permitted' : 'Forbidden' :
        result.outcome.value.value ? 'Passed' : 'Failed' :
        result.outcome?.type === 'classification' && result.outcome.value.kind === 'ref' ? showValue(result.outcome.value, entries) :
        (result.outcome?.type === 'quantity' || result.outcome?.type === 'progression') && result.outcome.value.kind === 'quantity' ?
          showValue(result.outcome.value, entries) :
        'Needs evidence')}</strong>{result.outcome && ' · ' + result.outcome.type} · Computation {result.computation}</p>
    {result.outstanding?.map((message, index) => <p key={index}>{message}</p>)}
    {result.reasons.length > 100 && <div className="form-actions">
      <button type="button" className="button secondary" disabled={!start}
        onClick={() => setPage({ result, start: start - 100 })}>Previous reasons</button>
      <span role="status">Reasons {start + 1}–{end} of {result.reasons.length}</span>
      <button type="button" className="button secondary" disabled={end === result.reasons.length}
        onClick={() => setPage({ result, start: end })}>Next reasons</button>
    </div>}
    <ul aria-label="Evaluation reasons">{result.reasons.slice(start, end).map(reason => {
      const operands = reason.code === 'UNIT_CONVERSION_APPLIED'
        ? showValue(reason.actual, entries) + ' converted to ' + showValue(reason.expected, entries)
        : reasonOperands(reason, value => showValue(value, entries))
      return <li key={reason.id}>{codes[reason.code] ?? authorityReasonLabels[reason.code] ?? reason.code}
        {operands && ' · ' + operands}
      </li>
    })}</ul>
  </div>
}

export function OperationalPreview({ revision, entries, worldId, token, edit, at, canSave = true, onStale, onReview, ...actions }: FormActions & {
  onStale?: () => void; onReview?: () => void
  revision: import('./wiki-api').PreviewDefinition; entries: WikiEntry[]; worldId: string; token: string; edit: number; at: number | null
  canSave?: boolean
}) {
  const [subject, setSubject] = useState('')
  const [tick, setTick] = useState(String(at ?? 0))
  const progression = revision.definition.purpose === 'progression'
  const [occurrences, setOccurrences] = useState<WikiEvent[]>()
  const [occurrence, setOccurrence] = useState('')
  const [occurrenceError, setOccurrenceError] = useState(false)
  useEffect(() => {
    if (!progression) return
    const controller = new AbortController()
    getWiki(worldId, { at: null, viewAs: '', entryId: '', section: 'timeline' }, controller.signal)
      .then(view => setOccurrences((view.timeline ?? []).filter(event => event.node_kind !== 'group')))
      .catch(() => { if (!controller.signal.aborted) setOccurrenceError(true) })
    return () => controller.abort()
  }, [worldId, progression])
  const preview = usePreviewWork<WikiRuleResult>(worldId, undefined, false, onStale)
  const resetDraft = preview.reset
  useLayoutEffect(() => { if (onStale) resetDraft() }, [edit, onStale, resetDraft])
  const { result, busy: pending, error } = preview
  const [policy, setPolicy] = useState<'strict' | 'flag'>('strict')
  const choices = entries.filter(entry => revision.definition.roles.subject === 'character'
    ? ['person', 'organism'].includes(entry.kind) : entry.kind === revision.definition.roles.subject)
  return <form className="wiki-form" aria-label="Evaluate operational rule" onSubmit={async event => {
    event.preventDefault()
    await preview.run((key, signal) => previewWikiOperational(worldId, token, edit, revision, subject,
      progression && tick === '' ? null : Number(tick), { key, signal }, progression ? occurrence : undefined))
  }}>
    <h2>Evaluate operational rule</h2>
    <label className="field">Subject<select required value={subject} disabled={pending || actions.busy} onChange={event => { setSubject(event.currentTarget.value); preview.reset() }}>
      <option value="">Choose a subject</option>{choices.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
    </select></label>
    {progression && <label className="field">Qualifying occurrence<select required value={occurrence}
      disabled={pending || actions.busy || !occurrences} onChange={event => {
        const id = event.currentTarget.value
        setOccurrence(id)
        const selected = occurrences?.find(row => row.id === id)
        setTick(selected?.tick != null ? String(selected.tick) : '')
        preview.reset()
      }}>
      <option value="">{occurrences ? 'Choose an occurrence' : 'Loading occurrences'}</option>
      {occurrences?.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
    </select></label>}
    {occurrenceError && <p role="alert">The timeline could not be loaded. Reopen this evaluation to try again.</p>}
    <label className="field">{progression ? 'Inspect at time (optional)' : 'Evaluate at time'}<input required={!progression} type="number" min="0" max={Number.MAX_SAFE_INTEGER}
      disabled={pending || actions.busy}
      value={tick} onChange={event => { setTick(event.currentTarget.value); preview.reset() }} /></label>
    <button className="button secondary" type="submit" disabled={pending || actions.busy || Boolean(preview.work) || (progression && !occurrence)}>Preview rule</button>
    <PreviewProgress work={preview.work} busy={pending} onContinue={() => preview.resume(token)} onRestart={preview.reset} />
    {error && <p role="alert">{error}</p>}{result && <RuleResult result={result} entries={entries} />}
    {canSave && revision.id && <><label className="field">Save policy<select value={policy} disabled={pending || actions.busy} onChange={event => setPolicy(event.currentTarget.value as typeof policy)}>
      <option value="strict">Block contradictions and incomplete validation</option><option value="flag">Save and flag</option></select></label>
    <button className="button primary" type="button" disabled={!subject || pending || actions.busy || (progression && !occurrence)} onClick={event => {
      if (event.currentTarget.form?.reportValidity()) actions.onSave({
        op: 'record_rule_evaluation', revision_id: revision.id!, subject_id: subject, policy,
        ...(progression ? { occurrence_id: occurrence, bindings: { subject: { id: subject, kind: revision.definition.roles.subject },
          occurrence: { id: occurrence, kind: 'occurrence' } } } : { tick: Number(tick) }),
      })
    }}>Save finding</button></>}
    <button className="button secondary" type="button" onClick={() => {
      preview.reset()
      if (onReview && (error || result?.computation === 'unsupported')) onReview()
      else actions.onCancel()
    }}>{revision.id ? 'Cancel' : 'Back to draft'}</button>
  </form>
}

import { ContinuityRecord } from './wiki-continuity'

function SavedRule({ worldId, id, entries, fields }: {
  worldId: string; id: string; entries: WikiEntry[]; fields: WikiField[]
}) {
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState<WikiRuleRevision>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (!open || saved) return
    const controller = new AbortController()
    getWikiOperationalRevision(worldId, id, controller.signal).then(row => {
      if (!controller.signal.aborted) setSaved(row)
    }).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [worldId, id, open, saved])
  const rule = saved?.definition
  return <>
    <button type="button" className="button secondary" aria-expanded={open}
      onClick={() => { setOpen(!open); setFailed(false) }}>{open ? 'Hide saved rule' : 'Review saved rule'}</button>
    {open && <section aria-label="Saved rule">
      {failed ? <p role="alert">Could not load the saved rule. Close and reopen to retry.</p> : !rule ? <p>Loading saved rule…</p> : <>
        <p>Revision {saved.revision} · Effective {ruleDates(rule) || 'at all times'}</p>
        <ol aria-label="Rule sources">{rule.source.map((source, index) => {
          const ref = source as { id: string }
          return <li key={index}>{entries.find(item => item.id === ref.id)?.name ?? ref.id}</li>
        })}</ol>
        <ExpressionEditor disabled entries={entries} fields={fields} subjectKind={rule.roles.subject}
          node={rule.expression as Expr} onChange={() => {}} />
      </>}
    </section>}
  </>
}

export function OperationalChecks({ worldId, fields, entryId, checks, historyPage, entries, entryHref, onOccurrence, repairActions, onRepair }: {
  fields: WikiField[]
  repairActions?: (check: WikiOperationalCheck) => React.ReactNode
  onRepair?: (check: WikiOperationalCheck) => void
  worldId: string; entryId: string; checks: WikiOperationalCheck[]; historyPage?: WikiHistoryPageInfo; entries: WikiEntry[];
  entryHref: (id: string, at: number | null) => string; onOccurrence?: (id: string) => void }) {
  const history = useEvaluationHistory(worldId + '.' + entryId, checks, historyPage,
    (base, after, signal, focus) => getWikiOperationalHistory(worldId, entryId, base, after, signal, focus), 'wiki-rule-check-')
  const seen = new Set<string>()
  return <section className="wiki-block" aria-label="Operational findings"><h2>Operational findings</h2>
    {history.rows.length === 0 && <p>No operational findings recorded.</p>}
    {history.rows.map(check => {
      const archived = seen.has(check.check_id); seen.add(check.check_id)
      return <details key={check.id} id={'wiki-rule-check-' + check.id} open={!archived}>
        <summary>{archived ? 'Earlier check · ' : ''}{check.status} · {check.occurrence_id ? 'Occurrence assessment' : 'time ' + check.tick} · review revision {check.source_edit}</summary>
        {check.snapshots.filter(snapshot => snapshot.kind === 'direct_rule_scope').map(snapshot => <p key={check.check_id}>
          Checked by a direct-entry scope.
          {snapshot.sources?.map(source => <span key={source}> · <a href={entryHref(source, null)}>
            {entries.find(entry => entry.id === source)?.name ?? 'Scope source'}
          </a></span>)}
        </p>)}
        {check.occurrence_id && onOccurrence && <button type="button" className="wiki-reference" onClick={() => onOccurrence(check.occurrence_id!)}>View assessment occurrence</button>}
        <p>Rule <a href={entryHref(check.entry_id, null)}>{entries.find(item => item.id === check.entry_id)?.name}</a>
          {' · Subject '}<a href={entryHref(check.subject_id, check.tick)}>{entries.find(item => item.id === check.subject_id)?.name}</a></p>
        <RuleResult result={check.result} entries={entries} />
        {!check.occurrence_id && !check.snapshots.some(item => item.kind === 'canonical_authority_evidence_ref' || item.kind === 'canonical_temporal_expression_snapshot') &&
          <SavedRule key={check.revision_id} worldId={worldId} id={check.revision_id} entries={entries} fields={fields} />}
        {!archived && check.repair_traits && repairActions?.(check)}
        {!archived && check.repair_measurements && onRepair && ['failed', 'unresolved'].includes(check.status) &&
          <button type="button" className="button secondary" onClick={() => onRepair(check)}>Review operational repair</button>}
        {check.repair_measurements && (archived || check.status === 'passed') &&
          <SavedOperationalRepair worldId={worldId} finding={check} entries={entries} entryHref={entryHref} />}
        {check.snapshots.filter(fact => fact.kind === 'continuity_assessment').map(capture =>
          <ContinuityRecord key={capture.occurrence} record={capture} entries={entries} />)}
        {check.snapshots.filter(fact => fact.kind === 'canonical_temporal_expression_snapshot').map(capture =>
          <TemporalEvidence key={capture.id} capture={capture} entries={entries} entryHref={entryHref} onOccurrence={onOccurrence} />)}
        {check.snapshots.filter(fact => fact.kind === 'canonical_authority_evidence_ref').map(capture =>
          <AuthorityFindingEvidence key={capture.evaluation_id} worldId={worldId} evaluationId={capture.evaluation_id} entries={entries} />)}
        <ul aria-label="Captured evidence">{check.snapshots.filter((fact): fact is WikiOperationalFactSnapshot => !fact.kind || fact.kind === 'assertion').map(fact => <li key={fact.id}>
          <a href={entryHref(fact.entry_id, check.tick) + '#wiki-record-' + fact.id}>Captured fact · {entries.find(item => item.id === fact.entry_id)?.name}</a>
          {' · '}{entries.find(entry => entry.id === fact.value)?.name ?? fact.value}{fact.source && ` · ${fact.source}`}
          {fact.citation_id && <> · <a href={entryHref(fact.citation_id, null)}>Source</a></>}
        </li>)}</ul>
      </details>
    })}
    <OlderChecks label="Load older operational checks" history={history} />
  </section>
}
