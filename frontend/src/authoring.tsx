import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { ApiError, listWorlds, request, type SignedInSession, type World } from './api'
import { clearAuthoringRequest, pendingAuthoringRequests, recoverAuthoringRequest, trackedAuthoringPost,
  type AuthoringReceipt, type PendingAuthoringRequest } from './authoring-recovery'
import { ContextScopePanel, restrictContextScope, type ContextScope } from './authoring-context'
import { GraphRepairPanel, type GraphReview, type SupportSelection } from './authoring-graph-repair'
import { LegacyImportPanel } from './authoring-legacy'
import { AnalysisPreflight, useAnalysisPreflight } from './authoring-preflight'
import { DirectReviewPanel, type DirectInventorySummary } from './authoring-direct-review'
import { buildReviewGroups, ReviewGroups } from './authoring-review-groups'
import { ReviewDependenciesPanel } from './authoring-review-dependencies'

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
type Evidence = { id?: string; source_id?: string; source_session_id?: string; source_label?: string; start?: number; end?: number; quote?: string; relation: string;
  world_id?: string; draft_id?: string; revision?: number; digest?: string; collection?: string; record_id?: string; pointer?: string; purpose?: string }
type Record = { id: string; kind: string; revision: number; payload: Content; evidence: Evidence[]; canonical_id: string | null; canonical_kind: string; active?: boolean }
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
type RunBudget = {
  limit_tokens: number; charged_tokens: number; reserved_tokens: number; remaining_tokens: number
  unknown_attempts: number; next_reservation_tokens: number; can_resume: boolean; lineage_active?: boolean; can_acknowledge?: boolean; review_token?: string
}
type Run = {
  id: string; state: string; model: string; method: string; error_code: string; report: RecordReport
  created_at: string; source_ids: string[]
  direct_resume_available?: boolean
  checkpoint_review_available?: { ordinal: number; digest: string } | null
  regions: { ordinal: number; source_id: string | null; stage: string; start: number; end: number; completed_at: string | null }[]
  proposals?: Proposal[]; usage: RunUsage; budget?: RunBudget | null; refresh_token?: string
}
type RunRefresh = Run | { unchanged: true; refresh_token: string }
type FeedbackOrigin = { index: number; digest: string }
type FeedbackQuestionPreview = { available: false; reason: string } |
  { available: true; snapshot_token: string; support: SupportSelection[]; kind: 'question'; payload: Content; evidence: Evidence[]; feedback_origin: FeedbackOrigin }
type InterpretationFeedback = {
  route: string; trigger: string; resolution: string; requires_recheck?: boolean
  reading_ids?: string[]
  action?: 'resolved' | 'context_review' | 'author_clarification' | 'outside_source' | 'source_reread'
  reread_reading_ids?: string[]; reread_question?: string
  reread_reason?: 'none' | 'unexamined_extent' | 'recoverable_evidence' | 'new_context'
}
type RevisionDiagnostic = {
  status: 'held' | 'merged'; code: string; prior_title?: string | null; supplied_target?: string
  reasons: string[]; revisions: { reason: string; kind?: string; changes: { [field: string]: unknown } }[]
  augmentations: { reason: string; kind?: string; [field: string]: unknown }[]
  evidence: Evidence[]; reference_titles: { [key: string]: string }
  origin_reading_ids?: string[]; evidence_ids?: string[]
}
type ContextFollowupRequest = { reading_ids: string[]; origin_reading_ids?: string[]; workspace_ids?: string[]; reason: string }
type HeldContextRequest = {
  status: 'already_supplied' | 'repeated_request' | 'budget_exhausted' | 'full_mapping_exhausted' | 'recovery_unselected'
  request: ContextFollowupRequest
}
type ContextFollowupEntry = {
  run_id: string; ordinal: number; decision: 'full' | 'targeted' | 'held' | 'recovery_selected'; metrics: { [key: string]: number }
  held: HeldContextRequest[]
  scheduled: ContextFollowupRequest[]
}
type CheckpointRecovery = {
  source_run_id: string; ordinal: number; selected_reading_count: number; total_readings: number
  pending_request_digests: string[]; selected_request_digests: string[]; held_requests: HeldContextRequest[]
  historical_context_requests?: { status: 'historical_review_required'; request_digest: string; request: ContextFollowupRequest }[]
  bounded_context_only: boolean; additional_global_mapping_allowed: boolean; additional_source_reread_allowed: boolean
}
type RecoveryReconciliationAction = {
  status: 'held'; code: string; operation: string; frozen_keys?: string[]; reference_titles?: { [key: string]: string }
  request: { key?: string; title?: string; from?: string; to?: string; target?: string; canonical_ref?: string; members?: string[]
    reason?: string; reading_ids?: string[]; evidence_ids?: string[]; link?: { target: string; relation: string; role?: string; qualifier?: string }
    links?: Content['links']; requires?: string[] }
}
type BroaderMappingHold = {
  status: 'pending' | 'released'; reason: string; planned_mapping_regions: number
  selected_readings: number; total_readings: number; affected_candidates: number
  estimated_tokens: number | null; estimate_basis: string; released_at?: string
}
type RecordReport = {
  synthesis_transport?: 'standard' | 'schema' | 'packed'
  optimization_profile?: 'packed-v1'
  source_worker_limit?: number
  compact_source_responses?: boolean
  compact_incremental_global_context?: boolean
  compact_source_protocol?: number
  seeded_parallel_mapping?: boolean
  seeded_mapping_protocol?: number
  source_affinity_mapping?: boolean
  seeded_review?: { remaining: number; dispositions: Array<{ hold_id: string; candidate_titles: string[]; resolved: boolean;
    issue: { code: string; link?: { relation: string; role: string; qualifier: string } }; decision: { reason: string } }> }
  structural_review?: { findings: unknown[]; issue: { code: string } | null }
  direct_inventory?: DirectInventorySummary
  direct_stage_progress?: { [stage: string]: number }
  direct_draft_pipeline?: { version: number; phase: string; admission: string }
  pause_requested?: boolean
  broader_mapping_hold?: BroaderMappingHold
  feedback?: InterpretationFeedback[]
  feedback_requested?: InterpretationFeedback[]
  previous_candidate_feedback?: InterpretationFeedback[]
  remaining_context_requests?: ContextFollowupRequest[]
  unresolved?: string[]; limitations?: string[]; unmapped_readings?: string[]
  coverage_status?: string
  mapping_coverage_status?: string
  provisional_checkpoint_review?: { source_run_id: string; ordinal: number; digest: string }
  context_request_recovery_metrics?: { context_requests_recovered?: number; context_requests_unroutable?: number;
    context_request_invalid_reading_handles?: number; context_request_invalid_workspace_handles?: number }
  context_followup_rounds?: number
  context_followup_trace?: ContextFollowupEntry[]
  checkpoint_recovery?: CheckpointRecovery
  recovery_reread_held?: InterpretationFeedback[]
  recovery_global_mapping_requested?: string
  recovery_reconciliation_held?: RecoveryReconciliationAction[]
  audit_scope?: { extract_ordinal: number; audit: 'selected' | 'reused' | 'not_selected'; reasons: string[] }[]
  scope_history?: { mode: 'full' | 'incremental'; reason: string; selected: number; total: number; affected_targets: number; changed_reading_fields?: { [key: string]: string[] } }[]
  resynthesis_scope_trace?: { ordinal: number; reason: string; global_reason: string; held?: string;
    declared: { mode: 'none' | 'targeted' | 'global'; origin_reading_ids: string[]; reading_ids: string[]; candidate_ids: string[] } }[]
  endpoint_review_findings?: { candidate_id: string; missing_role: string; reading_ids: string[]; reason: string; eligible: boolean }[]
  materialized_feedback_questions?: { digest: string; feedback_indices: number[]; status: string; record_id?: string }[]
  broader_mapping_reason?: string
  saved_identity_consolidations?: { from: string; to: string; target: string; reason: string; consolidated: boolean }[]
  candidate_revisions?: { target: string; fields: string[]; reason: string; reading_ids: string[] }[]
  revision_recovery?: { run_id: string; ordinal: number; diagnostics: RevisionDiagnostic[]; limitations: string[]; metrics: { [key: string]: number } }[]
  revision_recovery_metrics?: { revision_groups_merged?: number; revision_groups_held?: number }
  existing_confirmations?: { target: string; kind: string; reason: string; reading_ids: string[]; evidence: Evidence[] }[]
  failed_attempts?: { at: string; code: string; state: string; ordinal?: number; stage?: string; attempt?: number; usage?: { [key: string]: number } }[]
  regions?: (Run['regions'][number] & { coverage: string; limits: string[]; unresolved: string[]; reading_count?: number; reused_from?: { run_id: string; ordinal: number } | null })[]
}
type SessionDetail = { session: Session; workspace: Workspace; sources: Source[]; runs: Run[]; records: Record[]; direct_draft_enabled?: boolean; direct_compact_enabled?: boolean; experimental_optimizations_enabled?: boolean }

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

function positiveTokenLimit(value: string) {
  if (!/^\d+$/.test(value)) return undefined
  const limit = Number(value)
  return Number.isSafeInteger(limit) && limit > 0 ? limit : undefined
}

function RunBudgetPanel({ budget, state, errorCode, busy, recovery, expand, acknowledge }: {
  budget: RunBudget; state: string; errorCode: string; busy: boolean; recovery: boolean
  expand: (expectedLimit: number, newLimit: number) => Promise<boolean>
  acknowledge: (expectedLimit: number, expectedReviewToken: string) => Promise<boolean>
}) {
  const [newLimit, setNewLimit] = useState('')
  const [expectedLimit, setExpectedLimit] = useState(budget.limit_tokens)
  const proposed = positiveTokenLimit(newLimit)
  const stale = expectedLimit !== budget.limit_tokens
  const minimum = Math.max(budget.limit_tokens + 1, budget.charged_tokens + budget.reserved_tokens + Math.max(1, budget.next_reservation_tokens))
  const invalid = newLimit !== '' && (proposed === undefined || proposed < minimum)
  return <section className="authoring-fields" aria-label="Analysis token budget">
    <h3>Analysis token budget</h3>
    <p className="muted">{recovery ? 'Cumulative budget shared with the earlier analysis checkpoint and its recoveries' : 'Cumulative across this analysis and any checkpoint recoveries'}.</p>
    <dl className="authoring-publication-values">
      <div><dt>Token limit</dt><dd>{budget.limit_tokens.toLocaleString()}</dd></div>
      <div><dt>Charged tokens</dt><dd>{budget.charged_tokens.toLocaleString()}</dd></div>
      <div><dt>Reserved tokens</dt><dd>{budget.reserved_tokens.toLocaleString()}</dd></div>
      <div><dt>Remaining tokens</dt><dd>{budget.remaining_tokens.toLocaleString()}</dd></div>
      <div><dt>Attempts with unknown usage</dt><dd>{budget.unknown_attempts.toLocaleString()}</dd></div>
      <div><dt>Next operation reservation estimate (tokens)</dt><dd>{budget.next_reservation_tokens > 0 ? budget.next_reservation_tokens.toLocaleString() : 'Not recorded'}</dd></div>
    </dl>
    <p className="muted">Each reservation conservatively covers the request input and a capped model output, including reasoning. Actual reported usage replaces the reservation. The next reservation is an admission estimate and may exceed the eventual charge.</p>
    {budget.unknown_attempts > 0 && <p className="muted">Charged tokens include conservative estimated usage for attempts whose actual usage is unavailable.</p>}
    {state === 'paused' && errorCode === 'token_budget_review_required' && <p role="status" className="notice">Analysis paused for token budget review. Completed work is retained.</p>}
    {state === 'paused' && budget.lineage_active && <p className="muted">Another analysis in this checkpoint recovery chain is active. Pause it before changing the shared budget or resuming this analysis.</p>}
    {state === 'paused' && budget.can_acknowledge && budget.review_token && <div className="authoring-fields">
      <p className="muted">The accounted usage and next reservation fit the existing limit. Acknowledge the usage review to retain that limit, then Resume separately.</p>
      <button type="button" className="button secondary" disabled={busy} onClick={() => void acknowledge(budget.limit_tokens, budget.review_token!)}>Acknowledge usage within current limit</button>
    </div>}
    {state === 'paused' && !budget.can_resume && !budget.can_acknowledge && !budget.lineage_active && <p className="muted">Resume of this exact analysis requires an explicit higher token limit. You can leave it paused and retain the completed work while reviewing the remaining scope.</p>}
    {state === 'paused' && budget.can_resume && errorCode === 'token_budget_review_required' && <p role="status" className="muted">The current token limit permits Resume when ready.</p>}
    {state === 'paused' && !budget.lineage_active && <form onSubmit={event => {
      event.preventDefault()
      if (busy || stale || invalid || proposed === undefined) return
      void expand(expectedLimit, proposed).then(success => { if (success) setNewLimit('') })
    }} className="authoring-fields">
      <label className="field">New token limit<input value={newLimit} inputMode="numeric" aria-invalid={invalid || undefined}
        onChange={event => { setNewLimit(event.target.value); setExpectedLimit(budget.limit_tokens) }} /></label>
      {invalid && <p className="error-message">{minimum > budget.limit_tokens + 1 ? `Enter a whole-number limit of at least ${minimum.toLocaleString()} tokens to cover accounted usage and the next reservation.` : 'Enter a whole number greater than the current token limit.'}</p>}
      {stale && newLimit && <p className="muted">The current limit changed. Review the displayed limit and enter the new amount again.</p>}
      <p className="muted">Increasing the limit updates the cumulative budget. Resume separately to continue analysis.</p>
      <button type="submit" className="button secondary" disabled={busy || stale || invalid || proposed === undefined}>Increase token budget</button>
    </form>}
  </section>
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
    {pass.changed_reading_fields && ` · ${Object.keys(pass.changed_reading_fields).length} changed reading versions (${[...new Set(Object.values(pass.changed_reading_fields).flat())].sort().join(', ')})`}
    {pass.reason && ` · ${pass.reason.replaceAll('_', ' ')}`}
  </li>)}</ol></div>
}

function ResynthesisScopeDetails({ trace }: { trace: NonNullable<RecordReport['resynthesis_scope_trace']> }) {
  return <details><summary>Declared mapping scope ({trace.length})</summary>
    <ol>{trace.map((entry, index) => <li key={index}>
      <strong>{entry.declared.mode === 'global' ? 'Global remapping requested' : 'Targeted mapping requested'}</strong>
      {' · '}Region {entry.ordinal + 1} · {entry.declared.origin_reading_ids.length} originating readings · {entry.declared.reading_ids.length} referenced readings · {entry.declared.candidate_ids.length} candidates
      <p>{entry.reason}</p>
      {entry.held && <p className="muted">The complete targeted question exceeded the bounded context allowance and remains held for review.</p>}
    </li>)}</ol>
  </details>
}

function BroaderMappingReview({ hold, state }: { hold: BroaderMappingHold; state: string }) {
  const scope = <>
    <p>{hold.reason}</p>
    <p>{hold.planned_mapping_regions.toLocaleString()} planned mapping regions · {hold.selected_readings.toLocaleString()} of {hold.total_readings.toLocaleString()} readings selected · {hold.affected_candidates.toLocaleString()} earlier candidates affected</p>
    <p>{typeof hold.estimated_tokens === 'number' ? `${hold.estimated_tokens.toLocaleString()} estimated tokens` : 'Token estimate unavailable'}
      {hold.estimate_basis && ` · ${hold.estimate_basis.replaceAll('_', ' ')}`}</p>
  </>
  if (hold.status === 'pending' && state === 'paused') return <section className="notice" aria-label="Broader mapping review">
    <h3>Broader mapping review required</h3>{scope}
    <p>Completed work is retained. Resume to run the exact mapping plan shown here.</p>
  </section>
  return <details><summary>{hold.status === 'released' ? 'Broader mapping hold released' : 'Broader mapping hold'}</summary>
    {scope}{hold.status === 'released' && hold.released_at && <p className="muted">Released by the author · {new Date(hold.released_at).toLocaleString()}</p>}
  </details>
}

function reportReason(reason: string, labels: [string, string][]) {
  return labels.sort(([left], [right]) => right.length - left.length)
    .reduce((text, [id, label]) => {
      if (!id) return text
      const escaped = id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      return text.replace(new RegExp(`(?<![\\w-])${escaped}(?![\\w-])`, 'g'), () => label)
    }, reason)
}

