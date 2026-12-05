import { useRef, useState } from 'react'
import { Actions, type FormActions } from './wiki-forms'
import { ExpressionEditor, RuleResult, type Expr } from './wiki-operational-rules'
import { inputNode } from './wiki-mechanism-types'
import { RuleFrame, useRuleFrame } from './wiki-rule-frame'
import { canPerformEvent, getWikiAssociationReview, getWikiEventRules, isWikiActor, type WikiAssociationReview, type WikiEntry, type WikiEvent, type WikiField, type WikiRatingRule, type WikiRuleCandidate, type WikiRuleRevision, type WikiRuleValue } from './wiki-api'

const eventRoles = { performer: 'Performer', participant: 'Participant', target: 'Target', place: 'Place', item: 'Item',
  behavior: 'Recorded behavior', purpose: 'Purpose', fulfillment: 'Fulfillment', backstory: 'Backstory', era: 'Era', used_ability: 'Used ability', ability_actor: 'Ability performer' }
const constant = (value: object) => ({ kind: 'const', value })
const text = (value: string) => constant({ kind: 'text', value })
const primaryRoleLabel = (purpose: string) => ['acquisition', 'retention', 'use'].includes(purpose) ? 'Holder' : 'Subject'
const referenceKind = (domain: string) => domain.startsWith('ref:') ? domain.slice(4) : domain.includes(':') || ['boolean', 'text'].includes(domain) ? null : domain
const domainLabel = (domain: string, entries: WikiEntry[]): string => domain.startsWith('many:') ? 'Collection of ' + domainLabel(domain.slice(5), entries)
  : domain.startsWith('quantity:') ? 'Quantity in ' + (entries.find(entry => entry.id === domain.slice(9))?.name ?? domain.slice(9))
    : domain.replace(/^ref:/, '')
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

function isDirectScope(scope?: WikiRuleRevision) {
  return meta(scope, 'node_kinds')?.members?.some(member => member.value === 'entry') ?? false
}

function canScopeDirectly(rule: WikiRuleRevision) {
  return ['compliance', 'feasibility'].includes(rule.definition.purpose) &&
    rule.definition.registry === '00000000-0000-4000-8000-000000000019' &&
    Object.keys(rule.definition.roles).length === 1 && !!referenceKind(rule.definition.roles.subject)
}

