import { createContext, useContext, useState } from 'react'
import { Actions, TimeInput, type FormActions } from './wiki-forms'
import { ExpressionEditor, type Expr } from './wiki-operational-rules'
import type { WikiArticle, WikiEntry, WikiField, WikiRuleRevision, WikiStage } from './wiki-api'
import { StageEditor } from './wiki-stages'
import { invokeNode } from './wiki-mechanism-types'

const constant = (kind: string, values: object): Expr => ({ kind: 'const', value: { kind, ...values } })
const text = (value: string) => constant('text', { value })
const quantity = (decimal = '0', unit = 'scalar') => constant('quantity', { decimal, unit })
const reference = (kind: string, id = '') => constant('ref', { ref: { kind, id } })
const holder: Expr = { kind: 'role', name: 'holder' }
const call = (operator: string, bindings: Record<string, Expr> = {}, args: Expr[] = []): Expr =>
  ({ kind: 'call', clause: crypto.randomUUID(), operator, bindings, args })
const effectBody = (node: Expr): boolean => node.kind === 'call' && (node.operator === 'O15'
  ? node.args.slice(1).some(effectBody) : node.operator === 'O24' ? !node.bindings.output
    : ['O16', 'O17', 'O18', 'O19', 'O20', 'O21', 'O22', 'O23'].includes(node.operator))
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

export const StatusSupportEnabled = createContext(false)
export const RouteChoices = createContext<WikiArticle['route_choices']>(undefined)

export function EffectEditor({ node, onChange, entries, fields, roles, depth = 0, stages, mechanisms }: {
  node: Expr; onChange: (next: Expr) => void; entries: WikiEntry[]; fields: WikiField[]; roles: Record<string, string>; depth?: number
  stages?: WikiStage[]; mechanisms?: WikiRuleRevision[]
}) {
  const supportEnabled = useContext(StatusSupportEnabled)
  const routes = useContext(RouteChoices)
  if (node.kind !== 'call') return <p role="alert">This effect needs an operation.</p>
  const context = { entries, fields, roles, stages, mechanisms, depth: depth + 1 }
  const bindings = { ...(['O16', 'O21', 'O22'].includes(node.operator)
    ? { [node.operator === 'O16' ? 'payer' : 'subject']: holder } : {}), ...node.bindings }
  const update = (key: string, next: Expr) => onChange({ ...node, bindings: { ...bindings, [key]: next } })
  const unitChoices = [...['scalar', 'tick', 'rating_level', 'g', 'kg', 'tonne', 'cm', 'm'].map(value => ({ value, label: value })),
    ...Object.values(roles).filter(domain => domain.startsWith('quantity:')).map(domain => ({ value: domain.slice(9), label: domain.slice(9) })),
    ...entries.filter(entry => entry.kind === 'resource').map(entry => ({ value: entry.id, label: entry.name }))]
  const expression = (key: string, label: string) => <ExpressionEditor key={key} node={bindings[key]}
    onChange={next => update(key, next)} entries={entries} fields={fields} subjectKind="character" label={label}
    roles={Object.keys(roles).map(name => ({ name, label: `Bound ${name}` }))} roleKinds={roles}
    unitChoices={unitChoices} stages={stages} mechanisms={mechanisms} />
  const nested = (index: number) => <EffectEditor {...context} node={node.args[index]} onChange={next =>
    onChange({ ...node, args: node.args.map((item, position) => position === index ? next : item) })} />
  const key = (name: string) => bindings[name]?.kind === 'const' ? String(bindings[name].value.value) : ''
  const field = fields.find(field => field.key === key(node.operator === 'O19' || node.operator === 'O20' ? 'relation' : 'field'))
  return <fieldset className="wiki-effect-row"><legend>Effect</legend>
    <label className="field">Operation<select value={node.operator} onChange={event => onChange(event.currentTarget.value === 'O24' && mechanisms?.[0]
      ? invokeNode(mechanisms[0], roles) : fresh(event.currentTarget.value))}>
      {options.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      {mechanisms && <option value="O24">Invoke shared mechanism</option>}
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
        roleKinds={roles} unitChoices={unitChoices} stages={stages} mechanisms={mechanisms} label="If" />
      <section aria-label="Then effects"><h4>Then</h4>{nested(1)}</section>
      <section aria-label="Otherwise effects"><h4>Otherwise</h4>{nested(2)}</section>
    </> : node.operator === 'O24' ? <>
      <label className="field">Pinned mechanism<select required value={bindings.definition?.kind === 'const' ? bindings.definition.value.ref?.id : ''}
        onChange={event => {
          const revision = mechanisms?.find(row => row.id === event.currentTarget.value)
          if (revision) onChange(invokeNode(revision, roles))
        }}><option value="">Choose a mechanism</option>{mechanisms?.map(revision => <option key={revision.id} value={revision.id}>
          {entries.find(entry => entry.id === revision.definition.entry)?.name ?? 'Mechanism'} · revision {revision.revision}
        </option>)}</select></label>
      {Object.keys(bindings).filter(key => key !== 'definition').map(name => expression(name, `Input ${name}`))}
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
      {node.operator === 'O22' && (supportEnabled || bindings.combination) && <label>
        <input type="checkbox" checked={Boolean(bindings.combination)} disabled={!supportEnabled} onChange={event => {
          const { combination: _combination, contributor: _item, ...remaining } = bindings
          onChange({ ...node, bindings: event.currentTarget.checked
            ? { ...remaining, combination: text('any_active'), contributor: reference('item') } : remaining })
        }} /> Show one status while any supplying item is active
      </label>}
      {node.operator === 'O21' && (routes || bindings.connection) && <label className="field">Movement route
        <select value={key('connection') ? key('connection') + '/' + key('reverse') : ''} disabled={!routes}
          onChange={event => {
            const [id, direction] = event.currentTarget.value.split('/')
            const route = routes?.find(row => row.id === id)
            const reverse = direction === 'true'
            const { connection: _connection, reverse: _reverse, ...remaining } = bindings
            onChange({ ...node, bindings: route ? { ...remaining, connection: text(id), reverse: constant('boolean', { value: reverse }),
              destination: reference('place', reverse ? route.from_place : route.to_place) } : remaining })
          }}>
          <option value="">Place only</option>
          {bindings.connection && !routes?.some(route => route.id === key('connection')) &&
            <option value={key('connection') + '/' + key('reverse')}>Saved route unavailable</option>}
          {routes?.flatMap(route => [false, true].map(reverse => {
            const places = [route.from_place, route.to_place].map(id => entries.find(entry => entry.id === id)?.name ?? id)
            return <option key={route.id + '/' + reverse} value={route.id + '/' + reverse}>
              {route.name} · {(reverse ? places.reverse() : places).join(' → ')} · {reverse ? 'Reverse' : 'Forward'}
              {reverse && !route.bidirectional ? ' (one-way restriction)' : ''} · from {route.from_tick}{route.until_tick === null ? '' : ' until ' + route.until_tick}
            </option>
          }))}
        </select>
        {bindings.connection && <small>Requires a recorded departure waypoint at the preview time. Check each leg separately.</small>}
      </label>}
      {Object.keys(bindings).filter(key => !['field', 'relation', 'combination', 'connection', 'reverse'].includes(key)).map(key => expression(key,
        ({ payer: 'Payer', subject: 'Effect subject', resource: 'Cost resource', amount: 'Cost formula', value: 'Proposed value',
          delta: 'Signed delta', source: 'Relationship source', target: 'Relationship target', qualifier: 'Slot qualifier',
          coverage: 'Complete relationship history', destination: 'Move destination', status: 'Status definition',
          contributor: 'Supplying item', duration: 'Status duration', start: 'Status start', end: 'Status end' } as Record<string, string>)[key] ?? key))}
      {node.operator === 'O16' && <p>Choose the same resource for the cost and its quantity unit. Payment authority is checked separately from balance.</p>}
      {node.operator === 'O22' && <button type="button" className="button secondary" onClick={() => {
        const { duration, start: _start, end: _end, ...remaining } = bindings
        onChange({ ...node, bindings: { ...remaining, ...(duration ? { start: quantity('0', 'tick'), end: quantity('1', 'tick') }
          : { duration: quantity('3', 'tick') }) } })
      }}>{bindings.duration ? 'Use explicit status interval' : 'Use status duration'}</button>}
    </>}
  </fieldset>
}