function contextReferenceReason(reason: string, labels: [string, string][]) {
  return reportReason(reason, labels).replace(/\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b/gi, 'referenced identity')
    .replace(/\b[0-9a-f]{64}\b/gi, 'recorded reference')
}

function contextQuestionText(request: ContextFollowupRequest, names: Map<string, string>) {
  const originIds = request.origin_reading_ids || [], workspaceIds = request.workspace_ids || []
  const labels: [string, string][] = [
    ...originIds.map(id => [id, 'originating reading'] as [string, string]),
    ...request.reading_ids.map(id => [id, 'referenced reading'] as [string, string]),
    ...workspaceIds.map(id => [id, names.get(id) || 'permitted workspace reference'] as [string, string]),
  ]
  const reason = contextReferenceReason(request.reason, labels)
  const counts = [`${request.reading_ids.length} referenced reading${request.reading_ids.length === 1 ? '' : 's'}`]
  if (originIds.length) counts.push(`${originIds.length} originating reading${originIds.length === 1 ? '' : 's'}`)
  if (workspaceIds.length) counts.push(`${workspaceIds.length} permitted workspace reference${workspaceIds.length === 1 ? '' : 's'}`)
  return [reason, ...counts].join(' · ')
}

function ContextFollowupDetails({ report, runId, names }: { report: RecordReport; runId: string; names: Map<string, string> }) {
  const trace = report.context_followup_trace || []
  if (report.context_followup_rounds === undefined && !trace.length) return null
  const recovery = report.checkpoint_recovery
  const belongsToCurrent = (entry: ContextFollowupEntry) => entry.run_id === runId
  const current = trace.filter(belongsToCurrent), previous = trace.filter(entry => !belongsToCurrent(entry))
  const rounds = report.context_followup_rounds ?? current.filter(entry => entry.decision === 'targeted').length
  const heldCount = current.reduce((count, entry) => count + entry.held.length, 0)
  const statusLabels: { [status in ContextFollowupEntry['held'][number]['status']]: string } = {
    already_supplied: 'Exact context was already supplied', repeated_request: 'Context was previously requested',
    budget_exhausted: 'Targeted follow-up allowance reached', full_mapping_exhausted: 'Full mapping allowance reached',
    recovery_unselected: 'Outside the selected recovery scope',
  }
  const decisionLabels = { full: 'Full mapping requested', targeted: 'Targeted comparison scheduled', held: 'Kept unresolved for review',
    recovery_selected: 'Selected for bounded recovery' }
  function entries(items: ContextFollowupEntry[]) {
    return items.map((entry, index) => <details key={index}><summary>Region {entry.ordinal + 1} · {decisionLabels[entry.decision]}
      {' · '}{entry.scheduled.length} scheduled · {entry.held.length} held</summary>
      {entry.scheduled.length > 0 && <><h4>Context scheduled for comparison</h4><ul>{entry.scheduled.map((question, i) =>
        <li key={i}>{contextQuestionText(question, names)}</li>)}</ul></>}
      {entry.held.length > 0 && <><h4>Questions held unresolved</h4><ul>{entry.held.map((item, i) =>
        <li key={i}><strong>{statusLabels[item.status]}</strong> — {contextQuestionText(item.request, names)}</li>)}</ul></>}
      {!!entry.metrics.context_followup_duplicate_requests && <p className="muted">Repeated identical requests in this decision · {entry.metrics.context_followup_duplicate_requests}</p>}
    </details>)
  }
  return <details><summary>Context follow-up · {recovery ? 'Recovered checkpoint' : `${rounds} targeted ${rounds === 1 ? 'pass' : 'passes'}`} · {heldCount} held unresolved</summary>
    <p>Supplying exact context or requesting it again does not establish a resolution. Held questions remain available for review.</p>
    {current.length ? entries(current) : <p className="muted">No additional routing decisions recorded for this analysis.</p>}
    {previous.length > 0 && <details><summary>Earlier analysis context follow-up ({previous.length})</summary>{entries(previous)}</details>}
  </details>
}

function RecoveryReconciliationDetails({ actions, names }: { actions: RecoveryReconciliationAction[]; names: Map<string, string> }) {
  const operations: { [operation: string]: string } = {
    identity_merge: 'Identity merge', additional_link: 'Additional relationship', joint_group: 'Joint group',
    candidate: 'Candidate change', confirmation: 'Existing record reference',
  }
  const reasons: { [code: string]: string } = {
    checkpoint_merge_outside_scope: 'Merge extends beyond the selected recovery scope',
    checkpoint_link_outside_scope: 'Relationship extends beyond the selected recovery scope',
    checkpoint_group_outside_scope: 'Joint group extends beyond the selected recovery scope',
    checkpoint_frozen_partition_change: 'Change concerns a preserved candidate',
    checkpoint_identity_collision: 'Competing saved or Wiki identity',
    checkpoint_candidate_or_dependency_held: 'Candidate or dependency requires further review',
    checkpoint_reconciliation_fallback: 'Dependent reconciliation changes require further review',
    checkpoint_frozen_normalization_held: 'Preserved candidate structure requires further review',
    checkpoint_confirmation_outside_scope: 'Supporting reading is outside the selected recovery scope',
  }
  return <details><summary>Reconciliation actions held for review ({actions.length})</summary>
    <p>These additional actions remain subject to author review outside the selected mapping scope.</p>
    <ul>{actions.map((action, index) => {
      const request = action.request
      const known = new Map([...names, ...Object.entries(action.reference_titles || {})])
      const ids = [request.key, request.from, request.to, request.target, request.canonical_ref, request.link?.target,
        ...(request.members || []), ...(action.frozen_keys || [])].filter((id): id is string => Boolean(id))
      const referencedIds = [...new Set([...ids, ...(request.links || []).map(link => link.target), ...(request.requires || []),
        ...Object.keys(action.reference_titles || {})])]
      const labels: [string, string][] = [
        ...referencedIds.map(id => [id, known.get(id) || 'referenced identity'] as [string, string]),
        ...(request.reading_ids || []).map(id => [id, 'referenced reading'] as [string, string]),
        ...(request.evidence_ids || []).map(id => [id, 'verified evidence'] as [string, string]),
      ]
      const titles = [...new Set([request.title, ...ids.map(id => known.get(id))].filter((title): title is string => Boolean(title)))]
      return <li key={index}><strong>{operations[action.operation] || action.operation.replaceAll('_', ' ')}</strong> · {reasons[action.code] || action.code.replaceAll('_', ' ')}
        {titles.length > 0 && <p>{titles.map(title => contextReferenceReason(title, [...labels])).join(' · ')}</p>}
        {request.link?.relation && <p>Relationship · {request.link.relation.replaceAll('_', ' ')}{request.link.role && ` · ${contextReferenceReason(request.link.role, [...labels])}`}
          {request.link.qualifier && ` · ${contextReferenceReason(request.link.qualifier, [...labels])}`}</p>}
        {request.reason && <p>{contextReferenceReason(request.reason, [...labels])}</p>}
      </li>
    })}</ul>
  </details>
}

function CheckpointRecoveryDetails({ report, runs, names }: { report: RecordReport; runs: Run[]; names: Map<string, string> }) {
  const recovery = report.checkpoint_recovery
  if (!recovery) return null
  const sourceRun = runs.find(item => item.id === recovery.source_run_id)
  const sourceLabel = sourceRun ? `Earlier analysis from ${new Date(sourceRun.created_at).toLocaleString()} · ${sourceRun.model}` : 'Earlier analysis'
  const heldRereads = report.recovery_reread_held || []
  const historical = recovery.historical_context_requests || []
  return <section className="notice" aria-label="Recovered mapping checkpoint">
    <h3>Recovered mapping checkpoint</h3>
    <p>{sourceLabel} · Mapping checkpoint region {recovery.ordinal + 1}</p>
    <p>{recovery.bounded_context_only && 'Bounded context-only recovery · '}{recovery.selected_reading_count.toLocaleString()} of {recovery.total_readings.toLocaleString()} readings selected</p>
    <p>{recovery.selected_request_digests.length} of {recovery.pending_request_digests.length} pending context questions selected · {recovery.held_requests.length} held outside this recovery</p>
    {!recovery.additional_global_mapping_allowed && !recovery.additional_source_reread_allowed &&
      <p>The recovery is limited to the selected grounded context. Additional full mapping or source reread requests remain for author review.</p>}
    {historical.length > 0 && <details><summary>Earlier context questions requiring review ({historical.length})</summary>
      <p>These questions remain part of the earlier analysis record and require author review.</p>
      <ul>{historical.map((item, index) => <li key={index}>{contextQuestionText(item.request, names)}</li>)}</ul>
    </details>}
    {report.recovery_global_mapping_requested && <div><strong>Additional full mapping request held for review</strong>
      <p>{contextReferenceReason(report.recovery_global_mapping_requested, [...names])}</p></div>}
    {heldRereads.length > 0 && <details><summary>Additional source reread requests held for review ({heldRereads.length})</summary>
      {heldRereads.map((entry, index) => {
        const labels: [string, string][] = [...(entry.reading_ids || []), ...(entry.reread_reading_ids || [])].map(id => [id, 'referenced reading'])
        return <FeedbackEntry key={index} feedback={{ ...entry, trigger: contextReferenceReason(entry.trigger, [...labels]),
          resolution: contextReferenceReason(entry.resolution, [...labels]), reread_question: entry.reread_question && contextReferenceReason(entry.reread_question, [...labels]) }} />
      })}</details>}
    {report.recovery_reconciliation_held && report.recovery_reconciliation_held.length > 0 &&
      <RecoveryReconciliationDetails actions={report.recovery_reconciliation_held} names={names} />}
  </section>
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

function RevisionRecoveryDetails({ report, names, sources, sessionId }: {
  report: RecordReport; names: Map<string, string>; sources: Source[]; sessionId: string
}) {
  const groups = (report.revision_recovery || []).flatMap(pass => pass.diagnostics.map(diagnostic => ({ diagnostic, ordinal: pass.ordinal })))
  if (!groups.length) return null
  const held = report.revision_recovery_metrics?.revision_groups_held ?? groups.filter(group => group.diagnostic.status === 'held').length
  const merged = report.revision_recovery_metrics?.revision_groups_merged ?? groups.filter(group => group.diagnostic.status === 'merged').length
  const codeLabels: { [code: string]: string } = {
    unknown_or_mismatched_revision_target: 'Earlier target could not be verified', empty_revision_changes: 'No specific revision changes supplied',
    mismatched_augmentation_kind: 'Different record kinds', revision_and_substantive_augmentation_overlap: 'Overlapping revision and substantive addition',
    conflicting_revision_changes: 'Conflicting proposed field changes', revision_changes_overlap_with_augmentation_support: 'Revision overlaps supporting evidence',
    combined_revision_exceeds_contract: 'Combined changes exceed the supported record format', compatible_revision_rows_merged: 'Compatible revisions combined',
  }
  return <details><summary>Revision recovery · {merged} combined · {held} held for review</summary>
    {held > 0 && <p>Held revisions and additions remain unapplied. Inspect the competing changes and their exact evidence before reviewing the corresponding proposals.</p>}
    {merged > 0 && <p className="muted">Compatible revisions were combined into candidates for regular author review.</p>}
    {groups.map(({ diagnostic, ordinal }, index) => {
      const title = diagnostic.prior_title || 'Unresolved earlier candidate'
      const referenceNames = new Map([...names, ...Object.entries(diagnostic.reference_titles || {})])
      if (diagnostic.supplied_target) referenceNames.set(diagnostic.supplied_target, title)
      const reasonLabels: [string, string][] = [...referenceNames, ...(diagnostic.origin_reading_ids || []).map(id => [id, 'referenced reading'] as [string, string]),
        ...(diagnostic.evidence_ids || []).map(id => [id, 'verified evidence'] as [string, string])]
      const actions = [
        ...diagnostic.revisions.map(row => ({ type: 'Proposed revision', kind: row.kind, reason: row.reason, values: row.changes })),
        ...diagnostic.augmentations.map(row => {
          const { reason, kind, target, reading_ids, evidence_ids, ...values } = row
          return { type: 'Proposed addition', kind, reason, values }
        }),
      ]
      const extraReasons = diagnostic.reasons.filter(reason => !actions.some(action => action.reason === reason))
      return <details key={index} className="authoring-proposal"><summary>{diagnostic.status === 'held' ? 'Held revision' : 'Combined revision'} — {title}</summary>
        <p><strong>{codeLabels[diagnostic.code] || diagnostic.code.replaceAll('_', ' ')}</strong> · Region {ordinal + 1}</p>
        {extraReasons.map((reason, i) => <p key={i}>{reportReason(reason, [...reasonLabels])}</p>)}
        <ol>{actions.map((action, i) => <li key={i}><strong>{action.type}{action.kind && ` · ${action.kind.replaceAll('_', ' ')}`}</strong>
          <p>{reportReason(action.reason, [...reasonLabels])}</p>
          {Object.keys(action.values).length ? <PublicationValues value={Object.fromEntries(Object.entries(action.values)
            .map(([field, value]) => [field === 'requires' ? 'prerequisites' : field, value]))} names={referenceNames} /> :
            <p className="muted">Additional support without a proposed field change.</p>}
        </li>)}</ol>
        <EvidenceList evidence={diagnostic.evidence} sources={sources} sourceSessionId={sessionId} hideRawSourceId />
      </details>
    })}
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
const validAuthoringId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/

function failure(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'AUTHORING_CHANGED') return 'The source, proposal, permissions or saved project changed. Reload and review the current version.'
    if (error.code === 'ANALYSIS_PREFLIGHT_CHANGED') return 'Previous work or comparison context changed. No analysis started. Check the refreshed preview and confirm again.'
    if (error.code === 'DIRECT_STRATEGY_DISABLED') return 'Experimental direct drafting is currently disabled. Choose an available interpretation method.'
    if (error.code === 'PLAN_NOT_READY') return 'Connect an eligible ChatGPT plan and confirm your usage settings.'
    if (error.code === 'KEY_REUSED') return 'This request already has a different result. Reload before retrying.'
    if (error.code === 'AUTHORING_RETRY_STORAGE_UNAVAILABLE') return 'Browser session storage is unavailable. Enable it before retrying this authoring action.'
    return error.fieldErrors?.map(item => item.message).join(' ') || error.code.replaceAll('_', ' ').toLowerCase()
  }
  return 'CGS could not complete this action. Reopen the session and check its current state.'
}

const authoringRequestsChanged = 'cgs-authoring-requests-changed'

async function post<T>(path: string, account: SignedInSession, body: unknown, key?: string) {
  if (key && /^\/(sessions|workspaces)(?:\/|$)/.test(path)) {
    try { return await trackedAuthoringPost<T>(path, account, body, key) }
    finally { window.dispatchEvent(new Event(authoringRequestsChanged)) }
  }
  return request<T>(ROOT + path, { method: 'POST', headers: {
    'Content-Type': 'application/json', 'X-CSRFToken': account.csrf_token, ...(key ? { 'Idempotency-Key': key } : {}),
  }, body: JSON.stringify(body) })
}

type RecoveryCheck = { state: 'checking' | 'unresolved' | 'unavailable' | 'found'; receipt?: AuthoringReceipt }

function pendingRequestLabel(path: string, operation?: string) {
  const labels: { [operation: string]: string } = { create_session: 'Session creation', add_source: 'Source intake', start_run: 'Analysis start',
    save_selection: 'Draft save', create_manual: 'Manual record creation', edit_record: 'Saved correction', assign_session: 'Session assignment',
    reuse_personal: 'Draft reuse', publish: 'Wiki publication', promote_note: 'Note promotion', legacy_import: 'Legacy import',
    create_repair_proposal: 'Supporting proposal creation' }
  if (operation && labels[operation]) return labels[operation]
  if (path === '/sessions') return 'Session creation'
  if (path.endsWith('/sources')) return 'Source intake'
  if (path.endsWith('/runs')) return 'Analysis start'
  if (path.endsWith('/repair-proposals')) return 'Supporting proposal creation'
  if (path.endsWith('/save')) return 'Draft save'
  if (path.endsWith('/publication')) return 'Wiki publication'
  if (path.endsWith('/reuse')) return 'Draft reuse'
  if (path.endsWith('/promote')) return 'Note promotion'
  if (path.endsWith('/legacy-import')) return 'Legacy import'
  if (path.endsWith('/records')) return 'Manual record creation'
  if (path.includes('/records/')) return 'Saved correction'
  return 'Authoring request'
}