export function DiscoveryScopeForm({ rule, scope, direct = isDirectScope(scope), policy = 'flag', entries, fields, at, ...actions }: FormActions & {
  rule: WikiRuleRevision; scope?: WikiRuleRevision; direct?: boolean; policy?: 'strict' | 'flag'; entries: WikiEntry[]; fields: WikiField[]; at: number | null
}) {
  const primary = ['acquisition', 'retention', 'use'].includes(rule.definition.purpose) ? 'holder' : 'subject'
  const [family] = useState(scope?.definition.family ?? crypto.randomUUID())
  const frame = useRuleFrame(scope?.definition, at)
  const start = Math.max(0, ...frame.terms.map(term => term.kind === 'upper' ? 0 :
    term.tick + Number(term.kind === 'lower' && !term.inclusive)))
  const end = Math.min(Number.MAX_SAFE_INTEGER, ...frame.terms.map(term => term.kind === 'lower' ? Number.MAX_SAFE_INTEGER :
    term.tick - Number(term.kind === 'upper' && !term.inclusive)))
  const dateError = !frame.terms.length ? 'Add an effective date.' :
    !frame.terms.every(term => Number.isSafeInteger(term.tick) && term.tick >= 0) ? 'Enter a valid whole tick for each date.' :
    start > end ? 'The effective dates do not overlap. Check the bounds and which endpoints are included.' : ''
  const [clause] = useState(scope?.definition.expression.clause ?? crypto.randomUUID())
  const [roles, setRoles] = useState(() => Object.entries(scope?.definition.roles ?? rule.definition.roles).filter(([, kind]) => referenceKind(kind))
    .sort(([left], [right]) => left === primary ? -1 : right === primary ? 1 : left.localeCompare(right)).map(([name, kind]) =>
    ({ name, kind: referenceKind(kind)!, from: meta(scope, 'role_' + name)?.value ?? (direct ? 'subject' :
      name === 'holder' && rule.definition.purpose === 'use' ? 'ability_actor' : 'performer') })))
  const [inputs, setInputs] = useState<Record<string, Expr>>(() => Object.fromEntries(Object.entries(rule.definition.roles)
    .filter(([, domain]) => !referenceKind(domain)).map(([name, domain]) => [name,
      scope?.definition.expression.bindings['input_' + name] as Expr ?? inputNode(domain)])))
  const savedInputs = Object.keys(scope?.definition.expression.bindings ?? {})
    .filter(key => key.startsWith('input_')).map(key => key.slice(6))
  const added = scope ? Object.keys(inputs).filter(name => !savedInputs.includes(name)) : []
  const removed = savedInputs.filter(name => !Object.hasOwn(inputs, name))
  const changedInputs = added.length > 0 || removed.length > 0
  const [facets, setFacets] = useState(() => Object.keys(scope?.definition.expression.bindings ?? {}).filter(key => key.startsWith('match_')).map(key =>
    ({ role: key.slice(6), ids: meta(scope, key)?.members?.map(member => member.ref!.id) ?? [] })))
  const [expression, setExpression] = useState<Expr>(() => scope ? scope.definition.expression.args[0] as Expr :
    { kind: 'const', value: { kind: 'boolean', value: !direct } })
  const unitNames = new Set(['g', 'kg', 'tonne', 'cm', 'm', 'scalar', 'tick', 'rating_level',
    ...entries.filter(entry => entry.kind === 'resource').map(entry => entry.id)])
  for (const domain of Object.values(rule.definition.roles)) {
    const single = domain.replace(/^(many:)+/, '')
    if (single.startsWith('quantity:')) unitNames.add(single.slice(9))
  }
  const pending = [expression, ...Object.values(inputs)]
  while (pending.length) {
    const node = pending.pop()!
    if (node.kind === 'call') pending.push(...node.args, ...Object.values(node.bindings))
    else if (node.kind === 'const') {
      if (node.value.kind === 'quantity' && node.value.unit) unitNames.add(node.value.unit)
      if (node.value.kind === 'collection') pending.push(...(node.value.members ?? []).map(value => ({ kind: 'const' as const, value })))
    }
  }
  const units = [...unitNames].map(value => ({ value, label: entries.find(entry => entry.id === value)?.name ?? value }))
  const [kinds, setKinds] = useState(() => meta(scope, 'node_kinds')?.members?.map(item => item.value!) ?? (direct ? ['entry'] : ['occurrence', 'action']))
  const [inputError, setInputError] = useState('')
  const title = (scope ? 'Edit ' : 'New ') + (direct ? 'direct-entry scope' : 'event discovery scope')
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault(); const values = new FormData(event.currentTarget)
    if (dateError) return
    if (changedInputs && !values.has('reviewedInputs')) return
    if (new Set(roles.map(role => role.name)).size !== roles.length) { setInputError('Choose a distinct name for every input role.'); return }
    setInputError('')
    const matches: Record<string, string[]> = {}
    for (const facet of facets) matches[facet.role] = [...new Set([...(matches[facet.role] ?? []), ...facet.ids])]
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: scope?.id ?? null,
      policy: direct && values.get('policy') === 'strict' ? 'strict' : 'flag', definition: {
      family, entry: scope?.definition.entry ?? rule.definition.entry, purpose: 'discovery', result_domain: 'applicability',
      roles: Object.fromEntries(roles.map(role => [role.name, role.kind])), registry: '00000000-0000-4000-8000-000000000019',
      ...frame.fields,
      expression: { kind: 'call', operator: 'O24', clause, args: [expression], bindings: {
        rule_family: constant({ kind: 'ref', ref: { id: rule.definition.family, kind: 'rule_family' } }),
        node_kinds: constant({ kind: 'collection', members: kinds.map(value => ({ kind: 'text', value })) }),
        ...Object.fromEntries(roles.map(role => ['role_' + role.name, text(role.from)])),
        ...Object.fromEntries(Object.entries(inputs).map(([name, value]) => ['input_' + name, value])),
        ...Object.fromEntries(Object.entries(matches).map(([role, ids]) => ['match_' + role, constant({ kind: 'collection', members: ids.map(id =>
          meta(scope, 'match_' + role)?.members?.find(member => member.ref?.id === id) ??
          { kind: 'ref', ref: { id, kind: entries.find(entry => entry.id === id)!.kind } }) })])),
      } } as unknown as WikiRatingRule['expression'],
    } })
  }}><h2>{title}</h2><p>Rule: {entries.find(entry => entry.id === rule.definition.entry)?.name} · {rule.definition.purpose}</p>
    {inputError && <p role="alert">{inputError}</p>}
    {direct ? <p>Define when this rule governs entries of type {referenceKind(rule.definition.roles.subject)}.</p> : <>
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
    <button type="button" className="button secondary" disabled={actions.busy} onClick={() => setFacets([...facets, { role: 'behavior', ids: [] }])}>Require event facet</button></>}
    <ExpressionEditor node={expression} onChange={setExpression} entries={entries} fields={fields} subjectKind={referenceKind(rule.definition.roles[primary])!}
      roles={roles.map(role => ({ name: role.name, label: role.name === primary ? 'Rule ' + primary : role.name }))}
      roleKinds={Object.fromEntries(roles.map(role => [role.name, role.kind]))} unitChoices={units} disabled={actions.busy} label="Applies when" />
    {Object.entries(inputs).map(([name, value]) => <fieldset key={name}><legend>Rule input {name} · {domainLabel(rule.definition.roles[name], entries)}</legend>
      <ExpressionEditor node={value} onChange={next => setInputs({ ...inputs, [name]: next })} entries={entries} fields={fields}
        subjectKind={referenceKind(rule.definition.roles[primary])!} roles={roles.map(role => ({ name: role.name, label: role.name }))}
        roleKinds={Object.fromEntries(roles.map(role => [role.name, role.kind]))} unitChoices={units} disabled={actions.busy} label={'Value for ' + name} />
    </fieldset>)}
    {changedInputs && <fieldset disabled={actions.busy}>
      <legend>The rule’s inputs changed</legend>
      {removed.length > 0 && <p>Removed from the new scope revision: {removed.join(', ')}. The previous revision retains these inputs.</p>}
      {added.length > 0 && <p>New inputs: {added.join(', ')}. Check the suggested values above. They do not come from the saved scope.</p>}
      <label><input type="checkbox" name="reviewedInputs" required />I reviewed the input changes and want to save this revision.</label>
    </fieldset>}
    <RuleFrame frame={frame} entries={entries} disabled={actions.busy} sourceLabel="Scope source" />
    {dateError ? <p role="alert">{dateError}</p> : <p role="status">{start === end ? `Effective at tick ${start} only`
      : end === Number.MAX_SAFE_INTEGER ? `Effective from tick ${start} onward` : `Effective from tick ${start} through ${end}`}</p>}
    {direct && <label className="field">Save policy<select name="policy" defaultValue={policy} disabled={actions.busy}>
      <option value="strict">Strict · block failed requirements</option>
      <option value="flag">Flag · save with findings</option>
    </select></label>}
    <Actions {...actions} submit={direct ? 'Save direct-entry scope' : 'Save event scope'} />
  </form>
}

