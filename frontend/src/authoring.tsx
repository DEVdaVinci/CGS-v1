import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { ApiError, listWorlds, request, type SignedInSession, type World } from './api'

type Connection = {
  id: string; label: string; enabled: boolean; plan_enabled: boolean; spending_confirmed: boolean
  models: { id: string; label: string }[]
}
type ConnectionState = { connections: Connection[]; actions: { id: string; kind: string; state: string; error_code: string }[] }
type Workspace = { id: string; world_id: string | null; world_name: string; revision: number }
type Session = { id: string; workspace_id: string; title: string; revision: number; focus?: { kind: string; id: string; label: string } }
type Source = { id: string; label: string; kind: string; text: string; characters: number; digest: string; parent_id: string | null; lineage_kind: string }
type InterpretationTime = { domain: string; description: string; lower: number | null; upper: number | null; exact: number | null }
type Attribute = { field: string; value_kind: string; value: string | boolean | null; unit: string; polarity: string;
  commitment: string; qualifier: string; holder: string; time: InterpretationTime }
type Content = {
  title: string; description: string; commitment: string; holder: string
  qualifiers: string[]; classifications: string[]
  time: InterpretationTime; attributes?: Attribute[]
  links: { relation: string; target: string; role: string; qualifier: string }[]
  alternatives: string[]; reason: string
  basis?: string; confidence?: string
}
type Evidence = { source_id?: string; source_session_id?: string; source_label?: string; start?: number; end?: number; quote?: string; relation: string }
type Record = { id: string; kind: string; revision: number; payload: Content; evidence: Evidence[]; canonical_id: string | null; canonical_kind: string }
type Proposal = {
  id: string; record_id: string; kind: string; operation: string; payload: Content; original: Content
  decision: string; review_revision: number; group: string; dependencies: string[]; explicit_dependencies: string[]; evidence: Evidence[]
  before: Content | null
  routine_eligible: boolean
  polarity_review_required: boolean
  decision_history?: { revision: number; decision: string; reason: string; group: string | null; explicit_dependencies: string[] | null }[]
}
type ReviewStructure = { group: string; explicit_dependencies: string[] }
type RunUsage = {
  input_tokens: number; output_tokens: number; total_tokens: number
  provider_attempts?: number; cached_input_tokens?: number; reasoning_tokens?: number
}
type Run = {
  id: string; state: string; model: string; method: string; error_code: string; report: RecordReport
  created_at: string; source_ids: string[]
  regions: { ordinal: number; source_id: string | null; stage: string; start: number; end: number; completed_at: string | null }[]
  proposals?: Proposal[]; usage: RunUsage
}
type InterpretationFeedback = {
  route: string; trigger: string; resolution: string; requires_recheck?: boolean
  action?: 'resolved' | 'context_review' | 'author_clarification' | 'outside_source' | 'source_reread'
  reread_reading_ids?: string[]; reread_question?: string
  reread_reason?: 'none' | 'unexamined_extent' | 'recoverable_evidence' | 'new_context'
}
type RecordReport = {
  feedback?: InterpretationFeedback[]
  feedback_requested?: InterpretationFeedback[]
  previous_candidate_feedback?: InterpretationFeedback[]
  remaining_context_requests?: { reading_ids: string[]; reason: string }[]
  unresolved?: string[]; limitations?: string[]; unmapped_readings?: string[]
  coverage_status?: string
  audit_scope?: { extract_ordinal: number; audit: 'selected' | 'reused' | 'not_selected'; reasons: string[] }[]
  scope_history?: { mode: 'full' | 'incremental'; reason: string; selected: number; total: number; affected_targets: number }[]
  broader_mapping_reason?: string
  saved_identity_consolidations?: { from: string; to: string; target: string; reason: string; consolidated: boolean }[]
  candidate_revisions?: { target: string; fields: string[]; reason: string; reading_ids: string[] }[]
  existing_confirmations?: { target: string; kind: string; reason: string; reading_ids: string[]; evidence: Evidence[] }[]
  regions?: (Run['regions'][number] & { coverage: string; limits: string[]; unresolved: string[]; reading_count?: number; reused_from?: { run_id: string; ordinal: number } | null })[]
}
type SessionDetail = { session: Session; workspace: Workspace; sources: Source[]; runs: Run[]; records: Record[] }

const feedbackActionLabels: { [action in NonNullable<InterpretationFeedback['action']>]: string } = {
  resolved: 'Resolved during interpretation', context_review: 'Context review',
  author_clarification: 'Author clarification needed', outside_source: 'Evidence outside selected sources',
  source_reread: 'Source reread requested',
}
function FeedbackEntry({ feedback }: { feedback: InterpretationFeedback }) {
  const actionLabel = feedback.action ? feedbackActionLabels[feedback.action] :
    feedback.requires_recheck === false ? 'Resolved during interpretation' : ''
  return <p><strong>{feedback.route}</strong> {feedback.trigger} — {feedback.resolution}
    {actionLabel && ` · ${actionLabel}`}
    {feedback.action === 'source_reread' && feedback.reread_question && <> · Reread question — {feedback.reread_question}</>}
  </p>
}

function RunUsageSummary({ usage }: { usage: RunUsage }) {
  const labels = [`${usage.total_tokens.toLocaleString()} recorded tokens`]
  if (typeof usage.provider_attempts === 'number') labels.push(`${usage.provider_attempts.toLocaleString()} recorded provider calls`)
  if (typeof usage.cached_input_tokens === 'number') labels.push(`${usage.cached_input_tokens.toLocaleString()} reported cached input tokens`)
  if (typeof usage.reasoning_tokens === 'number') labels.push(`${usage.reasoning_tokens.toLocaleString()} reported reasoning tokens`)
  return <span className="muted">{labels.join(' · ')}</span>
}

function AuditSummary({ scope }: { scope: NonNullable<RecordReport['audit_scope']> }) {
  const selected = scope.filter(row => row.audit === 'selected').length
  const reused = scope.filter(row => row.audit === 'reused').length
  const omitted = scope.filter(row => row.audit === 'not_selected').length
  return <p className="muted"><strong>Independent audit scope</strong> · {selected} selected · {reused} reused · {omitted} not selected.
    {' '}Windows without a selected or reused independent audit retain their extraction-reported coverage.</p>
}

function MappingHistory({ history }: { history: NonNullable<RecordReport['scope_history']> }) {
  return <div><h4>Mapping scope by pass</h4><ol>{history.map((pass, index) => <li key={index}>
    {pass.mode === 'incremental' ? 'Incremental mapping' : 'Full mapping'} · {pass.selected.toLocaleString()} of {pass.total.toLocaleString()} readings selected
    {pass.affected_targets > 0 && ` · ${pass.affected_targets.toLocaleString()} earlier candidates affected`}
    {pass.reason && ` · ${pass.reason.replaceAll('_', ' ')}`}
  </li>)}</ol></div>
}

function reportReason(reason: string, labels: [string, string][]) {
  return labels.sort(([left], [right]) => right.length - left.length)
    .reduce((text, [id, label]) => {
      if (!id) return text
      const escaped = id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      return text.replace(new RegExp(`(?<![\\w-])${escaped}(?![\\w-])`, 'g'), () => label)
    }, reason)
}

function CandidateChanges({ report, records, candidates }: { report: RecordReport; records: Record[]; candidates: Map<string, string> }) {
  const consolidations = report.saved_identity_consolidations || []
  const revisions = report.candidate_revisions || []
  const savedNames = new Map(records.map(record => [record.id, record.payload.title]))
  const combined = consolidations.filter(item => item.consolidated).length
  return <>
    {consolidations.length > 0 && <details><summary>Saved identity updates · {combined} combined · {consolidations.length - combined} held separately</summary>
      <ul>{consolidations.map((item, index) => {
        const title = savedNames.get(item.target) || 'Saved record'
        return <li key={index}><strong>{title}</strong> · {item.consolidated ? 'Combined candidates for review' : 'Held separately for review'}
          {' — '}{reportReason(item.reason, [[item.target, title], [item.from, 'earlier candidate'], [item.to, 'later candidate']])}</li>
      })}</ul>
    </details>}
    {revisions.length > 0 && <details><summary>Candidate revisions ({revisions.length})</summary>
      <ul>{revisions.map((item, index) => {
        const title = savedNames.get(item.target) || candidates.get(item.target) || 'Candidate'
        const fields = item.fields.map(field => field === 'requires' ? 'prerequisites' : field.replaceAll('_', ' '))
        return <li key={index}><strong>{title}</strong> · Changed fields — {fields.join(', ')}
          {' · '}{item.reading_ids.length} supporting readings · {reportReason(item.reason, [[item.target, title], ...item.reading_ids.map(id => [id, 'referenced reading'] as [string, string])])}</li>
      })}</ul>
    </details>}
  </>
}

function ExistingRecordReferences({ confirmations, records, sources }: {
  confirmations: NonNullable<RecordReport['existing_confirmations']>; records: Record[]; sources: Source[]
}) {
  const savedNames = new Map(records.map(record => [record.id, record.payload.title]))
  return <details><summary>Existing record references ({confirmations.length})</summary>
    <p className="muted">These grounded references remain interpretation evidence for existing saved records.</p>
    <ul>{confirmations.map((item, index) => {
      const title = savedNames.get(item.target) || 'Saved record'
      return <li key={index}><strong>{title}</strong> · {item.kind.replaceAll('_', ' ')}
        <p>{reportReason(item.reason, [[item.target, title], ...item.reading_ids.map(id => [id, 'referenced reading'] as [string, string])])}</p>
        <EvidenceList evidence={item.evidence} sources={sources} hideRawSourceId />
      </li>
    })}</ul>
  </details>
}