function RecoveryPanel({ requests, checks, check, reopen }: {
  requests: PendingAuthoringRequest[]; checks: { [key: string]: RecoveryCheck }
  check: (pending: PendingAuthoringRequest) => void; reopen: (pending: PendingAuthoringRequest, receipt: AuthoringReceipt) => void
}) {
  if (!requests.length) return null
  return <section className="authoring-panel" aria-label="Interrupted authoring requests"><h2>Interrupted authoring requests</h2>
    {requests.map(pending => {
      const result = checks[pending.key]
      return <div className="authoring-row" key={pending.key}><div>
        <strong>{pendingRequestLabel(pending.path, result?.receipt?.operation)}</strong>
        {result?.state === 'found' && result.receipt ? <p role="status">{result.receipt.operation === 'publish'
          ? 'Publication request found. Open its validation and readback status.' : 'Saved receipt found. Reopen the confirmed authoring result.'}</p>
          : result?.state === 'checking' ? <p role="status">Checking the saved receipt…</p>
          : <p role="status">{result?.state === 'unavailable' ? 'Receipt lookup is temporarily unavailable.' : 'A saved receipt could not be verified.'}
            {' '}Retry the exact unchanged form to reuse its request identity, or check again.</p>}
      </div><div className="authoring-actions">
        {result?.receipt && result.state === 'found' ? <button className="button secondary" onClick={() => reopen(pending, result.receipt!)}>
          {result.receipt.operation === 'add_source' ? 'Open recovered source' : result.receipt.operation === 'start_run' ? 'Open recovered analysis' :
            result.receipt.operation === 'publish' ? 'Open publication status' : 'Open recovered authoring material'}</button> :
          <button className="button secondary" disabled={result?.state === 'checking'} onClick={() => check(pending)}>Check saved receipt</button>}
      </div></div>
    })}
  </section>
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

function originalPassageHref(item: Evidence, source: Source | undefined, sourceSessionId?: string) {
  const session = item.source_session_id || (source && sourceSessionId)
  const exact = item.start !== undefined && item.end !== undefined && Number.isSafeInteger(item.start) &&
    Number.isSafeInteger(item.end) && item.start >= 0 && item.end > item.start
  if (!session || !validAuthoringId.test(session) || !item.source_id || !validAuthoringId.test(item.source_id) || !exact) return undefined
  return '/authoring/?' + new URLSearchParams({ session, source: item.source_id, start: String(item.start), end: String(item.end) }).toString()
}

function legacyDraftHref(item: Evidence) {
  if (item.relation !== 'legacy_draft_import' || !item.world_id || !validAuthoringId.test(item.world_id) ||
      !item.draft_id || !validAuthoringId.test(item.draft_id) || item.revision === undefined || !Number.isSafeInteger(item.revision) || item.revision < 0) return undefined
  const query = new URLSearchParams({ draft: item.draft_id, revision: String(item.revision) })
  if (item.collection === 'entities' && item.record_id && validAuthoringId.test(item.record_id)) query.set('entry', item.record_id)
  return `/worlds/${item.world_id}/draft/?${query}`
}

function EvidenceList({ evidence, sources, hideRawSourceId = false, expanded, sourceSessionId }: {
  evidence: Evidence[]; sources: Source[]; hideRawSourceId?: boolean; expanded?: boolean; sourceSessionId?: string
}) {
  return <details open={expanded || undefined}><summary>Evidence ({evidence.length})</summary>{evidence.map((item, i) => {
    const source = sources.find(s => s.id === item.source_id)
    const href = originalPassageHref(item, source, sourceSessionId)
    const originalDraft = legacyDraftHref(item)
    return <blockquote key={i}><strong>{originalDraft ? 'Original Draft' : item.purpose === 'author_clarification' ? 'Author clarification' : source?.label || item.source_label ||
      (item.source_id ? (hideRawSourceId ? 'Source passage' : item.source_id) : 'Author action')}</strong>
      {' · ' + item.relation}{item.start !== undefined && <span className="muted"> · Characters {item.start}–{item.end}</span>}
      {item.quote && <p>{item.quote}</p>}{href && <a href={href}>Open original passage</a>}
      {originalDraft && <a href={originalDraft}>Open original scenario revision {item.revision}</a>}</blockquote>
  })}</details>
}

function SourcePassage({ source, focused, start, end }: { source: Source; focused: boolean; start: string | null; end: string | null }) {
  if (!focused || start === null && end === null) return <p className="authoring-prose">{source.text}</p>
  if (!start || !end || !/^\d+$/.test(start) || !/^\d+$/.test(end)) return <p role="alert">The linked original passage is unavailable.</p>
  const characters = Array.from(source.text)
  const first = Number(start), last = Number(end)
  if (!Number.isSafeInteger(first) || !Number.isSafeInteger(last) || first >= last || last > characters.length) return <p role="alert">The linked original passage is unavailable.</p>
  return <p className="authoring-prose">{characters.slice(0, first).join('')}<mark id="source-passage" tabIndex={-1}>{characters.slice(first, last).join('')}</mark>{characters.slice(last).join('')}</p>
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

function SupportingProposalForm({ names, busy, stale, support, create, cancel, initialKind, initial, initialEvidence, sources, sourceSessionId, feedbackOrigin }: {
  names: Map<string, string>; busy: boolean; stale: boolean; support: SupportSelection[]
  create: (kind: string, value: Content) => Promise<boolean>; cancel: () => void
  initialKind?: string; initial?: Content; initialEvidence?: Evidence[]; sources: Source[]; sourceSessionId: string; feedbackOrigin?: FeedbackOrigin
}) {
  const [kind, setKind] = useState(initialKind ?? 'placement')
  const [value, setValue] = useState<Content>(() => initial || ({ ...blankContent(), time: { ...unknownTime(), domain: 'presentation' } }))
  const count = new Set(support.flatMap(item => item.evidence_ids)).size
  useEffect(() => {
    const section = document.getElementById('supporting-repair-proposal')
    section?.focus({ preventScroll: true }); section?.scrollIntoView({ block: 'start' })
  }, [])
  return <section className="authoring-proposal" aria-label="Supporting proposal" id="supporting-repair-proposal" tabIndex={-1}>
    <h3>Supporting proposal</h3>
    <p className="muted">Create pending author-authored material using {count} selected source {count === 1 ? 'excerpt' : 'excerpts'}. Review the new proposal and its links before saving anything to your draft.</p>
    {initialEvidence && <EvidenceList evidence={initialEvidence} sources={sources} sourceSessionId={sourceSessionId} expanded hideRawSourceId />}
    {feedbackOrigin && value.commitment !== 'open' && <p role="status">Keep the unresolved review question open until it is clarified.</p>}
    {stale && <p role="status" className="notice">The relationship review has changed. Select evidence from the current check before creating a supporting proposal.</p>}
    <form onSubmit={event => {
      event.preventDefault()
      if (busy || stale) return
      void create(kind, { ...value, qualifiers: value.qualifiers.filter(Boolean), classifications: value.classifications.filter(Boolean), alternatives: value.alternatives.filter(Boolean) })
    }}>
      <label className="field">Material kind<select value={kind} disabled={!!feedbackOrigin} onChange={event => setKind(event.target.value)}>{manualKinds.map(k => <option key={k}>{k}</option>)}</select></label>
      <ContentFields value={value} setValue={setValue} names={names} />
      <div className="authoring-actions"><button className="button primary" disabled={busy || stale || !value.title.trim() || !value.description.trim() || !!feedbackOrigin && value.commitment !== 'open'}>Create supporting proposal</button>
        <button type="button" className="button secondary" disabled={busy} onClick={cancel}>Cancel supporting proposal</button></div>
    </form>
  </section>
}

function ProposalCard({ proposal, sources, names, candidateNames, decide, working, focused, sourceIds, sourceSessionId, supportingBusy, beginSupport }: {
  proposal: Proposal; sources: Source[]; names: Map<string, string>; candidateNames: Map<string, string>; working: boolean; focused?: boolean
  sourceIds: string[]; sourceSessionId: string; supportingBusy: boolean
  beginSupport: (proposal: Proposal, evidence: Evidence[]) => Promise<boolean>
  decide: (proposal: Proposal, decision: string, content?: Content, structure?: ReviewStructure, confirmPolarity?: boolean, clarification?: string) => Promise<boolean>
}) {
  const [editing, setEditing] = useState(false)
  const [content, setContent] = useState(proposal.payload)
  const [group, setGroup] = useState(proposal.group)
  const [requires, setRequires] = useState(proposal.explicit_dependencies)
  const [nextRequirement, setNextRequirement] = useState('')
  const [confirmPolarity, setConfirmPolarity] = useState(false)
  const [clarification, setClarification] = useState('')
  const [selectingSupport, setSelectingSupport] = useState(false)
  const [selectedSupport, setSelectedSupport] = useState<string[]>([])
  function resetEdit() { setContent(proposal.payload); setGroup(proposal.group); setRequires(proposal.explicit_dependencies); setNextRequirement(''); setConfirmPolarity(false); setClarification('') }
  useEffect(resetEdit, [proposal.review_revision])
  useEffect(() => { setSelectingSupport(false); setSelectedSupport([]) }, [proposal.review_revision, proposal.decision])
  const chosen = proposal.decision === 'saved'
  const authorCreated = proposal.decision_history?.some(decision => decision.reason === 'author_supporting_proposal')
  const supportAnchors = [...new Map(proposal.evidence.filter((item): item is Evidence & { id: string } =>
    typeof item.id === 'string' && /^[0-9a-f]{64}$/.test(item.id) && !!item.source_id && sourceIds.includes(item.source_id) &&
    typeof item.quote === 'string' && !!item.quote && typeof item.start === 'number' && Number.isSafeInteger(item.start) && item.start >= 0 &&
    typeof item.end === 'number' && Number.isSafeInteger(item.end) && item.end > item.start
  ).map(item => [item.id, item])).values()]
  const canSupport = ['pending', 'defer'].includes(proposal.decision) && supportAnchors.length > 0
  return <article className="authoring-proposal" id={'proposal-' + proposal.id} tabIndex={focused ? -1 : undefined}>
    <div className="authoring-heading"><div><span className="muted">{proposal.kind.replaceAll('_', ' ')} · {proposal.operation}{authorCreated && ' · Author-created supporting proposal'}</span>
      <h3>{proposal.payload.title}</h3></div><span className={'authoring-status status-' + proposal.decision}>{proposal.decision}</span></div>
    <p className="authoring-prose">{proposal.payload.description}</p>
    <p className="muted">{proposal.payload.commitment}{proposal.payload.holder && ' · ' + proposal.payload.holder}
      {' · ' + (proposal.payload.basis || 'unknown basis') + ' · ' + (proposal.payload.confidence || 'unknown') + ' confidence'}
      {proposal.payload.time.description && ' · ' + proposal.payload.time.description}</p>
    {proposal.payload.reason && <p>{proposal.payload.reason}</p>}
    {proposal.before && <details><summary>Existing saved values</summary><h4>Before proposed update</h4>
      <PublicationValues value={proposal.before} names={names} /><h4>Proposed values</h4><PublicationValues value={proposal.payload} names={names} /></details>}
    {proposal.payload.qualifiers.length > 0 && <ul>{proposal.payload.qualifiers.map((q, i) => <li key={i}>{q}</li>)}</ul>}
    {proposal.payload.classifications.length > 0 && <p className="muted">Classifications · {proposal.payload.classifications.join(' · ')}</p>}
    <AttributeValues attributes={proposal.payload.attributes} />
    {proposal.polarity_review_required && !chosen && <div className="authoring-fields"><p className="error-message">A property has false or zero together with denied polarity. Check its original evidence. These combinations can reverse or obscure the intended meaning.</p>
      {!editing && <label className="authoring-check"><input type="checkbox" checked={confirmPolarity} onChange={e => setConfirmPolarity(e.target.checked)} />I reviewed the evidence and confirm the stated property and denial mean what I intend.</label>}</div>}
    {proposal.payload.alternatives.length > 0 && <><strong>Alternatives</strong><ul>{proposal.payload.alternatives.map((q, i) => <li key={i}>{q}</li>)}</ul></>}
    {proposal.payload.links.length > 0 && <ul>{proposal.payload.links.map((l, i) => <li key={i}>{l.relation.replaceAll('_', ' ')} → {names.get(l.target) || l.target}{l.role && ' · ' + l.role}{l.qualifier && ' · ' + l.qualifier}</li>)}</ul>}
    {proposal.kind === 'relationship' && proposal.decision !== 'saved' && proposal.decision !== 'reject' && proposal.payload.links.some(link => link.relation === 'subject') !==
      proposal.payload.links.some(link => link.relation === 'object') && <p className="muted" role="note">
        This relationship has only one linked endpoint. Review the evidence and add the other party if supported, or leave the identity open.
      </p>}
    {(proposal.group || proposal.dependencies.length > 0) && <p className="muted">
      {proposal.group && <>Joint group {proposal.group}. </>}{proposal.dependencies.length > 0 && <>Requires {proposal.dependencies.map(id => names.get(id) || id).join(', ')}.</>}</p>}
    <EvidenceList evidence={proposal.evidence} sources={sources} expanded={focused} hideRawSourceId={focused} />
    {canSupport && (selectingSupport ? <section className="authoring-fields" aria-label="Select source support">
      <p>Select the exact excerpts that support the new proposal.</p>
      {supportAnchors.map(item => {
        const source = sources.find(value => value.id === item.source_id)
        const href = originalPassageHref(item, source, sourceSessionId)
        return <blockquote key={item.id}>
          <strong>{source?.label || item.source_label || 'Original source'}</strong> · Characters {item.start}–{item.end} · {item.relation}
          <p>{item.quote}</p>{href && <a href={href}>Open original passage</a>}
          <label className="authoring-check"><input type="checkbox" checked={selectedSupport.includes(item.id)}
            disabled={working || supportingBusy} onChange={event => setSelectedSupport(old =>
              event.target.checked ? [...old, item.id] : old.filter(id => id !== item.id))} />Use this evidence as support</label>
        </blockquote>
      })}
      <div className="authoring-actions"><button className="button primary"
        disabled={working || supportingBusy || editing || !selectedSupport.length} onClick={() => void beginSupport(proposal,
          supportAnchors.filter(item => selectedSupport.includes(item.id))).then(opened => {
            if (opened) { setSelectingSupport(false); setSelectedSupport([]) }
          })}>Prepare supporting proposal</button>
        <button className="button secondary" disabled={working} onClick={() => { setSelectingSupport(false); setSelectedSupport([]) }}>Cancel evidence selection</button>
      </div>
    </section> : <button className="button secondary" disabled={working || supportingBusy || editing}
      onClick={() => { setSelectingSupport(true); setSelectedSupport([]) }}>Add supporting proposal</button>)}
    {JSON.stringify(proposal.original) !== JSON.stringify(proposal.payload) && <details><summary>Original proposal</summary>
      <h4>{authorCreated ? 'Original author values' : 'Original model values'}</h4><PublicationValues value={proposal.original} names={names} />
      <h4>Current reviewed values</h4><PublicationValues value={proposal.payload} names={names} /></details>}
    {!!proposal.decision_history?.length && <details open={focused || undefined}><summary>Review history</summary><ul>{proposal.decision_history.map(d => <li key={d.revision}>Revision {d.revision} · {d.decision} · {d.reason.replaceAll('_', ' ')}
      {d.group && ' · Joint group ' + d.group}{!!d.explicit_dependencies?.length && ' · Prerequisites ' + d.explicit_dependencies.map(id => names.get(id) || id).join(', ')}</li>)}</ul></details>}
    {editing && <><ContentFields value={content} setValue={setContent} names={names} />
      <label className="field">Joint review group (leave blank for separate review)<input value={group} maxLength={100} onChange={e => setGroup(e.target.value)} /></label>
      <h4>Explicit prerequisites</h4><p className="muted">Required linked identities are also checked automatically from the links above.</p>
      {requires.map(id => <div className="authoring-actions" key={id}><span>{names.get(id) || id}</span><button className="button secondary" onClick={() => setRequires(old => old.filter(v => v !== id))}>Remove prerequisite</button></div>)}
      <div className="authoring-actions"><label className="field">Add prerequisite<select value={nextRequirement} onChange={e => setNextRequirement(e.target.value)}><option value="">Choose a proposal</option>
        {[...candidateNames].filter(([id]) => id !== proposal.record_id && !requires.includes(id)).map(([id, title]) => <option key={id} value={id}>{title}</option>)}</select></label>
        <button className="button secondary" disabled={!nextRequirement} onClick={() => { setRequires(old => [...old, nextRequirement]); setNextRequirement('') }}>Add prerequisite</button></div>
      <label className="field">Author clarification (optional)<textarea value={clarification} maxLength={2000} onChange={event => setClarification(event.target.value)} placeholder="Record your exact clarification of the corrected meaning" /></label>
      <button className="button primary" disabled={working} onClick={() => void decide(proposal, 'pending', {
        ...content, qualifiers: content.qualifiers.filter(Boolean), classifications: content.classifications.filter(Boolean), alternatives: content.alternatives.filter(Boolean),
      }, { group, explicit_dependencies: requires }, undefined, clarification.trim() ? clarification : undefined).then(saved => { if (saved) setEditing(false) })}>Apply correction for review</button></>}
    {!chosen && <div className="authoring-actions">
      <button className="button primary" disabled={working || editing || proposal.polarity_review_required && !confirmPolarity} onClick={() => void decide(proposal, 'accept', undefined, undefined, confirmPolarity)}>Accept</button>
      <button className="button secondary" disabled={working || editing || proposal.polarity_review_required && !confirmPolarity} onClick={() => void decide(proposal, 'open', undefined, undefined, confirmPolarity)}>Keep open</button>
      <button className="button secondary" disabled={working || editing} onClick={() => void decide(proposal, 'defer')}>Defer</button>
      <button className="button secondary" disabled={working || editing} onClick={() => void decide(proposal, 'reject')}>Reject</button>
      <button className="button secondary" disabled={working} onClick={() => { resetEdit(); setEditing(!editing) }}>{editing ? 'Cancel edit' : 'Edit proposal'}</button>
    </div>}
  </article>
}

type RecordSnapshot = { revision: number; payload: Content; active?: boolean; evidence: Evidence[];
  proposal_id?: string | null; proposal_run_id?: string | null; proposal_session_id?: string | null }
type RecordHistory = {
  record: Record; history: (RecordSnapshot & { created_at: string })[]
  reversal?: { payload: Content; active: boolean; conflicts: string[] }
}
type ReuseComparison = {
  origin: { workspace_id: string; id: string; kind: string; pinned: RecordSnapshot; current: Record }
  local: { initial: RecordSnapshot; current: Record }
  upstream_changed_fields: string[]; local_changed_fields: string[]
}
type PublicationPreview = { digest: string; wiki_revision: number; items: {
  id: string; revision: number; kind: string; prior: unknown; mapped: unknown; retained_in_draft: unknown
}[] }
type PublicationStatus = {
  state?: 'queued' | 'pending' | 'running' | 'complete' | 'failed' | 'cancelled'
  receipt_id: string; effects: { id: string }[]; readback: { id: string; status: string }[]
  wiki_revision: number; workspace_revision: number; verified?: boolean
  pending?: { state: string; processed: number; checks: number; validation_complete?: boolean }
  error?: { code?: string; message?: string }
}
type PublicationStatuses = { workspace: string; rows: PublicationStatus[]; unavailable: boolean }

function publicationActive(result: PublicationStatus) {
  return result.state === 'queued' || result.state === 'pending' || result.state === 'running'
}

function completedPublication(result: PublicationStatus) {
  return result.state === undefined || result.state === 'complete'
}

function hasPublicationReadback(result: PublicationStatus) {
  return completedPublication(result) && Array.isArray(result.effects) && Array.isArray(result.readback) &&
    result.effects.length > 0 && result.readback.length === result.effects.length &&
    result.effects.every(effect => result.readback.filter(item => item.id === effect.id).length === 1)
}

function publicationNotice(result: PublicationStatus, names: Map<string, string>) {
  if (!hasPublicationReadback(result)) return 'Independent Wiki publication readback is incomplete.'
  const confirmed = result.readback.filter(effect => effect.status === 'current_confirmed').length
  if (confirmed === result.effects.length && result.verified !== false) return `${confirmed} world records published and verified.`
  const remaining = result.readback.filter(effect => effect.status !== 'current_confirmed')
  return `${result.effects.length} publication effects recorded. ${confirmed} current records confirmed.` +
    (remaining.length ? ` ${remaining.map(effect => (names.get(effect.id) || 'Saved record') + ' (' + effect.status.replaceAll('_', ' ') + ')').join(', ')}.` : '')
}

const publicationStorageKey = (accountId: string, workspaceId: string) => `cgs.authoring-publications.${accountId}.${workspaceId}`

function readPublicationReceipts(accountId: string, workspaceId: string) {
  try {
    const value = JSON.parse(sessionStorage.getItem(publicationStorageKey(accountId, workspaceId)) || '[]')
    return new Set<string>(Array.isArray(value) ? value.filter(id => typeof id === 'string' && validAuthoringId.test(id)) : [])
  } catch { return new Set<string>() }
}

function storePublicationReceipts(accountId: string, workspaceId: string, receipts: Set<string>) {
  try {
    const key = publicationStorageKey(accountId, workspaceId)
    if (receipts.size) sessionStorage.setItem(key, JSON.stringify([...receipts]))
    else sessionStorage.removeItem(key)
  } catch { /* Active receipts can also be rediscovered from the server. */ }
}

function mergePublications(current: PublicationStatuses, workspace: string, rows: PublicationStatus[], unavailable = false, hidden: Set<string> = new Set()) {
  const merged = new Map((current.workspace === workspace ? current.rows : []).filter(row => !hidden.has(row.receipt_id))
    .map(row => [row.receipt_id, row] as const))
  rows.forEach(row => merged.set(row.receipt_id, row))
  return { workspace, rows: [...merged.values()], unavailable }
}

function PublicationReceiptPanel({ rows, unavailable, names, busy, cancel }: {
  rows: PublicationStatus[]; unavailable: boolean; names: Map<string, string>; busy: boolean; cancel: (receiptId: string) => void
}) {
  if (!rows.length && !unavailable) return null
  return <section className="authoring-proposal" aria-label="Wiki publication status"><h3>Wiki publication status</h3>
    {unavailable && <p role="status" className="muted">Publication status is temporarily unavailable. Checking again.</p>}
    {rows.map(row => <div className="authoring-row" key={row.receipt_id}><div>
      {publicationActive(row) ? <>
        <p role="status"><strong>{row.pending?.validation_complete ? 'Validation complete, awaiting publication' :
          row.state === 'running' || row.pending?.state === 'running' ? 'Publication validation running' : 'Publication queued for validation'}</strong></p>
        {row.pending && <p className="muted">{row.pending.processed.toLocaleString()} contexts processed · {row.pending.checks.toLocaleString()} checks</p>}
        <p className="muted">The reviewed draft remains available while canonical validation runs.</p>
      </> : row.state === 'cancelled' || row.state === 'failed' ? <>
        <p role="status"><strong>{row.state === 'cancelled' ? 'Publication cancelled' : 'Publication failed'}</strong></p>
        <p>{row.error?.message || 'The authoring draft remains saved for review.'}</p>
      </> : <p role="status">{publicationNotice(row, names)}</p>}
    </div>{publicationActive(row) && <button className="button secondary" disabled={busy} onClick={() => cancel(row.receipt_id)}>Cancel pending publication</button>}</div>)}
  </section>
}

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

function ReuseComparisonPanel({ comparison, names, sources, sourceSessionId }: {
  comparison: ReuseComparison; names: Map<string, string>; sources: Source[]; sourceSessionId?: string
}) {
  const snapshots = [
    { label: 'Personal origin at reuse', value: comparison.origin.pinned },
    { label: 'Current personal origin', value: comparison.origin.current },
    { label: 'Initial local record', value: comparison.local.initial },
    { label: 'Current local record', value: comparison.local.current },
  ]
  const changes = (fields: string[]) => fields.length ? fields.map(field => field.replaceAll('_', ' ')).join(', ') : 'None'
  return <section aria-label="Reuse comparison"><h4>Reuse comparison</h4>
    <p className="muted">Review the independent versions before making an explicit local correction.</p>
    <p><strong>Personal origin changes</strong> — {changes(comparison.upstream_changed_fields)}</p>
    <p><strong>Local record changes</strong> — {changes(comparison.local_changed_fields)}</p>
    {snapshots.map(({ label, value }) => <details key={label}><summary>{label} · Revision {value.revision} · {value.active === false ? 'Retired' : 'Active'}</summary>
      <PublicationValues value={value.payload} names={names} />
      <EvidenceList evidence={value.evidence} sources={sources} sourceSessionId={sourceSessionId} hideRawSourceId />
    </details>)}
  </section>
}

function SavedCard({ account, record, workspace, sources, names, refresh, report, focused, sourceSessionId, developed }: {
  account: SignedInSession; record: Record; workspace: Workspace; sources: Source[]; names: Map<string, string>
  refresh: () => Promise<unknown>; report: (error: unknown) => void
  focused?: boolean; sourceSessionId?: string; developed: (record: Record) => void
}) {
  const [editing, setEditing] = useState(false)
  const [content, setContent] = useState(record.payload)
  const [history, setHistory] = useState<RecordHistory>()
  const [reverse, setReverse] = useState<number>()
  const [pending, setPending] = useState(false)
  const [promotion, setPromotion] = useState<{ kind: string; payload: Content; revision: number; workspaceRevision: number }>()
  const [comparison, setComparison] = useState<ReuseComparison>()
  const reuseOrigin = record.evidence.findLast(item => ['author_reuse', 'author_promotion'].includes(item.relation))?.relation === 'author_reuse'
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
      setEditing(false); setHistory(undefined); setReverse(undefined); setComparison(undefined); await refresh()
    } catch (err) { report(err) } finally { setPending(false) }
  }
  async function promote() {
    if (!promotion?.kind) return
    setPending(true)
    try {
      const result = await post<{ record: Record }>(path + '/promote', account, {
        expected_revision: promotion.revision, expected_workspace_revision: promotion.workspaceRevision,
        kind: promotion.kind, payload: { ...promotion.payload, qualifiers: promotion.payload.qualifiers.filter(Boolean),
          classifications: promotion.payload.classifications.filter(Boolean), alternatives: promotion.payload.alternatives.filter(Boolean) },
      }, crypto.randomUUID())
      setPromotion(undefined); await refresh(); developed(result.record)
    } catch (err) { report(err) } finally { setPending(false) }
  }
  async function compare() {
    setPending(true)
    try { setComparison(await request<ReuseComparison>(ROOT + path + '/reuse-comparison')) }
    catch (err) { report(err) } finally { setPending(false) }
  }
  return <article className="authoring-proposal" id={'saved-' + record.id} tabIndex={focused ? -1 : undefined}>
    <span className="muted">{record.kind} · revision {record.revision}</span><h3>{record.payload.title}</h3>
    <p className="authoring-prose">{record.payload.description}</p><p>{record.payload.commitment}</p>
    {record.payload.classifications.length > 0 && <p className="muted">Classifications · {record.payload.classifications.join(' · ')}</p>}
    {record.payload.qualifiers.length > 0 && <ul>{record.payload.qualifiers.map((q, i) => <li key={i}>{q}</li>)}</ul>}
    <AttributeValues attributes={record.payload.attributes} />
    {record.payload.links.length > 0 && <ul>{record.payload.links.map((l, i) => <li key={i}>{l.relation} → <a href={'#saved-' + l.target}>{names.get(l.target) || l.target}</a></li>)}</ul>}
    <EvidenceList evidence={record.evidence} sources={sources} sourceSessionId={sourceSessionId} expanded={focused} hideRawSourceId={focused} />
    {focused && !record.evidence.some(item => originalPassageHref(item, sources.find(source => source.id === item.source_id), sourceSessionId)) &&
      <p className="muted">An exact original passage is unavailable for this record.</p>}
    <div className="authoring-actions">
      <button className="button secondary" disabled={pending || Boolean(promotion)} onClick={() => { setEditing(!editing); setContent(record.payload) }}>{editing ? 'Cancel edit' : 'Edit saved record'}</button>
      <button className="button secondary" disabled={pending} onClick={() => history ? setHistory(undefined) : void inspect()}>History</button>
      {record.kind === 'note' && <button className="button secondary" disabled={pending || editing} onClick={() => setPromotion(promotion ? undefined : {
        kind: '', payload: record.payload, revision: record.revision, workspaceRevision: workspace.revision,
      })}>{promotion ? 'Cancel promotion' : 'Promote note'}</button>}
      {reuseOrigin && <button className="button secondary" disabled={pending} onClick={() =>
        comparison ? setComparison(undefined) : void compare()}>{comparison ? 'Close reuse comparison' : 'Compare reused material'}</button>}
    </div>
    {editing && <><ContentFields value={content} setValue={setContent} names={names} /><button className="button primary" disabled={pending} onClick={() => void save('edit')}>Save correction</button></>}
    {promotion && <section aria-label="Promote saved note" className="authoring-fields"><h4>Develop a typed draft</h4>
      <p className="muted">The saved note remains available as the origin of the new typed record.</p>
      <label className="field">Develop as<select value={promotion.kind} onChange={event => setPromotion({ ...promotion, kind: event.target.value })}>
        <option value="">Choose record kind</option>{manualKinds.filter(kind => kind !== 'note').map(kind => <option key={kind}>{kind}</option>)}
      </select></label>
      <ContentFields value={promotion.payload} setValue={value => setPromotion({ ...promotion, payload: value })} names={names} />
      <button className="button primary" disabled={pending || !promotion.kind || !promotion.payload.title.trim()} onClick={() => void promote()}>Save developed draft</button>
    </section>}
    {comparison && <ReuseComparisonPanel comparison={comparison} names={names} sources={sources} sourceSessionId={sourceSessionId} />}
    {history && <section><h4>Saved revisions</h4>{history.history.map(r => <div className="authoring-row" key={r.revision}><div>
      <strong>Revision {r.revision}</strong><p>{r.payload.title} · {r.active ? 'Active' : 'Retired'}</p><p>{r.payload.description}</p>
      {r.proposal_session_id && r.proposal_run_id && r.proposal_id &&
        [r.proposal_session_id, r.proposal_run_id, r.proposal_id].every(id => validAuthoringId.test(id)) &&
        <a href={'/authoring/?' + new URLSearchParams({ session: r.proposal_session_id, run: r.proposal_run_id, proposal: r.proposal_id }).toString()}>Open saved proposal decision</a>}
      <details><summary>Structured values and evidence</summary><PublicationValues value={r.payload} names={names} />
        <EvidenceList evidence={r.evidence} sources={sources} sourceSessionId={sourceSessionId} hideRawSourceId /></details></div>
      <button className="button secondary" disabled={pending} onClick={() => void inspect(r.revision)}>Preview reversal</button></div>)}
      {history.reversal && <div className="notice"><strong>Proposed reversal of revision {reverse}</strong><p>{history.reversal.payload.title} · {history.reversal.active ? 'Active' : 'Retired'}</p>
        <PublicationValues value={history.reversal.payload} names={names} />{history.reversal.conflicts.length > 0 && <p>Conflicts — {history.reversal.conflicts.join(', ')}</p>}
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
  const [focusedRecordId, setFocusedRecordId] = useState(query.get('record') || '')
  const [focusedProposalId, setFocusedProposalId] = useState(query.get('proposal') || '')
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
  const [approveDirectDraft, setApproveDirectDraft] = useState(false)
  const [includeWorkspace, setIncludeWorkspace] = useState(true)
  const [includeWiki, setIncludeWiki] = useState(false)
  const [contextScope, setContextScope] = useState<ContextScope>()
  const [reuseReads, setReuseReads] = useState(false)
  const [allow, setAllow] = useState(false)
  const [synthesisTransport, setSynthesisTransport] = useState<'standard' | 'packed'>('standard')
  const [approvePacked, setApprovePacked] = useState(false)
  const [experimentalOptimizations, setExperimentalOptimizations] = useState(false)
  const [compactSourceResponses, setCompactSourceResponses] = useState(false)
  const [compactIncrementalGlobal, setCompactIncrementalGlobal] = useState(false)
  const [parallelWorkers, setParallelWorkers] = useState(2)
  const [seededParallelMapping, setSeededParallelMapping] = useState(false)
  const [sourceAffinityMapping, setSourceAffinityMapping] = useState(false)
  const [tokenBudgetInput, setTokenBudgetInput] = useState('')
  const tokenBudget = positiveTokenLimit(tokenBudgetInput)
  const tokenBudgetInvalid = tokenBudgetInput !== '' && tokenBudget === undefined
  const [tab, setTab] = useState<'review' | 'source' | 'saved'>('source')
  const [filter, setFilter] = useState('')
  const [reviewFilter, setReviewFilter] = useState('')
  const [reviewDecision, setReviewDecision] = useState('all')
  const [reviewKind, setReviewKind] = useState('all')
  const [reviewGroup, setReviewGroup] = useState<string | null>(null)
  const [reviewRisk, setReviewRisk] = useState('all')
  const [reviewPage, setReviewPage] = useState(1)
  const [repairSupport, setRepairSupport] = useState<{ snapshotToken: string; revisionKey: string; support: SupportSelection[]; initialKind?: string; initial?: Content; initialEvidence?: Evidence[]; feedbackOrigin?: FeedbackOrigin }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [excluded, setExcluded] = useState<string[]>([])
  const [publishSelected, setPublishSelected] = useState<string[]>([])
  const [reuseSelected, setReuseSelected] = useState<string[]>([])
  const [publication, setPublication] = useState<PublicationPreview>()
  const [publicationStatuses, setPublicationStatuses] = useState<PublicationStatuses>({ workspace: '', rows: [], unavailable: false })
  const [publicationRefresh, setPublicationRefresh] = useState(0)
  const publicationReceipts = useRef(new Map<string, Set<string>>())
  const publicationSubmission = useRef<{ workspace: string; digest: string; key: string } | undefined>(undefined)
  const [pendingRequests, setPendingRequests] = useState(() => pendingAuthoringRequests(account.account_id))
  const [recoveryChecks, setRecoveryChecks] = useState<{ [key: string]: RecoveryCheck }>({})
  const autoCheckedRequests = useRef(new Set<string>())
  const checkingRequests = useRef(new Set<string>())
  const [facet, setFacet] = useState<'all' | 'world' | 'story' | 'open'>('all')
  const focusedRecord = detail?.records.find(record => record.id === focusedRecordId)
  const focusedProposal = run?.proposals?.find(proposal => proposal.id === focusedProposalId)
  const requestedSourceId = query.get('source') || ''
  const focusedSourceAvailable = Boolean(detail?.sources.some(source => source.id === requestedSourceId))
  const publicationWorkspace = detail?.workspace.world_id ? detail.workspace.id : ''
  const currentSession = useRef(sessionId)
  const currentRunId = useRef(runId)
  const runRefresh = useRef<{ sequence: number; scope: string; token?: string; controller?: AbortController }>({ sequence: 0, scope: '' })
  currentRunId.current = runId
  const currentPublicationWorkspace = useRef(publicationWorkspace)
  currentSession.current = sessionId
  currentPublicationWorkspace.current = publicationWorkspace

  const report = useCallback((err: unknown) => { if (!onAuthError(err)) setError(failure(err)) }, [onAuthError])
  const reloadConnections = useCallback(async () => {
    setConnections(await request<ConnectionState>(ROOT + '/connections'))
  }, [])
  const reloadList = useCallback(async () => {
    const value = await request<{ sessions: Session[]; workspaces: Workspace[] }>(ROOT + '/sessions')
    setSessions(value.sessions); setWorkspaces(value.workspaces)
    return value
  }, [])
  const reloadSession = useCallback(async (id: string) => {
    const value = await request<SessionDetail>(ROOT + '/sessions/' + id)
    setDetail(current => currentSession.current === id ? value : current)
    return value
  }, [])
  const receiptsFor = useCallback((workspace: string) => {
    let receipts = publicationReceipts.current.get(workspace)
    if (!receipts) {
      receipts = readPublicationReceipts(account.account_id, workspace)
      publicationReceipts.current.set(workspace, receipts)
    }
    return receipts
  }, [account.account_id])
  const rememberPublication = useCallback((workspace: string, result: PublicationStatus) => {
    if (!validAuthoringId.test(result.receipt_id)) return
    const receipts = receiptsFor(workspace)
    if (result.state === 'failed' || result.state === 'cancelled' || hasPublicationReadback(result)) receipts.delete(result.receipt_id)
    else receipts.add(result.receipt_id)
    storePublicationReceipts(account.account_id, workspace, receipts)
  }, [account.account_id, receiptsFor])
  const showPublication = useCallback((workspace: string, result: PublicationStatus) => {
    rememberPublication(workspace, result)
    if (currentPublicationWorkspace.current === workspace) {
      setPublicationStatuses(current => mergePublications(current, workspace, [result]))
    }
  }, [rememberPublication])
  const checkRecovery = useCallback(async (pending: PendingAuthoringRequest) => {
    if (checkingRequests.current.has(pending.key)) return
    autoCheckedRequests.current.add(pending.key)
    checkingRequests.current.add(pending.key)
    setRecoveryChecks(current => ({ ...current, [pending.key]: { state: 'checking' } }))
    try {
      const receipt = await recoverAuthoringRequest(pending)
      if (!receipt) {
        setRecoveryChecks(current => ({ ...current, [pending.key]: { state: 'unresolved' } }))
        return
      }
      setRecoveryChecks(current => ({ ...current, [pending.key]: { state: 'found', receipt } }))
      void reloadList().catch(report)
      if (receipt.operation === 'publish' && validAuthoringId.test(receipt.workspace_id) && validAuthoringId.test(receipt.receipt_id)) {
        const receipts = receiptsFor(receipt.workspace_id)
        receipts.add(receipt.receipt_id)
        storePublicationReceipts(account.account_id, receipt.workspace_id, receipts)
        setPublicationRefresh(value => value + 1)
      }
    } catch (err) {
      if (!onAuthError(err)) setRecoveryChecks(current => ({ ...current, [pending.key]: { state: 'unavailable' } }))
    } finally { checkingRequests.current.delete(pending.key) }
  }, [account.account_id, onAuthError, receiptsFor, reloadList, report])
  useEffect(() => {
    const refresh = () => setPendingRequests(pendingAuthoringRequests(account.account_id))
    window.addEventListener(authoringRequestsChanged, refresh)
    refresh()
    return () => window.removeEventListener(authoringRequestsChanged, refresh)
  }, [account.account_id])
  useEffect(() => {
    pendingRequests.forEach(pending => { if (!autoCheckedRequests.current.has(pending.key)) void checkRecovery(pending) })
  }, [pendingRequests, checkRecovery])
  const reloadRun = useCallback(async (sid: string, rid: string, conditional = false) => {
    if (currentSession.current !== sid || currentRunId.current !== rid) return
    const scope = sid + '/' + rid
    const prior = runRefresh.current
    if (conditional && prior.scope === scope && prior.controller) return
    prior.controller?.abort()
    const controller = new AbortController()
    const sequence = prior.sequence + 1
    const token = conditional && prior.scope === scope ? prior.token : undefined
    runRefresh.current = { sequence, scope, token, controller }
    const current = () => runRefresh.current.sequence === sequence && currentSession.current === sid && currentRunId.current === rid
    try {
      const value = await request<RunRefresh>(ROOT + '/sessions/' + sid + '/runs/' + rid, {
        signal: controller.signal, cache: 'no-store',
        headers: token ? { 'X-CGS-Run-Refresh': token } : {},
      })
      if (!current()) return
      if ('unchanged' in value) {
        // An unchanged receipt is meaningful only for the exact displayed snapshot.
        if (!token || value.refresh_token !== token) runRefresh.current.token = undefined
      } else {
        runRefresh.current.token = value.state === 'complete' ? value.refresh_token : undefined
        setRun(value)
      }
    } catch (err) {
      if (!current() || controller.signal.aborted) return
      runRefresh.current.token = undefined
      if (err instanceof ApiError && [401, 403, 404].includes(err.status)) {
        setRun(undefined)
        setDetail(undefined)
      }
      throw err
    } finally {
      if (runRefresh.current.sequence === sequence) runRefresh.current.controller = undefined
    }
  }, [])
  useEffect(() => {
    void Promise.all([reloadConnections(), reloadList(), listWorlds().then(p => setWorlds(p.items))]).catch(report)
  }, [reloadConnections, reloadList, report])
  useEffect(() => {
    const timer = window.setInterval(() => void reloadConnections().catch(report), 3000)
    return () => window.clearInterval(timer)
  }, [reloadConnections, report])
  useEffect(() => {
    setDetail(undefined); setRun(undefined); setRunId(''); setSelectedSources([]); setAllow(false); setTokenBudgetInput('')
    setSynthesisTransport('standard'); setApprovePacked(false); setApproveDirectDraft(false); setExperimentalOptimizations(false)
    setPublishSelected([]); setPublication(undefined); setReuseSelected([]); setReuseReads(false); setCompactIncrementalGlobal(false); setContextScope(undefined)
    const params = new URLSearchParams(window.location.search)
    if (!sessionId || !validAuthoringId.test(sessionId)) {
      if (params.has('record') || params.has('source')) setError('The linked authoring material is unavailable.')
      return
    }
    let active = true
    void request<SessionDetail>(ROOT + '/sessions/' + sessionId).then(value => {
      if (!active) return
      setDetail(value); setSelectedSources(value.sources.map(s => s.id))
      const currentParams = new URLSearchParams(window.location.search)
      const linkedRun = currentParams.get('run')
      setFocusedProposalId(linkedRun ? currentParams.get('proposal') || '' : '')
      if (linkedRun) {
        if (value.runs.some(item => item.id === linkedRun)) setRunId(linkedRun)
        else setError('The linked analysis is unavailable.')
      } else if (value.runs.length) setRunId(value.runs[0].id)
      const linkedRecord = currentParams.has('source') ? '' : currentParams.get('record') || ''
      setFocusedRecordId(linkedRecord)
      if (linkedRecord) { setFilter(''); setFacet('all'); setTab('saved') }
      else if (currentParams.get('tab') === 'saved') { setFilter(''); setFacet('all'); setTab('saved') }
      else if (linkedRun) setTab('review')
      else setTab(currentParams.has('source') || !value.runs.length ? 'source' : 'review')
    }, err => {
      if (!active) return
      if ((params.has('record') || params.has('source')) && err instanceof ApiError && [403, 404].includes(err.status)) {
        setError('The linked authoring material is unavailable.')
      } else report(err)
    })
    return () => { active = false }
  }, [sessionId, report])
  useEffect(() => {
    if (tab !== 'saved' || !focusedRecord?.id) return
    const frame = window.requestAnimationFrame(() => {
      const article = document.getElementById('saved-' + focusedRecord.id)
      article?.focus({ preventScroll: true }); article?.scrollIntoView({ block: 'start' })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [tab, focusedRecord?.id])
  useEffect(() => {
    if (tab !== 'review' || !focusedProposal?.id) return
    const frame = window.requestAnimationFrame(() => {
      const article = document.getElementById('proposal-' + focusedProposal.id)
      article?.focus({ preventScroll: true }); article?.scrollIntoView({ block: 'start' })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [tab, focusedProposal?.id])
  useEffect(() => {
    if (tab !== 'source' || !requestedSourceId || !focusedSourceAvailable) return
    const frame = window.requestAnimationFrame(() => {
      const mark = document.getElementById('source-passage')
      mark?.focus({ preventScroll: true }); mark?.scrollIntoView({ block: 'center' })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [tab, requestedSourceId, focusedSourceAvailable])
  useEffect(() => {
    if (!publicationWorkspace || !sessionId) return
    const controller = new AbortController()
    const workspace = publicationWorkspace, session = sessionId
    const path = ROOT + '/workspaces/' + workspace + '/publication'
    const receipts = receiptsFor(workspace)
    let timer: number | undefined
    let stopped = false
    let discovered = false
    let refreshDraft = false
    setPublicationStatuses(current => current.workspace === workspace ? current : { workspace, rows: [], unavailable: false })
    async function poll() {
      try {
        const listed = await request<{ publications: PublicationStatus[] }>(path, { signal: controller.signal })
        if (controller.signal.aborted) return
        discovered = true
        for (const row of listed.publications) {
          if (validAuthoringId.test(row.receipt_id)) receipts.add(row.receipt_id)
        }
        storePublicationReceipts(account.account_id, workspace, receipts)
        const ids = [...receipts]
        const responses = await Promise.allSettled(ids.map(id => request<PublicationStatus>(path + '?receipt=' + id, { signal: controller.signal })))
        if (controller.signal.aborted) return
        const updates: PublicationStatus[] = []
        const hidden = new Set<string>()
        let unavailable = false
        for (const [index, result] of responses.entries()) {
          if (result.status === 'fulfilled' && result.value.receipt_id === ids[index]) {
            updates.push(result.value)
            rememberPublication(workspace, result.value)
          } else if (result.status === 'rejected' && result.reason instanceof ApiError && [403, 404].includes(result.reason.status)) {
            receipts.delete(ids[index]); hidden.add(ids[index])
          } else {
            unavailable = true
            if (result.status === 'rejected' && onAuthError(result.reason)) stopped = true
          }
        }
        storePublicationReceipts(account.account_id, workspace, receipts)
        if (currentPublicationWorkspace.current !== workspace) return
        setPublicationStatuses(current => mergePublications(current, workspace, updates, unavailable, hidden))
        refreshDraft = refreshDraft || updates.some(hasPublicationReadback)
        if (refreshDraft && currentSession.current === session) {
          await reloadSession(session)
          refreshDraft = false
        }
      } catch (err) {
        if (controller.signal.aborted) return
        if (onAuthError(err)) stopped = true
        else if (err instanceof ApiError && [403, 404].includes(err.status)) {
          stopped = true
          if (currentPublicationWorkspace.current === workspace) setPublicationStatuses({ workspace, rows: [], unavailable: false })
        } else if (currentPublicationWorkspace.current === workspace) {
          setPublicationStatuses(current => mergePublications(current, workspace, [], receipts.size > 0))
        }
      }
      if (!controller.signal.aborted && !stopped && (!discovered || receipts.size > 0 || refreshDraft)) {
        timer = window.setTimeout(() => void poll(), 2500)
      }
    }
    void poll()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [publicationWorkspace, sessionId, account.account_id, publicationRefresh, receiptsFor, rememberPublication, reloadSession, onAuthError])
  useEffect(() => {
    setExcluded([])
    setRepairSupport(undefined)
    setReviewFilter(''); setReviewDecision('all'); setReviewKind('all'); setReviewRisk('all'); setReviewGroup(null); setReviewPage(1)
  }, [sessionId, runId])
  useEffect(() => {
    setRun(undefined)
    if (!sessionId || !runId) return
    let active = true
    let timer: number | undefined
    async function tick() {
      try {
        await reloadRun(sessionId, runId, true)
      } catch (err) {
        if (active) report(err)
      } finally {
        if (active) timer = window.setTimeout(() => void tick(), 2500)
      }
    }
    void tick()
    return () => {
      active = false
      window.clearTimeout(timer)
      const prior = runRefresh.current
      if (prior.scope === sessionId + '/' + runId) {
        prior.controller?.abort()
        runRefresh.current = { sequence: prior.sequence + 1, scope: '' }
      }
    }
  }, [sessionId, runId, account.account_id, report, reloadRun])

  function choose(id: string) {
    setSessionId(id)
    setFocusedRecordId('')
    setFocusedProposalId('')
    setError('')
    const url = new URL(window.location.href)
    url.search = id ? '?session=' + id : ''
    window.history.replaceState(null, '', url)
  }
  function clearRecordFocus() {
    setFocusedRecordId('')
    const url = new URL(window.location.href)
    url.searchParams.delete('record')
    window.history.replaceState(null, '', url)
  }
  function clearProposalFocus() {
    setFocusedProposalId('')
    const url = new URL(window.location.href)
    url.searchParams.delete('proposal')
    window.history.replaceState(null, '', url)
  }
  function focusRepairProposal(proposalId: string) {
    setFocusedProposalId(proposalId); setReviewPage(1); setTab('review')
    const url = new URL(window.location.href)
    url.searchParams.set('session', sessionId); url.searchParams.set('run', runId); url.searchParams.set('proposal', proposalId)
    window.history.replaceState(null, '', url)
  }
  async function act(operation: () => Promise<void>) {
    if (busy) return false
    setBusy(true); setError(''); setNotice('')
    try { await operation(); return true } catch (err) { report(err); return false } finally { setBusy(false) }
  }
  function publishReviewed() {
    if (!publication || !detail || !publicationWorkspace) return
    const preview = publication, workspace = publicationWorkspace, session = sessionId
    void act(async () => {
      const previous = publicationSubmission.current
      const key = previous?.workspace === workspace && previous.digest === preview.digest ? previous.key : crypto.randomUUID()
      publicationSubmission.current = { workspace, digest: preview.digest, key }
      const result = await post<PublicationStatus>('/workspaces/' + workspace + '/publication', account, {
        operation: 'publish', selection: preview.items.map(item => ({ id: item.id, revision: item.revision })), reviewed_digest: preview.digest,
      }, key)
      publicationSubmission.current = undefined
      if (result.state !== undefined || !hasPublicationReadback(result)) {
        showPublication(workspace, result)
        setPublicationRefresh(value => value + 1)
      }
      if (currentSession.current !== session) return
      setPublication(undefined); setPublishSelected([])
      if (hasPublicationReadback(result)) {
        if (result.state === undefined) setNotice(publicationNotice(result, names))
        await reloadSession(session)
      }
    })
  }
  function cancelPendingPublication(receiptId: string) {
    if (!publicationWorkspace) return
    const workspace = publicationWorkspace, session = sessionId
    void act(async () => {
      try {
        const result = await post<PublicationStatus>('/workspaces/' + workspace + '/publication', account,
          { operation: 'cancel', receipt_id: receiptId })
        showPublication(workspace, result)
        if (hasPublicationReadback(result) && currentSession.current === session) await reloadSession(session)
      } finally { setPublicationRefresh(value => value + 1) }
    })
  }
  function reopenRecovered(pending: PendingAuthoringRequest, receipt: AuthoringReceipt) {
    void act(async () => {
      const pathSession = pending.path.match(/^\/sessions\/([^/]+)(?:\/|$)/)?.[1]
      if (['create_session', 'assign_session', 'reuse_personal'].includes(receipt.operation) &&
          (!receipt.references.session_id || !validAuthoringId.test(receipt.references.session_id))) {
        setError('The recovered authoring session is unavailable.'); return
      }
      if (['add_source', 'start_run'].includes(receipt.operation) && (!pathSession || !validAuthoringId.test(pathSession))) {
        setError('The recovered authoring session is unavailable.'); return
      }
      let destination = receipt.references.session_id || pathSession ||
        (detail?.workspace.id === receipt.workspace_id ? sessionId : sessions.find(item => item.workspace_id === receipt.workspace_id)?.id)
      if (!destination || !validAuthoringId.test(destination)) {
        const latest = await reloadList()
        destination = latest.sessions.find(item => item.workspace_id === receipt.workspace_id)?.id
      }
      if (!destination || !validAuthoringId.test(destination)) {
        setError('The recovered authoring session is unavailable.')
        return
      }
      const params = new URLSearchParams({ session: destination })
      if (receipt.operation === 'add_source') {
        if (!receipt.references.source_id || !validAuthoringId.test(receipt.references.source_id)) {
          setError('The recovered source reference is unavailable.'); return
        }
        params.set('source', receipt.references.source_id)
      } else if (['start_run', 'checkpoint_review', 'create_repair_proposal'].includes(receipt.operation)) {
        if (!receipt.references.run_id || !validAuthoringId.test(receipt.references.run_id)) {
          setError('The recovered analysis reference is unavailable.'); return
        }
        params.set('run', receipt.references.run_id)
        if (receipt.operation === 'create_repair_proposal') {
          if (!receipt.references.proposal_id || !validAuthoringId.test(receipt.references.proposal_id)) {
            setError('The recovered supporting proposal reference is unavailable.'); return
          }
          params.set('proposal', receipt.references.proposal_id)
        }
      } else if (['create_manual', 'edit_record', 'promote_note'].includes(receipt.operation)) {
        if (!receipt.references.record_id || !validAuthoringId.test(receipt.references.record_id)) {
          setError('The recovered saved record reference is unavailable.'); return
        }
        params.set('record', receipt.references.record_id)
      } else if (['save_selection', 'reuse_personal', 'publish', 'legacy_import'].includes(receipt.operation)) {
        params.set('tab', 'saved')
      }
      if (receipt.operation === 'publish') {
        if (!validAuthoringId.test(receipt.receipt_id) || !validAuthoringId.test(receipt.workspace_id)) {
          setError('The recovered publication receipt is unavailable.'); return
        }
        const receipts = receiptsFor(receipt.workspace_id)
        receipts.add(receipt.receipt_id)
        storePublicationReceipts(account.account_id, receipt.workspace_id, receipts)
      }
      clearAuthoringRequest(account.account_id, pending.key)
      setPendingRequests(pendingAuthoringRequests(account.account_id))
      window.location.assign('/authoring/?' + params.toString())
    })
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
  const activeModel = connected?.enabled && connected.plan_enabled && connected.spending_confirmed &&
    connected.models.some(m => m.id === model) ? model : ''
  const directDraft = method === 'direct_draft'
  const optimizationChoice = Boolean(detail?.experimental_optimizations_enabled && !directDraft && synthesisTransport === 'packed')
  const optimizationReady = !optimizationChoice || !experimentalOptimizations || Boolean(tokenBudget)
  const directReady = !directDraft || Boolean(detail?.direct_draft_enabled && approveDirectDraft && tokenBudget &&
    (synthesisTransport !== 'packed' || detail.direct_compact_enabled && approvePacked))
  useEffect(() => {
    if (detail && method === 'direct_draft' && !detail.direct_draft_enabled) {
      setMethod('selective'); setApproveDirectDraft(false); setAllow(false)
    }
  }, [detail?.direct_draft_enabled, method])
  useEffect(() => {
    if (detail && directDraft && synthesisTransport === 'packed' && !detail.direct_compact_enabled) {
      setSynthesisTransport('standard'); setApprovePacked(false); setAllow(false)
    }
  }, [detail?.direct_compact_enabled, directDraft, synthesisTransport])
  const options = { model: activeModel, method, source_ids: selectedSources, include_workspace: includeWorkspace,
    include_wiki: includeWiki, reuse_completed_reads: reuseReads, context_scope: contextScope, synthesis_transport: synthesisTransport,
    experimental_optimizations: optimizationChoice ? experimentalOptimizations : undefined,
    parallel_workers: optimizationChoice && experimentalOptimizations ? parallelWorkers : undefined,
    source_affinity_mapping: optimizationChoice && experimentalOptimizations && !seededParallelMapping ? sourceAffinityMapping : undefined,
    compact_source_responses: optimizationChoice && experimentalOptimizations ? compactSourceResponses : undefined,
    compact_incremental_global_context: optimizationChoice && experimentalOptimizations && reuseReads && !seededParallelMapping && compactIncrementalGlobal ? true : undefined,
    seeded_parallel_mapping: optimizationChoice && experimentalOptimizations && detail?.workspace.world_id === null &&
      (!includeWorkspace || !detail?.records.length) ? seededParallelMapping : undefined }
  const showPreview = tab === 'source' && detail?.session.id === sessionId && selectedSources.length > 0
  const preview = useAnalysisPreflight(account, sessionId, showPreview ? JSON.stringify(options) : '')
  const previewToken = preview.data?.token
  useEffect(() => { setAllow(false) }, [previewToken])
  const names = new Map([...(detail?.records || []).map(r => [r.id, r.payload.title] as const),
    ...(tab === 'review' ? run?.proposals || [] : []).map(p => [p.record_id, p.payload.title] as const)])
  const proposals = run?.proposals || []
  const candidateNames = new Map(proposals.map(row => [row.record_id, row.payload.title]))
  const repairRevisionKey = `${detail?.session.revision ?? ''}:${detail?.workspace.revision ?? ''}:${proposals.map(p => `${p.id}:${p.review_revision}:${p.decision}`).join('|')}`
  const repairNames = new Map([...(detail?.records || []).map(r => [r.id, r.payload.title] as const),
    ...proposals.filter(p => p.decision !== 'reject').map(p => [p.record_id, p.payload.title] as const)])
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
  const reviewGroups = useMemo(() => buildReviewGroups(proposals), [proposals])
  const currentReviewGroup = reviewGroups.find(group => group.id === reviewGroup)
  const groupProposalIds = new Set(currentReviewGroup?.proposalIds)
  useEffect(() => { if (reviewGroup && !currentReviewGroup) setReviewGroup(null) }, [reviewGroup, currentReviewGroup])
  const matchingProposals = proposals.filter(p => focusedProposalId ? p.id === focusedProposalId :
    (!currentReviewGroup || groupProposalIds.has(p.id)) &&
    reviewDecisionMatches(p, reviewDecision, excludedIds) &&
    (reviewKind === 'all' || p.kind === reviewKind) &&
    reviewRiskMatches(p, reviewRisk) && matches(p, reviewFilter))
  const pageCount = Math.max(1, Math.ceil(matchingProposals.length / reviewPageSize))
  const currentPage = Math.min(reviewPage, pageCount)
  const pageStart = (currentPage - 1) * reviewPageSize
  const visibleProposals = matchingProposals.slice(pageStart, pageStart + reviewPageSize)
  useEffect(() => setReviewPage(page => Math.min(page, pageCount)), [pageCount])

  function resetReviewFilters() {
    if (focusedProposalId) clearProposalFocus()
    setReviewFilter(''); setReviewDecision('all'); setReviewKind('all'); setReviewRisk('all'); setReviewGroup(null); setReviewPage(1)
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
  async function decide(proposal: Proposal, decision: string, payload?: Content, structure?: ReviewStructure, confirmPolarity?: boolean, clarification?: string) {
    return act(async () => {
      await post('/sessions/' + sessionId + '/runs/' + runId + '/proposals/' + proposal.id, account,
        { expected_revision: proposal.review_revision, decision, ...(payload ? { payload } : {}), ...structure, ...(confirmPolarity ? { confirm_polarity: true } : {}), ...(clarification ? { clarification } : {}) })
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
        <RecoveryPanel requests={pendingRequests} checks={recoveryChecks} check={checkRecovery} reopen={reopenRecovered} />
        {!detail && <div className="authoring-panel"><h2>Start a session</h2><p>Select a project or keep the material in your personal inbox.</p></div>}
        {detail && <>
          <div className="authoring-heading"><div><h2>{detail.session.title}</h2><p className="muted">{detail.workspace.world_name} · Revision {detail.workspace.revision}</p>
            {detail.session.focus?.id && <p className="muted">Browsing context · {detail.session.focus.label}</p>}</div></div>
          {publicationWorkspace === publicationStatuses.workspace && <PublicationReceiptPanel rows={publicationStatuses.rows}
            unavailable={publicationStatuses.unavailable} names={names} busy={busy} cancel={cancelPendingPublication} />}
          {!detail.workspace.world_id && <div className="authoring-actions"><label className="field">Assign to world<select value={worldId}
            onChange={e => setWorldId(e.target.value)}><option value="">Choose a world</option>{worlds.filter(w => w.role === 'owner' || w.role === 'editor' && w.capabilities.includes('edit_world')).map(w =>
              <option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
            <button className="button secondary" disabled={busy || !worldId} onClick={() => void act(async () => {
              await post('/sessions/' + sessionId, account, { world_id: worldId }, crypto.randomUUID()); await reloadList(); await reloadSession(sessionId)
              setRunId(''); setRun(undefined); setTab('source'); setContextScope(undefined); setAllow(false)
              setSynthesisTransport('standard'); setApprovePacked(false); setExperimentalOptimizations(false)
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
            <h3>Sources for this analysis</h3>{requestedSourceId && !focusedSourceAvailable && <p role="alert">The linked original source is unavailable.</p>}
            {detail.sources.map(s => <details key={s.id} className="authoring-source" open={query.get('source') === s.id || undefined}><summary>{s.label} · {s.kind} · {s.characters} characters</summary>
              <SourcePassage source={s} focused={query.get('source') === s.id} start={query.get('start')} end={query.get('end')} />
              <a href={'/api/v1/authoring/sessions/' + sessionId + '/sources/' + s.id + '/original'}>Download original</a>
              {detail.records.filter(r => r.evidence.some(e => e.source_id === s.id)).length > 0 && <><h4>Saved material citing this source</h4><ul>
                {detail.records.filter(r => r.evidence.some(e => e.source_id === s.id)).map(r => <li key={r.id}><button className="button secondary" onClick={() => { if (focusedRecordId) clearRecordFocus(); setFilter(r.payload.title); setTab('saved'); setFacet('all') }}>{r.payload.title}</button></li>)}
              </ul></>}
            </details>)}
            {detail.sources.map(s => <label key={s.id} className="authoring-check"><input type="checkbox" checked={selectedSources.includes(s.id)}
              onChange={e => { setAllow(false); setSelectedSources(old => e.target.checked ? [...old, s.id] : old.filter(id => id !== s.id)) }} />{s.label}</label>)}
            <label className="field">Connected account<select value={connectionId} onChange={e => { setConnectionId(e.target.value); setModel(''); setAllow(false) }}>
              <option value="">Choose account</option>{connections.connections.filter(c => c.enabled && c.plan_enabled && c.spending_confirmed).map(c => <option key={c.id} value={c.id}>{c.label}</option>)}</select></label>
            <label className="field">Model<select value={model} onChange={e => { setModel(e.target.value); setAllow(false) }}><option value="">Choose model</option>
              {connected?.models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}</select></label>
            <label className="field">Interpretation method<select value={method} onChange={e => {
              const next = e.target.value
              setMethod(next); setAllow(false); setApproveDirectDraft(false); setExperimentalOptimizations(false)
              if (next === 'direct_draft') { setReuseReads(false); setSynthesisTransport('standard'); setApprovePacked(false) }
            }}>
              <option value="selective">Selective with source audit</option><option value="staged">Staged</option><option value="direct">Direct</option>
              {detail.direct_draft_enabled && <option value="direct_draft">Experimental direct draft + independent audit</option>}</select></label>
            {directDraft && <p className="muted">Drafts typed material directly from source windows, audits independently, compares both readings and reconciles across windows. Live full-session fidelity and performance are unverified. This strategy starts with a fresh reading.{detail.direct_compact_enabled && ' Packed also condenses the independent audit, alignment and global review inputs.'}</p>}
            <label className="authoring-check"><input type="checkbox" checked={includeWorkspace} onChange={e => { const checked = e.target.checked; setIncludeWorkspace(checked); setContextScope(old => restrictContextScope(old, checked, includeWiki)); setAllow(false) }} />Include current saved authoring records and their reviewed field changes as comparison context</label>
            <label className="authoring-check"><input type="checkbox" checked={includeWiki} onChange={e => { const checked = e.target.checked; setIncludeWiki(checked); setContextScope(old => restrictContextScope(old, includeWorkspace, checked)); setAllow(false) }} />Include permitted Wiki names, overviews and event summaries from this world</label>
            <ContextScopePanel key={sessionId} sessionId={sessionId} includeWorkspace={includeWorkspace} includeWiki={includeWiki}
              value={contextScope} onChange={value => { setContextScope(value); setAllow(false) }} report={report} />
            {detail.runs.length > 0 && !directDraft && <label className="authoring-check"><input type="checkbox" checked={reuseReads} onChange={e => { setReuseReads(e.target.checked); if (!e.target.checked) setCompactIncrementalGlobal(false); setAllow(false) }} />Reuse completed readings of unchanged source regions (same model and method, limits retained)</label>}
            <label className="field">Synthesis transport<select value={synthesisTransport} disabled={directDraft && !detail.direct_compact_enabled} aria-describedby="authoring-transport-help"
              onChange={e => { setSynthesisTransport(e.target.value === 'packed' ? 'packed' : 'standard'); setApprovePacked(false); setExperimentalOptimizations(false); setAllow(false) }}>
              <option value="standard">Standard</option><option value="packed">Packed (experimental)</option></select></label>
            <p id="authoring-transport-help" className="muted">Packed uses a smaller reversible representation with exact reconstruction verified offline. Actual token savings for your sources are unmeasured. Equivalent live quality remains unverified. Changing transport may require fresh mapping even when completed source readings are reused.</p>
            {synthesisTransport === 'packed' && <label className="authoring-check"><input type="checkbox" checked={approvePacked}
              onChange={e => { setApprovePacked(e.target.checked); setAllow(false) }} />Approve experimental packed transport for this analysis.</label>}
            {optimizationChoice && <><label className="authoring-check"><input type="checkbox" checked={experimentalOptimizations}
              onChange={e => { setExperimentalOptimizations(e.target.checked); setAllow(false) }} />Use experimental interpretation optimizations for this analysis.</label>
              <p className="muted">Includes concurrent independent source reads, support-aware batching, compact support updates, scoped repairs, typed graph checks and grounded open question proposals. Requires a cumulative token budget. Live full-session quality and savings are still being evaluated.</p>
              {experimentalOptimizations && <label className="field">Parallel provider requests<select value={parallelWorkers} onChange={e => {setParallelWorkers(Number(e.target.value));setAllow(false)}}>
                <option value={2}>2 concurrent requests</option><option value={3}>3 concurrent requests (experimental)</option>
              </select></label>}
              {experimentalOptimizations && <><label className="authoring-check"><input type="checkbox" checked={compactSourceResponses}
                onChange={e => { setCompactSourceResponses(e.target.checked); setAllow(false) }} />Use experimental compact source responses.</label>
                <p className="muted">Extraction and independent audit use a smaller response format with complete exact quotations. Existing citations remain available. Live equivalent meaning has not yet been established.</p></>}</>}
            {optimizationChoice && experimentalOptimizations && !seededParallelMapping &&
              <><label className="authoring-check"><input type="checkbox" checked={sourceAffinityMapping}
                onChange={e => { setSourceAffinityMapping(e.target.checked); setAllow(false) }} />Group related source readings before ordinary mapping.</label>
                <p className="muted">Matching extraction and audit evidence stays together where possible. Mapping still considers earlier candidates sequentially.</p></>}
            {optimizationChoice && experimentalOptimizations && reuseReads && !seededParallelMapping &&
              <><label className="authoring-check"><input type="checkbox" checked={compactIncrementalGlobal}
                onChange={e => { setCompactIncrementalGlobal(e.target.checked); setAllow(false) }} />Use experimental scoped global review for reused interpretation.</label>
                <p className="muted">Keep the complete candidate identity and relationship index. Send full detail for changed material and its neighboring candidates. Hold unresolved questions when more grounding is needed.</p></>}
            {optimizationChoice && experimentalOptimizations && detail?.workspace.world_id === null && (!includeWorkspace || !detail?.records.length) &&
              <><label className="authoring-check"><input type="checkbox" checked={seededParallelMapping}
                onChange={e => { setSeededParallelMapping(e.target.checked); if (e.target.checked) { setSourceAffinityMapping(false); setCompactIncrementalGlobal(false) } setAllow(false) }} />Use experimental parallel mapping of grouped source readings.</label>
                <p className="muted">Unassigned authoring without selected saved context. Related extraction and audit readings are grouped before independent mapping, with explicit coverage and open decisions for global reconciliation. Full-session live quality remains unverified.</p></>}
            {directDraft && <label className="authoring-check"><input type="checkbox" checked={approveDirectDraft}
              onChange={e => { setApproveDirectDraft(e.target.checked); setAllow(false) }} />Approve experimental direct drafting for this analysis.</label>}
            <label className="field">Token budget ({directDraft || optimizationChoice && experimentalOptimizations ? 'required' : 'optional'})<input value={tokenBudgetInput} inputMode="numeric" aria-invalid={tokenBudgetInvalid || undefined}
              aria-describedby="authoring-token-budget-help" onChange={e => { setTokenBudgetInput(e.target.value); setAllow(false) }} /></label>
            <p id="authoring-token-budget-help" className={tokenBudgetInvalid ? 'error-message' : 'muted'}>{tokenBudgetInvalid ? 'Enter a positive whole-number token limit.' : 'Set an optional cumulative token limit for this analysis and checkpoint recoveries. A first-request preflight pauses before inference if its conservative reservation exceeds the limit.'}</p>
            {showPreview && <AnalysisPreflight session={sessionId} preview={preview} reuse={reuseReads} retry={preview.refresh} />}
            <label className="authoring-check"><input type="checkbox" disabled={!previewToken || !directReady || !optimizationReady} checked={allow} onChange={e => setAllow(e.target.checked)} />Send the selected sources and context to OpenAI using the selected ChatGPT plan.</label>
            <button className="button primary" disabled={busy || !allow || !activeModel || !previewToken || !selectedSources.length || tokenBudgetInvalid || !directReady || !optimizationReady || synthesisTransport === 'packed' && !approvePacked} onClick={() => void act(async () => {
              const value = await post<{ run_id: string }>('/sessions/' + sessionId + '/runs', account,
                { ...options, connection_id: connectionId, allow_provider: true, token_budget: tokenBudget,
                  preflight_token: previewToken, approve_direct_draft: directDraft ? approveDirectDraft : undefined,
                  approve_direct_compact: directDraft && synthesisTransport === 'packed' ? approvePacked : undefined }, crypto.randomUUID()).catch(err => {
                  if (err instanceof ApiError && err.code === 'ANALYSIS_PREFLIGHT_CHANGED') {
                    setAllow(false); preview.refresh()
                  }
                  throw err
                })
              setRunId(value.run_id); setAllow(false); setTokenBudgetInput(''); setSynthesisTransport('standard'); setApprovePacked(false); setApproveDirectDraft(false); setExperimentalOptimizations(false); setTab('review'); await reloadSession(sessionId)
            })}>Analyze selected sources</button>
          </section>}
          {tab === 'review' && <section className="authoring-panel">
            <label className="field">Analysis<select value={runId} onChange={e => {
              if (focusedProposalId) clearProposalFocus()
              const id = e.target.value
              setRunId(id)
              const url = new URL(window.location.href)
              if (id) url.searchParams.set('run', id); else url.searchParams.delete('run')
              window.history.replaceState(null, '', url)
            }}><option value="">Choose analysis</option>
              {detail.runs.map(r => <option key={r.id} value={r.id}>{new Date(r.created_at).toLocaleString()} · {r.model} · {r.method} · {r.report.provisional_checkpoint_review ? 'partial review' : r.id === run?.id ? run.state : r.state} · {r.source_ids.map(id => detail.sources.find(source => source.id === id)?.label || 'source').join(', ')}</option>)}</select></label>
            {run && <><div className="authoring-heading"><strong role="status">{run.report.provisional_checkpoint_review ? 'partial review' : run.state} · {run.regions.filter(r => r.completed_at).length}/{run.regions.length} regions</strong>
              <RunUsageSummary usage={run.usage} /></div>
              <progress max={run.regions.length || 1} value={run.regions.filter(r => r.completed_at).length} />
              <p className="muted">Pinned synthesis transport · {run.report.synthesis_transport === 'packed' ? 'Packed (experimental)' : run.report.synthesis_transport === 'schema' ? 'Schema' : 'Standard'}</p>
              {run.report.optimization_profile === 'packed-v1' && <p className="muted">Pinned experimental interpretation optimizations{run.report.source_worker_limit ? ` · up to ${run.report.source_worker_limit} independent provider requests at once` : ''}</p>}
              {run.report.compact_source_responses && <p className="muted">Pinned experimental compact source responses</p>}
              {run.report.compact_incremental_global_context && <p className="muted">Pinned experimental scoped global review for reused interpretation</p>}
              {run.report.seeded_parallel_mapping && <p className="muted">Pinned experimental independent mapping batches</p>}
              {run.budget && <RunBudgetPanel key={run.id} budget={run.budget} state={run.state} errorCode={run.error_code} busy={busy}
                recovery={Boolean(run.report.checkpoint_recovery)} expand={(expectedLimit, newLimit) => act(async () => {
                  await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'expand_budget', expected_limit_tokens: expectedLimit, limit_tokens: newLimit })
                  await reloadRun(sessionId, runId)
                })} acknowledge={(expectedLimit, expectedReviewToken) => act(async () => {
                  await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'acknowledge_budget', expected_limit_tokens: expectedLimit, expected_review_token: expectedReviewToken })
                  await reloadRun(sessionId, runId)
                })} />}
              {run.report.audit_scope && <AuditSummary scope={run.report.audit_scope} />}
              <CheckpointRecoveryDetails report={run.report} runs={detail.runs} names={names} />
              {!run.report.checkpoint_recovery && !!run.report.recovery_reconciliation_held?.length &&
                <RecoveryReconciliationDetails actions={run.report.recovery_reconciliation_held} names={names} />}

              {run.state !== 'complete' && run.report.scope_history && run.report.scope_history.length > 0 &&
                <details><summary>Mapping scope history</summary><MappingHistory history={run.report.scope_history} /></details>}
              {run.state !== 'complete' && <ContextFollowupDetails report={run.report} runId={run.id} names={names} />}
              {run.state === 'paused' && run.error_code === 'paused_by_author' && <p className="notice" role="status">Analysis paused. Completed work is retained and can be resumed.</p>}
              {run.checkpoint_review_available && <div className="notice">
                <p>Open a separate partial review of the latest reconciled checkpoint without using the model. Outstanding work remains unresolved. Saving from either analysis may require the other to be refreshed.</p>
                <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                  const checkpoint = run.checkpoint_review_available!
                  const result = await post<{ run_id: string }>('/sessions/' + sessionId + '/runs/' + runId, account,
                    { operation: 'review_checkpoint', ordinal: checkpoint.ordinal, expected_checkpoint_digest: checkpoint.digest }, crypto.randomUUID())
                  setRunId(result.run_id)
                  const url = new URL(window.location.href); url.searchParams.set('run', result.run_id)
                  window.history.replaceState(null, '', url); await reloadSession(sessionId)
                })}>Review completed checkpoint without inference</button>
              </div>}
              {run.report.broader_mapping_hold && <BroaderMappingReview hold={run.report.broader_mapping_hold} state={run.state} />}
              {run.error_code && !['paused_by_author', 'broader_mapping_review_required', 'token_budget_review_required'].includes(run.error_code) && <p className="error-message">{run.error_code.replaceAll('_', ' ')}. <a href={usageUrl} target="_blank" rel="noreferrer">Manage usage</a></p>}
              {run.state === 'running' && run.report.pause_requested && <p className="muted" role="status">Pause requested. Current analysis work can finish before the analysis pauses.</p>}
              {run.state === 'paused' && run.direct_resume_available === false &&
                <p className="notice">A retained experimental interpretation requires repair or review before resuming.</p>}
              <div className="authoring-actions">{run.state === 'paused' && <button className="button secondary" disabled={busy || run.budget?.can_resume === false || run.direct_resume_available === false} onClick={() => void act(async () => {
                await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'resume' }); await reloadRun(sessionId, runId)
              })}>Resume</button>}
              {['queued', 'running'].includes(run.state) && <button className="button secondary" disabled={busy || run.report.pause_requested} onClick={() => void act(async () => {
                await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'pause' }); await reloadRun(sessionId, runId)
              })}>Pause after current work</button>}
              {['queued', 'running', 'paused'].includes(run.state) && <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                await post('/sessions/' + sessionId + '/runs/' + runId, account, { operation: 'cancel' }); await reloadRun(sessionId, runId)
              })}>Cancel</button>}</div>
              {(run.report.direct_inventory || run.report.direct_draft_pipeline && ['paused', 'cancelled', 'failed', 'superseded'].includes(run.state)) && <DirectReviewPanel key={run.id} session={sessionId} run={run.id}
                inventory={run.report.direct_inventory} focusProposal={focusRepairProposal} report={report} />}
              {run.state === 'complete' && <>
                {run.report.provisional_checkpoint_review && <p className="notice" role="status">Partial checkpoint review. The original analysis remains paused or separately controlled. Review the unresolved evidence before accepting material. This copy is not a completed interpretation or an automatic reuse basis.</p>}
                {run.report.coverage_status === 'partial' && <p className="error-message" role="alert">Some source regions remain incompletely interpreted. Inspect coverage before treating the draft as comprehensive.</p>}
                {run.report.mapping_coverage_status === 'requires_review' && <p className="error-message" role="alert">Some comparison questions remain unresolved or proposed revisions were held for review. Inspect the recorded limitations and evidence before approving affected material.</p>}
                {run.report.structural_review && <p className="error-message" role="alert">Typed graph verification identified {run.report.structural_review.findings.length} relationship {run.report.structural_review.findings.length === 1 ? 'issue' : 'issues'}{run.report.structural_review.issue ? ' and an incomplete validation result' : ''}. Review the structural repair details before saving affected records.</p>}
                {!!run.report.seeded_review?.remaining && <p className="error-message" role="alert">Independent mapping has {run.report.seeded_review.remaining} dispositions requiring review. Inspect the affected proposals and source evidence before approving.</p>}
                {['reported_checked', 'checked'].includes(run.report.coverage_status || '') &&
                  Boolean(run.report.unresolved?.length || run.report.limitations?.length || run.report.unmapped_readings?.length ||
                    run.report.remaining_context_requests?.length ||
                    run.report.regions?.some(region => region.unresolved.length || region.limits.length)) &&
                  <p className="muted">Source extent reviewed; unresolved questions or source limitations remain.</p>}
                <details><summary>Coverage and interpretation checks</summary>
                  {!!run.report.seeded_review?.remaining && <details><summary>Independent mapping decisions ({run.report.seeded_review.remaining})</summary><ul>
                    {run.report.seeded_review.dispositions.filter(item => !item.resolved).map(item => <li key={item.hold_id}>
                      <strong>{item.candidate_titles.join(' / ') || 'Open mapping question'}</strong>
                      <p>{item.issue.code.replaceAll('_', ' ')}{item.issue.link ? ` · ${item.issue.link.relation} ${item.issue.link.role} ${item.issue.link.qualifier}` : ''}</p>
                      <p>{item.decision.reason}</p>
                    </li>)}
                  </ul></details>}
                  {run.report.scope_history && run.report.scope_history.length > 0 && <MappingHistory history={run.report.scope_history} />}
                  {!!run.report.resynthesis_scope_trace?.length && <ResynthesisScopeDetails trace={run.report.resynthesis_scope_trace} />}
                  {!!run.report.endpoint_review_findings?.length && <details><summary>Incomplete relationship materialization ({run.report.endpoint_review_findings.length})</summary>
                    <ul>{run.report.endpoint_review_findings.map(finding => <li key={`${finding.candidate_id}-${finding.missing_role}`}>
                      {finding.reason}{!finding.eligible && <p className="muted">The complete evidence scope requires review before additional mapping.</p>}
                    </li>)}</ul></details>}
                  {run.report.broader_mapping_reason && <p>Broader mapping reason — {run.report.broader_mapping_reason}</p>}
                  {run.report.context_request_recovery_metrics && <p>Context request recovery · {run.report.context_request_recovery_metrics.context_requests_recovered || 0} repaired · {run.report.context_request_recovery_metrics.context_requests_unroutable || 0} held unresolved. See the interpretation limitations for the original questions.</p>}
                  <ContextFollowupDetails report={run.report} runId={run.id} names={names} />
                  {run.report.failed_attempts ? (run.report.failed_attempts.length ? <details><summary>Failed analysis attempts ({run.report.failed_attempts.length})</summary>
                    <ul>{run.report.failed_attempts.map((attempt, i) => <li key={i}>
                      {attempt.stage ? attempt.stage.replaceAll('_', ' ') : 'Analysis'}{attempt.ordinal !== undefined && ` · Region ${attempt.ordinal + 1}`}
                      {attempt.attempt !== undefined && ` · Attempt ${attempt.attempt}`} · {attempt.code.replaceAll('_', ' ')} · {attempt.state.replaceAll('_', ' ')}
                      {attempt.at && ` · ${new Date(attempt.at).toLocaleString()}`}</li>)}</ul></details> :
                    <p className="muted">No failed attempts recorded.</p>) : <p className="muted">Failed-attempt detail is unavailable for this analysis.</p>}
                  <CandidateChanges report={run.report} records={detail.records} candidates={candidateNames} />
                  <RevisionRecoveryDetails report={run.report} names={names} sources={detail.sources} sessionId={detail.session.id} />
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
                  {(run.report.feedback || []).map((f, i) => {
                    const outcome = run.report.materialized_feedback_questions?.find(item => item.feedback_indices.includes(i))
                    const prepared = run.proposals?.find(proposal => proposal.record_id === outcome?.record_id)
                    return <div key={i}>
                    <FeedbackEntry feedback={f} />
                    {prepared ? <button className="button secondary" onClick={() => focusRepairProposal(prepared.id)}>Review prepared question</button> :
                      outcome?.status === 'existing_saved_question' ? <p className="muted">An exact open question already exists in saved material.</p> :
                      run.state === 'complete' && ['author_clarification', 'context_review', 'outside_source'].includes(f.action || '')
                      && !!f.reading_ids?.length && <button className="button secondary" disabled={busy || !!repairSupport}
                        onClick={() => void act(async () => {
                          const preview = await request<FeedbackQuestionPreview>(ROOT + '/sessions/' + sessionId + '/runs/' + runId + '/feedback/' + i + '/question-preview')
                          if (!preview.available) { setNotice(preview.reason); return }
                          setRepairSupport({ snapshotToken: preview.snapshot_token, revisionKey: repairRevisionKey,
                            support: preview.support, initialKind: preview.kind, initial: preview.payload, initialEvidence: preview.evidence, feedbackOrigin: preview.feedback_origin })
                          clearProposalFocus()
                        })}>Prepare review question</button>}
                    {outcome?.status === 'review_possible_question_overlap' && <p className="muted">An existing question uses some of this evidence. Compare it before creating a separate question.</p>}
                  </div>})}
                  {run.report.previous_candidate_feedback && run.report.previous_candidate_feedback.length > 0 && <details><summary>Prior candidate feedback</summary>
                    {run.report.previous_candidate_feedback.map((f, i) => <FeedbackEntry key={i} feedback={f} />)}
                  </details>}
                  {run.report.remaining_context_requests && run.report.remaining_context_requests.length > 0 && <div><h4>Remaining context requests</h4><ul>
                    {run.report.remaining_context_requests.map((item, i) => <li key={i}>{contextQuestionText(item, names)}</li>)}
                  </ul></div>}
                  {run.report.feedback_requested?.some(f => f.action === 'source_reread') && <details><summary>Source reread requests during analysis</summary>
                    {run.report.feedback_requested.filter(f => f.action === 'source_reread').map((f, i) => <FeedbackEntry key={i} feedback={f} />)}
                  </details>}
                  {(run.report.regions || []).map((r, i) =>
                    <p key={i}>{detail.sources.find(s => s.id === r.source_id)?.label || r.source_id} · Characters {r.start}–{r.end} · {r.stage} · {r.coverage} · {r.reading_count ?? 'unrecorded'} readings {r.reused_from && ' · Reused verified reading'} {r.limits.length || r.unresolved.length ? ' · ' + [...r.limits, ...r.unresolved].join(' · ') : ''}</p>)}
                  {(run.report.unmapped_readings || []).length > 0 && <p>{run.report.unmapped_readings?.length} unresolved destination assignments retained for review.</p>}
                </details>
                <GraphRepairPanel key={run.id} revisionKey={repairRevisionKey} busy={busy} report={report}
                  load={signal => request<GraphReview>(ROOT + '/sessions/' + sessionId + '/runs/' + runId + '/graph-repair', { signal })}
                  focusProposal={focusRepairProposal} beginSupport={(snapshotToken, support) => {
                    if (repairSupport) { setNotice('Cancel the current supporting proposal before selecting new evidence.'); return }
                    setRepairSupport({ snapshotToken, revisionKey: repairRevisionKey, support }); clearProposalFocus()
                  }} />
                {repairSupport && <SupportingProposalForm names={repairNames} busy={busy} support={repairSupport.support}
                  initialKind={repairSupport.initialKind} initial={repairSupport.initial} initialEvidence={repairSupport.initialEvidence}
                  sources={detail.sources} sourceSessionId={sessionId} feedbackOrigin={repairSupport.feedbackOrigin} stale={repairSupport.revisionKey !== repairRevisionKey} cancel={() => setRepairSupport(undefined)}
                  create={(kind, payload) => act(async () => {
                    if (repairSupport.revisionKey !== repairRevisionKey) throw new ApiError(409, 'AUTHORING_CHANGED')
                    const result = await post<{ proposal_id: string }>('/sessions/' + sessionId + '/runs/' + runId + '/repair-proposals', account,
                      { snapshot_token: repairSupport.snapshotToken, kind, payload, support: repairSupport.support,
                        ...(repairSupport.feedbackOrigin ? { feedback_origin: repairSupport.feedbackOrigin } : {}) }, crypto.randomUUID())
                    await reloadRun(sessionId, runId); setRepairSupport(undefined); focusRepairProposal(result.proposal_id)
                    setNotice('Supporting proposal created for review.')
                  })} />}
                {focusedProposalId && <div className="authoring-actions">
                  {focusedProposal ? <p className="notice">Linked proposal decision — {focusedProposal.payload.title}</p> : <p role="alert">The linked proposal is unavailable.</p>}
                  <button className="button secondary" onClick={resetReviewFilters}>Show all proposals</button>
                </div>}
                <div className="authoring-heading"><h3>{proposals.length} proposals · {selected.length} selected</h3>
                  <button className="button primary" disabled={busy || selected.length === 0 || Boolean(focusedProposalId)} onClick={() => void act(async () => {
                    const result = await post<{ effects: unknown[] }>('/sessions/' + sessionId + '/runs/' + runId + '/save', account,
                      { selection: selected.map(p => ({ id: p.id, revision: p.review_revision })) }, crypto.randomUUID())
                    setNotice(result.effects.length + ' changes saved to the authoring draft.'); await reloadRun(sessionId, runId); await reloadSession(sessionId)
                  })}>Save approved changes</button></div>
                {!focusedProposalId && <ReviewDependenciesPanel account={account} session={sessionId} run={runId}
                  proposalIds={selected.map(proposal => proposal.id)} snapshotKey={repairRevisionKey}
                  label="Inspect selected save requirements" focus={focusRepairProposal} />}
                {!focusedProposalId && proposals.length > 1 && <ReviewGroups groups={reviewGroups} proposals={proposals}
                  sources={detail.sources} selectedGroup={reviewGroup} selectGroup={id => { resetReviewFilters(); setReviewGroup(id) }} />}
                {!focusedProposalId && currentReviewGroup && <ReviewDependenciesPanel account={account} session={sessionId} run={runId}
                  proposalIds={proposals.filter(p => groupProposalIds.has(p.id) && p.decision !== 'saved').map(p => p.id)}
                  snapshotKey={repairRevisionKey} label="Inspect this set's save requirements" focus={focusRepairProposal} />}
                {!focusedProposalId && routine.length > 0 && <details><summary>Review {routine.length} routine proposals together</summary>
                  <p>New asserted records with source evidence and no identified alternative. Inspect the exact membership before accepting.</p>
                  <ul>{routine.map(p => <li key={p.id}><strong>{p.payload.title}</strong> · {p.kind} · {p.payload.description}</li>)}</ul>
                  <button className="button secondary" disabled={busy} onClick={() => void act(async () => {
                    await post('/sessions/' + sessionId + '/runs/' + runId + '/bulk-review', account,
                      { selection: routine.map(p => ({ id: p.id, revision: p.review_revision })) })
                    await reloadRun(sessionId, runId)
                  })}>Accept these {routine.length} proposals</button>
                </details>}
                <div className="authoring-review-filters" role="group" aria-label="Filter proposals">
                  <label className="field">Find proposals<input value={reviewFilter} onChange={e => { if (focusedProposalId) clearProposalFocus(); setReviewFilter(e.target.value); setReviewPage(1) }} /></label>
                  <label className="field">Decision<select value={reviewDecision} onChange={e => { if (focusedProposalId) clearProposalFocus(); setReviewDecision(e.target.value); setReviewPage(1) }}>
                    {reviewDecisionOptions.map(([value, label]) => <option key={value} value={value}>{label} ({proposals.filter(p => reviewDecisionMatches(p, value, excludedIds)).length})</option>)}
                  </select></label>
                  <label className="field">Proposal kind<select value={reviewKind} onChange={e => { if (focusedProposalId) clearProposalFocus(); setReviewKind(e.target.value); setReviewPage(1) }}>
                    <option value="all">All kinds ({proposals.length})</option>
                    {reviewKinds.map(kind => <option key={kind} value={kind}>{kind.replaceAll('_', ' ')} ({reviewKindCounts.get(kind)})</option>)}
                  </select></label>
                  <label className="field">Review requirement<select value={reviewRisk} onChange={e => { if (focusedProposalId) clearProposalFocus(); setReviewRisk(e.target.value); setReviewPage(1) }}>
                    {reviewRiskOptions.map(([value, label]) => <option key={value} value={value}>{label} ({proposals.filter(p => reviewRiskMatches(p, value)).length})</option>)}
                  </select></label>
                </div>
                <div className="authoring-heading">
                  <div><p id="authoring-review-results" role="status" tabIndex={-1}>{matchingProposals.length ?
                    `Showing ${pageStart + 1}–${pageStart + visibleProposals.length} of ${matchingProposals.length} matching proposals` :
                    proposals.length ? 'No proposals match these filters.' : 'This analysis contains no proposals.'}</p>
                    <p className="muted">Filter counts cover the full analysis. {selected.length} approved for this save across all pages.</p></div>
                  <button className="button secondary" disabled={!reviewFilter && reviewDecision === 'all' && reviewKind === 'all' && reviewRisk === 'all' && !reviewGroup} onClick={resetReviewFilters}>Clear filters</button>
                </div>
                {reviewNavigation('top')}
                {visibleProposals.map(p => <div key={p.id}>{['accept', 'open'].includes(p.decision) &&
                  <label className="authoring-check"><input type="checkbox" checked={!excludedIds.has(p.id)} onChange={e =>
                    setExcluded(old => e.target.checked ? old.filter(id => id !== p.id) : [...old, p.id])} />Include {p.payload.title} in this save</label>}
                  <ProposalCard proposal={p} sources={detail.sources} names={names} candidateNames={candidateNames} decide={decide} working={busy} focused={p.id === focusedProposalId}
                    sourceIds={run.source_ids} sourceSessionId={sessionId} supportingBusy={!!repairSupport}
                    beginSupport={(proposal, evidence) => act(async () => {
                      if (repairSupport || !['pending', 'defer'].includes(proposal.decision) || !evidence.length) return
                      const snapshot = await request<GraphReview>(ROOT + '/sessions/' + sessionId + '/runs/' + runId + '/graph-repair')
                      setRepairSupport({ snapshotToken: snapshot.snapshot_token, revisionKey: repairRevisionKey,
                        support: [{ proposal_id: proposal.id, review_revision: proposal.review_revision,
                          evidence_ids: evidence.map(item => item.id!) }],
                        initialKind: 'note', initial: blankContent(), initialEvidence: evidence })
                      clearProposalFocus()
                    })} /></div>)}
                {reviewNavigation('bottom')}
              </>}
            </>}
          </section>}
          {tab === 'saved' && <section className="authoring-panel">
            <h3>Project material</h3>
            {focusedRecordId && <div className="authoring-actions">
              {focusedRecord ? <p className="notice">Linked saved record — {focusedRecord.payload.title}</p> : <p role="alert">The linked saved record is unavailable.</p>}
              <button className="button secondary" onClick={clearRecordFocus}>Show all material</button>
            </div>}
            <label className="field">Find saved material<input value={filter} onChange={e => { if (focusedRecordId) clearRecordFocus(); setFilter(e.target.value) }} /></label>
            <ManualRecord key={'manual:' + detail.workspace.id} busy={busy} names={new Map(detail.records.map(r => [r.id, r.payload.title]))}
              create={async (kind, payload) => {
                try {
                  await post('/workspaces/' + detail.workspace.id + '/records', account,
                    { kind, payload, expected_revision: detail.workspace.revision }, crypto.randomUUID())
                  setError(''); setNotice('Draft record created.'); await reloadSession(sessionId); return true
                } catch (err) { report(err); return false }
              }} />
            {detail.workspace.world_id && <LegacyImportPanel key={'legacy:' + detail.workspace.id} account={account} workspaceId={detail.workspace.id}
              report={err => { setPendingRequests(pendingAuthoringRequests(account.account_id)); report(err) }}
              refreshed={async () => { setPendingRequests(pendingAuthoringRequests(account.account_id)); await reloadSession(sessionId) }} />}
            <div className="authoring-actions">{(['all','world','story','open'] as const).map(f => <button key={f} className={'button ' + (facet === f ? 'primary' : 'secondary')}
              aria-pressed={facet === f} onClick={() => { if (focusedRecordId) clearRecordFocus(); setFacet(f) }}>{f === 'story' ? 'Planning' : f === 'world' ? 'World draft' : f === 'open' ? 'Open ideas' : 'All material'}</button>)}</div>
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
                const preview = await post<PublicationPreview>('/workspaces/' + detail.workspace.id + '/publication', account,
                  { operation: 'preview', selection: detail.records.filter(r => publishSelected.includes(r.id)).map(r => ({ id: r.id, revision: r.revision })) })
                if (currentSession.current === sessionId) setPublication(preview)
              })}>Review Wiki publication</button></>}
            {publication && <section className="authoring-proposal"><h3>Review canonical publication</h3><p>Wiki revision {publication.wiki_revision}</p>
              {publication.items.map(item => <details key={item.id} open><summary>{names.get(item.id)} · {item.kind}</summary>
                <h4>Current Wiki values</h4>{item.prior === null ? <p className="muted">New Wiki record</p> : <PublicationValues value={item.prior} names={names} />}
                <h4>Proposed canonical values</h4><PublicationValues value={item.mapped} names={names} />
                <details><summary>Additional detail retained in authoring draft</summary><PublicationValues value={item.retained_in_draft} names={names} /></details>
              </details>)}
              <div className="authoring-actions"><button className="button primary" disabled={busy} onClick={publishReviewed}>Publish reviewed world changes</button><button className="button secondary" onClick={() => setPublication(undefined)}>Cancel publication</button></div>
            </section>}
            {detail.records.filter(r => focusedRecordId ? r.id === focusedRecordId : matches(r)).filter(r => focusedRecordId || facet === 'all' || (facet === 'story' && storyKinds.has(r.kind)) ||
              (facet === 'world' && !storyKinds.has(r.kind) && !['question','alternative','note'].includes(r.kind)) ||
              (facet === 'open' && (['question','alternative','note'].includes(r.kind) || ['open','conditional','disputed','tentative','hypothetical'].includes(r.payload.commitment)))).map(r => <div key={r.id}>
              {!detail.workspace.world_id && <label className="authoring-check"><input type="checkbox" checked={reuseSelected.includes(r.id)} onChange={e =>
                setReuseSelected(old => e.target.checked ? [...old, r.id] : old.filter(id => id !== r.id))} />Reuse {r.payload.title} in world</label>}
              {detail.workspace.world_id && r.payload.commitment === 'asserted' && ['person','organism','species','group','culture','place','territory','item','resource','ability','role','event','goal'].includes(r.kind)
                && <label className="authoring-check"><input type="checkbox" checked={publishSelected.includes(r.id)} onChange={e => {
                  setPublication(undefined); setPublishSelected(old => e.target.checked ? [...old, r.id] : old.filter(id => id !== r.id))
                }} />Include {r.payload.title} in Wiki publication</label>}
              <SavedCard account={account} record={r} workspace={detail.workspace} sources={detail.sources} sourceSessionId={detail.session.id} focused={r.id === focusedRecordId}
                names={names} refresh={() => { setError(''); setPublication(undefined); return reloadSession(sessionId) }} report={report}
                developed={created => { if (focusedRecordId) clearRecordFocus(); setFilter(''); setFacet('all'); setNotice('Developed saved draft — ' + created.payload.title) }} /></div>)}
            {!detail.records.length && <p className="muted">Approved material will appear here.</p>}
          </section>}
        </>}
      </section>
    </div>
  </div>
}