export function DiscoveryScopes({ rules, scopes, entries, onEdit }: { rules: WikiRuleRevision[]; scopes: WikiRuleRevision[]; entries: WikiEntry[];
  onEdit?: (rule: WikiRuleRevision, scope?: WikiRuleRevision, direct?: boolean) => void }) {
  if (!rules.length) return null
  return <section className="wiki-block" aria-label="Rule discovery scopes"><h2>Rule discovery scopes</h2>
    {rules.filter(rule => ['compliance', 'feasibility', 'acquisition', 'retention', 'use'].includes(rule.definition.purpose)).map(rule => <div key={rule.id}><p>{entries.find(entry => entry.id === rule.definition.entry)?.name} · Rule revision {rule.revision}</p>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule)}>New event discovery scope</button>}
      {onEdit && canScopeDirectly(rule) && <button type="button" className="button secondary" onClick={() => onEdit(rule, undefined, true)}>New direct-entry scope</button>}
      {scopes.filter(scope => (scope.definition.expression.bindings.rule_family as { value: { ref: { id: string } } }).value.ref.id === rule.definition.family).map(scope =>
        <div key={scope.id}><p>Scope revision {scope.revision} · {isDirectScope(scope) ? 'Direct entry' :
          primaryRoleLabel(rule.definition.purpose) + ' from ' + meta(scope,
            'role_' + (['acquisition', 'retention', 'use'].includes(rule.definition.purpose) ? 'holder' : 'subject'))?.value}</p>
          {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(rule, scope, isDirectScope(scope))}>
            {isDirectScope(scope) ? 'Edit direct-entry scope' : 'Edit event discovery scope'}</button>}</div>)}
    </div>)}
  </section>
}

