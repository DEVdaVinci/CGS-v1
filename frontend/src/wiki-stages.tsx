import { ExpressionEditor, type Expr } from './wiki-operational-rules'
import { EffectEditor } from './wiki-action-composition'
import { inputNode, outputDomain } from './wiki-mechanism-types'
import { kindLabel } from './wiki-forms'
import type { WikiEntry, WikiField, WikiRuleRevision, WikiStage, WikiKind } from './wiki-api'

const yes = (): Expr => ({ kind: 'const', value: { kind: 'boolean', value: true } })
const empty = (): Expr => ({ kind: 'call', operator: 'O23', clause: crypto.randomUUID(), args: [], bindings: {} })

export function StageEditor({ stages, onChange, mechanisms, entries, fields, roles }: {
  stages: WikiStage[]; onChange: (stages: WikiStage[]) => void; mechanisms: WikiRuleRevision[]
  entries: WikiEntry[]; fields: WikiField[]; roles: Record<string, string>
}) {
  const set = (id: string, update: Partial<WikiStage>) => onChange(stages.map(stage => stage.id === id ? { ...stage, ...update } : stage))
  const body = (revision: WikiRuleRevision) => ({
    mechanism_revision: revision.id,
    inputs: Object.fromEntries(Object.entries(revision.definition.roles).map(([name, domain]) => [name, inputNode(domain, roles, name)])),
    outputs: Object.entries(revision.definition.outputs ?? {}).map(([name, node]) => {
      const domain = outputDomain(node, revision.definition.roles)
      return { name, domain: domain.replace(/^many:/, ''), multiplicity: domain.startsWith('many:') ? 'many' as const : 'one' as const }
    }),
  })
  const context = { entries, fields, subjectKind: 'character', stages, mechanisms,
    roles: Object.keys(roles).map(name => ({ name, label: `Bound ${name}` })), roleKinds: roles }
  return <section aria-label="Connected stages"><h3>Connected stages</h3>
    <p>Entry and required values are checked separately. Use a milestone gate or a typed fallback for each earlier output. Array order does not settle concurrent writes.</p>
    {stages.map((stage, index) => <fieldset key={stage.id} aria-label={stage.name ?? `Stage ${index + 1}`}>
      <legend>{stage.name ?? `Stage ${index + 1}`}</legend>
      <label className="field">Stage name<input required maxLength={200} value={stage.name ?? `Stage ${index + 1}`}
        onChange={event => set(stage.id, { name: event.currentTarget.value })} /></label>
      <label className="field">Pinned mechanism<select required value={stage.mechanism_revision} onChange={event => {
        const revision = mechanisms.find(row => row.id === event.currentTarget.value)
        if (revision) set(stage.id, body(revision))
      }}><option value="">Choose a mechanism</option>{mechanisms.map(revision => <option key={revision.id} value={revision.id}>
        {entries.find(entry => entry.id === revision.definition.entry)?.name ?? 'Mechanism'} · revision {revision.revision}
      </option>)}</select></label>
      <p className="muted">Changing the mechanism replaces this stage's input bindings and exposed ports. Saved revisions keep their pins.</p>
      <ExpressionEditor {...context} label="Stage entry" node={stage.entry} onChange={entry => set(stage.id, { entry })} />
      {Object.entries(stage.inputs).map(([name, node]) => <ExpressionEditor key={name} {...context} label={`Stage input ${name}`}
        node={node} onChange={value => set(stage.id, { inputs: { ...stage.inputs, [name]: value } })} />)}
      <fieldset><legend>Exposed output ports</legend>{stage.outputs.map((port, position) => <div key={port.name}>
        <strong>{port.name}</strong>
        <label className="field">Port type<select value={port.domain.startsWith('quantity:') ? 'quantity' : port.domain.replace(/^ref:/, '')}
          onChange={event => set(stage.id, { outputs: stage.outputs.map((item, at) => at === position
            ? { ...item, domain: event.currentTarget.value === 'quantity' ? 'quantity:scalar' : event.currentTarget.value } : item) })}>
          <option value="quantity">Quantity</option><option value="boolean">Boolean</option><option value="text">Text</option>
          <option value="character">Actor · character or organism</option>
          {[...new Set(fields.flatMap(field => field.kinds))].sort().map(kind => <option key={kind} value={kind}>{kindLabel[kind as WikiKind]}</option>)}
        </select></label>
        {port.domain.startsWith('quantity:') && <label className="field">Port unit<input required value={port.domain.slice(9)}
          onChange={event => set(stage.id, { outputs: stage.outputs.map((item, at) => at === position
            ? { ...item, domain: 'quantity:' + event.currentTarget.value } : item) })} /></label>}
        <label className="field">Port cardinality<select value={port.multiplicity} onChange={event => set(stage.id, {
          outputs: stage.outputs.map((item, at) => at === position ? { ...item, multiplicity: event.currentTarget.value as typeof port.multiplicity } : item),
        })}><option value="one">One value</option><option value="optional">Optional · zero or one member</option><option value="many">Many · bounded collection</option></select></label>
      </div>)}</fieldset>
      <ExpressionEditor {...context} label="Stage completion" node={stage.completion} onChange={completion => set(stage.id, { completion })} />
      {stage.support.map((node, at) => <div key={at}>
        <ExpressionEditor {...context} label={`Ongoing support ${at + 1}`} node={node}
          onChange={value => set(stage.id, { support: stage.support.map((item, position) => position === at ? value : item) })} />
        <button type="button" className="button secondary" onClick={() => set(stage.id, { support: stage.support.filter((_, position) => position !== at) })}>Remove support</button>
      </div>)}
      <button type="button" className="button secondary" onClick={() => set(stage.id, { support: [...stage.support, yes()] })}>Add ongoing support</button>
      {stage.interrupt_effects.map((node, at) => <section key={at} aria-label={`Interruption effect ${at + 1}`}>
        <h4>Interruption effect {at + 1}</h4>
        <EffectEditor node={node} entries={entries} fields={fields} roles={roles} stages={stages} mechanisms={mechanisms}
          onChange={value => set(stage.id, { interrupt_effects: stage.interrupt_effects.map((item, position) => position === at ? value : item) })} />
        <button type="button" className="button secondary" onClick={() => set(stage.id, { interrupt_effects: stage.interrupt_effects.filter((_, position) => position !== at) })}>Remove interruption effect</button>
      </section>)}
      <button type="button" className="button secondary" onClick={() => set(stage.id, { interrupt_effects: [...stage.interrupt_effects, empty()] })}>Add interruption effect</button>
      <button type="button" className="button secondary" onClick={() => onChange(stages.filter(item => item.id !== stage.id))}>Remove stage</button>
    </fieldset>)}
    <button type="button" className="button secondary" disabled={!mechanisms.length} onClick={() => onChange([...stages, {
      id: crypto.randomUUID(), name: `Stage ${stages.length + 1}`, ...body(mechanisms[0]), entry: yes(), completion: yes(), support: [], interrupt_effects: [],
    }])}>Add stage</button>
  </section>
}