const reviewPageSize = 12
const reviewDecisionOptions = [
  ['all', 'All decisions'], ['pending', 'Pending'], ['accept', 'Accepted'], ['open', 'Kept open'],
  ['defer', 'Deferred'], ['reject', 'Rejected'], ['saved', 'Saved'],
  ['included', 'Included in this save'], ['excluded', 'Excluded from this save'],
] as const
const reviewRiskOptions = [
  ['all', 'All review requirements'], ['individual', 'Individual review needed'],
  ['routine', 'Routine review eligible'], ['polarity', 'Polarity check required'],
  ['joint', 'Joint group or prerequisite'],
] as const

function reviewDecisionMatches(proposal: Proposal, decision: string, excluded: Set<string>) {
  if (decision === 'all') return true
  if (decision === 'included' || decision === 'excluded') {
    return ['accept', 'open'].includes(proposal.decision) && excluded.has(proposal.id) === (decision === 'excluded')
  }
  return proposal.decision === decision
}

function reviewRiskMatches(proposal: Proposal, risk: string) {
  switch (risk) {
    case 'individual': return proposal.decision === 'pending' && !proposal.routine_eligible
    case 'routine': return proposal.routine_eligible
    case 'polarity': return proposal.decision !== 'saved' && proposal.polarity_review_required
    case 'joint': return Boolean(proposal.group || proposal.dependencies.length)
    default: return true
  }
}

const ROOT = '/authoring'
const usageUrl = 'https://chatgpt.com/settings/usage'

function failure(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'AUTHORING_CHANGED') return 'The source, proposal, permissions or saved project changed. Reload and review the current version.'
    if (error.code === 'PLAN_NOT_READY') return 'Connect an eligible ChatGPT plan and confirm your usage settings.'
    if (error.code === 'KEY_REUSED') return 'This request already has a different result. Reload before retrying.'
    return error.fieldErrors?.map(item => item.message).join(' ') || error.code.replaceAll('_', ' ').toLowerCase()
  }
  return 'CGS could not complete this action. Reopen the session and check its current state.'
}

function post<T>(path: string, account: SignedInSession, body: unknown, key?: string) {
  return request<T>(ROOT + path, { method: 'POST', headers: {
    'Content-Type': 'application/json', 'X-CSRFToken': account.csrf_token, ...(key ? { 'Idempotency-Key': key } : {}),
  }, body: JSON.stringify(body) })
}

function ConnectionPanel({ account, value, refreshed, report }: {
  account: SignedInSession; value: ConnectionState; refreshed: () => Promise<void>; report: (error: unknown) => void
}) {
  const [busy, setBusy] = useState(false)
  const [confirmed, setConfirmed] = useState<string[]>([])
  async function connect(connection_id?: string) {
    setBusy(true)
    try {
      const result = await post<{ url: string }>('/connections/connect', account, connection_id ? { connection_id } : {})
      window.location.assign(result.url)
    } catch (error) { report(error); setBusy(false) }
  }
  async function change(id: string, operation: string) {
    setBusy(true)
    try {
      await post('/connections/' + id, account, operation === 'confirm_usage' ? { operation, confirmed: true } : { operation })
      await refreshed()
    } catch (error) { report(error) } finally { setBusy(false) }
  }
  return <section className="authoring-panel" aria-labelledby="connection-heading">
    <div className="authoring-heading"><div><h2 id="connection-heading">AI connection</h2>
      <p className="muted">Eligible requests use your ChatGPT plan. <a href={usageUrl} target="_blank" rel="noreferrer">Manage usage</a></p></div>
      <button className="button secondary" disabled={busy} onClick={() => void connect()}>Continue with ChatGPT</button></div>
    {value.connections.map(connection => <div className="authoring-row" key={connection.id}>
      <div><strong>{connection.label}</strong> <span className="muted">{connection.enabled && connection.plan_enabled ? 'Using ChatGPT plan' : 'Connection inactive'}</span>
        {connection.enabled && connection.plan_enabled && !connection.spending_confirmed &&
          <div><p className="muted">In ChatGPT Usage, disable app credit use or set the CGS app limit below 100%. Check that automatic credit purchases cannot be triggered by CGS.</p><label><input type="checkbox" checked={confirmed.includes(connection.id)}
            onChange={e => setConfirmed(old => e.target.checked ? [...old, connection.id] : old.filter(id => id !== connection.id))} />
            I checked ChatGPT usage settings. This app cannot use purchased credits or cause automatic purchases.</label>
            <button type="button" className="button secondary" disabled={busy || !confirmed.includes(connection.id)}
              onClick={() => void change(connection.id, 'confirm_usage')}>Confirm usage settings</button></div>}
        {connection.enabled && connection.plan_enabled && <p className="muted">{connection.models.length} available models</p>}
      </div><div className="authoring-actions">
        {connection.enabled && connection.plan_enabled && <button className="button secondary" disabled={busy} onClick={() => void change(connection.id, 'catalog')}>Refresh models</button>}
        <button className="button secondary" disabled={busy} onClick={() => void connect(connection.id)}>Reconnect</button>
        <button className="button secondary" disabled={busy} onClick={() => void change(connection.id, 'disconnect')}>{connection.enabled ? 'Disconnect' : 'Remove connection credentials'}</button>
      </div>
    </div>)}
    {value.actions.slice(0, 3).map(action => <p key={action.id} role="status" className="muted">
      {action.kind === 'exchange' ? 'Sign-in' : action.kind === 'catalog' ? 'Model catalog' : 'Disconnect'} · {action.state}
      {action.error_code && ' · ' + action.error_code.replaceAll('_', ' ')}
    </p>)}
  </section>
}

const linkRelations = ['participant','performer','place','subject','object','holder','source','includes','depicts','mentions','reveals',
  'before','after','overlaps','depends_on','supports','qualifies','opposes','supersedes','alternative_to','member_of','related_to',
  'causes','enables','prevents','assigned_to','part_of','perspective','aims_at','other']
const commitments = ['asserted', 'tentative', 'conditional', 'hypothetical', 'disputed', 'open', 'reported', 'desired', 'predicted', 'superseded']
const unknownTime = (): InterpretationTime => ({ domain: 'unknown', description: '', lower: null, upper: null, exact: null })

function AttributeValues({ attributes }: { attributes?: Attribute[] }) {
  if (!attributes?.length) return null
  return <ul>{attributes.map((attribute, index) => <li key={index}><strong>{attribute.field}</strong> · {attribute.value_kind === 'unknown' ? 'Unknown' : String(attribute.value)}{attribute.unit && ' ' + attribute.unit}
    {' · ' + (attribute.polarity === 'denied' ? 'stated value denied' : attribute.polarity === 'affirmed' ? 'stated value affirmed' : 'polarity unknown') + ' · ' + attribute.commitment}{attribute.holder && ' · ' + attribute.holder}{attribute.qualifier && ' · ' + attribute.qualifier}
    {attribute.time.description && ' · ' + attribute.time.description}
    {attribute.time.exact !== null ? ' · ' + attribute.time.domain + ' ' + attribute.time.exact : attribute.time.lower !== null || attribute.time.upper !== null ? ` · ${attribute.time.domain} ${attribute.time.lower ?? '?'}–${attribute.time.upper ?? '?'}` : ''}
  </li>)}</ul>
}

function AttributeFields({ attributes, change }: { attributes: Attribute[]; change: (attributes: Attribute[]) => void }) {
  function update(index: number, patch: Partial<Attribute>) {
    change(attributes.map((attribute, i) => i === index ? { ...attribute, ...patch } : attribute))
  }
  return <details><summary>Structured attributes ({attributes.length})</summary>
    <p className="muted">Polarity affirms or denies the stated property and value. A true value with denied polarity means the predicate does not hold. Affirmed zero means zero; denied zero excludes zero.</p>
    {attributes.map((attribute, index) => <div key={index} className="authoring-fields authoring-proposal">
      <label className="field">Property or predicate<input required maxLength={150} value={attribute.field} onChange={e => update(index, { field: e.target.value })} /></label>
      <label className="field">Value type<select value={attribute.value_kind} onChange={e => update(index, { value_kind: e.target.value, value: e.target.value === 'unknown' ? null : e.target.value === 'boolean' ? false : '' })}>
        {['text','decimal','boolean','unknown'].map(kind => <option key={kind}>{kind}</option>)}</select></label>
      {attribute.value_kind === 'boolean' ? <label className="field">Value<select value={String(attribute.value)} onChange={e => update(index, { value: e.target.value === 'true' })}><option>true</option><option>false</option></select></label> :
        attribute.value_kind !== 'unknown' && <label className="field">Value<input required value={String(attribute.value ?? '')} onChange={e => update(index, { value: e.target.value })} /></label>}
      <label className="field">Unit<input value={attribute.unit} onChange={e => update(index, { unit: e.target.value })} /></label>
      <label className="field">Polarity<select value={attribute.polarity} onChange={e => update(index, { polarity: e.target.value })}>{['affirmed','denied','unknown'].map(v => <option key={v}>{v}</option>)}</select></label>
      <label className="field">Attribute commitment<select value={attribute.commitment} onChange={e => update(index, { commitment: e.target.value })}>{commitments.map(v => <option key={v}>{v}</option>)}</select></label>
      <label className="field">Attribute holder<input value={attribute.holder} onChange={e => update(index, { holder: e.target.value })} /></label>
      <label className="field">Qualification<input value={attribute.qualifier} onChange={e => update(index, { qualifier: e.target.value })} /></label>
      <label className="field">Attribute time / order<select value={attribute.time.domain} onChange={e => update(index, { time: { ...attribute.time, domain: e.target.value } })}>{['unknown','world','presentation'].map(v => <option key={v}>{v}</option>)}</select></label>
      <label className="field">Attribute time description<input value={attribute.time.description} onChange={e => update(index, { time: { ...attribute.time, description: e.target.value } })} /></label>
      <div className="authoring-actions">{(['lower','upper','exact'] as const).map(field => <label key={field} className="field">Attribute {field}<input type="number" value={attribute.time[field] ?? ''} onChange={e => update(index, { time: { ...attribute.time, [field]: e.target.value ? Number(e.target.value) : null } })} /></label>)}</div>
      <button type="button" className="button secondary" onClick={() => change(attributes.filter((_, i) => i !== index))}>Remove attribute</button>
    </div>)}
    <button type="button" className="button secondary" onClick={() => change([...attributes, { field: '', value_kind: 'unknown', value: null, unit: '', polarity: 'unknown', commitment: 'open', qualifier: '', holder: '', time: unknownTime() }])}>Add attribute</button>
  </details>
}

