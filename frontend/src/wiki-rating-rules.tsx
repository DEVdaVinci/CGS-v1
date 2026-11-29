import { useState } from 'react'
import type { WikiEntry, WikiRatingRule, WikiRuleRevision } from './wiki-api'
import { Actions, type FormActions } from './wiki-forms'

type RatingRow = { clause: string; readClause: string; trait: string; minimum: string }
type RatingNode = {
  clause: string
  args: [
    { clause: string; bindings: { qualifier: { value: { ref: { id: string } } } } },
    { value: { decimal: string } },
  ]
}

function blankRow(): RatingRow {
  return { clause: crypto.randomUUID(), readClause: crypto.randomUUID(), trait: '', minimum: '' }
}

function readRows(rule: WikiRatingRule): RatingRow[] {
  const expression = rule.expression
  const nodes = expression.operator === 'O03.GE' ? [expression] : expression.args
  return (nodes as RatingNode[]).map(node => ({
    clause: node.clause,
    readClause: node.args[0].clause,
    trait: node.args[0].bindings.qualifier.value.ref.id,
    minimum: node.args[1].value.decimal,
  }))
}

function buildComparison(row: RatingRow) {
  return {
    kind: 'call', operator: 'O03.GE', clause: row.clause, bindings: {}, args: [
      {
        kind: 'call', operator: 'O02', clause: row.readClause, args: [], bindings: {
          subject: { kind: 'role', name: 'holder' },
          field: { kind: 'const', value: { kind: 'text', value: 'actual_rating' } },
          qualifier: { kind: 'const', value: { kind: 'ref', ref: { id: row.trait, kind: 'trait' } } },
        },
      },
      { kind: 'const', value: { kind: 'quantity', decimal: row.minimum, unit: 'rating_level' } },
    ],
  }
}

function ruleDates(rule: WikiRatingRule) {
  return rule.effective.terms.map(term => {
    if (term.kind === 'exact') return `at time ${term.tick}`
    if (term.kind === 'lower') return `${term.inclusive ? 'from time' : 'after time'} ${term.tick}`
    return `${term.inclusive ? 'through time' : 'before time'} ${term.tick}`
  }).join(', ')
}

export function AcquisitionRules({ rules, entries, onEdit }: {
  rules: WikiRuleRevision[]
  entries: WikiEntry[]
  onEdit?: (revision?: WikiRuleRevision) => void
}) {
  return <section className="wiki-block" aria-label="Acquisition rules">
    <div className="wiki-card-heading">
      <h2>Acquisition rules</h2>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit()}>New acquisition rule</button>}
    </div>
    {rules.length === 0 && <p className="muted">No acquisition rules recorded.</p>}
    {rules.map(rule => <div key={rule.id}>
      <strong>{rule.definition.expression.operator === 'O05' ? 'At least one rating' : 'All ratings'}</strong>
      <p className="muted">Revision {rule.revision} · Effective {ruleDates(rule.definition)}</p>
      <ul>
        {readRows(rule.definition).map(row => (
          <li key={row.clause}>{entries.find(entry => entry.id === row.trait)?.name ?? 'Trait'} ≥ {row.minimum}</li>
        ))}
      </ul>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule)}>Edit acquisition rule</button>}
    </div>)}
  </section>
}

export function AcquisitionRuleForm({ ability, entries, at, revision, ...actions }: FormActions & {
  ability: WikiEntry
  entries: WikiEntry[]
  at: number | null
  revision?: WikiRuleRevision
}) {
  const [rows, setRows] = useState(() => revision ? readRows(revision.definition) : [blankRow()])
  const [mode, setMode] = useState(revision?.definition.expression.operator === 'O05' ? 'O05' : 'O04')
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const [groupClause] = useState(() => revision?.definition.expression.operator !== 'O03.GE'
    ? revision?.definition.expression.clause ?? crypto.randomUUID()
    : crypto.randomUUID())
  const traits = entries.filter(entry => entry.kind === 'trait')
  const title = revision ? 'Edit acquisition rule' : 'New acquisition rule'

  function updateRow(clause: string, patch: Partial<RatingRow>) {
    setRows(current => current.map(row => row.clause === clause ? { ...row, ...patch } : row))
  }

  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    const start = Number(new FormData(event.currentTarget).get('start'))
    actions.onSave({
      op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null, policy: 'strict',
      definition: {
        family, entry: ability.id, purpose: 'acquisition', roles: { holder: 'character' },
        source: revision?.definition.source ?? [],
        registry: revision?.definition.registry ?? '00000000-0000-4000-8000-000000000019',
        effective: revision?.definition.effective ?? { kind: 'constraints', terms: [{ kind: 'lower', tick: start, inclusive: true }] },
        expression: { kind: 'call', operator: mode, clause: groupClause, args: rows.map(buildComparison), bindings: {} },
      },
    })
  }}>
    <h2>{title}</h2>
    <p>{ability.name}</p>
    <label className="field">Ratings required
      <select value={mode} onChange={event => setMode(event.currentTarget.value)} disabled={actions.busy}>
        <option value="O04">All ratings</option>
        <option value="O05">At least one rating</option>
      </select>
    </label>
    {revision
      ? <p>Effective {ruleDates(revision.definition)}</p>
      : <label className="field">Effective from<input name="start" type="number" min="0" max={Number.MAX_SAFE_INTEGER}
        step="1" defaultValue={at ?? 0} required disabled={actions.busy} /></label>}
    {rows.map((row, index) => <fieldset key={row.clause} disabled={actions.busy}>
      <legend>Rating {index + 1}</legend>
      <label className="field">Trait
        <select value={row.trait} required onChange={event => updateRow(row.clause, { trait: event.currentTarget.value })}>
          <option value="">Choose a Trait</option>
          {traits.map(trait => <option value={trait.id} key={trait.id}>{trait.name}</option>)}
        </select>
      </label>
      <label className="field">Minimum rating
        <input value={row.minimum} inputMode="decimal" required pattern="-?(0|[1-9][0-9]*)(\.[0-9]+)?"
          onChange={event => updateRow(row.clause, { minimum: event.currentTarget.value })} />
      </label>
      {rows.length > 1 && <button type="button" className="button secondary"
        onClick={() => setRows(current => current.filter(item => item.clause !== row.clause))}>Remove rating</button>}
    </fieldset>)}
    <button type="button" className="button secondary" disabled={actions.busy}
      onClick={() => setRows(current => [...current, blankRow()])}>Add rating</button>
    <Actions {...actions} submit="Save acquisition rule" />
  </form>
}