const actionName: Record<string, string> = { add: 'Missing rule', correct: 'Binding correction', remove: 'Review stale association', keep: 'Association confirmed', outside: 'Outside scope', unresolved: 'Needs evidence' }
function Binding({ values, entries }: { values: Record<string, { id: string; kind: string } | null> | undefined; entries: WikiEntry[] }) {
  return <>{Object.entries(values ?? {}).map(([role, value]) => <span key={role}>{role}: {value ? entries.find(entry => entry.id === value.id)?.name ?? 'Record' : 'Unresolved'} </span>)}</>
}

function TypedInputs({ values, entries }: { values?: Record<string, WikiRuleValue>; entries: WikiEntry[] }) {
  const show = (value: WikiRuleValue): string => value.kind === 'collection' ? '[' + (value.members ?? []).map(show).join(', ') + ']'
    : value.kind === 'quantity' ? value.decimal + ' ' + (entries.find(entry => entry.id === value.unit)?.name ?? value.unit)
      : value.kind === 'ref' ? entries.find(entry => entry.id === value.ref?.id)?.name ?? 'Referenced entry'
        : value.kind === 'unknown' ? value.reason ?? 'Unresolved' : String(value.value)
  return <>{Object.entries(values ?? {}).map(([name, value]) => <span key={name}>{name}: {show(value)} </span>)}</>
}