function ContentFields({ value, setValue, names }: { value: Content; setValue: (value: Content) => void; names: Map<string, string> }) {
  function changeLink(index: number, change: Partial<Content['links'][number]>) {
    setValue({ ...value, links: value.links.map((link, i) => i === index ? { ...link, ...change } : link) })
  }
  return <div className="authoring-fields">
    <label className="field">Title<input value={value.title} maxLength={150} onChange={e => setValue({ ...value, title: e.target.value })} /></label>
    <label className="field">Description<textarea rows={4} value={value.description} onChange={e => setValue({ ...value, description: e.target.value })} /></label>
    <label className="field">Commitment<select value={value.commitment} onChange={e => setValue({ ...value, commitment: e.target.value })}>
      {commitments.map(s => <option key={s}>{s}</option>)}
    </select></label>
    <label className="field">Holder / viewpoint<input value={value.holder} onChange={e => setValue({ ...value, holder: e.target.value })} /></label>
    <label className="field">Basis<select value={value.basis || 'unknown'} onChange={e => setValue({ ...value, basis: e.target.value })}>
      {['expressed','contextual','necessary','defeasible','speculative','unknown'].map(v => <option key={v}>{v}</option>)}</select></label>
    <label className="field">Interpretation confidence<select value={value.confidence || 'unknown'} onChange={e => setValue({ ...value, confidence: e.target.value })}>
      {['strong','mixed','weak','unknown'].map(v => <option key={v}>{v}</option>)}</select></label>
    <label className="field">Qualifiers (one per line)<textarea rows={3} value={value.qualifiers.join('\n')}
      onChange={e => setValue({ ...value, qualifiers: e.target.value.split('\n') })} /></label>
    <label className="field">Classifications (one per line)<textarea rows={2} value={value.classifications.join('\n')}
      onChange={e => setValue({ ...value, classifications: e.target.value.split('\n') })} /></label>
    <AttributeFields attributes={value.attributes || []} change={attributes => setValue({ ...value, attributes })} />
    <label className="field">Time / order<select value={value.time.domain}
      onChange={e => setValue({ ...value, time: { ...value.time, domain: e.target.value } })}>
      <option value="unknown">Unknown</option><option value="world">World time</option><option value="presentation">Presentation order</option></select></label>
    <label className="field">Time description<input value={value.time.description} onChange={e => setValue({ ...value, time: { ...value.time, description: e.target.value } })} /></label>
    <div className="authoring-actions">{(['lower', 'upper', 'exact'] as const).map(field => <label key={field} className="field">{field}
      <input type="number" value={value.time[field] ?? ''} onChange={e => setValue({ ...value, time: { ...value.time, [field]: e.target.value ? Number(e.target.value) : null } })} />
    </label>)}</div>
    <label className="field">Alternatives (one per line)<textarea rows={3} value={value.alternatives.join('\n')}
      onChange={e => setValue({ ...value, alternatives: e.target.value.split('\n') })} /></label>
    <h4>Links</h4>
    {value.links.map((link, index) => <div className="authoring-row" key={index}>
      <label className="field">Relationship<select value={link.relation} onChange={e => changeLink(index, { relation: e.target.value })}>
        {linkRelations.map(r => <option key={r} value={r}>{r.replaceAll('_', ' ')}</option>)}</select></label>
      <label className="field">Target<select value={link.target} onChange={e => changeLink(index, { target: e.target.value })}>
        {!names.has(link.target) && <option value={link.target}>Unresolved {link.target}</option>}
        {Array.from(names.entries()).map(([id, title]) => <option key={id} value={id}>{title}</option>)}</select></label>
      <label className="field">Role<input value={link.role} onChange={e => changeLink(index, { role: e.target.value })} /></label>
      <label className="field">Qualifier<input value={link.qualifier} onChange={e => changeLink(index, { qualifier: e.target.value })} /></label>
      <button type="button" className="button secondary" onClick={() => setValue({ ...value, links: value.links.filter((_, i) => i !== index) })}>Remove link</button>
    </div>)}
    <button type="button" className="button secondary" disabled={!names.size} onClick={() => {
      const target = names.keys().next().value
      if (target) setValue({ ...value, links: [...value.links, { target, relation: 'related_to', role: '', qualifier: '' }] })
    }}>Add link</button>
  </div>
}

function EvidenceList({ evidence, sources, hideRawSourceId = false }: { evidence: Evidence[]; sources: Source[]; hideRawSourceId?: boolean }) {
  return <details><summary>Evidence ({evidence.length})</summary>{evidence.map((item, i) =>
    <blockquote key={i}><strong>{sources.find(s => s.id === item.source_id)?.label || item.source_label ||
      (item.source_id ? (hideRawSourceId ? 'Source passage' : item.source_id) : 'Author action')}</strong>
      {' · ' + item.relation}{item.start !== undefined && <span className="muted"> · Characters {item.start}–{item.end}</span>}
      {item.quote && <p>{item.quote}</p>}{item.source_session_id && item.source_id && <a href={'/authoring/?session=' + item.source_session_id + '&source=' + item.source_id + '&start=' + (item.start ?? '') + '&end=' + (item.end ?? '')}>Open original passage</a>}</blockquote>)}</details>
}

function SourcePassage({ source, focused, start, end }: { source: Source; focused: boolean; start: string | null; end: string | null }) {
  if (!focused || !start || !end || !/^\d+$/.test(start) || !/^\d+$/.test(end)) return <p className="authoring-prose">{source.text}</p>
  const characters = Array.from(source.text)
  const first = Number(start), last = Number(end)
  if (first >= last || last > characters.length) return <p className="authoring-prose">{source.text}</p>
  return <p className="authoring-prose">{characters.slice(0, first).join('')}<mark id="source-passage">{characters.slice(first, last).join('')}</mark>{characters.slice(last).join('')}</p>
}

const manualKinds = ['person','organism','species','group','organization','culture','institution','polity','place','territory',
  'item','resource','ability','rule','definition','role','event','state','relationship','claim','observation','belief','motive','goal',
  'work','season','episode','volume','chapter','scene','placement','arc','thread','dialogue','theme','audience','direction','question','alternative','note']

function blankContent(): Content {
  return { title: '', description: '', commitment: 'open', holder: '', basis: 'expressed', confidence: 'unknown',
    qualifiers: [], classifications: [], attributes: [], time: unknownTime(),
    links: [], alternatives: [], reason: '' }
}

function ManualRecord({ names, busy, create }: { names: Map<string, string>; busy: boolean; create: (kind: string, value: Content) => Promise<boolean> }) {
  const [kind, setKind] = useState('note')
  const [value, setValue] = useState(blankContent)
  const [saving, setSaving] = useState(false)
  return <details className="authoring-proposal"><summary>Add material manually</summary>
    <p className="muted">Create a draft record directly, with your authorship recorded in its evidence.</p>
    <form onSubmit={event => {
      event.preventDefault(); setSaving(true)
      void create(kind, { ...value, qualifiers: value.qualifiers.filter(Boolean), classifications: value.classifications.filter(Boolean), alternatives: value.alternatives.filter(Boolean) })
        .then(saved => { if (saved) setValue(blankContent()) }).finally(() => setSaving(false))
    }}>
      <label className="field">Material kind<select value={kind} onChange={event => setKind(event.target.value)}>
        {manualKinds.map(k => <option key={k}>{k}</option>)}</select></label>
      <ContentFields value={value} setValue={setValue} names={names} />
      <button className="button primary" disabled={saving || busy || !value.title.trim() || !value.description.trim()}>Create draft record</button>
    </form>
  </details>
}

