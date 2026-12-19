import { useEffect, useRef, useState } from 'react'
import { Actions, type FormActions } from './wiki-forms'
import { ExpressionEditor, RuleResult, type Expr } from './wiki-operational-rules'
import { getWiki, getWikiAuthorityCatalog, getWikiAuthorityHistory, getWikiAuthorityRevision, getWikiAuthorityPreviewEvidence, previewWikiAuthority, type WikiAuthorityCase, type WikiAuthorityDefinition,
  type WikiAuthorityPreviewEvidence, type WikiAuthorityRevision, type WikiEntry, type WikiEvent, type WikiField, type WikiRuleResult } from './wiki-api'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'

export const authorityRegistry = '00000000-0000-4000-8000-000000000021'
type AuthorityDraft = WikiAuthorityDefinition & { format_version: 3 | 4 | 6; revision_intent: NonNullable<WikiAuthorityDefinition['revision_intent']> }
const constant = (value: Parameters<typeof valueNode>[0]) => valueNode(value)
function valueNode(value: { kind: string; value?: string | boolean; ref?: { id: string; kind: string }; decimal?: string; unit?: string }): Expr { return { kind: 'const', value } }
const text = (value: string) => constant({ kind: 'text', value })
const reference = (kind: string, id: string) => constant({ kind: 'ref', ref: { kind, id } })
const boolean = (value: boolean) => constant({ kind: 'boolean', value })
const call = (operator: string, args: Expr[] = [], bindings: Record<string, Expr> = {}): Expr => ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
const asNode = (definition: WikiAuthorityDefinition) => definition.expression as unknown as Extract<Expr, { kind: 'call' }>
const refId = (value?: Expr) => value?.kind === 'const' ? value.value.ref?.id ?? '' : ''
const textValue = (value?: Expr) => value?.kind === 'const' ? String(value.value.value ?? '') : ''
const tickValue = (value?: Expr) => value?.kind === 'const' ? value.value.decimal ?? '' : ''
const tickNode = (value: string) => constant({ kind: 'quantity', decimal: value, unit: 'tick' })
const lawAdoptionDraft = () => ({ enacted_by: reference('group', ''), adoption_target: reference('definition_revision', ''),
  adoption_authority: reference('definition_family', ''), adopted_at: tickNode(''), adoption_policy: text('issuance') })
const isWorldLaw = (definition: WikiAuthorityDefinition) => textValue(asNode(definition).bindings.governing_basis) === 'world_law'
const instrumentNames: Record<string, string> = { 'O14.root': 'World-authored issuing power', 'O14.delegation': 'Delegated issuing power',
  'O14.waiver': 'Waive a named requirement or instrument', 'O14.replacement': 'Replace a named condition', 'O14.priority': 'Give a named clause priority' }

export function authorityClauses(node: Expr): Extract<Expr, { kind: 'call' }>[] {
  if (node.kind !== 'call') return []
  return [node, ...node.args.flatMap(authorityClauses)]
}

function renameRole(node: Expr, before: string, after: string): Expr {
  return node.kind === 'role' ? { ...node, name: node.name === before ? after : node.name } : node.kind === 'call'
    ? { ...node, args: node.args.map(value => renameRole(value, before, after)), bindings: Object.fromEntries(Object.entries(node.bindings).map(([key, value]) => [key, renameRole(value, before, after)])) } : node
}

function clauseSummary(node: Expr, entries: WikiEntry[]): string {
  if (node.kind === 'role') return 'bound ' + node.name
  if (node.kind !== 'call') return node.kind === 'const' ? node.value.kind === 'ref' ? entries.find(entry => entry.id === node.value.ref?.id)?.name ?? 'Referenced entry'
    : node.value.kind === 'quantity' ? `${node.value.decimal} ${node.value.unit}` : String(node.value.value ?? node.value.kind) : 'Named output'
  if (node.operator === 'O14.requirement') return clauseSummary(node.args[0], entries)
  if (node.operator === 'O02') return `${clauseSummary(node.bindings.subject, entries)} · ${textValue(node.bindings.field).replaceAll('_', ' ')}${node.bindings.qualifier ? ' · ' + clauseSummary(node.bindings.qualifier, entries) : ''}`
  const comparison: Record<string, string> = { 'O03.GE': '≥', 'O03.LE': '≤', 'O03.GT': '>', 'O03.LT': '<', 'O03.EQ': '=', 'O03.NE': '≠' }
  return comparison[node.operator] ? node.args.map(value => clauseSummary(value, entries)).join(' ' + comparison[node.operator] + ' ')
    : instrumentNames[node.operator] ?? (node.operator === 'O04' ? 'All declared conditions' : node.operator === 'O05' ? 'Any declared condition' : 'Declared condition')
}

function initialDefinition(instrument: boolean): AuthorityDraft {
  return { format_version: 3, revision_intent: { kind: 'initial' }, family: crypto.randomUUID(), entry: '',
    purpose: instrument ? 'instrument' : 'compliance', result_domain: instrument ? 'waiver' : 'compliance', roles: { subject: 'person' },
    registry: authorityRegistry, source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: call(instrument ? 'O14.waiver' : 'O14.governed', [instrument ? boolean(true) : call('O14.requirement', [boolean(false)], { when_waived: boolean(true) })], {
      issuer: reference('group', ''), jurisdiction: reference('place', ''), operation: text(''),
      ...(instrument ? { target: reference('definition_revision', ''), clause: reference('clause', ''), authority: reference('definition_family', ''),
        issued_at: constant({ kind: 'quantity', decimal: '0', unit: 'tick' }), chain_policy: text('continuing') } : {}),
    }) as unknown as WikiAuthorityDefinition['expression'] }
}

