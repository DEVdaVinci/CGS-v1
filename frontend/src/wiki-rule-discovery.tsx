import { useRef, useState } from 'react'
import { Actions, type FormActions } from './wiki-forms'
import { ExpressionEditor, RuleResult, type Expr } from './wiki-operational-rules'
import { canPerformEvent, getWikiEventRules, isWikiActor, type WikiEntry, type WikiEvent, type WikiField, type WikiRatingRule, type WikiRuleCandidate, type WikiRuleRevision } from './wiki-api'

const eventRoles = { performer: 'Performer', participant: 'Participant', target: 'Target', place: 'Place', item: 'Item',
  behavior: 'Recorded behavior', purpose: 'Purpose', fulfillment: 'Fulfillment', backstory: 'Backstory', era: 'Era', used_ability: 'Used ability', ability_actor: 'Ability performer' }
const constant = (value: object) => ({ kind: 'const', value })
const text = (value: string) => constant({ kind: 'text', value })
function fitsRole(entry: WikiEntry, role: string) {
  if (role === 'performer') return canPerformEvent(entry)
  if (role === 'participant') return isWikiActor(entry) || entry.kind === 'group'
  if (role === 'ability_actor') return isWikiActor(entry)
  if (role === 'fulfillment') return entry.kind === 'requirement' || entry.kind === 'method_step'
  const kind = role === 'used_ability' ? 'ability' : role === 'purpose' ? 'goal' : role
  return role === 'target' || role === 'backstory' || entry.kind === kind
}
function meta(scope: WikiRuleRevision | undefined, key: string) {
  return (scope?.definition.expression.bindings[key] as { value?: { value?: string; members?: { kind: string; value?: string; ref?: { id: string; kind: string } }[] } } | undefined)?.value
}

