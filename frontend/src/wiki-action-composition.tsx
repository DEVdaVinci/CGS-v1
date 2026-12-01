import { useState } from 'react'
import { Actions, TimeInput, type FormActions } from './wiki-forms'
import { ExpressionEditor, type Expr } from './wiki-operational-rules'
import type { WikiEntry, WikiField, WikiRuleRevision } from './wiki-api'

const constant = (kind: string, values: object): Expr => ({ kind: 'const', value: { kind, ...values } })
const text = (value: string) => constant('text', { value })
const quantity = (decimal = '0', unit = 'scalar') => constant('quantity', { decimal, unit })
const reference = (kind: string, id = '') => constant('ref', { ref: { kind, id } })
const holder: Expr = { kind: 'role', name: 'holder' }
const call = (operator: string, bindings: Record<string, Expr> = {}, args: Expr[] = []): Expr =>
  ({ kind: 'call', clause: crypto.randomUUID(), operator, bindings, args })
const options = [['O16', 'Reserve cost'], ['O17', 'Set physical value'], ['O18', 'Adjust quantity'],
  ['O19', 'Add relationship'], ['O20', 'End relationship'], ['O21', 'Move'], ['O22', 'Bounded status'],
  ['O23', 'Ordered group'], ['O15', 'Conditional group']]

function fresh(operator: string): Expr {
  if (operator === 'O23') return call(operator)
  if (operator === 'O15') return call(operator, {}, [constant('boolean', { value: true }), call('O23'), call('O23')])
  if (operator === 'O16') return call(operator, { payer: holder, resource: reference('resource'), amount: quantity('0', '') })
  if (operator === 'O21') return call(operator, { subject: holder, destination: reference('place') })
  if (operator === 'O22') return call(operator, { subject: holder, status: reference('status_def'), duration: quantity('3', 'tick') })
  if (operator === 'O19' || operator === 'O20') return call(operator, {
    source: reference('item'), relation: text('possessor'), target: holder,
    ...(operator === 'O20' ? { coverage: constant('boolean', { value: false }) } : {}),
  })
  return call(operator, { subject: holder, field: text(operator === 'O18' ? 'inventory' : 'condition'),
    ...(operator === 'O18' ? { delta: quantity(), qualifier: reference('item') } : { value: text('') }) })
}