function ProposalCard({ proposal, sources, names, candidateNames, decide, working }: {
  proposal: Proposal; sources: Source[]; names: Map<string, string>; candidateNames: Map<string, string>; working: boolean
  decide: (proposal: Proposal, decision: string, content?: Content, structure?: ReviewStructure, confirmPolarity?: boolean) => Promise<boolean>
}) {
  const [editing, setEditing] = useState(false)
  const [content, setContent] = useState(proposal.payload)
  const [group, setGroup] = useState(proposal.group)
  const [requires, setRequires] = useState(proposal.explicit_dependencies)
  const [nextRequirement, setNextRequirement] = useState('')
  const [confirmPolarity, setConfirmPolarity] = useState(false)
  function resetEdit() { setContent(proposal.payload); setGroup(proposal.group); setRequires(proposal.explicit_dependencies); setNextRequirement(''); setConfirmPolarity(false) }
  useEffect(resetEdit, [proposal.review_revision])
  const chosen = proposal.decision === 'saved'
  return <article className="authoring-proposal">
    <div className="authoring-heading"><div><span className="muted">{proposal.kind.replaceAll('_', ' ')} · {proposal.operation}</span>
      <h3>{proposal.payload.title}</h3></div><span className={'authoring-status status-' + proposal.decision}>{proposal.decision}</span></div>
    <p className="authoring-prose">{proposal.payload.description}</p>
    <p className="muted">{proposal.payload.commitment}{proposal.payload.holder && ' · ' + proposal.payload.holder}
      {' · ' + (proposal.payload.basis || 'unknown basis') + ' · ' + (proposal.payload.confidence || 'unknown') + ' confidence'}
      {proposal.payload.time.description && ' · ' + proposal.payload.time.description}</p>
    {proposal.payload.reason && <p>{proposal.payload.reason}</p>}
    {proposal.before && <details><summary>Existing saved values</summary><strong>{proposal.before.title}</strong><p>{proposal.before.description}</p>
      <p>{proposal.before.commitment} · {proposal.before.time.description}</p></details>}
    {proposal.payload.qualifiers.length > 0 && <ul>{proposal.payload.qualifiers.map((q, i) => <li key={i}>{q}</li>)}</ul>}
    {proposal.payload.classifications.length > 0 && <p className="muted">Classifications · {proposal.payload.classifications.join(' · ')}</p>}
    <AttributeValues attributes={proposal.payload.attributes} />
    {proposal.polarity_review_required && !chosen && <div className="authoring-fields"><p className="error-message">A property has false or zero together with denied polarity. Check its original evidence. These combinations can reverse or obscure the intended meaning.</p>
      {!editing && <label className="authoring-check"><input type="checkbox" checked={confirmPolarity} onChange={e => setConfirmPolarity(e.target.checked)} />I reviewed the evidence and confirm the stated property and denial mean what I intend.</label>}</div>}
    {proposal.payload.alternatives.length > 0 && <><strong>Alternatives</strong><ul>{proposal.payload.alternatives.map((q, i) => <li key={i}>{q}</li>)}</ul></>}
    {proposal.payload.links.length > 0 && <ul>{proposal.payload.links.map((l, i) => <li key={i}>{l.relation.replaceAll('_', ' ')} → {names.get(l.target) || l.target}{l.role && ' · ' + l.role}{l.qualifier && ' · ' + l.qualifier}</li>)}</ul>}
    {(proposal.group || proposal.dependencies.length > 0) && <p className="muted">
      {proposal.group && <>Joint group {proposal.group}. </>}{proposal.dependencies.length > 0 && <>Requires {proposal.dependencies.map(id => names.get(id) || id).join(', ')}.</>}</p>}
    <EvidenceList evidence={proposal.evidence} sources={sources} />
    {JSON.stringify(proposal.original) !== JSON.stringify(proposal.payload) && <details><summary>Original proposal</summary><p>{proposal.original.title}</p><p>{proposal.original.description}</p></details>}
    {!!proposal.decision_history?.length && <details><summary>Review history</summary><ul>{proposal.decision_history.map(d => <li key={d.revision}>Revision {d.revision} · {d.decision} · {d.reason.replaceAll('_', ' ')}
      {d.group && ' · Joint group ' + d.group}{!!d.explicit_dependencies?.length && ' · Prerequisites ' + d.explicit_dependencies.map(id => names.get(id) || id).join(', ')}</li>)}</ul></details>}
    {editing && <><ContentFields value={content} setValue={setContent} names={names} />
      <label className="field">Joint review group (leave blank for separate review)<input value={group} maxLength={100} onChange={e => setGroup(e.target.value)} /></label>
      <h4>Explicit prerequisites</h4><p className="muted">Required linked identities are also checked automatically from the links above.</p>
      {requires.map(id => <div className="authoring-actions" key={id}><span>{names.get(id) || id}</span><button className="button secondary" onClick={() => setRequires(old => old.filter(v => v !== id))}>Remove prerequisite</button></div>)}
      <div className="authoring-actions"><label className="field">Add prerequisite<select value={nextRequirement} onChange={e => setNextRequirement(e.target.value)}><option value="">Choose a proposal</option>
        {[...candidateNames].filter(([id]) => id !== proposal.record_id && !requires.includes(id)).map(([id, title]) => <option key={id} value={id}>{title}</option>)}</select></label>
        <button className="button secondary" disabled={!nextRequirement} onClick={() => { setRequires(old => [...old, nextRequirement]); setNextRequirement('') }}>Add prerequisite</button></div>
      <button className="button primary" disabled={working} onClick={() => void decide(proposal, 'pending', {
        ...content, qualifiers: content.qualifiers.filter(Boolean), classifications: content.classifications.filter(Boolean), alternatives: content.alternatives.filter(Boolean),
      }, { group, explicit_dependencies: requires }).then(saved => { if (saved) setEditing(false) })}>Apply correction for review</button></>}
    {!chosen && <div className="authoring-actions">
      <button className="button primary" disabled={working || editing || proposal.polarity_review_required && !confirmPolarity} onClick={() => void decide(proposal, 'accept', undefined, undefined, confirmPolarity)}>Accept</button>
      <button className="button secondary" disabled={working || editing || proposal.polarity_review_required && !confirmPolarity} onClick={() => void decide(proposal, 'open', undefined, undefined, confirmPolarity)}>Keep open</button>
      <button className="button secondary" disabled={working || editing} onClick={() => void decide(proposal, 'defer')}>Defer</button>
      <button className="button secondary" disabled={working || editing} onClick={() => void decide(proposal, 'reject')}>Reject</button>
      <button className="button secondary" disabled={working} onClick={() => { resetEdit(); setEditing(!editing) }}>{editing ? 'Cancel edit' : 'Edit proposal'}</button>
    </div>}
  </article>
}

type RecordHistory = {
  record: Record; history: { revision: number; payload: Content; active: boolean; created_at: string; evidence: Evidence[] }[]
  reversal?: { payload: Content; active: boolean; conflicts: string[] }
}
type PublicationPreview = { digest: string; wiki_revision: number; items: {
  id: string; revision: number; kind: string; prior: unknown; mapped: unknown; retained_in_draft: unknown
}[] }

function PublicationValues({ value, names }: { value: unknown; names: Map<string, string> }) {
  if (value === null || value === undefined) return <span className="muted">Unknown</span>
  if (Array.isArray(value)) return value.length ? <ul>{value.map((item, index) => <li key={index}><PublicationValues value={item} names={names} /></li>)}</ul> : <span className="muted">None</span>
  if (typeof value === 'object') {
    const entries = Object.entries(value)
    return entries.length ? <dl className="authoring-publication-values">{entries.map(([field, item]) => <div key={field}>
      <dt>{({ tick: 'Exact world time', start_tick: 'Earliest time', end_tick: 'Latest time', date_precision: 'Date precision',
        linked_records: 'Linked draft records', participant_ids: 'Participants', performer_ids: 'Performers', place_ids: 'Places', target_ids: 'Targets' } as { [key: string]: string })[field] || field.replaceAll('_', ' ')}</dt>
      <dd><PublicationValues value={item} names={names} /></dd></div>)}</dl> : <span className="muted">None</span>
  }
  return <span>{typeof value === 'string' ? names.get(value) || value || 'None' : String(value)}</span>
}

function SavedCard({ account, record, workspace, sources, names, refresh, report }: {
  account: SignedInSession; record: Record; workspace: Workspace; sources: Source[]; names: Map<string, string>
  refresh: () => Promise<unknown>; report: (error: unknown) => void
}) {
  const [editing, setEditing] = useState(false)
  const [content, setContent] = useState(record.payload)
  const [history, setHistory] = useState<RecordHistory>()
  const [reverse, setReverse] = useState<number>()
  const [pending, setPending] = useState(false)
  const path = '/workspaces/' + workspace.id + '/records/' + record.id
  async function inspect(revision?: number) {
    setPending(true)
    try { setHistory(await request<RecordHistory>(ROOT + path + (revision !== undefined ? '?reverse=' + revision : ''))); setReverse(revision) }
    catch (err) { report(err) } finally { setPending(false) }
  }
  async function save(operation: string) {
    setPending(true)
    try {
      await post(path, account, { operation, expected_revision: record.revision, ...(operation === 'edit' ?
        { payload: { ...content, qualifiers: content.qualifiers.filter(Boolean), classifications: content.classifications.filter(Boolean), alternatives: content.alternatives.filter(Boolean) } } :
        { target_revision: reverse }) }, crypto.randomUUID())
      setEditing(false); setHistory(undefined); setReverse(undefined); await refresh()
    } catch (err) { report(err) } finally { setPending(false) }
  }
  return <article className="authoring-proposal" id={'saved-' + record.id}>
    <span className="muted">{record.kind} · revision {record.revision}</span><h3>{record.payload.title}</h3>
    <p className="authoring-prose">{record.payload.description}</p><p>{record.payload.commitment}</p>
    {record.payload.classifications.length > 0 && <p className="muted">Classifications · {record.payload.classifications.join(' · ')}</p>}
    {record.payload.qualifiers.length > 0 && <ul>{record.payload.qualifiers.map((q, i) => <li key={i}>{q}</li>)}</ul>}
    <AttributeValues attributes={record.payload.attributes} />
    {record.payload.links.length > 0 && <ul>{record.payload.links.map((l, i) => <li key={i}>{l.relation} → <a href={'#saved-' + l.target}>{names.get(l.target) || l.target}</a></li>)}</ul>}
    <EvidenceList evidence={record.evidence} sources={sources} />
    <div className="authoring-actions">
      <button className="button secondary" disabled={pending} onClick={() => { setEditing(!editing); setContent(record.payload) }}>{editing ? 'Cancel edit' : 'Edit saved record'}</button>
      <button className="button secondary" disabled={pending} onClick={() => history ? setHistory(undefined) : void inspect()}>History</button>
    </div>
    {editing && <><ContentFields value={content} setValue={setContent} names={names} /><button className="button primary" disabled={pending} onClick={() => void save('edit')}>Save correction</button></>}
    {history && <section><h4>Saved revisions</h4>{history.history.map(r => <div className="authoring-row" key={r.revision}><div>
      <strong>Revision {r.revision}</strong><p>{r.payload.title} · {r.active ? 'Active' : 'Retired'}</p><p>{r.payload.description}</p></div>
      <button className="button secondary" disabled={pending} onClick={() => void inspect(r.revision)}>Preview reversal</button></div>)}
      {history.reversal && <div className="notice"><strong>Proposed reversal of revision {reverse}</strong><p>{history.reversal.payload.title} · {history.reversal.active ? 'Active' : 'Retired'}</p>
        <p>{history.reversal.payload.description}</p>{history.reversal.conflicts.length > 0 && <p>Conflicts: {history.reversal.conflicts.join(', ')}</p>}
        <button className="button primary" disabled={pending || history.reversal.conflicts.length > 0} onClick={() => void save('reverse')}>Apply this reversal</button></div>}
    </section>}
    {record.canonical_id && workspace.world_id && <a href={'/worlds/' + workspace.world_id + '/wiki/?' +
      (record.canonical_kind === 'event' ? 'section=timeline&event=' : 'entry=') + record.canonical_id}>Open Wiki record</a>}
  </article>
}

