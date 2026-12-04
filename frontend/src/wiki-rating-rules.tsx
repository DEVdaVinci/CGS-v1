import { useState } from 'react'
import { RuleFrame, useRuleFrame } from './wiki-rule-frame'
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
  const expression = ratingExpression(rule)
  const nodes = expression.operator === 'O03.GE' ? [expression] : expression.args
  return (nodes as RatingNode[]).map(node => ({
    clause: node.clause,
    readClause: node.args[0].clause,
    trait: node.args[0].bindings.qualifier.value.ref.id,
    minimum: node.args[1].value.decimal,
  }))
}

function ratingExpression(rule: WikiRatingRule) {
  return rule.expression.operator === 'O14'
    ? rule.expression.args[0] as WikiRatingRule['expression'] : rule.expression
}

function questIssuer(rule: WikiRatingRule) {
  if (rule.expression.operator !== 'O14') return ''
  return (rule.expression.bindings.issuer as { value: { ref: { id: string } } }).value.ref.id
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

export function ruleDates(rule: WikiRatingRule) {
  return rule.effective.terms.map(term => {
    if (term.kind === 'exact') return `at time ${term.tick}`
    if (term.kind === 'lower') return `${term.inclusive ? 'from time' : 'after time'} ${term.tick}`
    return `${term.inclusive ? 'through time' : 'before time'} ${term.tick}`
  }).join(', ')
}

export function AcquisitionRules({ rules, entries, onEdit, purpose = 'acquisition' }: {
  rules: WikiRuleRevision[]
  entries: WikiEntry[]
  onEdit?: (revision?: WikiRuleRevision) => void
  purpose?: 'acquisition' | 'retention'
}) {
  const label = purpose === 'retention' ? 'Retention' : 'Acquisition'
  return <section className="wiki-block" aria-label={`${label} rules`}>
    <div className="wiki-card-heading">
      <h2>{label} rules</h2>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit()}>New {purpose} rule</button>}
    </div>
    {rules.length === 0 && <p className="muted">No {purpose} rules recorded.</p>}
    {rules.map(rule => <div key={rule.id}>
      <strong>{ratingExpression(rule.definition).operator === 'O05' ? 'At least one rating' : 'All ratings'}</strong>
      {questIssuer(rule.definition) && <p>Alternate quest award issuer {entries.find(entry => entry.id === questIssuer(rule.definition))?.name}</p>}
      <p className="muted">Revision {rule.revision} · Effective {ruleDates(rule.definition)}</p>
      <ul>
        {readRows(rule.definition).map(row => (
          <li key={row.clause}>{entries.find(entry => entry.id === row.trait)?.name ?? 'Trait'} ≥ {row.minimum}</li>
        ))}
      </ul>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule)}>Edit {purpose} rule</button>}
    </div>)}
  </section>
}

export function AcquisitionRuleForm({ ability, entries, at, revision, purpose = 'acquisition', ...actions }: FormActions & {
  ability: WikiEntry
  entries: WikiEntry[]
  at: number | null
  revision?: WikiRuleRevision
  purpose?: 'acquisition' | 'retention'
}) {
  const [rows, setRows] = useState(() => revision ? readRows(revision.definition) : [blankRow()])
  const existingRatings = revision && ratingExpression(revision.definition)
  const [mode, setMode] = useState(existingRatings?.operator === 'O05' ? 'O05' : 'O04')
  const [revisionMode, setRevisionMode] = useState('correction')
  const frame = useRuleFrame(revision?.definition, at)
  const [policy, setPolicy] = useState<'strict' | 'flag'>('strict')
  const [issuerId, setIssuerId] = useState(() => revision ? questIssuer(revision.definition) : '')
  const [questClause] = useState(() => revision?.definition.expression.operator === 'O14'
    ? revision.definition.expression.clause : crypto.randomUUID())
  const [family] = useState(() => revision?.definition.family ?? crypto.randomUUID())
  const [groupClause] = useState(() => existingRatings?.operator !== 'O03.GE'
    ? existingRatings?.clause ?? crypto.randomUUID()
    : crypto.randomUUID())
  const traits = entries.filter(entry => entry.kind === 'trait')
  const issuers = entries.filter(entry => ['person', 'organism', 'group'].includes(entry.kind))
  const title = `${revision ? 'Edit' : 'New'} ${purpose} rule`

  function updateRow(clause: string, patch: Partial<RatingRow>) {
    setRows(current => current.map(row => row.clause === clause ? { ...row, ...patch } : row))
  }

  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    const start = Number(new FormData(event.currentTarget).get('start'))
    const ratings = existingRatings?.operator === 'O03.GE' && rows.length === 1 && mode === 'O04'
      ? { ...buildComparison(rows[0]), kind: 'call' as const }
      : { kind: 'call' as const, operator: mode, clause: groupClause, args: rows.map(buildComparison), bindings: {} }
    const issuer = issuers.find(entry => entry.id === issuerId)
    const expression = issuer ? {
      kind: 'call' as const, operator: 'O14', clause: questClause, args: [ratings],
      bindings: { issuer: { kind: 'const', value: { kind: 'ref', ref: { kind: issuer.kind, id: issuer.id } } } },
    } : ratings
    actions.onSave({
      op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null, policy,
      definition: {
        ...revision?.definition, family, entry: ability.id, purpose, roles: { holder: 'character' },
        source: frame.fields.source,
        registry: revision?.definition.registry ?? '00000000-0000-4000-8000-000000000019',
        effective: revisionMode === 'correction' ? frame.fields.effective
          : { kind: 'constraints', terms: [{ kind: 'lower', tick: start, inclusive: true }] },
        expression,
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
    <label className="field">Alternate quest award issuer
      <select value={issuerId} onChange={event => setIssuerId(event.currentTarget.value)} disabled={actions.busy}>
        <option value="">Ratings only</option>
        {issuers.map(issuer => <option value={issuer.id} key={issuer.id}>{issuer.name}</option>)}
      </select>
    </label>
    {revision && <>
      <label className="field">Revision meaning
        <select value={revisionMode} onChange={event => setRevisionMode(event.currentTarget.value)} disabled={actions.busy}>
          <option value="correction">Correct the existing effective interval</option>
          <option value="amendment">Amend from a later time</option>
        </select>
      </label>
      <p>Existing interval: {ruleDates(revision.definition)}. Earlier evaluations remain in grant history.</p>
    </>}
    {revisionMode === 'correction' ? <RuleFrame frame={frame} entries={entries} disabled={actions.busy} /> :
      <label className="field">Effective from
        <input key={revisionMode} name="start" type="number" min="0" max={Number.MAX_SAFE_INTEGER}
          step="1" defaultValue={at ?? 0}
          required disabled={actions.busy} /></label>}
    <label className="field">Save policy
      <select value={policy} onChange={event => setPolicy(event.currentTarget.value as 'strict' | 'flag')} disabled={actions.busy}>
        <option value="strict">Block contradictions and incomplete validation</option>
        <option value="flag">Save and flag affected grants</option>
      </select>
    </label>
    {policy === 'strict' && <p>A missing rating can leave a saved finding unresolved. It does not establish eligibility.</p>}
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
    <Actions {...actions} submit={`Save ${purpose} rule`} />
  </form>
}