function EffectEditor({ node, onChange, entries, fields, roles, depth = 0 }: {
  node: Expr; onChange: (next: Expr) => void; entries: WikiEntry[]; fields: WikiField[]; roles: Record<string, string>; depth?: number
}) {
  if (node.kind !== 'call') return <p role="alert">This effect needs an operation.</p>
  const context = { entries, fields, roles, depth: depth + 1 }
  const bindings = { ...(['O16', 'O21', 'O22'].includes(node.operator)
    ? { [node.operator === 'O16' ? 'payer' : 'subject']: holder } : {}), ...node.bindings }
  const update = (key: string, next: Expr) => onChange({ ...node, bindings: { ...bindings, [key]: next } })
  const unitChoices = [...['scalar', 'tick', 'rating_level', 'g', 'kg', 'tonne', 'cm', 'm'].map(value => ({ value, label: value })),
    ...entries.filter(entry => entry.kind === 'resource').map(entry => ({ value: entry.id, label: entry.name }))]
  const expression = (key: string, label: string) => <ExpressionEditor key={key} node={bindings[key]}
    onChange={next => update(key, next)} entries={entries} fields={fields} subjectKind="character" label={label}
    roles={Object.keys(roles).map(name => ({ name, label: `Bound ${name}` }))} roleKinds={roles}
    unitChoices={unitChoices} />
  const nested = (index: number) => <EffectEditor {...context} node={node.args[index]} onChange={next =>
    onChange({ ...node, args: node.args.map((item, position) => position === index ? next : item) })} />
  const key = (name: string) => bindings[name]?.kind === 'const' ? String(bindings[name].value.value) : ''
  const field = fields.find(field => field.key === key(node.operator === 'O19' || node.operator === 'O20' ? 'relation' : 'field'))
  return <fieldset className="wiki-effect-row"><legend>Effect</legend>
    <label className="field">Operation<select value={node.operator} onChange={event => onChange(fresh(event.currentTarget.value))}>
      {options.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
    </select></label>
    {depth >= 32 ? <p role="alert">Composition reached the supported nesting limit.</p> : node.operator === 'O23' ? <>
      <ol>{node.args.map((item, index) => <li key={item.kind === 'call' ? item.clause : index}>
        {nested(index)}<div className="form-actions">
          <button type="button" className="button secondary" disabled={index === 0} onClick={() => {
            const args = [...node.args]; [args[index - 1], args[index]] = [args[index], args[index - 1]]; onChange({ ...node, args })
          }}>Move effect up</button>
          <button type="button" className="button secondary" onClick={() => onChange({ ...node, args: node.args.filter((_, position) => position !== index) })}>Remove effect</button>
        </div></li>)}</ol>
      <button type="button" className="button secondary" onClick={() => onChange({ ...node, args: [...node.args, fresh('O16')] })}>Add effect</button>
    </> : node.operator === 'O15' ? <>
      <ExpressionEditor node={node.args[0]} onChange={next => onChange({ ...node, args: [next, ...node.args.slice(1)] })}
        entries={entries} fields={fields} subjectKind="character" roles={Object.keys(roles).map(name => ({ name, label: `Bound ${name}` }))}
        roleKinds={roles} unitChoices={unitChoices} label="If" />
      <section aria-label="Then effects"><h4>Then</h4>{nested(1)}</section>
      <section aria-label="Otherwise effects"><h4>Otherwise</h4>{nested(2)}</section>
    </> : <>
      {(node.operator === 'O17' || node.operator === 'O18' || node.operator === 'O19' || node.operator === 'O20') && <>
        <label className="field">{node.operator === 'O19' || node.operator === 'O20' ? 'Relationship' : 'Effect field'}
          <select required value={field?.key ?? ''} onChange={event => {
            const selected = fields.find(field => field.key === event.currentTarget.value)!
            const { qualifier: _qualifier, ...remaining } = bindings
            const name = ['O19', 'O20'].includes(node.operator) ? 'relation' : 'field'
            const value = selected.value_kind === 'text' ? text('') : quantity('0', selected.key === 'mass_kg' ? 'kg' : 'scalar')
            onChange({ ...node, bindings: { ...remaining, [name]: text(selected.key),
              ...(node.operator === 'O17' ? { value } : {}),
              ...(selected.qualifier_required ? { qualifier: reference(selected.qualifier_kind ?? '') } : {}) } })
          }}><option value="">Choose a field</option>{fields.filter(field => !field.initial_only && (
            node.operator === 'O17' ? field.section === 'Physical traits and condition' && ['text', 'integer', 'decimal'].includes(field.value_kind)
              : node.operator === 'O18' ? ['integer', 'decimal'].includes(field.value_kind) : field.value_kind === 'reference'
          )).map(field => <option key={field.key} value={field.key}>{field.label}</option>)}</select>
        </label>
      </>}
      {Object.keys(bindings).filter(key => !['field', 'relation'].includes(key)).map(key => expression(key,
        ({ payer: 'Payer', subject: 'Effect subject', resource: 'Cost resource', amount: 'Cost formula', value: 'Proposed value',
          delta: 'Signed delta', source: 'Relationship source', target: 'Relationship target', qualifier: 'Slot qualifier',
          coverage: 'Complete relationship history', destination: 'Move destination', status: 'Status definition',
          duration: 'Status duration', start: 'Status start', end: 'Status end' } as Record<string, string>)[key] ?? key))}
      {node.operator === 'O16' && <p>Choose the same resource for the cost and its quantity unit. Payment authority is checked separately from balance.</p>}
      {node.operator === 'O22' && <button type="button" className="button secondary" onClick={() => {
        const { duration, start: _start, end: _end, ...remaining } = bindings
        onChange({ ...node, bindings: { ...remaining, ...(duration ? { start: quantity('0', 'tick'), end: quantity('1', 'tick') }
          : { duration: quantity('3', 'tick') }) } })
      }}>{bindings.duration ? 'Use explicit status interval' : 'Use status duration'}</button>}
    </>}
  </fieldset>
}

export function ComposedActivationForm({ ability, entries, fields, at, revision, ...actions }: FormActions & {
  ability: WikiEntry; entries: WikiEntry[]; fields: WikiField[]; at: number | null; revision?: WikiRuleRevision
}) {
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const [roles, setRoles] = useState<Record<string, string>>(() => revision?.definition.roles ?? { holder: 'character' })
  const [root, setRoot] = useState<Expr>(() => revision?.definition.expression as Expr ?? call('O23'))
  const [newRole, setNewRole] = useState('')
  const [source, setSource] = useState('')
  const kinds = [...new Set(['character', ...fields.flatMap(field => field.kinds)])].sort()
  const lower = revision?.definition.effective.terms.find(term => term.kind === 'lower' || term.kind === 'exact')
  return <form className="wiki-form" aria-label="Compose activation rule" onSubmit={event => {
    event.preventDefault()
    if (root.kind !== 'call') return
    const form = new FormData(event.currentTarget)
    const sources = [...revision?.definition.source ?? []]
    if (source && !sources.some(item => (item as { id?: string }).id === source)) sources.push({ id: source, kind: 'source' })
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null, policy: 'strict', definition: {
      ...revision?.definition, family, entry: ability.id, purpose: 'use', result_domain: 'proposed_effects', roles,
      expression: root, registry: '00000000-0000-4000-8000-000000000019', source: sources,
      effective: revision?.definition.effective ?? { kind: 'constraints', terms: [{ kind: 'lower', tick: Number(form.get('start')), inclusive: true }] },
    } })
  }}>
    <h2>{revision ? 'Edit activation composition' : 'Compose activation rule'}</h2><p>{ability.name}</p>
    <p>Steps use a private working state. Later formulas can read earlier proposed values. Preview spends zero.</p>
    {!revision && <TimeInput name="start" label="Effective from" day={lower?.tick ?? at ?? 0} />}
    <fieldset><legend>Typed roles</legend>
      {Object.entries(roles).map(([name, kind]) => <div key={name}><label className="field">{name}<select value={kind} disabled={name === 'holder'}
        onChange={event => setRoles({ ...roles, [name]: event.currentTarget.value })}>
        {kinds.map(kind => <option key={kind} value={kind}>{kind}</option>)}
      </select></label>{name !== 'holder' && <button type="button" className="button secondary" onClick={() => {
        const { [name]: _removed, ...remaining } = roles; setRoles(remaining)
      }}>Remove role {name}</button>}</div>)}
      <label className="field">New role name<input value={newRole} onChange={event => setNewRole(event.currentTarget.value)} /></label>
      <button type="button" className="button secondary" disabled={!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(newRole) || newRole in roles || Object.keys(roles).length >= 128}
        onClick={() => { setRoles({ ...roles, [newRole]: 'item' }); setNewRole('') }}>Add typed role</button>
    </fieldset>
    <label className="field">Add source<select value={source} onChange={event => setSource(event.currentTarget.value)}><option value="">Keep existing sources</option>
      {entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
    <EffectEditor node={root} onChange={setRoot} entries={entries} fields={fields} roles={roles} />
    <Actions {...actions} submit="Save activation rule" />
  </form>
}