const storyKinds = new Set(['work','season','episode','volume','chapter','scene','placement','arc','thread','dialogue','theme','audience','direction'])
function PlanningOutline({ records }: { records: Record[] }) {
  const units = records.filter(r => ['work','season','episode','volume','chapter','scene','placement'].includes(r.kind))
  const unitIds = new Set(units.map(r => r.id))
  const children = new Map<string, Set<string>>()
  const contained = new Set<string>()
  function edge(parent: string, child: string) {
    if (!unitIds.has(parent) || !unitIds.has(child)) return
    if (!children.has(parent)) children.set(parent, new Set())
    children.get(parent)?.add(child); contained.add(child)
  }
  for (const r of units) for (const link of r.payload.links) {
    if (link.relation === 'includes') edge(r.id, link.target)
    if (link.relation === 'part_of') edge(link.target, r.id)
  }
  const byId = new Map(units.map(r => [r.id, r]))
  function ordered(ids: string[]) {
    // Use explicit ordering constraints. A display fallback is alphabetical and
    // does not establish canonical or narrative order.
    const available = new Set(ids)
    const edges = new Map<string, Set<string>>()
    const indegree = new Map(ids.map(id => [id, 0]))
    for (const id of ids) for (const link of byId.get(id)?.payload.links || []) {
      if (!available.has(link.target) || !['before','after'].includes(link.relation)) continue
      const first = link.relation === 'before' ? id : link.target, second = link.relation === 'before' ? link.target : id
      if (!edges.has(first)) edges.set(first, new Set())
      if (!edges.get(first)?.has(second)) { edges.get(first)?.add(second); indegree.set(second, (indegree.get(second) || 0) + 1) }
    }
    const output: string[] = []
    while (output.length < ids.length) {
      const ready = ids.filter(id => available.has(id) && !indegree.get(id)).sort((a,b) => byId.get(a)!.payload.title.localeCompare(byId.get(b)!.payload.title))
      if (!ready.length) return [...output, ...ids.filter(id => available.has(id))]
      const id = ready[0]; output.push(id); available.delete(id)
      for (const target of edges.get(id) || []) indegree.set(target, (indegree.get(target) || 0) - 1)
    }
    return output
  }
  function branch(id: string, ancestors: Set<string>) {
    if (ancestors.has(id)) return null
    const record = byId.get(id)
    if (!record) return null
    const next = new Set([...ancestors, id])
    return <li key={id}><a href={'#saved-' + id}>{record.payload.title}</a> <span className="muted">· {record.kind} {record.payload.time.description}</span>
      {(children.get(id)?.size || 0) > 0 && <ul>{ordered(Array.from(children.get(id) || [])).map(child => branch(child, next))}</ul>}</li>
  }
  return <div className="authoring-panel"><h3>Work outline</h3>
    <p className="muted">Explicit placements and ordering are reflected here. Unordered units use alphabetical display order.</p>
    {units.length ? <ul>{ordered(units.filter(u => !contained.has(u.id)).map(u => u.id)).map(id => branch(id, new Set()))}</ul> : <p>No narrative units have been saved.</p>}
    <h3>Threads and intentions</h3><ul>{records.filter(r => ['arc','thread','theme','audience','direction','goal'].includes(r.kind)).map(r =>
      <li key={r.id}><a href={'#saved-' + r.id}>{r.payload.title}</a> · {r.payload.commitment}</li>)}</ul>
  </div>
}