function AmendmentEvidence({ worldId, reviewId, entries }: { worldId: string; reviewId: string; entries: WikiEntry[] }) {
  const [review, setReview] = useState<WikiAssociationReview>()
  const [status, setStatus] = useState<'idle' | 'loading' | 'failed'>('idle')
  async function open() {
    setStatus('loading')
    try {
      setReview(await getWikiAssociationReview(worldId, reviewId))
      setStatus('idle')
    } catch {
      setStatus('failed')
    }
  }
  if (review) return <p>Originally proposed <Binding values={review.proposal?.bindings} entries={entries} /></p>
  return <>
    <button type="button" className="button secondary" disabled={status === 'loading'} onClick={() => { void open() }}>
      {status === 'loading' ? 'Loading original proposal' : 'View original proposal'}
    </button>
    {status === 'failed' && <p role="alert">Could not load the original proposal. Try again.</p>}
  </>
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
    {data.associations.map(row => <p key={row.id}>Saved rule · <Binding values={row.bindings} entries={entries} /><TypedInputs values={row.inputs} entries={entries} /></p>)}
    {data.candidates.map(candidate => <div key={candidate.id} role="region" aria-label={actionName[candidate.action] + ' for ' + (entries.find(entry => entry.id === candidate.rule.definition.entry)?.name ?? 'rule')}>
      <p><strong>{actionName[candidate.action]}</strong> · {entries.find(entry => entry.id === candidate.rule.definition.entry)?.name} · Rule revision {candidate.rule.revision}</p>
      <p>{candidate.evidence.explanation}</p>
      {candidate.action !== 'remove' && <p>Proposed <Binding values={candidate.bindings} entries={entries} /></p>}
      {Object.keys(candidate.evidence.scope_bindings).length > 0 && <p>Scope inputs <Binding values={candidate.evidence.scope_bindings} entries={entries} /></p>}
      <p><TypedInputs values={candidate.inputs} entries={entries} /></p>
      {candidate.before.bindings && <p>Saved <Binding values={candidate.before.bindings} entries={entries} /></p>}
      {candidate.action === 'keep' && candidate.evidence.result && <details>
        <summary>Finding for this application</summary>
        <RuleResult result={candidate.evidence.result} entries={entries} />
      </details>}
      {candidate.evidence.ambiguous && candidate.action !== 'keep' && <p role="status">Several actors fit this event role. This is one possible binding; review the alternatives.</p>}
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
      <p>Before <Binding values={review.before.bindings} entries={entries} /><TypedInputs values={review.before.inputs} entries={entries} /> → After <Binding values={review.after.bindings} entries={entries} /><TypedInputs values={review.after.inputs} entries={entries} /></p>
      {review.decision === 'amend' && <AmendmentEvidence worldId={worldId} reviewId={review.id} entries={entries} />}
    </div>)}{(data.review_offset ?? 0) > 0 && <button type="button" className="button secondary" disabled={paging}
      onClick={() => { void loadPage(offset, Math.max(0, (data.review_offset ?? 0) - 100)) }}>Newer decisions</button>}
    {data.more_reviews && <button type="button" className="button secondary" disabled={paging}
      onClick={() => { void loadPage(offset, (data.review_offset ?? 0) + 100) }}>Older decisions</button>}</details>}
  </section>
}