export function ComposedActivationForm({ ability, entries, fields, at, revision, purpose = 'use', mechanisms = [], ...actions }: FormActions & {
  ability: WikiEntry; entries: WikiEntry[]; fields: WikiField[]; at: number | null; revision?: WikiRuleRevision
  purpose?: 'use' | 'mechanism'; mechanisms?: WikiRuleRevision[]
}) {
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const [roles, setRoles] = useState<Record<string, string>>(() => revision?.definition.roles ?? (purpose === 'use' ? { holder: 'character' } : {}))
  const [root, setRoot] = useState<Expr>(() => revision?.definition.expression as Expr ?? (purpose === 'mechanism' ? constant('boolean', { value: true }) : call('O23')))
  const [newRole, setNewRole] = useState('')
  const [source, setSource] = useState('')
  const [stages, setStages] = useState<WikiStage[]>(revision?.definition.stages ?? [])
  const [outputs, setOutputs] = useState<Record<string, Expr>>(revision?.definition.outputs ?? {})
  const [outputName, setOutputName] = useState('')
  const [predicate, setPredicate] = useState(!effectBody(root))
  const kinds = [...new Set(['character', ...fields.flatMap(field => field.kinds)])].sort()
  const lower = revision?.definition.effective.terms.find(term => term.kind === 'lower' || term.kind === 'exact')
  const context = { entries, fields, subjectKind: 'character', stages, mechanisms, roleKinds: roles,
    roles: Object.keys(roles).map(name => ({ name, label: `Bound ${name}` })) }
  return <form className="wiki-form" aria-label={purpose === 'use' ? 'Compose activation rule' : 'Reusable mechanism'} onSubmit={event => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const sources = [...revision?.definition.source ?? []]
    if (source && !sources.some(item => (item as { id?: string }).id === source)) sources.push({ id: source, kind: 'source' })
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null, policy: 'strict', definition: {
      ...revision?.definition, format_version: 2, family, entry: ability.id, purpose, result_domain: 'proposed_effects', roles, stages, outputs,
      expression: root as WikiRuleRevision['definition']['expression'], registry: '00000000-0000-4000-8000-000000000019', source: sources,
      effective: revision?.definition.effective ?? { kind: 'constraints', terms: [{ kind: 'lower', tick: Number(form.get('start')), inclusive: true }] },
    } })
  }}>
    <h2>{purpose === 'mechanism' ? revision ? 'Edit reusable mechanism' : 'New reusable mechanism' : revision ? 'Edit activation composition' : 'Compose activation rule'}</h2><p>{ability.name}</p>
    <p>Steps use a private working state. Later formulas can read earlier proposed values. Preview spends zero.</p>
    {!revision && <TimeInput name="start" label="Effective from" day={lower?.tick ?? at ?? 0} />}
    <fieldset><legend>Typed roles</legend>
      {Object.entries(roles).map(([name, kind]) => <div key={name}><label className="field">{name}<select value={kind.startsWith('quantity:') ? 'quantity' : kind.startsWith('many:') ? 'many' : kind} disabled={name === 'holder' && purpose === 'use'}
        onChange={event => setRoles({ ...roles, [name]: event.currentTarget.value === 'quantity' ? 'quantity:scalar' : event.currentTarget.value === 'many' ? 'many:quantity:scalar' : event.currentTarget.value })}>
        {kinds.map(kind => <option key={kind} value={kind}>{kind}</option>)}
        <option value="quantity">Quantity</option><option value="boolean">Boolean</option><option value="text">Text</option><option value="many">Bounded collection</option>
      </select></label>{kind.startsWith('quantity:') && <label className="field">Input unit<input required value={kind.slice(9)} onChange={event => setRoles({ ...roles, [name]: 'quantity:' + event.currentTarget.value })} /></label>}
      {kind.startsWith('many:') && <label className="field">Member domain<input required value={kind.slice(5)} onChange={event => setRoles({ ...roles, [name]: 'many:' + event.currentTarget.value })} /></label>}
      {(name !== 'holder' || purpose !== 'use') && <button type="button" className="button secondary" onClick={() => {
        const { [name]: _removed, ...remaining } = roles; setRoles(remaining)
      }}>Remove role {name}</button>}</div>)}
      <label className="field">New role name<input value={newRole} onChange={event => setNewRole(event.currentTarget.value)} /></label>
      <button type="button" className="button secondary" disabled={!/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(newRole) || newRole in roles || Object.keys(roles).length >= 128}
        onClick={() => { setRoles({ ...roles, [newRole]: 'item' }); setNewRole('') }}>Add typed role</button>
    </fieldset>
    <label className="field">Add source<select value={source} onChange={event => setSource(event.currentTarget.value)}><option value="">Keep existing sources</option>
      {entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
    <StageEditor stages={stages} onChange={setStages} mechanisms={mechanisms} entries={entries} fields={fields} roles={roles} />
    {stages.length > 0 && <p>The body below checks the resulting stage proposal. Put a startup cost in a predecessor stage and gate dependent stages on its completion.</p>}
    <label className="field">Definition body<select value={predicate ? 'predicate' : 'effects'} onChange={event => {
      const selected = event.currentTarget.value === 'predicate'; setPredicate(selected); setRoot(selected ? constant('boolean', { value: true }) : call('O23'))
    }}><option value="effects">Ordered effects</option><option value="predicate">Readiness predicate</option></select></label>
    {predicate ? <ExpressionEditor {...context} label="Definition readiness" node={root} onChange={setRoot} />
      : <EffectEditor node={root} onChange={setRoot} entries={entries} fields={fields} roles={roles} stages={stages} mechanisms={mechanisms} />}
    <section aria-label="Named outputs"><h3>Named outputs</h3>
      {Object.entries(outputs).map(([name, node]) => <div key={name}>
        <h4>{name}</h4><ExpressionEditor {...context} label={`Output ${name}`} node={node} onChange={next => setOutputs({ ...outputs, [name]: next })} />
        <button type="button" className="button secondary" onClick={() => { const { [name]: _removed, ...remaining } = outputs; setOutputs(remaining) }}>Remove output {name}</button>
      </div>)}
      <label className="field">New output name<input value={outputName} onChange={event => setOutputName(event.currentTarget.value)} /></label>
      <button type="button" className="button secondary" disabled={!outputName.trim() || outputName in outputs || Object.keys(outputs).length >= 128}
        onClick={() => { setOutputs({ ...outputs, [outputName]: quantity() }); setOutputName('') }}>Add named output</button>
    </section>
    <Actions {...actions} submit={purpose === 'use' ? 'Save activation rule' : 'Save mechanism'} />
  </form>
}