export function Authoring({ account, onAuthError }: { account: SignedInSession; onAuthError: (error: unknown) => boolean }) {
  const query = new URLSearchParams(window.location.search)
  const [connections, setConnections] = useState<ConnectionState>({ connections: [], actions: [] })
  const [sessions, setSessions] = useState<Session[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [worlds, setWorlds] = useState<World[]>([])
  const [sessionId, setSessionId] = useState(query.get('session') || '')
  const [worldId, setWorldId] = useState(query.get('world') || '')
  const [title, setTitle] = useState('')
  const [detail, setDetail] = useState<SessionDetail>()
  const [runId, setRunId] = useState('')
  const [run, setRun] = useState<Run>()
  const [sourceText, setSourceText] = useState('')
  const [sourceLabel, setSourceLabel] = useState('Transcript')
  const [sourceKind, setSourceKind] = useState('transcript')
  const [originalBase64, setOriginalBase64] = useState<string>()
  const [sourceParent, setSourceParent] = useState('')
  const [lineageKind, setLineageKind] = useState('revision')
  const [sourceStart, setSourceStart] = useState('')
  const [sourceEnd, setSourceEnd] = useState('')
  const [selectedSources, setSelectedSources] = useState<string[]>([])
  const [connectionId, setConnectionId] = useState('')
  const [model, setModel] = useState('')
  const [method, setMethod] = useState('selective')
  const [includeWorkspace, setIncludeWorkspace] = useState(true)
  const [includeWiki, setIncludeWiki] = useState(false)
  const [reuseReads, setReuseReads] = useState(false)
  const [allow, setAllow] = useState(false)
  const [tab, setTab] = useState<'review' | 'source' | 'saved'>('source')
  const [filter, setFilter] = useState('')
  const [reviewFilter, setReviewFilter] = useState('')
  const [reviewDecision, setReviewDecision] = useState('all')
  const [reviewKind, setReviewKind] = useState('all')
  const [reviewRisk, setReviewRisk] = useState('all')
  const [reviewPage, setReviewPage] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [excluded, setExcluded] = useState<string[]>([])
  const [publishSelected, setPublishSelected] = useState<string[]>([])
  const [reuseSelected, setReuseSelected] = useState<string[]>([])
  const [publication, setPublication] = useState<PublicationPreview>()
  const [facet, setFacet] = useState<'all' | 'world' | 'story' | 'open'>('all')

  const report = useCallback((err: unknown) => { if (!onAuthError(err)) setError(failure(err)) }, [onAuthError])
  const reloadConnections = useCallback(async () => {
    setConnections(await request<ConnectionState>(ROOT + '/connections'))
  }, [])
  const reloadList = useCallback(async () => {
    const value = await request<{ sessions: Session[]; workspaces: Workspace[] }>(ROOT + '/sessions')
    setSessions(value.sessions); setWorkspaces(value.workspaces)
  }, [])
  const reloadSession = useCallback(async (id: string) => {
    const value = await request<SessionDetail>(ROOT + '/sessions/' + id)
    setDetail(current => current?.session.id && current.session.id !== id ? current : value)
    return value
  }, [])
  const reloadRun = useCallback(async (sid: string, rid: string) => {
    const value = await request<Run>(ROOT + '/sessions/' + sid + '/runs/' + rid)
    setRun(current => current?.id && current.id !== rid ? current : value)
    return value
  }, [])
  useEffect(() => {
    void Promise.all([reloadConnections(), reloadList(), listWorlds().then(p => setWorlds(p.items))]).catch(report)
  }, [reloadConnections, reloadList, report])
  useEffect(() => {
    const timer = window.setInterval(() => void reloadConnections().catch(report), 3000)
    return () => window.clearInterval(timer)
  }, [reloadConnections, report])
  useEffect(() => {
    setDetail(undefined); setRun(undefined); setRunId(''); setSelectedSources([]); setAllow(false)
    setPublishSelected([]); setPublication(undefined); setReuseSelected([]); setReuseReads(false)
    if (!sessionId) return
    let active = true
    void request<SessionDetail>(ROOT + '/sessions/' + sessionId).then(value => {
      if (!active) return
      setDetail(value); setSelectedSources(value.sources.map(s => s.id))
      if (value.runs.length) { setRunId(value.runs[0].id); setTab(new URLSearchParams(window.location.search).has('source') ? 'source' : 'review') } else setTab('source')
    }, report)
    return () => { active = false }
  }, [sessionId, report])
  useEffect(() => {
    setExcluded([])
    setReviewFilter(''); setReviewDecision('all'); setReviewKind('all'); setReviewRisk('all'); setReviewPage(1)
  }, [sessionId, runId])
  useEffect(() => {
    setRun(undefined)
    if (!sessionId || !runId) return
    let active = true
    const tick = () => void request<Run>(ROOT + '/sessions/' + sessionId + '/runs/' + runId)
      .then(value => { if (active) setRun(value) }, err => { if (active) report(err) })
    tick()
    const timer = window.setInterval(tick, 2500)
    return () => { active = false; window.clearInterval(timer) }
  }, [sessionId, runId, report])

  function choose(id: string) {
    setSessionId(id)
    const url = new URL(window.location.href)
    url.search = id ? '?session=' + id : ''
    window.history.replaceState(null, '', url)
  }
  async function act(operation: () => Promise<void>) {
    if (busy) return false
    setBusy(true); setError(''); setNotice('')
    try { await operation(); return true } catch (err) { report(err); return false } finally { setBusy(false) }
  }
  function create(event: FormEvent) {
    event.preventDefault()
    void act(async () => {
      const focus = worldId === query.get('world') ? (query.get('entry') ? { entry: query.get('entry') } : query.get('event') ? { event: query.get('event') } : {}) : {}
      const value = await post<Session>('/sessions', account, { title, world_id: worldId || null, focus }, crypto.randomUUID())
      setTitle(''); await reloadList(); choose(value.id)
    })
  }
  function addSource(event: FormEvent) {
    event.preventDefault()
    void act(async () => {
      const saved = await post<Source>('/sessions/' + sessionId + '/sources', account,
        { label: sourceLabel, kind: sourceKind, text: sourceText, ...(originalBase64 ? { original_base64: originalBase64 } : {}),
          parent_id: sourceParent || null, lineage_kind: sourceParent ? lineageKind : 'independent',
          start_ms: sourceStart === '' ? null : Number(sourceStart), end_ms: sourceEnd === '' ? null : Number(sourceEnd) }, crypto.randomUUID())
      setSourceText(''); setOriginalBase64(undefined); setSourceParent(''); setSourceStart(''); setSourceEnd('')
      setSelectedSources(old => [...old, saved.id]); setAllow(false); await reloadSession(sessionId)
      setNotice('Source saved.')
    })
  }
  const connected = connections.connections.find(c => c.id === connectionId)
  const names = new Map([...(detail?.records || []).map(r => [r.id, r.payload.title] as const),
    ...(tab === 'review' ? run?.proposals || [] : []).map(p => [p.record_id, p.payload.title] as const)])
  const proposals = run?.proposals || []
  const candidateNames = new Map(proposals.map(row => [row.record_id, row.payload.title]))
  const accepted = proposals.filter(p => ['accept', 'open'].includes(p.decision))
  const routine = proposals.filter(p => p.routine_eligible)
  const excludedIds = new Set(excluded)
  const selected = accepted.filter(p => !excludedIds.has(p.id))
  const matches = ({ kind, payload }: { kind: string; payload: Content }, search = filter) => !search.trim() || [kind, payload.title, payload.description,
    payload.holder, ...payload.classifications, ...payload.qualifiers, ...payload.alternatives,
    ...payload.links.map(link => [link.relation, names.get(link.target) || link.target, link.role, link.qualifier].join(' ')),
    ...(payload.attributes || []).map(attribute => [attribute.field, attribute.value, attribute.unit, attribute.holder, attribute.qualifier].join(' '))]
    .join(' ').toLowerCase().includes(search.trim().toLowerCase())
  const reviewKindCounts = new Map<string, number>()
  for (const p of proposals) reviewKindCounts.set(p.kind, (reviewKindCounts.get(p.kind) || 0) + 1)
  const reviewKinds = [...reviewKindCounts.keys()].sort((a, b) => a.localeCompare(b))
  const matchingProposals = proposals.filter(p =>
    reviewDecisionMatches(p, reviewDecision, excludedIds) &&
    (reviewKind === 'all' || p.kind === reviewKind) &&
    reviewRiskMatches(p, reviewRisk) && matches(p, reviewFilter))
  const pageCount = Math.max(1, Math.ceil(matchingProposals.length / reviewPageSize))
  const currentPage = Math.min(reviewPage, pageCount)
  const pageStart = (currentPage - 1) * reviewPageSize
  const visibleProposals = matchingProposals.slice(pageStart, pageStart + reviewPageSize)
  useEffect(() => setReviewPage(page => Math.min(page, pageCount)), [pageCount])

  function resetReviewFilters() {
    setReviewFilter(''); setReviewDecision('all'); setReviewKind('all'); setReviewRisk('all'); setReviewPage(1)
  }

  function reviewNavigation(position: 'top' | 'bottom') {
    if (pageCount <= 1) return null
    return <nav className="authoring-review-navigation" aria-label={`Proposal pages (${position})`}>
      <button className="button secondary" disabled={currentPage === 1} onClick={() => changeReviewPage(currentPage - 1, position)}>Previous page</button>
      {position === 'top' ? <label className="field">Page<select value={currentPage} onChange={e => setReviewPage(Number(e.target.value))}>
        {Array.from({ length: pageCount }, (_, i) => <option key={i + 1} value={i + 1}>{i + 1} of {pageCount}</option>)}
      </select></label> : <span>Page {currentPage} of {pageCount}</span>}
      <button className="button secondary" disabled={currentPage === pageCount} onClick={() => changeReviewPage(currentPage + 1, position)}>Next page</button>
    </nav>
  }

  function changeReviewPage(page: number, position: 'top' | 'bottom') {
    setReviewPage(page)
    if (position === 'bottom') document.getElementById('authoring-review-results')?.focus()
  }
  async function decide(proposal: Proposal, decision: string, payload?: Content, structure?: ReviewStructure, confirmPolarity?: boolean) {
    return act(async () => {
      await post('/sessions/' + sessionId + '/runs/' + runId + '/proposals/' + proposal.id, account,
        { expected_revision: proposal.review_revision, decision, ...(payload ? { payload } : {}), ...structure, ...(confirmPolarity ? { confirm_polarity: true } : {}) })
      await reloadRun(sessionId, runId)
    })
  }
  return <div className="authoring">
    <div className="authoring-heading"><div><a href={detail?.workspace.world_id ? '/worlds/' + detail.workspace.world_id + '/' : '/'}>← Worlds</a>
      <h1>Automatic authoring</h1><p className="muted">Capture your ideas, review what CGS understands and save material to your project.</p></div></div>
    {error && <p className="error-message" role="alert">{error}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    {query.get('connection') === 'pending' && connections.actions.some(a => a.kind === 'exchange' && ['queued', 'running'].includes(a.state)) && <p className="notice">Sign-in returned. Waiting for the connection worker to validate your account.</p>}
    {query.get('connection') === 'invalid' && <p className="error-message">The sign-in could not be verified. Start a new connection.</p>}
    <ConnectionPanel account={account} value={connections} refreshed={reloadConnections} report={report} />
    <div className="authoring-layout">
      <aside className="authoring-panel">
        <h2>Sessions</h2><form onSubmit={create} className="authoring-fields">
          <label className="field">Project<select value={worldId} onChange={e => setWorldId(e.target.value)}><option value="">Personal inbox</option>
            {worlds.filter(w => w.role === 'owner' || w.role === 'editor' && w.capabilities.includes('edit_world')).map(w => <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
          <label className="field">Session name<input value={title} required maxLength={150} onChange={e => setTitle(e.target.value)} /></label>
          <button className="button primary" type="submit" disabled={busy || !title.trim()}>Capture ideas</button>
        </form>
        <ul className="authoring-session-list">{sessions.map(s => <li key={s.id}><button className={'button ' + (s.id === sessionId ? 'primary' : 'secondary')}
          onClick={() => choose(s.id)}>{s.title}<small>{workspaces.find(w => w.id === s.workspace_id)?.world_name}</small></button></li>)}</ul>
      </aside>
      <section className="authoring-main">
        {!detail && <div className="authoring-panel"><h2>Start a session</h2><p>Select a project or keep the material in your personal inbox.</p></div>}
        {detail && <>
          <div className="authoring-heading"><div><h2>{detail.session.title}</h2><p className="muted">{detail.workspace.world_name} · Revision {detail.workspace.revision}</p>
            {detail.session.focus?.id && <p className="muted">Browsing context · {detail.session.focus.label}</p>}</div></div>
          {!detail.workspace.world_id && <div className="authoring-actions"><label className="field">Assign to world<select value={worldId}
            onChange={e => setWorldId(e.target.value)}><option value="">Choose a world</option>{worlds.filter(w => w.role === 'owner' || w.role === 'editor' && w.capabilities.includes('edit_world')).map(w =>
              <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
            <button className="button secondary" disabled={busy || !worldId} onClick={() => void act(async () => {
              await post('/sessions/' + sessionId, account, { world_id: worldId }, crypto.randomUUID()); await reloadList(); await reloadSession(sessionId)
              setRunId(''); setRun(undefined); setTab('source')
            })}>Assign session</button></div>}
          <div className="authoring-actions" role="tablist" aria-label="Authoring workspace">
            {(['source', 'review', 'saved'] as const).map(t => <button key={t} role="tab" aria-selected={tab === t}
              className={'button ' + (tab === t ? 'primary' : 'secondary')} onClick={() => { setTab(t); if (t === 'saved') void reloadSession(sessionId).catch(report) }}>
              {t === 'source' ? 'Sources & analysis' : t === 'review' ? 'Review' : 'Saved material'}</button>)}</div>
          {tab === 'source' && <section className="authoring-panel">
            <h3>Add a source</h3><form onSubmit={addSource} className="authoring-fields">
              <label className="field">Label<input required value={sourceLabel} maxLength={150} onChange={e => setSourceLabel(e.target.value)} /></label>
              <label className="field">Type<select value={sourceKind} onChange={e => setSourceKind(e.target.value)}>
                <option value="transcript">Transcript</option><option value="writing">Writing</option><option value="context">Background context</option><option value="clarification">Later clarification</option></select></label>
              <label className="field">Open a text file<input type="file" accept=".txt,.md,text/plain,text/markdown" onChange={e => {
                const file = e.target.files?.[0]
                if (file) void file.arrayBuffer().then(buffer => {
                  const bytes = new Uint8Array(buffer)
                  const value = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
                  let binary = ''
                  for (let offset = 0; offset < bytes.length; offset += 16384) binary += String.fromCharCode(...bytes.subarray(offset, offset + 16384))
                  setOriginalBase64(btoa(binary)); setSourceText(value); setSourceLabel(file.name.slice(0, 150))
                }).catch(report)
              }} /></label>
              <label className="field">Exact source text<textarea rows={9} value={sourceText} required onChange={e => { setOriginalBase64(undefined); setSourceText(e.target.value) }} /></label>
              <label className="field">Earlier source (if this is a corrected version or another rendition)<select value={sourceParent} onChange={e => setSourceParent(e.target.value)}>
                <option value="">Independent material</option>{detail.sources.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label>
              {sourceParent && <label className="field">Relationship<select value={lineageKind} onChange={e => setLineageKind(e.target.value)}>
                <option value="revision">Corrected version</option><option value="rendition">Overlapping or alternative rendition</option></select></label>}
              <div className="authoring-actions"><label className="field">Start (ms, optional)<input type="number" min={0} value={sourceStart} onChange={e => setSourceStart(e.target.value)} /></label>
                <label className="field">End (ms, optional)<input type="number" min={0} value={sourceEnd} onChange={e => setSourceEnd(e.target.value)} /></label></div>
              <p className="muted">{sourceText.length.toLocaleString()} characters</p><button className="button primary" disabled={busy || !sourceText.trim()}>Save source</button>
            </form>
            <h3>Sources for this analysis</h3>{detail.sources.map(s => <details key={s.id} className="authoring-source" open={query.get('source') === s.id || undefined}><summary>{s.label} · {s.kind} · {s.characters} characters</summary>
              <SourcePassage source={s} focused={query.get('source') === s.id} start={query.get('start')} end={query.get('end')} />
              <a href={'/api/v1/authoring/sessions/' + sessionId + '/sources/' + s.id + '/original'}>Download original</a>
              {detail.records.filter(r => r.evidence.some(e => e.source_id === s.id)).length > 0 && <><h4>Saved material citing this source</h4><ul>
                {detail.records.filter(r => r.evidence.some(e => e.source_id === s.id)).map(r => <li key={r.id}><button className="button secondary" onClick={() => { setFilter(r.payload.title); setTab('saved'); setFacet('all') }}>{r.payload.title}</button></li>)}
              </ul></>}
            </details>)}
            {detail.sources.map(s => <label key={s.id} className="authoring-check"><input type="checkbox" checked={selectedSources.includes(s.id)}
              onChange={e => { setAllow(false); setSelectedSources(old => e.target.checked ? [...old, s.id] : old.filter(id => id !== s.id)) }} />{s.label}</label>)}
            <label className="field">Connected account<select value={connectionId} onChange={e => { setConnectionId(e.target.value); setModel(''); setAllow(false) }}>
              <option value="">Choose account</option>{connections.connections.filter(c => c.enabled && c.plan_enabled && c.spending_confirmed).map(c => <option key={c.id} value={c.id}>{c.label}</option>)}</select></label>
            <label className="field">Model<select value={model} onChange={e => { setModel(e.target.value); setAllow(false) }}><option value="">Choose model</option>
              {connected?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
            <label className="field">Interpretation method<select value={method} onChange={e => { setMethod(e.target.value); setAllow(false) }}>
              <option value="selective">Selective with source audit</option><option value="staged">Staged</option><option value="direct">Direct</option></select></label>
            <label className="authoring-check"><input type="checkbox" checked={includeWorkspace} onChange={e => { setIncludeWorkspace(e.target.checked); setAllow(false) }} />Include current saved authoring records and their reviewed field changes as comparison context</label>
            <label className="authoring-check"><input type="checkbox" checked={includeWiki} onChange={e => { setIncludeWiki(e.target.checked); setAllow(false) }} />Include permitted Wiki names, overviews and event summaries from this world</label>
            {detail.runs.length > 0 && <label className="authoring-check"><input type="checkbox" checked={reuseReads} onChange={e => { setReuseReads(e.target.checked); setAllow(false) }} />Reuse completed readings of unchanged source regions (same model and method, limits retained)</label>}
            <label className="authoring-check"><input type="checkbox" checked={allow} onChange={e => setAllow(e.target.checked)} />Send the selected sources and context to OpenAI using the selected ChatGPT plan.</label>
            <button className="button primary" disabled={busy || !allow || !model || !selectedSources.length} onClick={() => void act(async () => {
              const value = await post<{ run_id: string }>('/sessions/' + sessionId + '/runs', account,
                { connection_id: connectionId, model, method, source_ids: selectedSources, allow_provider: true, include_workspace: includeWorkspace, include_wiki: includeWiki, reuse_completed_reads: reuseReads }, crypto.randomUUID())
              setRunId(value.run_id); setAllow(false); setTab('review'); await reloadSession(sessionId)
            })}>Analyze selected sources</button>
          </section>}
          {tab === 'review' && <section className="authoring-panel">
            <label className="field">Analysis<select value={runId} onChange={e => setRunId(e.target.value)}><option value="">Choose analysis</option>
              {detail.runs.map(r => <option key={r.id} value={r.id}>{new Date(r.created_at).toLocaleString()} · {r.model} · {r.method} · {r.id === run?.id ? run.state : r.state} · {r.source_ids.map(id => detail.sources.find(source => source.id === id)?.label || 'source').join(', ')}</option>)}</select></label>
            {run && <><div className="authoring-heading"><strong role="status">{run.state} · {run.regions.filter(r => r.completed_at).length}/{run.regions.length} regions</strong>
              <RunUsageSummary usage={run.usage} /></div>
              <progress max={run.regions.length || 1} value={run.regions.filter(r => r.completed_at).length} />
              {run.report.audit_scope && <AuditSummary scope={run.report.audit_scope} />}
              {run.state !== 'complete' && run.report.scope_history && run.report.scope_history.length > 0 &&
                <details><summary>Mapping scope history</summary><MappingHistory history={run.report.scope_history} /></details>}
              {run.error_code && <p className="error-message">{run.error_code.replaceAll('_', ' ')}. <a href={usageUrl} target="_blank" rel="noreferrer">Manage usage</a></p>}
              <div className="authoring-actions">{run.state === 'paused' && <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'resume' }); await reloadRun(sessionId, runId)
              })}>Resume</button>}
              {['queued', 'running', 'paused'].includes(run.state) && <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'cancel' }); await reloadRun(sessionId, runId)
              })}>Cancel</button>}</div>
              {run.state === 'complete' && <>
                {run.report.coverage_status === 'partial' && <p className="error-message" role="alert">Some source regions remain incompletely interpreted. Inspect coverage before treating the draft as comprehensive.</p>}
                {['reported_checked', 'checked'].includes(run.report.coverage_status || '') &&
                  Boolean(run.report.unresolved?.length || run.report.limitations?.length || run.report.unmapped_readings?.length ||
                    run.report.remaining_context_requests?.length ||
                    run.report.regions?.some(region => region.unresolved.length || region.limits.length)) &&
                  <p className="muted">Source extent reviewed; unresolved questions or source limitations remain.</p>}
                <details><summary>Coverage and interpretation checks</summary>
                  {run.report.scope_history && run.report.scope_history.length > 0 && <MappingHistory history={run.report.scope_history} />}
                  {run.report.broader_mapping_reason && <p>Broader mapping reason — {run.report.broader_mapping_reason}</p>}
                  <CandidateChanges report={run.report} records={detail.records} candidates={candidateNames} />
                  {run.report.existing_confirmations && run.report.existing_confirmations.length > 0 &&
                    <ExistingRecordReferences confirmations={run.report.existing_confirmations} records={detail.records} sources={detail.sources} />}
                  {run.report.audit_scope && run.report.audit_scope.length > 0 && <details><summary>Independent audit windows</summary><ul>
                    {run.report.audit_scope.map(window => {
                      const region = run.regions.find(r => r.ordinal === window.extract_ordinal)
                      const source = region && detail.sources.find(s => s.id === region.source_id)
                      return <li key={window.extract_ordinal}>{source && region ? `${source.label} · Characters ${region.start}–${region.end}` : `Extraction ${window.extract_ordinal + 1}`} · {window.audit.replaceAll('_', ' ')}
                        {window.reasons.length > 0 && ` · ${window.reasons.map(reason => reason.replaceAll('_', ' ')).join(' · ')}`}</li>
                    })}</ul></details>}
                  {[...(run.report.limitations || []), ...(run.report.unresolved || [])].map((s, i) => <p key={i}>{s}</p>)}
                  {(run.report.feedback || []).map((f, i) => <FeedbackEntry key={i} feedback={f} />)}
                  {run.report.previous_candidate_feedback && run.report.previous_candidate_feedback.length > 0 && <details><summary>Prior candidate feedback</summary>
                    {run.report.previous_candidate_feedback.map((f, i) => <FeedbackEntry key={i} feedback={f} />)}
                  </details>}
                  {run.report.remaining_context_requests && run.report.remaining_context_requests.length > 0 && <div><h4>Remaining context requests</h4><ul>
                    {run.report.remaining_context_requests.map((item, i) => <li key={i}>{item.reason} · {item.reading_ids.length} referenced readings</li>)}
                  </ul></div>}
                  {run.report.feedback_requested?.some(f => f.action === 'source_reread') && <details><summary>Source reread requests during analysis</summary>
                    {run.report.feedback_requested.filter(f => f.action === 'source_reread').map((f, i) => <FeedbackEntry key={i} feedback={f} />)}
                  </details>}
                  {(run.report.regions || []).map((r, i) =>
                    <p key={i}>{detail.sources.find(s => s.id === r.source_id)?.label || r.source_id} · Characters {r.start}–{r.end} · {r.stage} · {r.coverage} · {r.reading_count ?? 'unrecorded'} readings {r.reused_from && ' · Reused verified reading'} {r.limits.length || r.unresolved.length ? ' · ' + [...r.limits, ...r.unresolved].join(' · ') : ''}</p>)}
                  {(run.report.unmapped_readings || []).length > 0 && <p>{run.report.unmapped_readings?.length} unresolved destination assignments retained for review.</p>}
                </details>
                <div className="authoring-heading"><h3>{proposals.length} proposals · {selected.length} selected</h3>
                  <button className="button primary" disabled={busy || selected.length === 0} onClick={() => void act(async () => {
                    const result = await post<{ effects: unknown[] }>('/sessions/' + sessionId + '/runs/' + runId + '/save', account,
                      { selection: selected.map(p => ({ id: p.id, revision: p.review_revision })) }, crypto.randomUUID())
                    setNotice(result.effects.length + ' changes saved to the authoring draft.'); await reloadRun(sessionId, runId); await reloadSession(sessionId)
                  })}>Save approved changes</button></div>
                {routine.length > 0 && <details><summary>Review {routine.length} routine proposals together</summary>
                  <p>New asserted records with source evidence and no identified alternative. Inspect the exact membership before accepting.</p>
                  <ul>{routine.map(p => <li key={p.id}><strong>{p.payload.title}</strong> · {p.kind} · {p.payload.description}</li>)}</ul>
                  <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                    await post('/sessions/' + sessionId + '/runs/' + runId + '/bulk-review', account,
                      { selection: routine.map(p => ({ id: p.id, revision: p.review_revision })) })
                    await reloadRun(sessionId, runId)
                  })}>Accept these {routine.length} proposals</button>
                </details>}
                <div className="authoring-review-filters" role="group" aria-label="Filter proposals">
                  <label className="field">Find proposals<input value={reviewFilter} onChange={e => { setReviewFilter(e.target.value); setReviewPage(1) }} /></label>
                  <label className="field">Decision<select value={reviewDecision} onChange={e => { setReviewDecision(e.target.value); setReviewPage(1) }}>
                    {reviewDecisionOptions.map(([value, label]) => <option key={value} value={value}>{label} ({proposals.filter(p => reviewDecisionMatches(p, value, excludedIds)).length})</option>)}
                  </select></label>
                  <label className="field">Proposal kind<select value={reviewKind} onChange={e => { setReviewKind(e.target.value); setReviewPage(1) }}>
                    <option value="all">All kinds ({proposals.length})</option>
                    {reviewKinds.map(kind => <option key={kind} value={kind}>{kind.replaceAll('_', ' ')} ({reviewKindCounts.get(kind)})</option>)}
                  </select></label>
                  <label className="field">Review requirement<select value={reviewRisk} onChange={e => { setReviewRisk(e.target.value); setReviewPage(1) }}>
                    {reviewRiskOptions.map(([value, label]) => <option key={value} value={value}>{label} ({proposals.filter(p => reviewRiskMatches(p, value)).length})</option>)}
                  </select></label>
                </div>
                <div className="authoring-heading">
                  <div><p id="authoring-review-results" role="status" tabIndex={-1}>{matchingProposals.length ?
                    `Showing ${pageStart + 1}–${pageStart + visibleProposals.length} of ${matchingProposals.length} matching proposals` :
                    proposals.length ? 'No proposals match these filters.' : 'This analysis contains no proposals.'}</p>
                    <p className="muted">Filter counts cover the full analysis. {selected.length} approved for this save across all pages.</p></div>
                  <button className="button secondary" disabled={!reviewFilter && reviewDecision === 'all' && reviewKind === 'all' && reviewRisk === 'all'} onClick={resetReviewFilters}>Clear filters</button>
                </div>
                {reviewNavigation('top')}
                {visibleProposals.map(p => <div key={p.id}>{['accept', 'open'].includes(p.decision) &&
                  <label className="authoring-check"><input type="checkbox" checked={!excludedIds.has(p.id)} onChange={e =>
                    setExcluded(old => e.target.checked ? old.filter(id => id !== p.id) : [...old, p.id])} />Include {p.payload.title} in this save</label>}
                  <ProposalCard proposal={p} sources={detail.sources} names={names} candidateNames={candidateNames} decide={decide} working={busy} /></div>)}
                {reviewNavigation('bottom')}
              </>}
            </>}
          </section>}
          {tab === 'saved' && <section className="authoring-panel">
            <h3>Project material</h3><label className="field">Find saved material<input value={filter} onChange={e => setFilter(e.target.value)} /></label>
            <ManualRecord key={detail.workspace.id} busy={busy} names={new Map(detail.records.map(r => [r.id, r.payload.title]))}
              create={async (kind, payload) => {
                try {
                  await post('/workspaces/' + detail.workspace.id + '/records', account,
                    { kind, payload, expected_revision: detail.workspace.revision }, crypto.randomUUID())
                  setNotice('Draft record created.'); await reloadSession(sessionId); return true
                } catch (err) { report(err); return false }
              }} />
            <div className="authoring-actions">{(['all','world','story','open'] as const).map(f => <button key={f} className={'button ' + (facet === f ? 'primary' : 'secondary')}
              aria-pressed={facet === f} onClick={() => setFacet(f)}>{f === 'story' ? 'Planning' : f === 'world' ? 'World draft' : f === 'open' ? 'Open ideas' : 'All material'}</button>)}</div>
            {facet === 'story' && <PlanningOutline records={detail.records} />}
            {facet === 'world' && <div><h4>World timeline</h4><ul>{detail.records.filter(r => r.kind === 'event' && r.payload.time.domain !== 'presentation')
              .sort((a,b) => (a.payload.time.exact ?? a.payload.time.lower ?? Infinity) - (b.payload.time.exact ?? b.payload.time.lower ?? Infinity))
              .map(r => <li key={r.id}><a href={'#saved-' + r.id}>{r.payload.title}</a> · {r.payload.time.description || (r.payload.time.exact ?? 'unknown')}</li>)}</ul></div>}
            {!detail.workspace.world_id && detail.records.length > 0 && <div className="authoring-actions">
              <p>Select the personal records to reuse in the chosen world, including linked records. Their original revisions remain accessible.</p>
              <button className="button secondary" disabled={busy || !worldId || !reuseSelected.length} onClick={() => void act(async () => {
                const result = await post<{ session_id: string; effects: unknown[] }>('/workspaces/' + detail.workspace.id + '/reuse', account,
                  { world_id: worldId, selection: detail.records.filter(r => reuseSelected.includes(r.id)).map(r => ({ id: r.id, revision: r.revision })) }, crypto.randomUUID())
                await reloadList(); choose(result.session_id); setNotice(result.effects.length + ' personal records reused in the world draft.')
              })}>Reuse selected material in world</button>
            </div>}
            {detail.workspace.world_id && <><p className="muted">Select asserted world records to review a separate Wiki publication. Story and unresolved material stay in the authoring draft.</p>
              <button className="button secondary" disabled={busy || !publishSelected.length} onClick={() => void act(async () => {
                setPublication(await post<PublicationPreview>('/workspaces/' + detail.workspace.id + '/publication', account,
                  { operation: 'preview', selection: detail.records.filter(r => publishSelected.includes(r.id)).map(r => ({ id: r.id, revision: r.revision })) }))
              })}>Review Wiki publication</button></>}
            {publication && <section className="authoring-proposal"><h3>Review canonical publication</h3><p>Wiki revision {publication.wiki_revision}</p>
              {publication.items.map(item => <details key={item.id} open><summary>{names.get(item.id)} · {item.kind}</summary>
                <h4>Current Wiki values</h4>{item.prior === null ? <p className="muted">New Wiki record</p> : <PublicationValues value={item.prior} names={names} />}
                <h4>Proposed canonical values</h4><PublicationValues value={item.mapped} names={names} />
                <details><summary>Additional detail retained in authoring draft</summary><PublicationValues value={item.retained_in_draft} names={names} /></details>
              </details>)}
              <div className="authoring-actions"><button className="button primary" disabled={busy} onClick={() => void act(async () => {
                const result = await post<{ effects: { id: string }[]; readback: { id: string; status: string }[] }>('/workspaces/' + detail.workspace.id + '/publication', account,
                  { operation: 'publish', selection: detail.records.filter(r => publishSelected.includes(r.id)).map(r => ({ id: r.id, revision: r.revision })),
                    reviewed_digest: publication.digest }, crypto.randomUUID())
                const confirmed = result.readback.filter(effect => effect.status === 'current_confirmed').length
                const remaining = result.readback.filter(effect => effect.status !== 'current_confirmed')
                setNotice(remaining.length ? `${result.effects.length} world records published. ${confirmed} confirmed; ${remaining.map(effect => (names.get(effect.id) || effect.id) + ' (' + effect.status.replaceAll('_', ' ') + ')').join(', ')}.`
                  : `${result.effects.length} world records published and verified.`)
                setPublication(undefined); setPublishSelected([]); await reloadSession(sessionId)
              })}>Publish reviewed world changes</button><button className="button secondary" onClick={() => setPublication(undefined)}>Cancel publication</button></div>
            </section>}
            {detail.records.filter(r => matches(r)).filter(r => facet === 'all' || (facet === 'story' && storyKinds.has(r.kind)) ||
              (facet === 'world' && !storyKinds.has(r.kind) && !['question','alternative','note'].includes(r.kind)) ||
              (facet === 'open' && (['question','alternative','note'].includes(r.kind) || ['open','conditional','disputed','tentative','hypothetical'].includes(r.payload.commitment)))).map(r => <div key={r.id}>
              {!detail.workspace.world_id && <label className="authoring-check"><input type="checkbox" checked={reuseSelected.includes(r.id)} onChange={e =>
                setReuseSelected(old => e.target.checked ? [...old, r.id] : old.filter(id => id !== r.id))} />Reuse {r.payload.title} in world</label>}
              {detail.workspace.world_id && r.payload.commitment === 'asserted' && ['person','organism','species','group','culture','place','territory','item','resource','ability','role','event','goal'].includes(r.kind)
                && <label className="authoring-check"><input type="checkbox" checked={publishSelected.includes(r.id)} onChange={e => {
                  setPublication(undefined); setPublishSelected(old => e.target.checked ? [...old, r.id] : old.filter(id => id !== r.id))
                }} />Include {r.payload.title} in Wiki publication</label>}
              <SavedCard account={account} record={r} workspace={detail.workspace} sources={detail.sources}
                names={names} refresh={() => { setPublication(undefined); return reloadSession(sessionId) }} report={report} /></div>)}
            {!detail.records.length && <p className="muted">Approved material will appear here.</p>}
          </section>}
        </>}
      </section>
    </div>
  </div>
}