export function AuthorityForm({ entries, fields, events, revisions, correctable, revision, instrument = false, entry, at, enactmentEnabled = false, worldLawEnabled = false, ...actions }: FormActions & {
  entries: WikiEntry[]; fields: WikiField[]; events: WikiEvent[]; revisions: WikiAuthorityRevision[]; correctable?: string[]; revision?: WikiAuthorityRevision; instrument?: boolean; entry?: WikiEntry; at: number | null
  enactmentEnabled?: boolean; worldLawEnabled?: boolean
}) {
  const [definition, setDefinition] = useState<AuthorityDraft>(() => revision ? { ...revision.definition,
    ...(revision.definition.format_version === 6 ? { expression: { ...revision.definition.expression,
      bindings: { ...revision.definition.expression.bindings, ...lawAdoptionDraft() } } } : {}),
    format_version: revision.definition.format_version === 4 || revision.definition.format_version === 6 ? revision.definition.format_version : 3,
    revision_intent: { kind: 'amendment' } } : { ...initialDefinition(instrument), ...(entry ? { entry: entry.id } : {}),
      ...(entry?.kind === 'ability' && !instrument ? { purpose: 'acquisition' as const, result_domain: 'eligibility' as const, roles: { holder: 'character' } } : {}) })
  const [policy, setPolicy] = useState<'strict' | 'flag'>('flag')
  const node = asNode(definition), isInstrument = definition.purpose === 'instrument'
  const worldLaw = isWorldLaw(definition), lawScoped = definition.format_version === 6
  const role = Object.keys(definition.roles)[0], subjectKind = definition.roles[role]
  const parties = entries.filter(entry => ['person', 'organism', 'group'].includes(entry.kind))
  const update = (patch: Partial<AuthorityDraft>) => setDefinition(current => ({ ...current, ...patch }))
  const expression = (next: Expr) => update({ expression: next as unknown as WikiAuthorityDefinition['expression'] })
  const binding = (name: string, value: Expr) => expression({ ...node, bindings: { ...node.bindings, [name]: value } })
  const target = revisions.find(row => row.id === refId(node.bindings.target))
  const lawmaking = textValue(node.bindings.permission) === 'enact'
  const clauses = target ? lawmaking && target.definition.format_version === 6 ? [asNode(target.definition)]
    : authorityClauses(asNode(target.definition)).filter(value => ['O14.requirement', 'O14.waiver', 'O14.replacement', 'O14.priority'].includes(value.operator)) : []
  const select = (label: string, value: string, choices: { id: string; name: string }[], change: (id: string) => void, disabled = false) =>
    <label className="field">{label}<select required disabled={disabled} value={value} onChange={event => change(event.currentTarget.value)}>
      <option value="">Choose {label.toLowerCase()}</option>{choices.map(choice => <option key={choice.id} value={choice.id}>{choice.name}</option>)}
    </select></label>
  const entryBinding = (label: string, key: string, choices = entries) => select(label, refId(node.bindings[key]), choices,
    id => binding(key, reference(choices.find(entry => entry.id === id)?.kind ?? 'entity', id)))
  const revisionChoices = revisions.map(row => ({ id: row.id, name: `${entries.find(entry => entry.id === row.definition.entry)?.name ?? 'Captured definition'} · revision ${row.revision} · ${row.definition.purpose}` }))
  const lawRevisions = new Set(revisions.filter(row => row.definition.format_version === 6).map(row => row.id))
  const classScopeAllowed = ['person', 'organism', 'character'].includes(subjectKind)
  const correct = (id: string) => {
    const earlier = revisions.find(row => row.id === id)
    update({ ...(lawScoped && earlier?.definition.format_version === 6 ? earlier.definition : {}),
      format_version: definition.format_version, revision_intent: { kind: 'correction', corrects: id } })
  }
  const title = `${revision ? 'Edit' : 'New'} ${isInstrument ? 'authority instrument' : 'authority question'}`
  return <form className="wiki-form" aria-label={title} onSubmit={event => {
    event.preventDefault()
    actions.onSave({ op: 'save_definition_revision', version: 1, supersedes: revision?.id ?? null, definition, policy })
  }}><h2>{title}</h2><fieldset disabled={actions.busy}>
    {select('Definition article', definition.entry, ['acquisition', 'retention'].includes(definition.purpose) ? entries.filter(entry => entry.kind === 'ability') : entries, entry => update({ entry }))}
    {select('Source', (definition.source[0] as { id?: string } | undefined)?.id ?? '', entries.filter(entry => entry.kind === 'source'),
      id => update({ source: [{ kind: 'source', id }, ...definition.source.slice(1)] }))}
    {revision && <>
      <label className="field">Meaning of this edit<select value={definition.revision_intent.kind} onChange={event => {
        if (event.currentTarget.value === 'correction') correct(revision.id)
        else update({ revision_intent: { kind: 'amendment' }, ...(lawScoped ? { expression: { ...revision.definition.expression,
          bindings: { ...revision.definition.expression.bindings, ...lawAdoptionDraft() } } } : {}) })
      }}>
        <option value="amendment">Prospective in-world amendment</option><option value="correction">Correct an erroneous recorded account</option></select></label>
      {definition.revision_intent.kind === 'correction' && select('Recorded revision being corrected', definition.revision_intent.corrects,
        revisionChoices.filter(choice => revisions.find(row => row.id === choice.id)?.definition.family === definition.family && (!correctable || correctable.includes(choice.id))),
        correct)}
      <p>Corrections replace the named erroneous account. In-world amendments require independent authority; they do not establish their own right to govern.</p>
    </>}
    {revision && isInstrument && ['O14.waiver', 'O14.replacement', 'O14.priority'].includes(node.operator) && <fieldset disabled={!enactmentEnabled}>
      <legend>Enactment and displacement scope</legend>
      <label className="field">Scope of this reissue<select value={definition.enactment?.kind ?? 'universal_scope'} onChange={event => update({
        format_version: 4, enactment: event.currentTarget.value === 'exact_scope'
          ? { kind: 'exact_scope', bindings: { [role]: { kind: subjectKind, id: '' } } } : { kind: 'universal_scope' },
      })}>
        <option value="universal_scope">All beneficiaries under independently established scope</option>
        <option value="exact_scope">Only one explicitly bound beneficiary</option>
      </select></label>
      {definition.enactment?.kind === 'exact_scope' && <>
        <p>This reissue displaces the earlier instrument only for the named {role}. Its independent issuing path is checked with this saved binding.</p>
        {select('Enacted beneficiary', definition.enactment.bindings[role]?.id ?? '', entries.filter(entry => subjectKind === 'entity'
          || (subjectKind === 'character' ? ['person', 'organism'].includes(entry.kind) : entry.kind === subjectKind)), id => update({
          format_version: 4, enactment: { kind: 'exact_scope', bindings: { [role]: { kind: subjectKind, id } } },
        }))}
      </>}
      <p>The applicability predicate below is separate from this displacement scope. A person chosen in Preview does not supply an enactment binding.</p>
      {!enactmentEnabled && <p>Explicit enactment authoring requires its compatible deployment.</p>}
    </fieldset>}
    {!isInstrument && <label className="field">Question phase<select value={definition.purpose} disabled={Boolean(revision)} onChange={event => {
      const purpose = event.currentTarget.value as 'compliance' | 'feasibility' | 'decision' | 'acquisition' | 'retention'
      const nextRole = ['acquisition', 'retention'].includes(purpose) ? 'holder' : 'subject'
      update({ purpose, result_domain: purpose === 'acquisition' || purpose === 'retention' ? 'eligibility' : purpose,
        roles: { [nextRole]: nextRole === 'holder' ? 'character' : 'person' }, expression: renameRole(node, role, nextRole) as unknown as WikiAuthorityDefinition['expression'] })
    }}><option value="compliance">Compliance</option><option value="feasibility">Feasibility</option><option value="decision">Permission decision</option><option value="acquisition">Acquisition</option><option value="retention">Retention</option></select></label>}
    <label className="field">Bound subject kind<select required disabled={Boolean(revision) || ['acquisition', 'retention'].includes(definition.purpose)} value={subjectKind} onChange={event => {
      const kind = event.currentTarget.value
      if (node.bindings.scope_class && !['person', 'organism', 'character'].includes(kind)) {
        const { scope_field: _field, scope_class: _class, ...remaining } = node.bindings
        update({ roles: { [role]: kind }, format_version: worldLaw ? 6 : 3, expression: { ...node, bindings: remaining } })
      } else update({ roles: { [role]: kind } })
    }}>
      <option value="character">Character (person or organism)</option><option value="entity">Any entity</option>
      {[...new Set(entries.map(entry => entry.kind))].map(kind => <option key={kind} value={kind}>{kind.replaceAll('_', ' ')}</option>)}
    </select></label>
    {isInstrument && <label className="field">Instrument effect<select value={node.operator} disabled={Boolean(revision)} onChange={event => {
      const operator = event.currentTarget.value
      const { recipient: _recipient, permission: _permission, can_delegate: _canDelegate, authority: _authority, chain_policy: _chain, preferred: _preferred, preferred_clause: _preferredClause, ...common } = node.bindings
      const next = { ...node, operator, args: operator === 'O14.replacement' ? [node.args[0], boolean(false)] : [node.args[0]], bindings: {
        ...common, ...(['O14.root', 'O14.delegation'].includes(operator) ? { recipient: reference('group', ''), permission: text('waive'), can_delegate: boolean(false) } : {}),
        ...(operator !== 'O14.root' ? { authority: reference('definition_family', ''), chain_policy: text('continuing') } : {}),
        ...(operator === 'O14.priority' ? { preferred: reference('definition_revision', ''), preferred_clause: reference('clause', '') } : {}),
      } }
      update({ expression: next as unknown as WikiAuthorityDefinition['expression'], result_domain: ['O14.root', 'O14.delegation'].includes(operator) ? 'issuing_authority' : operator.slice(4) as 'waiver' | 'replacement' | 'priority' })
    }}>{Object.entries(instrumentNames).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select></label>}
    {!isInstrument && worldLawEnabled && <>
      <label className="field">Governing source<select value={worldLaw ? 'world_law' : 'issuer'} disabled={Boolean(revision)} onChange={event => {
        const { issuer: _issuer, governing_basis: _basis, ...remaining } = node.bindings
        const impersonal = event.currentTarget.value === 'world_law'
        update({ format_version: impersonal || remaining.scope_class ? 6 : 3, expression: { ...node,
          bindings: { ...remaining, ...(impersonal ? { governing_basis: text('world_law') } : { issuer: reference('group', '') }) } } })
      }}><option value="issuer">Issued requirement</option><option value="world_law">World law</option></select></label>
      {classScopeAllowed && <label className="field">Class scope<select value={textValue(node.bindings.scope_field)}
        disabled={Boolean(revision)} onChange={event => {
          const { scope_field: _field, scope_class: _class, ...remaining } = node.bindings
          const field = event.currentTarget.value
          update({ format_version: worldLaw || field ? 6 : 3, expression: { ...node,
            bindings: { ...remaining, ...(field ? { scope_field: text(field), scope_class: _class ?? reference('class', '') } : {}) } } })
        }}><option value="">All declared subjects</option><option value="character_class">Members of a primary Class</option>
        <option value="extra_class">Members of an additional Class</option></select></label>}
      {node.bindings.scope_class && select('Governing Class', refId(node.bindings.scope_class), entries.filter(item => item.kind === 'class'),
        id => binding('scope_class', reference('class', id)), Boolean(revision && definition.revision_intent.kind === 'amendment'))}
    </>}
    {!worldLaw && entryBinding('Issuer', 'issuer', parties)}{entryBinding('Jurisdiction or domain', 'jurisdiction')}
    <label className="field">Operation or phase<input required value={textValue(node.bindings.operation)} onChange={event => binding('operation', text(event.currentTarget.value))} /></label>
    {!isInstrument && <label className="field">Question occurrence (optional)<select value={refId(node.bindings.occurrence)} onChange={event => {
      const { occurrence: _occurrence, ...remaining } = node.bindings
      expression({ ...node, bindings: event.currentTarget.value ? { ...remaining, occurrence: reference('occurrence', event.currentTarget.value) } : remaining })
    }}><option value="">Choose an explicit evaluation time instead</option>{events.map(event => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label>}
    {!isInstrument && lawScoped && node.bindings.adopted_at && <fieldset disabled={!worldLawEnabled}>
      <legend>Independent law adoption</legend>
      {select('Earlier governing revision', refId(node.bindings.adoption_target), revisionChoices.filter(choice =>
        lawRevisions.has(choice.id) && revisions.find(row => row.id === choice.id)?.definition.family === definition.family),
      id => binding('adoption_target', reference('definition_revision', id)))}
      {entryBinding('Acting lawmaker', 'enacted_by', parties)}
      {select('Independent lawmaking power', refId(node.bindings.adoption_authority), revisions.filter(row =>
        textValue(asNode(row.definition).bindings.permission) === 'enact'
        && refId(asNode(row.definition).bindings.target) === refId(node.bindings.adoption_target))
        .filter((row, index, rows) => rows.findIndex(candidate => candidate.definition.family === row.definition.family) === index)
        .map(row => ({ id: row.definition.family, name: entries.find(item => item.id === row.definition.entry)?.name ?? 'Lawmaking power' })),
      id => binding('adoption_authority', reference('definition_family', id)))}
      <label className="field">Adoption timing<select value={node.bindings.adopted_at.kind === 'const' && node.bindings.adopted_at.value.kind === 'ref' ? 'occurrence' : 'tick'}
        onChange={event => binding('adopted_at', event.currentTarget.value === 'occurrence' ? reference('occurrence', '') : tickNode(''))}>
        <option value="tick">Exact time</option><option value="occurrence" disabled={events.length === 0}>Known occurrence</option></select></label>
      {node.bindings.adopted_at.kind === 'const' && node.bindings.adopted_at.value.kind === 'ref'
        ? select('Adopting occurrence', refId(node.bindings.adopted_at), events, id => binding('adopted_at', reference('occurrence', id)))
        : <label className="field">Adopted at time<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1"
          value={tickValue(node.bindings.adopted_at)} onChange={event => binding('adopted_at', tickNode(event.currentTarget.value))} /></label>}
      <label className="field">Lawmaking authority continuity<select value={textValue(node.bindings.adoption_policy)} onChange={event => binding('adoption_policy', text(event.currentTarget.value))}>
        <option value="issuance">Authority at adoption</option><option value="continuing">Authority at adoption and while the law applies</option></select></label>
    </fieldset>}
    {isInstrument && <>
      {select('Target revision', refId(node.bindings.target), lawmaking ? revisionChoices.filter(choice => lawRevisions.has(choice.id)) : revisionChoices, id => {
        const selected = revisions.find(row => row.id === id)
        const next = { ...node, bindings: { ...node.bindings, target: reference('definition_revision', id), clause: reference('clause', '') } }
        update({ expression: (selected && !revision ? renameRole(next, role, Object.keys(selected.definition.roles)[0]) : next) as unknown as WikiAuthorityDefinition['expression'],
          ...(selected && !revision ? { roles: selected.definition.roles } : {}) })
      })}
      {select('Target clause', refId(node.bindings.clause), clauses.map((clause, index) => ({ id: clause.clause,
        name: lawmaking ? 'Whole governing revision' : `Clause ${index + 1} · ${clauseSummary(clause, entries)}` })), id => binding('clause', reference('clause', id)))}
      {['O14.root', 'O14.delegation'].includes(node.operator) && <>
        {entryBinding('Recipient', 'recipient', parties)}
        <label className="field">Issuing permission<select value={textValue(node.bindings.permission)} onChange={event => {
          const permission = event.currentTarget.value
          expression({ ...node, bindings: { ...node.bindings, permission: text(permission),
            ...(permission === 'enact' || lawmaking ? { clause: reference('clause', '') } : {}) } })
        }}>
          <option value="waive">Issue a waiver</option><option value="replace">Issue a replacement</option><option value="priority">Issue priority</option>
          {(worldLawEnabled || lawmaking) && <option value="enact">Adopt amendments to a governing law</option>}</select></label>
        <label className="checkbox"><input type="checkbox" checked={textValue(node.bindings.can_delegate) === 'true'} onChange={event => binding('can_delegate', boolean(event.currentTarget.checked))} />May delegate this issuing permission</label>
      </>}
      {node.operator !== 'O14.root' && <>
        {select('Independent issuing chain', refId(node.bindings.authority), revisions.filter(row => ['O14.root', 'O14.delegation'].includes(asNode(row.definition).operator))
          .filter((row, index, rows) => rows.findIndex(candidate => candidate.definition.family === row.definition.family) === index)
          .map(row => ({ id: row.definition.family, name: `${entries.find(entry => entry.id === row.definition.entry)?.name ?? 'Issuing power'} · revision ${row.revision}` })), id => binding('authority', reference('definition_family', id)))}
        <label className="field">Authority continuity<select value={textValue(node.bindings.chain_policy)} onChange={event => binding('chain_policy', text(event.currentTarget.value))}>
          <option value="continuing">Issuance and continued authority at use</option><option value="issuance">Authority at issuance only</option></select></label>
      </>}
      {node.operator === 'O14.priority' && <>
        {select('Preferred revision', refId(node.bindings.preferred), revisionChoices, id => binding('preferred', reference('definition_revision', id)))}
        {select('Preferred clause', refId(node.bindings.preferred_clause), authorityClauses(asNode(revisions.find(row => row.id === refId(node.bindings.preferred))?.definition ?? initialDefinition(false)))
          .filter(clause => ['O14.requirement', 'O14.waiver', 'O14.replacement', 'O14.priority'].includes(clause.operator))
          .map((clause, index) => ({ id: clause.clause, name: `Clause ${index + 1} · ${clause.clause.slice(0, 8)}` })), id => binding('preferred_clause', reference('clause', id)))}
      </>}
      <label className="field">Issuance timing<select value={refId(node.bindings.issued_at) ? 'occurrence' : 'tick'} onChange={event => binding('issued_at', event.currentTarget.value === 'occurrence'
        ? reference('occurrence', events[0]?.id ?? '') : constant({ kind: 'quantity', decimal: '0', unit: 'tick' }))}>
        <option value="tick">Exact time</option><option value="occurrence" disabled={events.length === 0}>Known occurrence</option></select></label>
      {refId(node.bindings.issued_at) ? select('Issuing occurrence', refId(node.bindings.issued_at), events.map(event => ({ id: event.id, name: event.name })), id => binding('issued_at', reference('occurrence', id)))
        : <label className="field">Issued at time<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1" value={node.bindings.issued_at?.kind === 'const' ? node.bindings.issued_at.value.decimal ?? '' : ''}
          onChange={event => binding('issued_at', constant({ kind: 'quantity', decimal: event.currentTarget.value, unit: 'tick' }))} /></label>}
    </>}
    <ExpressionEditor node={node.args[0]} onChange={next => expression({ ...node, args: [next, ...node.args.slice(1)] })} entries={entries} fields={fields}
      subjectKind={subjectKind} roles={[{ name: role, label: 'Bound ' + role }]} roleKinds={definition.roles} governing={!isInstrument}
      label={isInstrument ? 'Beneficiary or issuing scope' : 'Combined raw requirements'} />
    {node.operator === 'O14.replacement' && <ExpressionEditor node={node.args[1]} onChange={next => expression({ ...node, args: [node.args[0], next] })}
      entries={entries} fields={fields} subjectKind={subjectKind} roles={[{ name: role, label: 'Bound ' + role }]} label="Replacement condition" />}
    <AuthorityEffectiveTerms value={definition.effective} events={events} onChange={effective => update({ effective })} />
    <p>{isInstrument ? instrumentNames[node.operator] : 'Evaluate raw criteria, then apply independently authorized scoped instruments.'}</p>
    <label className="field">Save policy<select value={policy} onChange={event => setPolicy(event.currentTarget.value as typeof policy)}>
      <option value="flag">Save with reviewable findings</option><option value="strict">Block unresolved or contradictory findings</option></select></label>
    {at !== null && <p>The viewer is at time {at}. The definition uses the explicit effective terms above.</p>}
    <Actions busy={actions.busy} onCancel={actions.onCancel} submit="Save authority definition" />
  </fieldset></form>
}

export function useAuthorityCatalogue(worldId: string, sourceEdit: number, entryId?: string) {
  const [rows, setRows] = useState<WikiAuthorityRevision[]>([]), [next, setNext] = useState<string | null>(null)
  const [busy, setBusy] = useState(true), [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => {
    active.current?.abort()
    const controller = new AbortController(); active.current = controller
    setBusy(true); setError(''); setRows([]); setNext(null)
    void getWikiAuthorityCatalog(worldId, sourceEdit, controller.signal, undefined, entryId).then(page => {
      if (!controller.signal.aborted) { setRows(page.definitions); setNext(page.next) }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not read authority definitions.') })
      .finally(() => { if (!controller.signal.aborted) setBusy(false) })
    return () => { controller.abort(); active.current?.abort() }
  }, [worldId, sourceEdit, entryId])
  async function more() {
    if (!next || busy) return
    const controller = new AbortController(); active.current?.abort(); active.current = controller
    setBusy(true); setError('')
    try {
      const page = await getWikiAuthorityCatalog(worldId, sourceEdit, controller.signal, next, entryId)
      if (!controller.signal.aborted) { setRows(current => [...current, ...page.definitions]); setNext(page.next) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not read the next authority page.') }
    finally { if (!controller.signal.aborted) setBusy(false) }
  }
  return { rows, busy, error, next, more }
}

export function AuthorityPanel({ worldId, sourceEdit, entryId, entries, onEdit, onPreview, enactmentEnabled = false, worldLawEnabled = false }: {
  worldId: string; sourceEdit: number; entryId?: string; entries: WikiEntry[]
  enactmentEnabled?: boolean; worldLawEnabled?: boolean
  onEdit?: (instrument: boolean, revision?: WikiAuthorityRevision) => void; onPreview?: (revision: WikiAuthorityRevision) => void
}) {
  const page = useAuthorityCatalogue(worldId, sourceEdit, entryId)
  const showDefinitions = Boolean(page.rows.length || onEdit || !entryId)
  const readingEmpty = page.busy && !page.rows.length
  return <section aria-label="Authority definitions">
    {page.busy && !showDefinitions && <p role="status" className="visually-hidden">Reading authority definitions…</p>}
    {page.error && <p role="alert">{page.error}</p>}
    {showDefinitions && <AuthorityDefinitions revisions={page.rows} entries={entries} onEdit={onEdit} onPreview={onPreview}
      reading={readingEmpty} enactmentEnabled={enactmentEnabled} worldLawEnabled={worldLawEnabled} />}
    {page.next && <button type="button" className="button secondary" disabled={page.busy} onClick={() => void page.more()}>
      {page.busy ? 'Reading authority definitions…' : 'Load more authority definitions'}
    </button>}
  </section>
}

export function AuthorityEditor({ worldId, sourceEdit, entries, fields, revision, instrument, entry, at, enactmentEnabled = false, worldLawEnabled = false, ...actions }: FormActions & {
  worldId: string; sourceEdit: number; entries: WikiEntry[]; fields: WikiField[]; revision?: WikiAuthorityRevision; instrument?: boolean; entry?: WikiEntry; at: number | null
  enactmentEnabled?: boolean; worldLawEnabled?: boolean
}) {
  const catalogue = useAuthorityCatalogue(worldId, sourceEdit)
  const [events, setEvents] = useState<WikiEvent[]>([]), [history, setHistory] = useState<(WikiAuthorityRevision & { correctable: boolean })[]>([])
  const [pinned, setPinned] = useState<WikiAuthorityRevision[]>([]), [before, setBefore] = useState<number | null>(null)
  const [ready, setReady] = useState(false), [reading, setReading] = useState(false), [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController(); active.current = controller
    setReady(false); setError(''); setHistory([]); setPinned([])
    async function prepare() {
      const family = revision ? refId(asNode(revision.definition).bindings.authority ?? asNode(revision.definition).bindings.adoption_authority) : ''
      const lineageRequest = revision ? getWikiAuthorityHistory(worldId, sourceEdit, revision.definition.family, controller.signal) : Promise.resolve(null)
      const [timeline, lineage, chain] = await Promise.all([getWiki(worldId, { at: null, viewAs: '', entryId: '', section: 'timeline' }, controller.signal),
        lineageRequest, family ? family === revision?.definition.family ? lineageRequest : getWikiAuthorityHistory(worldId, sourceEdit, family, controller.signal) : Promise.resolve(null)])
      if (timeline.edit_counter !== sourceEdit) throw new Error('The Wiki changed. Reopen it before editing this authority definition.')
      const ids = revision ? ['target', 'preferred', 'adoption_target'].map(key => refId(asNode(revision.definition).bindings[key])).filter(Boolean) : []
      const targets = await Promise.all([...new Set(ids)].map(id => getWikiAuthorityRevision(worldId, id, controller.signal)))
      if (targets.some(row => row.definition.registry !== authorityRegistry)) throw new Error('A pinned target needs its compatible authority reader.')
      if (!controller.signal.aborted) {
        setEvents(timeline.timeline ?? []); setHistory(lineage?.revisions ?? []); setBefore(lineage?.next ?? null); setPinned([...targets, ...(chain?.revisions.slice(0, 1) ?? [])]); setReady(true)
      }
    }
    void prepare().catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not prepare authority authoring.') })
    return () => { controller.abort(); active.current?.abort() }
  }, [worldId, sourceEdit, revision?.id])
  async function older() {
    if (!revision || before === null) return
    const controller = new AbortController(); active.current?.abort(); active.current = controller
    setReading(true); setError('')
    try {
      const page = await getWikiAuthorityHistory(worldId, sourceEdit, revision.definition.family, controller.signal, before)
      if (!controller.signal.aborted) { setHistory(current => [...current, ...page.revisions]); setBefore(page.next) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not read earlier authority revisions.') }
    finally { if (!controller.signal.aborted) setReading(false) }
  }
  const revisions = [...new Map([...catalogue.rows, ...history, ...pinned, ...(revision ? [revision] : [])].map(row => [row.id, row])).values()]
  return <section aria-label="Authority authoring">
    {(!ready || catalogue.busy) && <p role="status">Reading definition choices and recorded history…</p>}
    {(error || catalogue.error) && <p role="alert">{error || catalogue.error}</p>}
    {catalogue.next && <button type="button" className="button secondary" disabled={catalogue.busy || actions.busy} onClick={() => void catalogue.more()}>Load more target definitions</button>}
    {before !== null && <button type="button" className="button secondary" disabled={reading || actions.busy} onClick={() => void older()}>Load earlier family revisions</button>}
    {ready && <AuthorityForm {...actions} entries={entries} fields={fields} events={events} revisions={revisions} revision={revision} instrument={instrument} entry={entry}
      correctable={history.filter(row => row.correctable).map(row => row.id)} at={at} enactmentEnabled={enactmentEnabled} worldLawEnabled={worldLawEnabled} />}
    {!ready && <button type="button" className="button secondary" onClick={actions.onCancel}>Close</button>}
  </section>
}

function AuthorityEffectiveTerms({ value, events, onChange }: { value: WikiAuthorityDefinition['effective']; events: WikiEvent[]; onChange: (next: WikiAuthorityDefinition['effective']) => void }) {
  const update = (index: number, term: typeof value.terms[number]) => onChange({ ...value, terms: value.terms.map((row, position) => position === index ? term : row) })
  return <fieldset><legend>Effective bounds and occurrence anchors</legend>{value.terms.map((term, index) => <div key={index}>
    <label className="field">Bound {index + 1}<select value={term.kind} onChange={event => {
      const kind = event.currentTarget.value as typeof term.kind
      update(index, kind === 'relative' ? { kind, order: 'before', event: '' } : kind === 'exact' ? { kind, tick: 0 } : { kind, tick: 0, inclusive: kind === 'lower' })
    }}><option value="lower">Starts at or after</option><option value="upper">Ends at or before</option><option value="exact">Exact time</option><option value="relative">Before or after an occurrence</option></select></label>
    {term.kind === 'relative' ? <>
      <label className="field">Ordering<select value={term.order} onChange={event => update(index, { ...term, order: event.currentTarget.value as 'before' | 'after' })}>
        <option value="before">Strictly before</option><option value="after">Strictly after</option></select></label>
      <label className="field">Anchor occurrence<select required value={term.event} onChange={event => update(index, { ...term, event: event.currentTarget.value })}>
        <option value="">Choose an occurrence</option>{events.map(event => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label>
    </> : <>
      <label className="field">Bound time<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1" value={term.tick} onChange={event => update(index, { ...term, tick: Number(event.currentTarget.value) })} /></label>
      {term.kind !== 'exact' && <label className="checkbox"><input type="checkbox" checked={term.inclusive} onChange={event => update(index, { ...term, inclusive: event.currentTarget.checked })} />Include this boundary time</label>}
    </>}
    <button type="button" className="button secondary" disabled={value.terms.length === 1} onClick={() => onChange({ ...value, terms: value.terms.filter((_, position) => position !== index) })}>Remove bound {index + 1}</button>
  </div>)}<button type="button" className="button secondary" onClick={() => onChange({ ...value, terms: [...value.terms, { kind: 'upper', tick: 0, inclusive: false }] })}>Add effective bound</button></fieldset>
}

export function AuthorityDefinitions({ revisions, entries, onEdit, onPreview, reading = false, enactmentEnabled = false, worldLawEnabled = false }: {
  revisions: WikiAuthorityRevision[]; entries: WikiEntry[]; onEdit?: (instrument: boolean, revision?: WikiAuthorityRevision) => void
  onPreview?: (revision: WikiAuthorityRevision) => void
  reading?: boolean; enactmentEnabled?: boolean; worldLawEnabled?: boolean
}) {
  return <>{[false, true].map(instrument => <section key={String(instrument)} className="wiki-block" aria-label={instrument ? 'Issuing powers and modifiers' : 'Authority questions'}>
    <div className="wiki-card-heading"><h2>{instrument ? 'Issuing powers and modifiers' : 'Authority questions'}</h2>
      {onEdit && <button type="button" className="button secondary" onClick={() => onEdit(instrument)}>New authority {instrument ? 'instrument' : 'question'}</button>}</div>
    {!revisions.some(row => (row.definition.purpose === 'instrument') === instrument) && <p aria-live={instrument ? undefined : 'polite'}>
      {reading ? (instrument ? 'Reading issuing powers…' : 'Reading authority definitions…')
        : `No authority ${instrument ? 'instruments' : 'questions'} recorded.`}
    </p>}
    {revisions.filter(row => (row.definition.purpose === 'instrument') === instrument).map(row => <div key={row.id}>
      <h3>{entries.find(entry => entry.id === row.definition.entry)?.name ?? 'Authority definition'}</h3>
      <p>{instrument ? instrumentNames[asNode(row.definition).operator] : row.definition.purpose} · revision {row.revision}
        {' · '}{textValue(asNode(row.definition).bindings.operation)}</p>
      <p>{isWorldLaw(row.definition) ? 'World law' : `Issuer: ${entries.find(entry => entry.id === refId(asNode(row.definition).bindings.issuer))?.name ?? 'Recorded issuer'}`}
        {' · '}Jurisdiction or domain: {entries.find(entry => entry.id === refId(asNode(row.definition).bindings.jurisdiction))?.name ?? 'Recorded domain'}</p>
      {asNode(row.definition).bindings.scope_class && <p>{textValue(asNode(row.definition).bindings.scope_field) === 'extra_class' ? 'Additional Class' : 'Primary Class'} scope · {entries.find(entry =>
        entry.id === refId(asNode(row.definition).bindings.scope_class))?.name ?? 'Recorded Class'}</p>}
      {row.definition.enactment && <p>Reissue scope: {row.definition.enactment.kind === 'universal_scope' ? 'All beneficiaries under independently established scope'
        : Object.entries(row.definition.enactment.bindings).map(([role, party]) => `${role}: ${entries.find(entry => entry.id === party.id)?.name ?? 'Saved beneficiary'}`).join(', ')}</p>}
      {onEdit && <button type="button" className="button secondary" disabled={(row.definition.format_version === 4 && !enactmentEnabled)
        || ((row.definition.format_version === 6 || textValue(asNode(row.definition).bindings.permission) === 'enact') && !worldLawEnabled)}
        onClick={() => onEdit(instrument, row)}>Edit authority {instrument ? 'instrument' : 'question'}</button>}
      {!instrument && onPreview && <button type="button" className="button secondary" onClick={() => onPreview(row)}>Evaluate authority question</button>}
    </div>)}
  </section>)}</>
}

export function AuthorityPreview({ worldId, token, edit, revision, entries, at, canSave = true, ...actions }: FormActions & {
  worldId: string; token: string; edit: number; revision: WikiAuthorityRevision; entries: WikiEntry[]; at: number | null; canSave?: boolean
}) {
  const role = Object.keys(revision.definition.roles)[0], kind = revision.definition.roles[role]
  const occurrence = refId(asNode(revision.definition).bindings.occurrence)
  const [subject, setSubject] = useState(''), [tick, setTick] = useState(at === null ? '' : String(at))
  const [policy, setPolicy] = useState<'strict' | 'flag'>('flag')
  const preview = usePreviewWork<WikiRuleResult>(worldId)
  const storage = 'cgs.authority-preview.' + worldId + '.' + revision.id
  const [savedKey, setSavedKey] = useState(() => typeof sessionStorage === 'undefined' ? '' : sessionStorage.getItem(storage) ?? '')
  const [evidence, setEvidence] = useState<WikiAuthorityPreviewEvidence>(), [error, setError] = useState(''), [reading, setReading] = useState(false)
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => active.current?.abort(), [])
  const choices = entries.filter(entry => kind === 'entity' || (kind === 'character' ? ['person', 'organism'].includes(entry.kind) : entry.kind === kind))
  const reset = () => { preview.reset(); active.current?.abort(); setEvidence(undefined); setReading(false); setError('') }
  async function read(section: WikiAuthorityPreviewEvidence['section'], offset = 0, historical = false) {
    active.current?.abort()
    const controller = new AbortController(); active.current = controller
    setReading(true); setError('')
    try {
      const packet = await getWikiAuthorityPreviewEvidence(worldId, savedKey, section, offset, historical, controller.signal)
      if (!controller.signal.aborted) {
        if (packet.kind === 'work_status' || packet.kind === 'actor_work') void preview.run(async () => packet, savedKey)
        else setEvidence(packet)
      }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'The saved authority evidence could not be opened.') }
    finally { if (!controller.signal.aborted) setReading(false) }
  }
  const busy = preview.busy || actions.busy || reading
  const name = (id: string) => entries.find(entry => entry.id === id)?.name ?? 'Captured entry'
  const point = (id: string) => id === '@clock-origin' ? 'time 0' : id.startsWith('@query-position:') ? 'time ' + id.slice('@query-position:'.length)
    : evidence?.events.find(event => event.id === id)?.name ?? (id.startsWith('@') ? 'Question position' : 'Captured occurrence ' + id.slice(0, 8))
  return <form className="wiki-form" aria-label="Evaluate authority question" onSubmit={event => {
    event.preventDefault(); setEvidence(undefined); setError('')
    void preview.run((key, signal) => {
      setSavedKey(key); sessionStorage.setItem(storage, key)
      return previewWikiAuthority(worldId, token, edit, revision, subject, occurrence ? null : Number(tick), { key, signal })
    })
  }}><h2>Evaluate authority question</h2>
    <label className="field">Bound {role}<select required disabled={busy} value={subject} onChange={event => { setSubject(event.currentTarget.value); reset() }}>
      <option value="">Choose a subject</option>{choices.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select></label>
    {occurrence ? <p>The question uses its explicitly recorded occurrence. No representative date is selected.</p>
      : <label className="field">Evaluate at time<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1" disabled={busy}
        value={tick} onChange={event => { setTick(event.currentTarget.value); reset() }} /></label>}
    <button type="submit" className="button secondary" disabled={busy || Boolean(preview.work)}>Preview authority question</button>
    <PreviewProgress work={preview.work} busy={preview.busy} onContinue={() => preview.resume(token)} onRestart={reset} />
    {(preview.error || error) && <p role="alert">{preview.error || error}</p>}
    {preview.result && <section aria-label="Effective authority disposition"><h3>Effective disposition</h3><RuleResult result={preview.result} entries={entries} /></section>}
    {savedKey && <div className="wiki-actions">
      <button type="button" className="button secondary" disabled={busy || Boolean(preview.work)} onClick={() => void read('cases')}>Show captured authority cases</button>
      <button type="button" className="button secondary" disabled={busy || Boolean(preview.work)} onClick={() => void read('cases', 0, true)}>Reopen saved preview as historical</button>
    </div>}
    {evidence && <section aria-label="Saved authority evidence"><h3>Saved authority evidence</h3>
      <p>Source revision {evidence.source_edit}. Captured subjects: {Object.entries(evidence.question.bindings).map(([name, bound]) => `${name}: ${entries.find(entry => entry.id === bound.id)?.name ?? bound.id}`).join(', ')}.</p>
      <p>This is the saved question and its evidence. Editing the current form does not recompute it.</p>
      <RuleResult result={evidence.result} entries={entries} />
      {(['cases', 'revisions'] as const).map(section => <button key={section} type="button" className="button secondary" disabled={busy}
        onClick={() => void read(section, 0, true)}>Captured {section}</button>)}
      <p>Showing {evidence.items.length ? evidence.offset + 1 : 0}–{evidence.offset + evidence.items.length} of {evidence.total} {evidence.section}.</p>
      {evidence.section === 'cases' ? (evidence.items as WikiAuthorityCase[]).map((item, index) => <details key={index} open><summary>Captured case {evidence.offset + index + 1} · {item.state}</summary>
        {item.conditions.length > 0 && <ul aria-label="Captured case boundaries">{item.conditions.map((term, condition) => <li key={condition}>
          {term.upper === -1 ? `${point(term.left)} before ${point(term.right)}` : term.upper === 0 ? `${point(term.left)} at or before ${point(term.right)}`
            : `${point(term.left)} − ${point(term.right)} ≤ ${term.upper} ticks`}
        </li>)}</ul>}
        {item.details && <>
          <h4>Raw criteria</h4>{'raw_value' in item.details.precedence && <p>Combined raw criterion: {item.details.precedence.raw_value === true ? 'satisfied' : item.details.precedence.raw_value === false ? 'not satisfied' : 'unresolved'}.</p>}
          <ul>{item.details.result.reasons.filter(reason => reason.code.startsWith('RAW_')).map(reason => <li key={reason.id}>
            {reason.code === 'RAW_CONDITION_MET' ? 'Criterion met' : reason.code === 'RAW_CONDITION_UNMET' ? 'Criterion not met' : reason.code.replaceAll('_', ' ').toLowerCase()}
            {' · '}{reason.actual?.kind === 'quantity' ? `${reason.actual.decimal} ${reason.actual.unit}` : String(reason.actual?.value ?? reason.actual?.reason ?? '')}
            {reason.expected?.kind === 'quantity' && ` · required ${reason.expected.decimal} ${reason.expected.unit}`}
          </li>)}</ul>
          <h4>Effective disposition and issuing evidence</h4><RuleResult result={item.details.result} entries={entries} />
          {item.details.precedence.adoption_cases?.map((candidate, position) => <details key={position}><summary>Possible amendment adoption {position + 1}</summary>
            <ul>{Object.values(candidate.choices).map((adopted, choice) => <li key={choice}>{adopted ? 'Amendment adopted' : 'Prior governing state retained'}</li>)}</ul>
            <RuleResult result={candidate.result} entries={entries} /></details>)}
        </>}
      </details>) : evidence.section === 'revisions' ? (evidence.items as { id: string; revision: number; definition: WikiAuthorityDefinition }[]).map(row => <section key={row.id}>
        <h4>{entries.find(entry => entry.id === row.definition.entry)?.name ?? 'Captured definition'} · revision {row.revision}</h4>
        <p>{instrumentNames[asNode(row.definition).operator] ?? row.definition.purpose} · {textValue(asNode(row.definition).bindings.operation)}</p>
        <p>{isWorldLaw(row.definition) ? 'World law' : `Issuer: ${name(refId(asNode(row.definition).bindings.issuer))}`} · Jurisdiction or domain: {name(refId(asNode(row.definition).bindings.jurisdiction))}</p>
        {asNode(row.definition).bindings.scope_class && <p>Governing Class · {name(refId(asNode(row.definition).bindings.scope_class))}</p>}
        {asNode(row.definition).bindings.adopted_at && <p>Adoption by {name(refId(asNode(row.definition).bindings.enacted_by))} · {refId(asNode(row.definition).bindings.adopted_at)
          ? point(refId(asNode(row.definition).bindings.adopted_at)) : tickValue(asNode(row.definition).bindings.adopted_at)}</p>}
        <p>Source: {row.definition.source.map(source => name((source as { id: string }).id)).join(', ')}</p>
        <p>Effective: {row.definition.effective.terms.map(term => term.kind === 'relative' ? `${term.order} ${point(term.event)}`
          : term.kind === 'exact' ? `at ${term.tick}` : `${term.kind === 'lower' ? term.inclusive ? 'from' : 'after' : term.inclusive ? 'through' : 'before'} ${term.tick}`).join('; ')}</p>
        {asNode(row.definition).bindings.issued_at && <p>Issued: {refId(asNode(row.definition).bindings.issued_at) ? point(refId(asNode(row.definition).bindings.issued_at))
          : asNode(row.definition).bindings.issued_at.kind === 'const' ? (asNode(row.definition).bindings.issued_at as Extract<Expr, { kind: 'const' }>).value.decimal : 'Captured occurrence'}
          {' · '}{textValue(asNode(row.definition).bindings.chain_policy) === 'continuing' ? 'Continuing issuing authority required' : 'Authority assessed at issuance'}</p>}
        <p>{clauseSummary(asNode(row.definition).args[0], entries)}</p>
      </section>) : null}
      {evidence.next_offset !== null && <button type="button" className="button secondary" disabled={busy} onClick={() => void read(evidence.section, evidence.next_offset!, true)}>Next captured {evidence.section}</button>}
    </section>}
    {canSave && ['compliance', 'feasibility', 'decision'].includes(revision.definition.purpose) && <>
      <label className="field">Finding policy<select value={policy} disabled={busy} onChange={event => setPolicy(event.currentTarget.value as typeof policy)}>
        <option value="flag">Save with reviewable findings</option><option value="strict">Block unresolved or contradictory findings</option></select></label>
      <button type="button" className="button primary" disabled={busy || !subject} onClick={event => {
        if (event.currentTarget.form?.reportValidity()) actions.onSave({ op: 'record_rule_evaluation', revision_id: revision.id, subject_id: subject,
          ...(occurrence ? { occurrence_id: occurrence } : { tick: Number(tick) }), policy })
      }}>Save authority finding</button>
    </>}
    <button type="button" className="button secondary" disabled={busy} onClick={actions.onCancel}>Close</button>
  </form>
}