export function DiscoveryScopeForm({ rule, scope, entries, fields, at, ...actions }: FormActions & {
  rule: WikiRuleRevision; scope?: WikiRuleRevision; entries: WikiEntry[]; fields: WikiField[]; at: number | null
}) {
  const [family] = useState(scope?.definition.family ?? crypto.randomUUID())
  const [clause] = useState(scope?.definition.expression.clause ?? crypto.randomUUID())
  const [roles, setRoles] = useState(() => Object.entries(scope?.definition.roles ?? { subject: rule.definition.roles.subject })
    .sort(([left], [right]) => left === 'subject' ? -1 : right === 'subject' ? 1 : left.localeCompare(right)).map(([name, kind]) =>
    ({ name, kind, from: meta(scope, 'role_' + name)?.value ?? 'performer' })))
  const [facets, setFacets] = useState(() => Object.keys(scope?.definition.expression.bindings ?? {}).filter(key => key.startsWith('match_')).map(key =>
    ({ role: key.slice(6), ids: meta(scope, key)?.members?.map(member => member.ref!.id) ?? [] })))
  const [expression, setExpression] = useState<Expr>(() => scope ? scope.definition.expression.args[0] as Expr : { kind: 'const', value: { kind: 'boolean', value: true } })
  const [kinds, setKinds] = useState(() => meta(scope, 'node_kinds')?.members?.map(item => item.value!) ?? ['occurrence', 'action'])
  const [inputError, setInputError] = useState('')
  const title = scope ? 'Edit event discovery scope' : 'New event discovery scope'
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault(); const values = new FormData(event.currentTarget)
    if (new Set(roles.map(role => role.name)).size !== roles.length) { setInputError('Choose a distinct name for every input role.'); return }
    setInputError('')
    const matches: Record<string, string[]> = {}
    for (const facet of facets) matches[facet.role] = [...new Set([...(matches[facet.role] ?? []), ...facet.ids])]
    const source = String(values.get('source') ?? '')
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: scope?.id ?? null, policy: 'flag', definition: {
      family, entry: rule.definition.entry, purpose: 'discovery', result_domain: 'applicability',
      roles: Object.fromEntries(roles.map(role => [role.name, role.kind])), registry: '00000000-0000-4000-8000-000000000019',
      source: [...(source ? [{ id: source, kind: 'source' }] : []), ...(scope?.definition.source.slice(1) ?? [])],
      effective: scope ? { ...scope.definition.effective, terms: scope.definition.effective.terms.map(term => term.kind === 'lower' ? { ...term, tick: Number(values.get('start')) } : term) }
        : { kind: 'constraints', terms: [{ kind: 'lower', tick: Number(values.get('start')), inclusive: true }] },
      expression: { kind: 'call', operator: 'O24', clause, args: [expression], bindings: {
        rule_family: constant({ kind: 'ref', ref: { id: rule.definition.family, kind: 'rule_family' } }),
        node_kinds: constant({ kind: 'collection', members: kinds.map(value => ({ kind: 'text', value })) }),
        ...Object.fromEntries(roles.map(role => ['role_' + role.name, text(role.from)])),
        ...Object.fromEntries(Object.entries(matches).map(([role, ids]) => ['match_' + role, constant({ kind: 'collection', members: ids.map(id =>
          ({ kind: 'ref', ref: { id, kind: entries.find(entry => entry.id === id)!.kind } })) })])),
      } } as unknown as WikiRatingRule['expression'],
    } })
  }}><h2>{title}</h2><p>Rule: {entries.find(entry => entry.id === rule.definition.entry)?.name} · {rule.definition.purpose}</p>
    {inputError && <p role="alert">{inputError}</p>}
    <p>Discovery uses typed event roles and this authored scope, independently of manual rule links.</p>
    <fieldset disabled={actions.busy}><legend>Event kinds</legend>
      {['occurrence', 'action'].map(kind => <label key={kind}><input type="checkbox" checked={kinds.includes(kind)} onChange={event => setKinds(event.currentTarget.checked ? [...kinds, kind] : kinds.filter(value => value !== kind))} />{kind}</label>)}
    </fieldset>
    {roles.map((role, index) => <fieldset key={index} disabled={actions.busy}><legend>Role {index + 1}</legend>
      <label className="field">Input name<input required pattern="[a-z][a-z0-9_]*" value={role.name} disabled={index === 0}
        onChange={event => setRoles(roles.map((item, i) => i === index ? { ...item, name: event.currentTarget.value } : item))} /></label>
      <label className="field">Input type<select value={role.kind} disabled={index === 0} onChange={event => setRoles(roles.map((item, i) => i === index ? { ...item, kind: event.currentTarget.value } : item))}>
        {['character', ...new Set(entries.map(entry => entry.kind))].map(kind => <option key={kind} value={kind}>{kind}</option>)}
      </select></label>
      <label className="field">Bind from event<select value={role.from} onChange={event => setRoles(roles.map((item, i) => i === index ? { ...item, from: event.currentTarget.value } : item))}>
        {Object.entries(eventRoles).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      {index > 0 && <button type="button" className="button secondary" onClick={() => setRoles(roles.filter((_, i) => i !== index))}>Remove role</button>}
    </fieldset>)}
    <button type="button" className="button secondary" disabled={actions.busy || roles.length >= 8} onClick={() => setRoles([...roles, { name: 'context_' + crypto.randomUUID().slice(0, 8), kind: 'place', from: 'place' }])}>Add context role</button>
    {facets.map((facet, index) => <fieldset key={index} disabled={actions.busy}><legend>Required facet {index + 1}</legend>
      <label className="field">Event facet role<select value={facet.role} onChange={event => setFacets(facets.map((item, i) => i === index ? { ...item, role: event.currentTarget.value } : item))}>
        {Object.entries(eventRoles).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      <label className="field">Required linked entries<select multiple required value={facet.ids} onChange={event => {
        const ids = [...event.currentTarget.selectedOptions].map(option => option.value)
        setFacets(facets.map((item, i) => i === index ? { ...item, ids } : item))
      }}>{entries.filter(entry => fitsRole(entry, facet.role)).map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
      <button type="button" className="button secondary" onClick={() => setFacets(facets.filter((_, i) => i !== index))}>Remove facet</button>
    </fieldset>)}
    <button type="button" className="button secondary" disabled={actions.busy} onClick={() => setFacets([...facets, { role: 'behavior', ids: [] }])}>Require event facet</button>
    <ExpressionEditor node={expression} onChange={setExpression} entries={entries} fields={fields} subjectKind={rule.definition.roles.subject}
      roles={roles.map(role => ({ name: role.name, label: role.name === 'subject' ? 'Rule subject' : role.name }))}
      roleKinds={Object.fromEntries(roles.map(role => [role.name, role.kind]))} disabled={actions.busy} label="Applies when" />
    {(!scope || scope.definition.effective.terms.some(term => term.kind === 'lower')) && <label className="field">Effective from<input name="start" type="number" min="0" max={Number.MAX_SAFE_INTEGER} required defaultValue={scope?.definition.effective.terms.find(term => term.kind === 'lower')?.tick ?? at ?? 0} /></label>}
    <label className="field">Scope source<select name="source" defaultValue={(scope?.definition.source[0] as { id?: string } | undefined)?.id ?? ''}>
      <option value="">No source selected</option>{entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
    </select></label><Actions {...actions} submit="Save event scope" />
  </form>
}

export function DiscoveryScopes({ rules, scopes, entries, onEdit }: { rules: WikiRuleRevision[]; scopes: WikiRuleRevision[]; entries: WikiEntry[];
  onEdit?: (rule: WikiRuleRevision, scope?: WikiRuleRevision) => void }) {
  if (!rules.length) return null
  return <section className="wiki-block" aria-label="Event discovery scopes"><h2>Event discovery scopes</h2>
    {rules.map(rule => <div key={rule.id}><p>{entries.find(entry => entry.id === rule.definition.entry)?.name} · Rule revision {rule.revision}</p>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule)}>New event discovery scope</button>}
      {scopes.filter(scope => (scope.definition.expression.bindings.rule_family as { value: { ref: { id: string } } }).value.ref.id === rule.definition.family).map(scope =>
        <div key={scope.id}><p>Scope revision {scope.revision} · Subject from {meta(scope, 'role_subject')?.value}</p>
          {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule, scope)}>Edit event discovery scope</button>}</div>)}
    </div>)}
  </section>
}