export function RuleDiscoveryReview({ event, candidate, entries, ...actions }: FormActions & { event: WikiEvent; candidate?: WikiRuleCandidate; entries: WikiEntry[] }) {
  const [decision, setDecision] = useState<'accept' | 'reject' | 'independent' | 'amend'>(candidate && ['add', 'correct', 'remove'].includes(candidate.action) ? 'accept' : 'reject')
  const [amendedId, setAmendedId] = useState('')
  const alternatives = candidate ? event.rule_discovery?.candidates.filter(proposal =>
    proposal.id !== candidate.id && proposal.rule.id === candidate.rule.id &&
    proposal.before.id === candidate.before.id && ['add', 'correct'].includes(proposal.action)) ?? [] : []
  const amended = alternatives.find(proposal => proposal.id === amendedId)
  const canKeepBoth = candidate?.action === 'correct' && !!candidate.independent_support
  const [restart, setRestart] = useState(false)
  return <form className="wiki-form" aria-label="Review discovered rule" onSubmit={eventForm => {
    eventForm.preventDefault()
    const rationale = String(new FormData(eventForm.currentTarget).get('rationale') ?? '')
    if (candidate) {
      if (decision === 'amend') {
        if (amended) actions.onSave({ op: 'review_association', version: 1, proposal: candidate.id, decision,
          bindings: amended.bindings, reason: rationale })
      } else {
        actions.onSave({ op: 'review_rule_candidate', candidate_id: candidate.id,
          ...(decision === 'independent' ? { decision: 'accept' as const, independent: true } : { decision }), rationale })
      }
    }
    else if (restart) actions.onSave({ op: 'restart_rule_discovery', event_id: event.id })
    else if (event.rule_discovery?.run) actions.onSave({ op: 'continue_rule_discovery', run_id: event.rule_discovery.run.id })
  }}><h2>{candidate ? 'Review discovered rule' : 'Continue event discovery'}</h2><p>{event.name}</p>
    {candidate ? <>
      <p>{candidate.evidence.explanation}</p><p>Before <Binding values={candidate.before.bindings} entries={entries} /></p>
      {candidate.independent_support?.result && <><h3>Saved application finding</h3>
        <RuleResult result={candidate.independent_support.result} entries={entries} /></>}
      {candidate.action === 'remove'
        ? <p>Removing this association ends the saved link. Earlier decisions and evidence remain in history.</p>
        : <p>Proposed <Binding values={candidate.bindings} entries={entries} /><TypedInputs values={candidate.inputs} entries={entries} /></p>}
      {canKeepBoth && <p>Both assignments have support. Replacing removes the saved assignment from this event.
        Keeping both adds a separate finding. Rejecting leaves the saved assignment unchanged.</p>}
      {candidate.action === 'correct' && !canKeepBoth && candidate.before.bindings &&
        <p>Keeping both requires a completed check supporting two distinct assignments with their current inputs.</p>}
      {Object.keys(candidate.evidence.scope_bindings).length > 0 && <p>Scope inputs <Binding values={candidate.evidence.scope_bindings} entries={entries} /></p>}
      {candidate.evidence.ambiguous && <p>Several actors fit this role. Accepting selects this exact binding.</p>}
      <h3>Scope evidence</h3><RuleResult result={candidate.evidence.scope} entries={entries} />
      {candidate.evidence.result && <><h3>{candidate.rule.definition.purpose} finding</h3><RuleResult result={candidate.evidence.result} entries={entries} /></>}
      <ul>{candidate.evidence.snapshots.map((input, index) => <li key={input.id + index}>Captured {input.value} · {input.source || 'No source text'}{input.citation_id && ' · ' + entries.find(entry => entry.id === input.citation_id)?.name}</li>)}</ul>
      <p>Accepting changes the event's rule association. The recorded occurrence and its state changes remain intact.</p>
      <label className="field">Review decision<select value={decision} disabled={actions.busy} onChange={event => setDecision(event.currentTarget.value as typeof decision)}>
        {['add', 'correct', 'remove'].includes(candidate.action) && <option value="accept">{candidate.action === 'remove' ? 'Remove saved association' : canKeepBoth ? 'Replace the saved binding' : 'Accept proposed association'}</option>}
        {canKeepBoth && <option value="independent">Keep both independently</option>}
        {!!alternatives.length && <option value="amend">Amend to another assignment</option>}
        <option value="reject">{candidate.action === 'remove' ? 'Keep saved association' : 'Reject suggestion'}</option>
      </select></label>
      {decision === 'independent' && <p>Explain why the rule applies separately to both. Each will keep its own finding.</p>}
      {decision === 'amend' && <><label className="field">Amended assignment<select required value={amendedId}
        disabled={actions.busy} onChange={change => setAmendedId(change.currentTarget.value)}>
        <option value="">Choose an eligible assignment</option>
        {alternatives.map(proposal => <option key={proposal.id} value={proposal.id}>
          {Object.entries(proposal.bindings).map(([role, value]) => role + ': ' +
            (entries.find(entry => entry.id === value.id)?.name ?? 'Record')).join(', ')}
        </option>)}
      </select></label>
      {amended?.evidence.result && <RuleResult result={amended.evidence.result} entries={entries} />}</>}
      <label className="field">Review reason<textarea name="rationale" required={decision === 'independent' || decision === 'amend'}
        maxLength={decision === 'amend' ? 2048 : 1000} /></label>
    </> : <><p>The next bounded batch resumes against the same source. Choose a new analysis when the source changed; earlier evidence stays in History.</p>
      <label className="field">Discovery source<select value={restart ? 'new' : 'existing'} disabled={actions.busy} onChange={change => setRestart(change.currentTarget.value === 'new')}>
        <option value="existing">Resume the existing source</option><option value="new">Start a new analysis from the current source</option>
      </select></label></>}
    <Actions {...actions} submit={candidate ? 'Save rule review' : 'Continue discovery'} />
  </form>
}