const actionName: Record<string, string> = { add: 'Missing rule', correct: 'Binding correction', remove: 'Review stale association', keep: 'Association confirmed', outside: 'Outside scope', unresolved: 'Needs evidence' }
function Binding({ values, entries }: { values: Record<string, { id: string; kind: string } | null> | undefined; entries: WikiEntry[] }) {
  return <>{Object.entries(values ?? {}).map(([role, value]) => <span key={role}>{role}: {value ? entries.find(entry => entry.id === value.id)?.name ?? 'Record' : 'Unresolved'} </span>)}</>
}

export function EventRuleDiscovery({ worldId, event, entries, onReview }: { worldId: string; event: WikiEvent; entries: WikiEntry[];
  onReview?: (candidate?: WikiRuleCandidate) => void }) {
  const [data, setData] = useState(event.rule_discovery)
  const [error, setError] = useState('')
  const [offset, setOffset] = useState(0)
  const [paging, setPaging] = useState(false)
  const pageRequest = useRef(false)
  async function loadPage(nextOffset: number, reviewOffset = 0) {
    if (pageRequest.current) return
    pageRequest.current = true; setPaging(true); setError('')
    try {
      const next = await getWikiEventRules(worldId, event.id, nextOffset, reviewOffset)
      setData(next); setOffset(nextOffset)
    } catch { setError('Could not load the requested discovery page. Try again.') }
    finally { pageRequest.current = false; setPaging(false) }
  }
  if (!data?.run && !data?.associations.length) return null
  return <section aria-label="Event rule discovery" className="wiki-event-effects"><h5>Rule discovery</h5>
    <p>{data.run?.complete ? 'Discovery batch complete' : 'Discovery unfinished'} · {data.run?.checked ?? 0} contexts inspected</p>
    <p aria-live="polite">Candidate page {Math.floor(offset / 100) + 1} · {data.candidates.length} shown{paging ? ' · Loading' : ''}</p>
    {!data.run?.complete && onReview && <button type="button" className="button secondary" onClick={() => onReview()}>Continue discovery</button>}
    {data.associations.map(row => <p key={row.id}>Saved rule · <Binding values={row.bindings} entries={entries} /></p>)}
    {data.candidates.map(candidate => <div key={candidate.id} role="region" aria-label={actionName[candidate.action] + ' for ' + (entries.find(entry => entry.id === candidate.rule.definition.entry)?.name ?? 'rule')}>
      <p><strong>{actionName[candidate.action]}</strong> · {entries.find(entry => entry.id === candidate.rule.definition.entry)?.name} · Rule revision {candidate.rule.revision}</p>
      <p>{candidate.evidence.explanation}</p><p>Proposed <Binding values={candidate.bindings} entries={entries} /></p>
      <p>Scope inputs <Binding values={candidate.evidence.scope_bindings} entries={entries} /></p>
      {candidate.before.bindings && <p>Saved <Binding values={candidate.before.bindings} entries={entries} /></p>}
      {candidate.evidence.ambiguous && <p role="status">Several actors fit this event role. This is one possible binding; review the alternatives.</p>}
      {candidate.previous_decision && <p>Earlier decision: {candidate.previous_decision}. Objective applicability was checked again.</p>}
      {onReview && candidate.action !== 'keep' && <button type="button" className="button secondary" onClick={() => onReview(candidate)}>Review discovery</button>}
    </div>)}
    {(offset > 0 || data.run?.more_candidates) && <div className="form-actions">
      {offset > 0 && <button className="button secondary" type="button" disabled={paging} onClick={() => { void loadPage(Math.max(0, offset - 100)) }}>Previous discoveries</button>}
      {data.run?.more_candidates && <button className="button secondary" type="button" disabled={paging} onClick={() => { void loadPage(offset + 100) }}>More discoveries</button>}
    </div>}
    {error && <p role="alert">{error}</p>}
    {!!data.reviews.length && <details><summary>Rule review history</summary>{data.reviews.map(review => <div key={review.id}>
      <p>{review.decision} · Revision {review.source_edit} · {review.rationale}</p>
      <p>Before <Binding values={review.before.bindings} entries={entries} /> → After <Binding values={review.after.bindings} entries={entries} /></p>
    </div>)}{(data.review_offset ?? 0) > 0 && <button type="button" className="button secondary" disabled={paging}
      onClick={() => { void loadPage(offset, Math.max(0, (data.review_offset ?? 0) - 100)) }}>Newer decisions</button>}
    {data.more_reviews && <button type="button" className="button secondary" disabled={paging}
      onClick={() => { void loadPage(offset, (data.review_offset ?? 0) + 100) }}>Older decisions</button>}</details>}
  </section>
}

export function RuleDiscoveryReview({ event, candidate, entries, ...actions }: FormActions & { event: WikiEvent; candidate?: WikiRuleCandidate; entries: WikiEntry[] }) {
  const [decision, setDecision] = useState<'accept' | 'reject'>(candidate && ['add', 'correct', 'remove'].includes(candidate.action) ? 'accept' : 'reject')
  const [restart, setRestart] = useState(false)
  return <form className="wiki-form" aria-label="Review discovered rule" onSubmit={eventForm => {
    eventForm.preventDefault()
    if (candidate) actions.onSave({ op: 'review_rule_candidate', candidate_id: candidate.id, decision, rationale: String(new FormData(eventForm.currentTarget).get('rationale') ?? '') })
    else if (restart) actions.onSave({ op: 'restart_rule_discovery', event_id: event.id })
    else if (event.rule_discovery?.run) actions.onSave({ op: 'continue_rule_discovery', run_id: event.rule_discovery.run.id })
  }}><h2>{candidate ? 'Review discovered rule' : 'Continue event discovery'}</h2><p>{event.name}</p>
    {candidate ? <>
      <p>{candidate.evidence.explanation}</p><p>Before <Binding values={candidate.before.bindings} entries={entries} /></p>
      <p>Proposed <Binding values={candidate.bindings} entries={entries} /></p>
      <p>Scope inputs <Binding values={candidate.evidence.scope_bindings} entries={entries} /></p>
      {candidate.evidence.ambiguous && <p>Several actors fit this role. Accepting selects this exact binding.</p>}
      <h3>Scope evidence</h3><RuleResult result={candidate.evidence.scope} entries={entries} />
      {candidate.evidence.result && <><h3>{candidate.rule.definition.purpose} finding</h3><RuleResult result={candidate.evidence.result} entries={entries} /></>}
      <ul>{candidate.evidence.snapshots.map((input, index) => <li key={input.id + index}>Captured {input.value} · {input.source || 'No source text'}{input.citation_id && ' · ' + entries.find(entry => entry.id === input.citation_id)?.name}</li>)}</ul>
      <p>Accepting changes the event's rule association. The recorded occurrence and its state changes remain intact.</p>
      <label className="field">Review decision<select value={decision} disabled={actions.busy} onChange={event => setDecision(event.currentTarget.value as typeof decision)}>
        {['add', 'correct', 'remove'].includes(candidate.action) && <option value="accept">Accept proposed association</option>}<option value="reject">Reject suggestion</option>
      </select></label>
      <label className="field">Review reason<textarea name="rationale" maxLength={1000} /></label>
    </> : <><p>The next bounded batch resumes against the same source. Choose a new analysis when the source changed; earlier evidence stays in History.</p>
      <label className="field">Discovery source<select value={restart ? 'new' : 'existing'} disabled={actions.busy} onChange={change => setRestart(change.currentTarget.value === 'new')}>
        <option value="existing">Resume the existing source</option><option value="new">Start a new analysis from the current source</option>
      </select></label></>}
    <Actions {...actions} submit={candidate ? 'Save rule review' : 'Continue discovery'} />
  </form>
}
