import { ApiError, request } from './api'
import type { Expr } from './wiki-operational-rules'
import type { WikiSaveReceipt, WikiSaveStop, WikiSaveWork } from './wiki-save-work'

export const wikiReadVersion = 10
const positionKnowledgeHeaders = { 'X-CGS-Position-Knowledge': '1' }

export type WikiKind = 'person' | 'place' | 'group' | 'class' | 'ability' | 'item'
  | 'species' | 'organism' | 'culture' | 'role' | 'resource' | 'body_part' | 'trait' | 'goal'
  | 'image' | 'model_3d' | 'texture' | 'animation' | 'map' | 'territory' | 'era'
  | 'source' | 'process' | 'skill' | 'milestone'
  | 'requirement' | 'method' | 'method_step' | 'status_def' | 'context' | 'relation_def' | 'relation'
  | 'body_fn' | 'resource_mv' | 'value_def' | 'preference' | 'motivation'
  | 'behavior' | 'rel_term' | 'health_case'
  | 'property' | 'stimulus' | 'response'
export type WikiEntry = {
  id: string; name: string; kind: WikiKind; author_only?: boolean
  catalog_type?: 'vehicle'; classification_needs_review?: boolean
}
export type WikiEntryTemplate = WikiKind | 'vehicle'
export type WikiField = {
  key: string
  label: string
  kinds: WikiKind[]
  value_kind: 'text' | 'integer' | 'decimal' | 'reference' | 'distribution' | 'time_window' | 'probability_range' | 'entry_kind'
  target_kind: WikiKind | null
  choices: string[]
  section: string
  target_kinds: WikiKind[]
  qualifier_kind: WikiKind | null
  qualifier_required: boolean
  many: boolean
  uses_unit?: boolean
  initial_only?: boolean
  minimum?: number | null
  maximum?: number | null
}
export type WikiValue = string | number

export function formatTimeWindow(value: WikiValue) {
  if (value === 'unknown') return 'Unknown date'
  const [earliest, latest] = String(value).split(':')
  return 'Between time ' + earliest + ' and ' + latest
}
export type WikiSection = 'overview' | 'all' | 'characters' | 'organisms' | 'places' | 'groups'
  | 'items' | 'vehicles' | 'maps' | 'library' | 'definitions' | 'media' | 'timeline' | 'sources'
export const wikiHistoryPanels = {
  facts: { label: 'Facts and state', needsDate: true, placeOnly: false },
  health: { label: 'Health records', needsDate: true, placeOnly: false },
  relationships: { label: 'Relationships', needsDate: false, placeOnly: false },
  hierarchy: { label: 'Place hierarchy', needsDate: true, placeOnly: true },
  layout: { label: 'Layout and routes', needsDate: true, placeOnly: true },
  events: { label: 'Related events', needsDate: false, placeOnly: false },
  evidence: { label: 'Claims and evidence', needsDate: false, placeOnly: false },
  findings: { label: 'Consistency findings', needsDate: false, placeOnly: false },
} as const
export type WikiHistoryPanel = keyof typeof wikiHistoryPanels
export type WikiLocation = {
  at: number | null; viewAs: string; entryId: string; section?: WikiSection; eventId?: string; history?: boolean
  historyPanel?: WikiHistoryPanel
}
export type WikiTemporalPoint = { kind: 'tick'; tick: number } | { kind: 'occurrence'; id: string; name: string; same_declared_tick?: number }
type WikiUnresolvedEnd = { kind: 'unresolved'; message: string }
export type WikiTemporalEnd = WikiTemporalPoint | { kind: 'unbounded' } | WikiUnresolvedEnd
  | { kind: 'earlier_of'; bounds: (WikiTemporalPoint | WikiUnresolvedEnd)[] }
export type WikiEffectiveInterval = {
  start: WikiTemporalPoint; end: WikiTemporalEnd
  start_inclusive: true; end_inclusive: false
}
export type WikiAssertion = {
  id: string; field: string; value: WikiValue
  declared_interval: { from_tick: number | null; until_tick: number | null }
  effective_interval: WikiEffectiveInterval
  history_declaration?: { intent: 'canonical_history'; anchor?: { source_id: string }; boundary?: { id: string; source_id: string } }
  applied_transition_end?: { id: string; profile: string; source_edit: number; state: 'selected' | 'unbounded' | 'undetermined';
    applied_event_id: string; next_producer_id: string; current_producer_id: string | null; boundary_event_id: string | null }
  author_only: boolean; source: string; event_id: string | null
  citation_id: string | null
  qualifier_id?: string | null
  unit?: string | null
  unit_version_id?: string
  unit_review_required?: boolean
}
export function effectiveIntervalText(interval: WikiEffectiveInterval) {
  const point = (value: WikiTemporalPoint | WikiUnresolvedEnd) => value.kind === 'unresolved' ? 'an unresolved next change' : value.kind === 'tick' ? 'time ' + value.tick
    : value.name + (value.same_declared_tick !== undefined ? ' (same boundary as time ' + value.same_declared_tick + ')' : '')
  const end = interval.end
  return 'From ' + point(interval.start) + (end.kind === 'unbounded' ? '' : end.kind === 'earlier_of'
    ? ' until the earlier of ' + end.bounds.map(point).join(' and ') : ' until ' + point(end))
}
export function assertionIntervalText(fact: Pick<WikiAssertion, 'effective_interval'>) {
  return effectiveIntervalText(fact.effective_interval)
}
export type WikiClaim = {
  id: string; field: string; value: WikiValue; tick: number | null; speaker_id: string | null
  date_precision: EventDatePrecision; start_tick: number | null; end_tick: number | null
  author_only: boolean; source: string
  citation_id: string | null
  anchor_event_id?: string
  additional_citation_ids?: string[]
  qualifier_id?: string | null
  unit?: string | null
  unit_version_id?: string
  unit_review_required?: boolean
}
export type WikiObservation = {
  learning_source_id?: string
  id: string; field: string; value: WikiValue; about_tick: number | null; learned_at: number
  observer_id: string; source_kind: 'assertion' | 'claim'; source_id?: string; speaker_id?: string
  entry_id: string; qualifier_id?: string | null
  unit?: string | null
  learning_note?: string; author_only?: boolean
}

export type WikiSignalReading = {
  id: string; field: string; value: WikiValue; unit: string | null; qualifier_id: string | null; about_tick: number
}
export type WikiSignalLink = { sensor_id: string; carrier_id: string; recipient_id: string; from_tick: number | null; until_tick: number | null }
export type SignalTransport = 'at_dispatch' | 'through_receipt'
type AbilityUse = { ability_id: string; actor_id: string }
export type EventDatePrecision = 'exact' | 'bounded' | 'unknown'
export const eventSignificances = { major: 'Major', minor: 'Minor' } as const
export type EventSignificance = keyof typeof eventSignificances

export type WikiEvent = {
  rule_discovery?: WikiEventDiscovery
  id: string; name: string; tick: number | null; source: string; description: string
  summary: string; method: string
  citation_id: string | null
  date_precision: EventDatePrecision
  significance?: EventSignificance
  node_kind: 'group' | 'occurrence' | 'action'; parent_id: string | null; sort_order: number
  start_tick: number | null; end_tick: number | null; display_start: number | null; display_end: number | null
  cross_reference_ids: string[]
  cause_event_ids: string[]
  cause_state: (WikiAssertion & { entry_id: string })[]
  links: { entry_id: string; role: 'participant' | 'performer' | 'target' | 'place' | 'item'
    | 'purpose' | 'backstory' | 'era' | 'fulfillment' | 'behavior' }[]
  ability_use: AbilityUse | null
  changes: {
    id: string; entry_id: string; field: string; value: WikiValue | null; previous_value: WikiValue | null
    qualifier_id: string | null
    unit?: string | null; previous_unit?: string | null
    intent?: 'canonical_history'
  }[]
}

export type WikiGrantEvaluation = {
  id: string
  temporal_proof_id?: string | null
  source_edit: number
  learned_at: number
  source: string
  status: 'passed' | 'failed' | 'unresolved' | 'outside'
  rules: {
    revision_id: string
    mode?: 'all' | 'any' | 'authority'
    authority?: WikiGrantAuthorityConclusion | { cases: WikiGrantAuthorityConclusion[] }
    status: 'passed' | 'failed' | 'unresolved'
    rating_status?: 'passed' | 'failed' | 'unresolved'
    quest_award?: { award_id: string; issuer_id: string; source_id: string; from_tick: number; until_tick: number | null } | null
    temporal?: { cases: number[]; varying_actuals: string[]; applicability_varies: boolean; quest_varies: boolean }
    checks: {
      clause: string
      trait_id: string
      status: 'passed' | 'failed' | 'unresolved'
      actual: string | null
      minimum: string
      evidence?: {
        id: string; entry_id: string; value: string; from_tick: number | null; until_tick: number | null
        source: string; citation_id: string | null
      }[]
    }[]
  }[]
}
export type WikiCurrentGrantPhase = {
  source_edit: number | null; evaluation_id: string | null
  status: 'passed' | 'failed' | 'unresolved' | 'outside'
  evidence_state?: string
}
export type WikiLearnedAbility = {
  retention_repair_history?: WikiRetentionRepairHistory
  current_acquisition?: WikiCurrentGrantPhase
  current_retention?: WikiCurrentGrantPhase
  evaluation_history_pages?: { acquisition: WikiHistoryPageInfo; retention: WikiHistoryPageInfo }
  ended_at?: number | null
  repairs?: { id: string; source_edit: number; receipt_id: string; base_evaluation_id: string; successor_evaluation_id: string;
    operational_goals?: { before: string; after: string; status: string }[]
    feasibility_review?: { complete: boolean; checks: { before: string; after: string; status: string }[] }
    replacement_checks?: SavedReplacementCheck[]
    source_id: string | null; edits: WikiRepairEdit[]; policy: 'strict' | 'flag' }[]
  retention_evaluations?: (Omit<WikiGrantEvaluation, 'learned_at' | 'source'> & { from_tick: number; until_tick: number | null })[]
  assignments?: { id: string; name: string; tick: number; required: boolean; cancelled?: boolean }[]
  id: string
  ability_id: string
  learned_at: number
  source: string
  evaluations?: WikiGrantEvaluation[]
}
export type WikiFinding = {
  id: string; field: string
  code: 'CANON_CONFLICT' | 'LIFESPAN_CONFLICT' | 'DATE_OUTSIDE_WINDOW' | 'OBSERVATION_SOURCE_CHANGED' | 'OBSERVATION_SOURCE_UNRESOLVED' | 'PROBABILITY_OUTSIDE_RANGE'
    | 'RELATIONSHIP_PARTY_KIND' | 'RELATIONSHIP_PARTY_LIMIT'
  record_ids: string[]; from_tick: number | null; until_tick: number | null
  details?: ({ relationship_type_id: string } & (
    { actual_kind: WikiKind; allowed_kinds: WikiKind[] } | { actual_count: number; maximum_count: number }
  )) | { kind: 'temporal_finding_scope'; version: 1; state: string }
  record_entries?: Record<string, string>
  record_fields?: Record<string, string>
}
export type WikiEffectiveValue = {
  temporal?: boolean; member_value?: WikiValue
  field: string; qualifier_id?: string; default_sources?: string[]; unit?: string
  default_candidates?: { value: WikiValue; unit: string | null; source_ids: string[] }[]
} & ({ state: 'value'; value: WikiValue } | { state: 'unknown' | 'conflict' | 'conditional_conflict' })
export type WikiTemporalState = 'present' | 'absent' | 'undetermined' | 'conflict' | 'conditional_conflict'
export type WikiLinkedFact = {
  order_state?: string; scope_state?: string; history_record_ids?: string[]
  id: string; entry_id: string; field: string; label: string; qualifier_id: string | null
  order?: number | null; order_conflict?: boolean; order_shared?: boolean
  party_scope?: string | null; scope_conflict?: boolean
} & ({ assessment: true; state: WikiTemporalState; query: { kind: 'tick'; tick: number } }
  | { assessment?: false; from_tick: number; until_tick: number | null; source: string })
export type WikiProposition = {
  id: string; holder_id: string; subject_id: string; kind: 'belief' | 'desired_state'
  field: string; value: WikiValue; qualifier_id: string | null; from_tick: number; until_tick: number | null
  about_tick: number | null; evidence_id: string | null; source: string; author_only: boolean
  unit?: string | null
  additional_evidence_ids?: string[]; confidence?: string
}
export const causalPhases = { cause: 'Cause', intermediary: 'Intermediary', outcome: 'Outcome' } as const
export type CausalPhase = keyof typeof causalPhases
export type WikiCausalAccount = {
  id: string; title: string; applicability: string; citation_id: string | null
  from_tick: number; until_tick: number | null; author_only: boolean
  terms: { phase: CausalPhase; belief: WikiProposition }[]
}
type CausalAccountInput = Omit<WikiCausalAccount, 'id' | 'terms'> & {
  holder_id: string; terms: { phase: CausalPhase; belief_id: string }[]
}
export type WikiWaypoint = { id: string; name: string; x_cm: number; y_cm: number }
export type WikiBounds = { left_cm: number; top_cm: number; width_cm: number; height_cm: number }
export type WikiLayoutFrame = {
  id: string; place_id: string; name: string; from_tick: number; points: WikiWaypoint[]
} & WikiBounds
export type WikiConnection = {
  id: string; name: string; from_place: string; from_point: string; to_place: string; to_point: string
  from_tick: number; until_tick: number | null; bidirectional: boolean; length_cm: number | null
  description: string; source: string
}
export type WikiPlaceLayout = {
  frame: WikiLayoutFrame | null; available: WikiLayoutFrame[]; connections: WikiConnection[]
}
export type WikiMapPin = {
  id: string; label: string; x: number; y: number; place_id: string | null
}
export type WikiImageMap = {
  width: number; height: number; pins: WikiMapPin[]
}
export type WikiArticleSection = { id: string; heading: string; body: string }
export type WikiDiscovery = { observer_id: string; learned_at: number; source: string }
export type WikiEventReport = {
  id: string; event_id?: string; observer_id: string; title: string; account: string; source: string
  learned_at: number; reported_tick: number | null; earliest_tick: number | null; latest_tick: number | null
  known_entry_ids: string[]; author_only?: boolean
}
type EventReportInput = Omit<WikiEventReport, 'id' | 'event_id'> & { event_id: string }
export type WikiWorldHome = { introduction: string; cover_map_id: string | null; featured: WikiEntry[] }
export type WikiLibraryPurpose = 'property' | 'stimulus' | 'response' | 'emission' | 'interception'
export type WikiRatingRule = {
  format_version?: 2 | 5 | 7
  outputs?: Record<string, Expr>
  stages?: WikiStage[]
  family: string
  entry: string
  purpose: 'acquisition' | 'retention' | 'use' | 'compliance' | 'feasibility' | 'decision' | 'classification' | 'formula' | 'progression' | 'discovery' | 'mechanism' | WikiLibraryPurpose
  roles: Record<string, string>
  result_domain?: 'proposed_effects' | 'compliance' | 'feasibility' | 'decision' | 'classification' | 'quantity' | 'progression' | 'applicability' | WikiLibraryPurpose
  effective: { kind: 'constraints'; terms: ({ kind: 'exact'; tick: number } | { kind: 'lower' | 'upper'; tick: number; inclusive: boolean })[] }
  expression: {
    kind: 'call'
    operator: string
    clause: string
    args: unknown[]
    bindings: Record<string, unknown>
  }
  registry: string
  source: unknown[]
}
export type WikiRuleRevision = { id: string; revision: number; definition: WikiRatingRule }
export type PreviewDefinition = WikiRuleRevision | { definition: WikiRatingRule; id?: undefined }
function previewSelection(rule: PreviewDefinition) {
  return rule.id ? { kind: 'saved', revision: rule.id } : { kind: 'candidate', definition: rule.definition }
}
export type WikiAuthorityDefinition = Omit<WikiRatingRule, 'format_version' | 'purpose' | 'result_domain' | 'effective'> & {
  format_version?: 2 | 3 | 4 | 6
  enactment?: { kind: 'universal_scope' } | { kind: 'exact_scope'; bindings: Record<string, { id: string; kind: string }> }
  revision_intent?: { kind: 'initial' | 'amendment' } | { kind: 'correction'; corrects: string }
  purpose: 'compliance' | 'feasibility' | 'decision' | 'acquisition' | 'retention' | 'instrument'
  result_domain: 'compliance' | 'feasibility' | 'decision' | 'eligibility' | 'issuing_authority' | 'waiver' | 'replacement' | 'priority'
  effective: { kind: 'constraints'; terms: (WikiRatingRule['effective']['terms'][number] | { kind: 'relative'; order: 'before' | 'after'; event: string })[] }
}
export type WikiAuthorityRevision = { id: string; revision: number; definition: WikiAuthorityDefinition }
export type WikiAuthorityCatalog = { kind: 'authority_definition_catalog'; version: 1; source_edit: number; definitions: WikiAuthorityRevision[]; next: string | null }
export type WikiAuthorityHistory = { kind: 'authority_revision_history'; version: 1; source_edit: number; family: string; revisions: (WikiAuthorityRevision & { correctable: boolean })[]; next: number | null }
export function getWikiAuthorityCatalog(worldId: string, sourceEdit: number, signal: AbortSignal, after?: string, entryId?: string) {
  return request<WikiAuthorityCatalog>(wikiPath(worldId) + '/authority-definitions?' + new URLSearchParams({ source_edit: String(sourceEdit),
    ...(after ? { after } : {}), ...(entryId ? { entry_id: entryId } : {}) }), { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export function getWikiAuthorityHistory(worldId: string, sourceEdit: number, family: string, signal: AbortSignal, before?: number) {
  return request<WikiAuthorityHistory>(wikiPath(worldId) + '/authority-definition-families/' + family + '/revisions?'
    + new URLSearchParams({ source_edit: String(sourceEdit), ...(before ? { before: String(before) } : {}) }), { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export function getWikiOperationalRevision(worldId: string, id: string, signal: AbortSignal) {
  return request<WikiRuleRevision>(wikiPath(worldId) + '/definitions/revisions/' + id, { signal })
}
export function getWikiAuthorityRevision(worldId: string, id: string, signal: AbortSignal) {
  return request<WikiAuthorityRevision>(wikiPath(worldId) + '/definitions/revisions/' + id, { signal })
}
export type WikiAuthorityPrecedence = {
  profile?: string
  governing_revision?: { id: string; clause: string }
  raw_value?: boolean | null
  enactments?: Record<string, { scope: { kind?: 'exact_scope' | 'universal_scope'; bindings?: Record<string, { id: string; kind: string }> }; adopted: boolean | null; outside_scope?: boolean; issuance_path: string[]; predecessor?: string | null }>
  states?: Record<string, boolean | null>
  edges?: [string, string, string[]][]
  graph?: { effective: Record<string, boolean | null>; cycles: { clauses: string[]; conditional: boolean }[]; cycle_affected: string[] }
  records?: Record<string, string>
  adoption_cases?: { choices: Record<string, boolean>; result: WikiRuleResult; precedence: WikiAuthorityPrecedence }[]
}
export type WikiAuthorityCase = { conditions: { left: string; right: string; upper: number; evidence: string[] }[];
  state: string; value: unknown; details?: { result: WikiRuleResult; precedence: WikiAuthorityPrecedence } }
export type WikiAuthorityPreviewEvidence = {
  kind: 'canonical_authority_preview_evidence' | 'canonical_authority_finding_evidence'; version: 1; profile: string; work?: string; evaluation?: string; source_edit: number; result: WikiRuleResult
  question: { definition: WikiAuthorityDefinition; bindings: Record<string, { id: string; kind: string }>; frame: {
    world: string; source_edit: number; time: { kind: string; terms?: { kind: string; tick?: number }[] }
  } }
  section: 'cases' | 'revisions' | 'reads' | 'temporal_reads'; offset: number; total: number; next_offset: number | null
  events: { id: string; name: string; date_precision: string }[]
  items: unknown[]
}
export type WikiStage = {
  id: string; name?: string; mechanism_revision: string; entry: Expr; inputs: Record<string, Expr>
  outputs: { name: string; domain: string; multiplicity: 'one' | 'optional' | 'many' }[]
  support: Expr[]; completion: Expr; interrupt_effects: Expr[]
}
export type WikiRuleValue = { kind: string; value?: string | boolean; decimal?: string; unit?: string; unit_version?: string; unit_label?: string; reason?: string; ref?: { id: string; kind: string }; members?: WikiRuleValue[] }
export type WikiRuleResult = {
  effects?: { operator: string; arguments: Record<string, WikiRuleValue> }[]
  coverage?: string; outstanding?: string[]; revisions?: string[]
  applicability: string; computation: string; outcome: { type: string; value: WikiRuleValue } | null
  reasons: { id: string; code: string; clause: string; actual: WikiRuleValue | null; expected: WikiRuleValue | null; evidence: { id: string; kind: string }[] }[]
}
export type WikiTemporalEvidence = {
  kind: 'canonical_temporal_expression_snapshot'; version: 1 | 2 | 3; id: string
  regions: { state: string }[]
  fixed_reads?: { key: string; values: WikiRuleValue[]; search_disposition: string;
    dependency: { subject: { id: string }; field: string; tick: number; empty: boolean };
    evidence: { id: string; entry_id: string; value: WikiValue; source: string; citation_id: string | null }[] }[]
  diagnostics?: { reasons: { id: string; code: string; actual: WikiRuleValue | null; expected: WikiRuleValue | null }[];
    lookups?: { clause: string; subject: { id: string }; field: string; target: WikiRuleValue;
      query: { kind: 'tick'; tick: number }; search_disposition: string; coverage_evaluated: boolean;
      coverage: { value: WikiRuleValue } | null }[] }[]
  positions: { events: { id: string; name: string; date_precision: string }[] }[]
  reads: { snapshot: { captures: {
    declarations?: { id: string; entry_id: string; field: string; qualifier_id?: string | null; value: WikiValue; from_tick: number | null; until_tick: number | null; opened_by_id: string | null }[]
    events?: { id: string; name: string; date_precision: string }[]
    boundaries?: { id: string; assertion_id: string; event_id: string; source_id: string; active: boolean }[]
    applied_ends?: { assertion_id: string; state: 'selected' | 'unbounded' | 'undetermined';
      boundary: { kind: 'tick'; tick: number } | { kind: 'event'; event_id: string } | { kind: 'unresolved'; point: string } | null }[]
    orders?: { id: string; before_id: string; after_id: string; source_id: string; active: boolean }[]
    coverages?: { id: string; source_id: string; entry_id: string; field: string; selection: string; initial_state_complete: boolean; active: boolean }[]
  }[] } }[]
}
export type WikiGrantAuthorityConclusion = { outcome: WikiRuleResult['outcome']; reasons: WikiRuleResult['reasons']; revisions: string[]; precedence: WikiAuthorityPrecedence }
export type WikiAuthorityCapture = {
  kind: 'canonical_authority_question_snapshot'; version: 1 | 2 | 3 | 4 | 5 | 6; profile: string
  definition: WikiAuthorityDefinition; bindings: Record<string, { id: string; kind: string }>
  revisions: { id: string; revision: number; definition: WikiAuthorityDefinition }[]
  temporal_reads?: { snapshot: WikiTemporalEvidence['reads'][number]['snapshot'] }[]
  positions?: WikiTemporalEvidence['positions']
}
export type WikiGrantLegacySnapshot = {
  kind: 'canonical_grant_phase_proof'; version: 1; profile: string; purpose: 'acquisition' | 'retention';
  query: { kind: 'tick'; tick: number } | { kind: 'range' }; reads: WikiTemporalEvidence['reads'];
  regions: { state: string; value_json: string | null; details: { conflicting_traits?: string[]; legacy?: { conflicting_traits?: string[] } } | null }[];
  intervals: { from_tick: number; until_tick: number | null; conclusions: string[]; cases: number[]; conflict: boolean }[]
}
export type WikiGrantProof = { kind: 'grant_temporal_proof'; version: 1 | 2; id: string; source_edit: number;
  snapshot: WikiGrantLegacySnapshot | (Omit<WikiGrantLegacySnapshot, 'version' | 'reads'> & { version: 2; legacy: WikiGrantLegacySnapshot; authorities: WikiAuthorityCapture[] }) }
export function getWikiGrantProof(worldId: string, proofId: string, signal: AbortSignal) {
  return request<WikiGrantProof>(wikiPath(worldId) + '/grant-temporal-proofs/' + proofId,
    { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
type ContinuityLaw = { family: string; head: string; answer: boolean | null; applicability: string; reasons: string[]; revisions: string[]; governing: string[] }
type ContinuityGrant = { id: string; holder: string; learned_at: number; ended_at: number | null; acquisition: string; retention: string }
export type WikiContinuity = {
  kind: 'continuity_assessment'; version: 1; transition: string; occurrence: string; tick: number | null; ability: string
  bindings: Record<string, { id: string; kind: string }>; register_complete: boolean
  identity_law: ContinuityLaw | null; inheritance_law: ContinuityLaw | null; destination_law: ContinuityLaw | null
  original_grant: ContinuityGrant | null; distinct_grant: ContinuityGrant | null
  decision: { identity: string; alternatives: { identity: string; subject: string; derived_from: string | null
    ends_body: string | null; begins_body: string; destination: string; direct_grant: string | null
    direct_access: boolean | null; inherited_access: boolean | null; access: boolean | null
    destination_permitted: boolean | null; use: boolean | null }[] }
}
export type WikiOperationalCheck = {
  repair_traits?: string[]
  repair_measurements?: true
  id: string; check_id: string; revision_id: string; entry_id: string; subject_id: string; tick: number | null; occurrence_id?: string; source_edit: number
  status: 'passed' | 'failed' | 'unresolved' | 'outside' | 'classified' | 'calculated' | 'assessed'; result: WikiRuleResult
  snapshots: (WikiOperationalFactSnapshot | WikiTemporalEvidence | WikiAuthorityEvidenceRef | WikiContinuity |
    { kind: 'direct_rule_scope'; version: 1; scope_revisions?: string[]; sources?: string[] })[]
}
export type WikiOperationalFactSnapshot = { kind?: 'assertion'; id: string; entry_id: string; value: string; source: string; citation_id: string | null; from_tick: number; until_tick: number | null }
export type WikiRepairMeasurementEdit = { assertion_id: string; value: string }
export type WikiRepairMeasurement = { id: string; entry_id: string; entry: string; label: string; value: string; unit: string;
  source: string; citation_id: string | null; from_tick: number; until_tick: number | null }
type PreservedObservation = { id: string; assertion_id: string; learned_at: number }
export type WikiOperationalRepairPreview = { kind: 'operational_repair_preview'; version: 1; source_edit: number;
  base_finding: WikiOperationalCheck; measurements: WikiRepairMeasurement[]; plan: string | null;
  checks: { id: string | null; check_id: string; entry_id: string; subject_id: string; tick: number; status: string; source: { id: string }[];
    reasons: Pick<WikiRuleResult['reasons'][number], 'id' | 'code' | 'actual' | 'expected'>[]; unchecked?: string; prior_status: string | null }[];
  more_measurements: boolean; changed_measurements: number;
  preserved_observations: PreservedObservation[];
  variable: string | null; step: string | null; unchecked: string[]; range_status: 'not_requested' | 'unsupported' | 'conditional';
  intervals: { lower: string; upper: string; lower_inclusive: boolean; upper_inclusive: boolean }[] | null }
export type WikiOperationalRepairApplication = { id: string; version: 1; source_edit: number; source_id: string;
  receipt_id: string; base_evaluation_id: string; successor_evaluation_id: string;
  measurements: { before: WikiRepairMeasurement; value: string }[];
  preserved_observations?: PreservedObservation[];
  checked: { id: string | null; check_id: string; result_id: string; status: string; subject_id: string; entry_id?: string; tick: number }[] }
export type WikiAuthorityEvidenceRef = { kind: 'canonical_authority_evidence_ref'; version: 1; evaluation_id: string; source_edit: number; profile: string }
export function getWikiAuthorityFindingEvidence(worldId: string, evaluationId: string, section: WikiAuthorityPreviewEvidence['section'], offset: number, signal: AbortSignal) {
  return request<WikiAuthorityPreviewEvidence>(wikiPath(worldId) + '/operational-findings/' + evaluationId + '/authority-evidence?'
    + new URLSearchParams({ section, offset: String(offset), limit: '5', historical: 'true' }), { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export type WikiArticle = {
  sensor_samples?: (WikiSignalReading & { entry_id: string; learned_at: number })[]
  signals?: {
    links: (WikiSignalLink & { id: string })[]
    captures: (WikiSignalReading & { subject_id: string; sensor_id: string; source_kind: 'assertion' | 'claim' | 'sample'
      source_id: string; edit: number; author_only: boolean
      deliveries: (Omit<WikiSignalLink, 'sensor_id'> & { id: string; observer_id: string; learned_at: number
        observation_id: string | null; transport: SignalTransport; link_id: string })[] })[]
  }
  artifact_knowledge?: WikiArtifactKnowledge[]
  more_artifact_knowledge?: boolean
  mechanism_rules?: WikiRuleRevision[]
  mechanism_dependencies?: WikiRuleRevision[]
  discovery_scopes?: WikiRuleRevision[]
  library_definitions?: WikiRuleRevision[]
  property_values?: WikiPropertyRecord[]
  property_modifiers?: WikiPropertyModifier[]
  property_modifiers_history?: WikiHistoryPage<WikiPropertyModifierHistoryEntry>
  response_history?: WikiResponseHistory[]
  response_history_page?: Omit<WikiResponseHistoryPage, 'history'>
  operational_rules?: WikiRuleRevision[]
  rule_evaluations?: WikiOperationalCheck[]
  rule_evaluations_page?: WikiHistoryPageInfo
  entry: WikiEntry
  acquisition_rules?: WikiRuleRevision[]
  retention_rules?: WikiRuleRevision[]
  activation_rules?: WikiRuleRevision[]
  quest_awards?: { id: string; ability_id: string; issuer_id: string; source_id: string; from_tick: number; until_tick: number | null }[]
  overview?: string
  sections?: WikiArticleSection[]
  variant_of_id?: string | null
  variant_ids?: string[]
  causal_accounts?: WikiCausalAccount[]
  last_sightings?: WikiObservation[]
  discoveries?: WikiDiscovery[]
  values?: WikiEffectiveValue[]
  assertions?: WikiAssertion[]
  overview_assertion_ids?: string[]
  claims?: WikiClaim[]
  relationship_history?: {
    id: string; field: string; other_id: string; outgoing: boolean; kind: 'fact' | 'claim'
    start: number | null; end: number | null; tick: number | null
    effective_interval?: WikiEffectiveInterval
    citation_id: string | null; qualifier_id: string | null; anchor_event_id: string | null
  }[]
  events?: WikiEvent[]
  event_ancestors?: WikiEvent[]
  family?: {
    parents: string[]; children: string[]
    siblings: { entry_id: string; declared: boolean; shared_parent_ids: string[] }[]
  }
  family_assessment?: {
    population_coverage: 'partial'; parent_coverage: 'complete' | 'partial'
    parents: { entry_id: string; state: WikiTemporalState }[]
    children: { entry_id: string; state: WikiTemporalState }[]
    siblings: { entry_id: string; state: WikiTemporalState; declared_state: WikiTemporalState; shared_parent_ids: string[] }[]
  }
  incoming_assessment?: { population_coverage: 'partial'; links: WikiLinkedFact[] }
  place_assessment?: {
    state: 'value' | 'undetermined' | 'conflict' | 'conditional_conflict'; territory_coverage: 'partial'
    territories: { place_id: string; territory_id: string; state: WikiTemporalState | 'not_on_path' }[]
  }
  learned_abilities?: WikiLearnedAbility[]
  contents?: WikiEntry[]
  parts?: WikiEntry[]
  occupants?: WikiEntry[]
  place_path?: string[]
  place_path_needs_review?: boolean
  enclosing_territories?: { place_id: string; territory_id: string }[]
  layout?: WikiPlaceLayout
  route_choices?: Pick<WikiConnection, 'id' | 'name' | 'from_place' | 'to_place' | 'from_tick' | 'until_tick' | 'bidirectional'>[]
  recent_proposals?: { id: string; edit: number; revision: string; tick: number }[]
  position_history?: {
    frame: WikiLayoutFrame | null
    records: { id: string; edit: number; source: string; occurrence: string | null; occurrence_changed?: boolean
      point: WikiWaypoint & WikiBounds & { layout_id: string; place_id: string; from_tick: number } }[]
  }
  image_map?: WikiImageMap
  legacy_location_review?: boolean
  observations: WikiObservation[]
  findings?: WikiFinding[]
  incoming_links?: WikiLinkedFact[]
  propositions?: WikiProposition[]
  age_years?: number | null
}
export type WikiView = {
  read_version: typeof wikiReadVersion
  authority_authoring?: boolean
  continuity_authoring?: boolean
  continuity_questions?: WikiRuleRevision[]
  continuity_assessments?: { id: string; check_id: string; source_edit: number; snapshot: WikiContinuity }[]
  authority_enactment_authoring?: boolean
  world_law_authoring?: boolean
  authority_knowledge_authoring?: boolean
  history_authoring?: boolean
  mechanisms?: WikiRuleRevision[]
  analysis_indexes?: WikiAnalysisIndexes
  shared_library?: WikiRuleRevision[]
  property_policy_authoring?: boolean
  response_model_authoring?: boolean
  modifier_support_authoring?: boolean
  rule_policy?: 'strict' | 'flag'
  operational_rules?: WikiRuleRevision[]
  world_name: string; at: number | null; viewpoint: WikiEntry | null; entries: WikiEntry[]; fields: WikiField[]
  world_introduction?: string
  world_home?: WikiWorldHome
  home_cover_ids?: string[]
  article: WikiArticle | null; can_edit?: boolean; edit_counter?: number
  event_reports?: WikiEventReport[]
  timeline?: WikiEvent[]
  days_per_year?: number | null
}

export function isWikiActor(entry: WikiEntry) {
  return entry.kind === 'person' || entry.kind === 'organism'
}

export function canPerformEvent(entry: WikiEntry) {
  return isWikiActor(entry) || entry.kind === 'group' || entry.kind === 'item'
}

type TypedValue = { field: string; value: WikiValue; author_only: boolean; qualifier_id?: string }
type FieldChange = { entry_id: string } & TypedValue
type EventChange = FieldChange & { mode?: 'set' | 'add' | 'end'; source?: string }
export type WikiEventRuleEdit =
  | { mode: 'add'; revision_id: string; bindings: Record<string, string> }
  | { mode: 'edit'; association_id: string; revision_id: string; bindings: Record<string, string> }
  | { mode: 'remove'; association_id: string }
type EventDetails = {
  manual_rules?: { family_id: string; subject_id: string }[]
  rule_association_edits?: WikiEventRuleEdit[]
  name: string; source: string; description: string; ability_use: AbilityUse | null
  citation_id?: string | null
  significance?: EventSignificance | ''
  participant_ids: string[]; place_ids: string[]; item_ids: string[]
  performer_ids?: string[]
  target_ids?: string[]
  summary?: string; method?: string
  cause_event_ids?: string[]; cause_assertion_ids?: string[]
  purpose_ids?: string[]; backstory_ids?: string[]; era_ids?: string[]; fulfillment_ids?: string[]
  behavior_ids?: string[]
  start_tick?: number | null; end_tick?: number | null
  cross_reference_ids?: string[]
}
type ClaimDate = { tick: number | null; date_precision: EventDatePrecision; start_tick: number | null; end_tick: number | null }
export type WikiHistoryPosition = { kind: 'tick'; tick: number } | { kind: 'event'; event_id: string }
  | { kind: 'event_step'; event_id: string; step_id: string }
type WikiCanonicalBasis = { basis: 'world_authored_canon'; source_id: string; policy?: 'strict' | 'flag' }
export type WikiCanonicalCommand = WikiCanonicalBasis & (
  | { op: 'record_canonical_history'; intent: 'canonical_history'; event_id: string; step_id?: string; entry_id: string; field: string;
      qualifier_id?: string | null; value: WikiValue; declaration: 'value' | 'member' | 'end'; persistence: 'standing' | 'instant';
      end_assertion_id: string | null; end_relation?: 'same_boundary'; source_note?: string; author_only?: boolean }
  | { op: 'record_event_step'; event_id: string; name: string; ordinal: number }
  | { op: 'record_event_order'; before_id: string; after_id: string; revision_id?: string; active?: boolean }
  | { op: 'record_history_coverage'; entry_id: string; field: string; qualifier_id: string | null; member_value: WikiValue | null;
      selection: 'slot' | 'collection'; scope: 'all_producers'; initial_state_complete: boolean;
      from: WikiHistoryPosition; through: WikiHistoryPosition; revision_id?: string; active?: boolean }
  | { op: 'correct_event_boundary'; intent: 'canonical_history'; revision_id: string; event_id: string; step_id?: string;
      active: boolean; end_relation?: 'same_boundary' })
export type WikiRateTime = WikiHistoryPosition
export type WikiUnitRevision = {
  id: string; declaration_id: string; revision: number; label: string; source_edit: number | null; author_only: boolean
  from_tick: number | null; until_tick: number | null; opened_by_id: string | null; closed_by_id: string | null
  source: string; citation_id: string | null
}
export type WikiUnitRate = {
  id: string; conversion_id: string; from_unit: WikiUnitRevision; to_unit: WikiUnitRevision; to_entry_id: string
  source_id: string; source_name: string; source_edit: number; numerator: string; denominator: string
  effective: { from: WikiRateTime; until: WikiRateTime | null }; context_ids: string[]; replaced: boolean; requires_author_only?: boolean
}
export type WikiUnitHistory = {
  kind: 'unit_history'; version: 1; base_edit: number; units: WikiUnitRevision[]; rates: WikiUnitRate[]
  next_unit: string | null; next_rate: string | null; rate_steps?: Record<string, string>; rate_events?: Record<string, string>
}

export type WikiCommand =
  | { op: 'save_unit_conversion'; from_unit_id: string; to_unit_id: string; source_id: string; from_time: WikiRateTime
      until_time?: WikiRateTime; context_ids: string[]; numerator: string; denominator: string; supersedes?: string }
  | { op: 'capture_signal'; sensor_id: string; about_tick: number; source_kind: 'assertion' | 'claim' | 'sample'
      source_id: string; sample?: { entry_id: string; field: string; qualifier_id?: string; value: WikiValue; author_only: boolean } }
  | { op: 'deliver_signal'; capture_id: string; link_id: string; learned_at: number; observer_id: string; transport: SignalTransport }
  | { op: 'record_position'; subject_id: string; tick: number; place_id: string; point_id: string; source_id: string; occurrence_id?: string }
  | WikiCanonicalCommand
  | { op: 'record_artifact_observation'; observer_id: string; source_kind: 'definition_revision' | 'authority_definition' | 'quest_award' | 'grant_assessment' | 'property_value' | 'temporal_assessment' | 'effective_property_assessment' | 'unit_conversion_revision' | 'named_position_assessment'; source_id: string; position_question?: number; learned_at: number; learning_note: string; learning_source_id: string | null; author_only: boolean; property_subject_id?: string;
      unit_position_lesson_id?: string;
      temporal_snapshot_id?: string; temporal_question_id?: string; disclosed_order_ids?: string[]; disclosed_coverage_ids?: string[];
      assessment_tick?: number; about_tick?: number; disclosure_digest?: string; supersedes?: string | null }
  | { op: 'rebuild_analysis_indexes'; work_id?: string | null; lease_generation?: number | null }
  | { op: 'restart_rule_discovery'; event_id: string }
  | { op: 'review_rule_candidate'; candidate_id: string; decision: 'accept' | 'reject'; rationale: string; independent?: boolean }
  | { op: 'review_association'; version: 1; proposal: string; decision: 'amend';
      bindings: WikiRuleCandidate['bindings']; reason: string }
  | { op: 'continue_rule_discovery'; run_id: string }
  | { op: 'record_property_value'; subject_id: string; property_id: string; value: WikiRuleValue; from_tick: number; until_tick: number | null; source_id: string; author_only: boolean; supersedes: string | null }
  | { op: 'record_property_modifier'; subject_id: string; property_id: string; operation: WikiPropertyModifier['operation'];
      support?: ModifierSupport;
      operand: WikiRuleValue; position: number; from_tick: number; until_tick: number | null; source_id: string;
      author_only: boolean; supersedes: string | null }
  | { op: 'record_response_evidence'; emission_revision: string; targets: string[]; tick: number; expected_edit: number; invocation_id: string }
  | { op: 'set_rule_policy'; policy: 'strict' | 'flag' }
  | { op: 'apply_repair'; version: 1; base_evaluation: string; edits: WikiRepairEdit[]; policy: 'strict' | 'flag'; source?: { id: string; kind: 'source' } }
  | { op: 'apply_repair'; version: 2; operational_goals?: string[]; replacement_checks?: ReplacementCheck[]; base_evaluation: string; edits: WikiRepairEdit[]; policy: 'strict' | 'flag'; source?: { id: string; kind: 'source' } }
  | { op: 'apply_retention_repair'; version: 1 | 2 | 3; replacement_checks?: ReplacementCheck[]; base_evaluation: string; edits: WikiRepairEdit[]; policy: 'strict' | 'flag';
      goal: WikiRetentionRepairGoal; source?: { id: string; kind: 'source' } }
  | { op: 'apply_operational_repair'; base_evaluation: string; source_id: string; plan: string; measurements: WikiRepairMeasurementEdit[];
      acknowledge_observation_findings?: boolean }
  | ({ op: 'record_rule_evaluation'; revision_id: string; subject_id: string; policy: 'strict' | 'flag'; bindings?: Record<string, { kind: string; id: string }> }
      & ({ tick: number; occurrence_id?: never } | { tick?: never; occurrence_id: string }))
  | { op: 'save_definition_revision'; version: 1; definition: WikiRatingRule | WikiAuthorityDefinition; supersedes: string | null; policy: 'strict' | 'flag' }
  | { op: 'record_quest_award'; ability_id: string; holder_id: string; issuer_id: string; source_id: string; from_tick: number; until_tick: number | null }
  | { op: 'record_ability_assignment'; grant_id: string; name: string; tick: number; required: boolean }
  | {
    op: 'create_entry'; name: string; kind: WikiKind; author_only: boolean; overview?: string; policy?: 'strict' | 'flag'
    catalog_type?: 'vehicle'; initial_at?: number; initial_values?: TypedValue[]; variant_of_id?: string
  }
  | { op: 'rename_entry'; entry_id: string; name: string }
  | { op: 'set_variant_origin'; entry_id: string; variant_of_id: string | null }
  | { op: 'update_overview'; entry_id: string; overview: string }
  | { op: 'update_world_introduction'; introduction: string }
  | { op: 'update_world_home'; introduction: string; cover_map_id: string | null; featured_entry_ids: string[] }
  | ({ op: 'set_discovery'; entry_id: string; learned_at: number | null } & Pick<WikiDiscovery, 'observer_id' | 'source'>)
  | (EventReportInput & ({ op: 'record_event_report' } | { op: 'correct_event_report'; report_id: string }))
  | { op: 'update_article_sections'; entry_id: string; sections: WikiArticleSection[] }
  | ({ op: 'record_fact'; from_tick: number; until_tick: number | null; source: string; citation_id?: string | null } & FieldChange)
  | { op: 'correct_fact'; assertion_id: string; value: WikiValue; from_tick?: number; source?: string; citation_id?: string | null; author_only?: boolean; bind_unit?: boolean }
  | ({
    op: 'record_event'; tick: number | null; date_precision?: EventDatePrecision
    changes: EventChange[]; parent_id?: string; node_kind?: 'action' | 'occurrence'
  } & EventDetails)
  | ({ op: 'record_event_group'; parent_id?: string } & EventDetails)
  | ({ op: 'edit_event'; event_id: string; tick?: number | null; date_precision?: EventDatePrecision } & EventDetails)
  | { op: 'organize_event'; event_id: string; parent_id: string | null; position?: number }
  | { op: 'correct_event_date'; event_id: string; tick: number }
  | ({
    op: 'record_claim'; speaker_id: string | null; source: string; citation_id?: string | null; additional_citation_ids?: string[]
    anchor_event_id?: string | null
  } & FieldChange & ClaimDate)
  | ({
    op: 'correct_claim'; claim_id: string; value: WikiValue; source: string; citation_id: string | null
    additional_citation_ids?: string[]; author_only: boolean; bind_unit?: boolean; anchor_event_id?: string | null
  } & ClaimDate)
  | {
    op: 'record_observation'; observer_id: string; source_id: string; source_kind: 'assertion' | 'claim'
    learned_at: number; about_tick?: number; learning_note?: string; learning_source_id?: string; author_only?: boolean
  }
  | ({
    holder_id: string; from_tick: number; until_tick: number | null; about_tick: number | null
    evidence_id: string | null; source: string; additional_evidence_ids?: string[]; confidence?: string | null
  } & FieldChange & (
    { op: 'record_proposition' } | { op: 'correct_proposition'; proposition_id: string }
    | { op: 'change_belief'; previous_belief_id: string }
  ))
  | (CausalAccountInput & ({ op: 'record_causal_account' } | { op: 'correct_causal_account'; account_id: string }))
  | { op: 'set_calendar'; days_per_year: number | null }
  | ({ op: 'save_layout'; place_id: string; name: string; from_tick: number } & WikiBounds)
  | { op: 'save_waypoint'; place_id: string; point_id?: string; from_tick: number; name: string; x_cm: number; y_cm: number }
  | ({ op: 'save_connection'; connection_id?: string } & Omit<WikiConnection, 'id'>)
  | { op: 'create_image_map'; name: string; author_only: boolean; upload_id: string; policy?: 'strict' | 'flag' }
  | { op: 'attach_map_image'; map_id: string; upload_id: string }
  | ({ op: 'save_map_pin'; map_id: string; pin_id?: string } & Omit<WikiMapPin, 'id'>)
  | { op: 'remove_map_pin'; map_id: string; pin_id: string }
  | { op: 'record_learned_ability'; character_id: string; ability_id: string; learned_at: number; source: string; policy?: 'flag' }
  | { op: 'correct_learned_ability'; learned_ability_id: string; learned_at: number; source: string; policy?: 'flag' }

export type WikiAttempt = {
  key: string
  edit: number
  command: WikiCommand
  location: WikiLocation
  validation?: { processed: number; checks?: number; publication?: number; workId?: string; receiptId?: string }
  stop?: WikiSaveStop
  retainedDraft?: true
}

const wikiPath = (worldId: string) => '/worlds/' + encodeURIComponent(worldId) + '/wiki'

export type WikiSourceEventScope = { id: string; kind: 'event'; name: string; date_precision: 'exact' | 'bounded' | 'unknown';
  tick: number | null; start_tick: number | null; end_tick: number | null }
export type WikiSourceRecordScope = {
  kind: 'source_record'; record: { id: string; kind: 'assertion' }; value: string
  from_tick: number | null; until_tick: number | null; opened_by: WikiSourceEventScope | null; closed_by: WikiSourceEventScope | null
  canonical_anchor: { source_id: string; basis: 'world_authored_canon'; persistence: 'standing' | 'instant'; source_edit: number } | null
  boundaries: { id: string; event: WikiSourceEventScope; source_id: string; basis: 'world_authored_canon';
    source_edit: number; active: boolean; supersedes_id: string | null }[]
  applied_end: { id: string; applied_event: WikiSourceEventScope; next_producer_id: string;
    boundary_event: WikiSourceEventScope | null; source_edit: number; profile: string; capture_digest: string } | null
}
export type ReplacementCheck = { assignment: string; grant: string; evaluation: string; role: 'authorization' | 'availability' }
export type SavedReplacementCheck = ReplacementCheck & { check: string; after: string; status: string; tick: number; holder: string }
export type WikiRepairEdit = {
  subject: { id: string; kind: string }; field: string; qualifier: { id: string; kind: string } | null
  action: 'set' | 'add' | 'end' | 'remove' | 'correct_source'; value: WikiRuleValue | null
  effective: WikiRatingRule['effective'] | WikiSourceRecordScope
}
export type WikiRepairPreview = {
  version?: 1 | 2
  kind?: 'repair_tree' | 'retention_repair_tree'
  goal?: WikiRetentionRepairGoal
  interval?: WikiRatingRule['effective']
  base_evaluation: string
  base_edit: number
  root_issue_ids: string[]
  rating_scope?: string[]
  reasons: { id: string; code: string; actual: { value: string }; evidence?: { id: string; kind: string }[] }[]
  issues: { id: string; reason_ids: string[]; options: string[] }[]
  options: {
    id: string; description: string; downstream_issue_ids: string[]; edits: WikiRepairEdit[]
    fixed_issue_ids: string[]
    requirements: { clause: string; subject: { id: string; kind: string }; condition: WikiRepairCondition;
      evidence: { id: string; kind: string }[] }[]
    cost: { distinct_edits: number; minimum?: 'proved' | 'best_found' | 'incomplete'; assumptions: string[] }; unexamined: string[]
  }[]
}
export type WikiRepairCondition = { kind: string; operator?: string; args?: WikiRepairCondition[];
  bindings?: Record<string, WikiRepairCondition>; value?: WikiRuleValue; name?: string }

export type WikiRetentionRepairGoal = 'continuing_eligibility' | 'access_dependents'
export type WikiRetentionRepairHistory = {
  state: 'ready' | 'compatible_reader_required'; base_edit: number; next: string | null
  repairs: { id: string; version?: 1 | 2 | 3; source_edit: number; receipt_id: string; base_evaluation_id: string; successor_evaluation_id: string | null;
    replacement_checks?: SavedReplacementCheck[]
    source_id: string | null; from_tick: number; until_tick: number | null; edits: WikiRepairEdit[];
    policy: 'strict' | 'flag'; goal: WikiRetentionRepairGoal }[]
}

export function getWikiRetentionRepairHistory(worldId: string, grant: string, baseEdit: number, after: string | undefined, signal: AbortSignal) {
  const params = new URLSearchParams({ base_edit: String(baseEdit), reader_version: '3' })
  if (after) params.set('after', after)
  return request<WikiRetentionRepairHistory>(wikiPath(worldId) + '/grants/' + encodeURIComponent(grant) + '/retention-repairs?' + params, { signal })
}

export function startWikiRepairPreview(worldId: string, evaluation: string, inputs: {
  baseEdit: number; at: number; keepAccess: boolean; retentionGoal?: WikiRetentionRepairGoal
  proposedRatings?: Record<string, string>; routePage?: number; operationalGoals?: string[]; allowedRatings?: string[]
}, key: string, token: string, signal: AbortSignal) {
  const path = inputs.retentionGoal ? '/retention-evaluations/' : '/grant-evaluations/'
  const payload = {
    base_edit: inputs.baseEdit, from_tick: inputs.at, keep_access: inputs.keepAccess,
    ...(inputs.retentionGoal ? { goal: inputs.retentionGoal, repair_version: 2 }
      : inputs.operationalGoals ? { operational_goals: inputs.operationalGoals } : {}),
    ...(inputs.routePage ? { route_page: inputs.routePage } : {}),
    ...(!inputs.retentionGoal && inputs.allowedRatings ? { allowed_ratings: inputs.allowedRatings } : {}),
    ...(inputs.proposedRatings && Object.keys(inputs.proposedRatings).length ? { proposed_ratings: inputs.proposedRatings } : {}),
  }
  return request<PreviewReply<WikiRepairPreview>>(wikiPath(worldId) + path + encodeURIComponent(evaluation) + '/repairs', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token, 'Idempotency-Key': key },
    body: JSON.stringify(payload),
  })
}

export function wikiHref(worldId: string, { at = null, viewAs = '', entryId = '', section, eventId, history, historyPanel }: Partial<WikiLocation> = {}, hash = '') {
  const params = new URLSearchParams()
  if (at !== null) params.set('at', String(at))
  if (viewAs) params.set('view_as', viewAs)
  if (entryId) params.set('entry', entryId)
  if (section && section !== 'overview') params.set('section', section)
  if (section === 'timeline' && eventId) params.set('event', eventId)
  if (entryId && history) params.set('tab', 'history')
  if (entryId && history && historyPanel && !viewAs) params.set('panel', historyPanel)
  return wikiPath(worldId) + '/' + (params.size ? '?' + params : '') + hash
}

export function getWikiHome(worldId: string, signal: AbortSignal) {
  return request<WikiWorldHome & { can_edit: boolean }>(wikiPath(worldId) + '/home', { signal })
}

export function getWikiWork(worldId: string, workId: string, signal: AbortSignal) {
  return request<WikiSaveWork>(wikiPath(worldId) + '/rule-work/' + encodeURIComponent(workId), { signal })
}

export type WikiPreviewWork = ({ kind: 'work_status'; version: 1; source_edit: number; receipt: null } | { kind: 'actor_work'; version: 2 }) & {
  id: string
  state: 'queued' | 'leased' | 'expired' | 'computed' | 'failed' | 'stale' | 'historical' | 'cancelled'
  continuation_available: boolean; outstanding: string[]
}
export type WikiTaughtRate = {
  conversion_id: string; revision_id: string; from_unit_id: string; from_entry_id: string; from_label: string
  to_unit_id: string; to_entry_id: string; to_label: string; context_ids: string[]
  from_tick?: number; until_tick?: number | null; numerator: string; denominator: string; position_mode?: 'reviewed'
}
export type WikiTaughtRatePosition = { lesson_id: string; event_id: string; step_id: string; event_name: string; step_name: string }
export type WikiOrderedRateReview = { kind: 'ordered_unit_rate_review'; version: 1; digest: string;
  rate: WikiTaughtRate; position: WikiTaughtRatePosition; source_id: string }
export type WikiOrderedRateResult = { kind: 'actor_ordered_unit_rate'; version: 1; state: 'value' | 'unresolved' | 'conflict' | 'unsupported' | 'superseded';
  amount?: string; unit_label?: string; unit_version_id?: string; position?: WikiTaughtRatePosition; rate_lesson_id?: string;
  rate_revision_id?: string; learned_by?: number }
export type WikiArtifactKnowledge = { id: string; kind: 'definition_revision' | 'quest_award' | 'grant_assessment' | 'property_reading' | 'temporal_assessment' | 'effective_property_assessment' | 'unit_conversion' | 'unsupported_artifact';
  rate?: WikiTaughtRate; learned_at: number;
  profile?: string; lineage?: { revision: number; supersedes: string | null };
  learning_note?: string; learning_source_id?: string | null; author_only?: boolean; revision?: string; entry?: string;
  purpose?: string; roles?: Record<string, string>; holder?: string; ability?: string; issuer?: string;
  effective?: { from_tick: number; until_tick: number | null }; grant?: string; acquired_at?: number; ended_at?: number | null;
  assessment_tick?: number; acquisition?: string; retention?: string; status?: string; reason?: string; supersedes?: string | null;
  subject?: { id: string; kind: string }; property?: string; value?: WikiRuleValue; about_tick?: number; stimulus?: string; state?: string;
  assessment?: WikiTemporalAssessment; orders?: WikiDisclosedOrder[]; coverages?: WikiDisclosedCoverage[]; occurrences?: WikiDisclosedOccurrence[];
  positions?: WikiDisclosedPosition[] }
export type WikiDisclosedOccurrence = { id: string; name: string }
export type WikiDisclosedPosition = { event_id: string; step_id: string; name: string }
export type WikiTemporalQuestion = { id: string; subject: { id: string; kind: string }; field: string; qualifier_id: string | null;
  member_value: WikiValue | null; query: { kind: 'occurrence'; id: string; name: string; step_id?: string; step_name?: string } }
export type WikiTemporalAssessment = Omit<WikiTemporalQuestion, 'id'> & {
  state: 'value' | 'absent' | 'undetermined' | 'conflict' | 'conditional_conflict'; value: WikiRuleValue | null }
export type WikiDisclosedOrder = { id: string; before_id: string; after_id: string; source_id: string; basis: string; active: true }
export type WikiDisclosedCoverage = { id: string; entry_id: string; field: string; qualifier_id: string | null; member_value: WikiValue | null;
  selection: 'slot' | 'collection'; initial_state_complete: boolean; from_tick: number | null; from_event_id: string | null;
  through_tick: number | null; through_event_id: string | null; from_step_id?: string | null; through_step_id?: string | null; scope: 'all_producers'; source_id: string; basis: string; active: true }
export type WikiTemporalDisclosure = { kind: 'temporal_assessment_disclosure'; version: 1; source_edit: number; digest: string; requires_author_only: boolean;
  disclosure: { kind: 'temporal_assessment'; profile: string; assessment: WikiTemporalAssessment; orders: WikiDisclosedOrder[];
    coverages: WikiDisclosedCoverage[]; occurrences: WikiDisclosedOccurrence[] };
  support_options: { orders: WikiDisclosedOrder[]; coverages: WikiDisclosedCoverage[]; occurrences: WikiDisclosedOccurrence[] } }

export type WikiHistoryKind = 'assertions' | 'boundaries' | 'orders' | 'coverages' | 'occurrences' | 'steps'
export type WikiHistoryStep = { id: string; event_id: string; name: string; ordinal: number; source_id: string; source_edit: number }
export type WikiOccurrenceOption = { id: string; name: string; date_precision: EventDatePrecision; tick: number | null; start_tick: number | null; end_tick: number | null }
export type WikiHistoryRecord = {
  kind: 'assertion' | 'boundary' | 'order' | 'coverage' | 'step'; id: string; current?: boolean; active?: boolean; source_edit?: number;
  step_id?: string | null; step_name?: string; step__name?: string; name?: string; ordinal?: number;
  from_step_id?: string | null; from_step__name?: string; through_step_id?: string | null; through_step__name?: string;
  entry_id?: string; field?: string; qualifier_id?: string | null; value?: WikiValue;
  from_tick?: number | null; until_tick?: number | null; opened_by_id?: string | null; citation_id?: string | null;
  canonical_source_id?: string | null; persistence?: string | null; source_id?: string; source?: string; author_only?: boolean;
  assertion_id?: string; assertion__entry_id?: string; assertion__field?: string; assertion__value?: WikiValue;
  event_id?: string; before_id?: string; after_id?: string; from_event_id?: string | null; through_event_id?: string | null;
  through_tick?: number | null; initial_state_complete?: boolean; selection?: 'slot' | 'collection'; member_value?: WikiValue | null;
  supersedes_id?: string | null;
}
export type WikiHistoryEvidence<T = WikiHistoryRecord> = { kind: WikiHistoryKind; version: 1; source_edit: number; items: T[];
  more: boolean; next_offset: number; occurrences: WikiOccurrenceOption[]; references: WikiEntry[] }
export function getHistoryEvidence<T = WikiHistoryRecord>(worldId: string, kind: WikiHistoryKind,
  scope: { subject?: string; event?: string; boundary?: string; field?: string; qualifier?: string; offset?: number; q?: string } = {}, signal?: AbortSignal) {
  const params = new URLSearchParams({ kind })
  for (const [key, value] of Object.entries(scope)) if (value !== undefined) params.set(key, String(value))
  return request<WikiHistoryEvidence<T>>(wikiPath(worldId) + '/history-evidence?' + params,
    { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export type WikiStateQuestion = { entry_id: string; field: string; qualifier_id: string | null; member_value: WikiValue | null; query: WikiHistoryPosition }
export type WikiStateResult = { kind: 'canonical_slot_states'; version: 1; source_edit: number; computation: 'complete'; work_id?: string;
  slots: { state: string; value: { value: WikiValue; unit: string | null } | null; evidence: string[] }[]; capture: unknown }
export function previewWikiState(worldId: string, token: string, sourceEdit: number, questions: WikiStateQuestion[], key: string, signal?: AbortSignal) {
  return request<PreviewReply<WikiStateResult>>(wikiPath(worldId) + '/state-assessments', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token, 'Idempotency-Key': key },
    body: JSON.stringify({ kind: 'state_assessment', version: 1, source_edit: sourceEdit, questions }) })
}
export type WikiPositionDisclosure = Omit<WikiTemporalDisclosure, 'kind' | 'disclosure' | 'support_options'> & {
  kind: 'named_position_disclosure'
  disclosure: WikiTemporalDisclosure['disclosure'] & { positions: WikiDisclosedPosition[] }
  support_options: WikiTemporalDisclosure['support_options'] & { positions: WikiDisclosedPosition[] }
}
export type WikiActorNamedPosition = { kind: 'actor_named_position_state'; version: 1; actor: string; learned_by: number;
  assessment: WikiTemporalAssessment; coverage: 'complete' | 'partial'; evidence: { id: string; kind: 'artifact_observation' }[] }
export function reviewNamedPositionLesson(worldId: string, token: string, workId: string, orders: string[], coverages: string[], signal?: AbortSignal) {
  return request<WikiPositionDisclosure>(wikiPath(worldId) + '/state-assessments/position-disclosure', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
    body: JSON.stringify({ work_id: workId, position_question: 0, order_ids: orders, coverage_ids: coverages }) })
}
export function checkNamedPositionLesson(worldId: string, actor: string, lesson: string, learnedBy: number, signal?: AbortSignal) {
  return request<WikiActorNamedPosition>(wikiPath(worldId) + '/actor-position-lessons/' + encodeURIComponent(actor) + '/'
    + encodeURIComponent(lesson) + '?' + new URLSearchParams({ learned_by: String(learnedBy) }), { signal })
}

export type WikiDisclosureAssessment = { id: string; source_edit: number; status: string; snapshots: { id: string; questions: WikiTemporalQuestion[] }[] }
export function getTemporalDisclosures(worldId: string, subject: string, offset: number, signal: AbortSignal) {
  return request<{ assessments: WikiDisclosureAssessment[]; more: boolean; next_offset: number }>(wikiPath(worldId) + '/artifact-disclosures?'
    + new URLSearchParams({ temporal_subject: subject, offset: String(offset) }), { signal })
}
export function previewTemporalDisclosure(worldId: string, token: string, evaluation: string, snapshot: string, question: string,
  orderIds: string[], coverageIds: string[], signal: AbortSignal) {
  return request<WikiTemporalDisclosure>(wikiPath(worldId) + '/artifact-disclosures', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
    body: JSON.stringify({ kind: 'temporal_assessment', evaluation, snapshot, question, order_ids: orderIds, coverage_ids: coverageIds }) })
}
export type WikiPropertyReadingDisclosure = { kind: 'property_reading_disclosure'; version: 1; source_edit: number; digest: string; requires_author_only: boolean;
  disclosure: { kind: 'property_reading'; subject: { id: string; kind: string }; property: string; value: WikiRuleValue; about_tick: number } }
export type WikiDisclosureProperty = { id: string; property: string; name: string; from_tick: number; until_tick: number | null; author_only: boolean; superseded: boolean }
export function getDisclosureProperties(worldId: string, subject: string, offset: number, signal: AbortSignal) {
  return request<{ readings: WikiDisclosureProperty[]; more: boolean; next_offset: number }>(wikiPath(worldId) + '/artifact-disclosures?'
    + new URLSearchParams({ subject, offset: String(offset) }), { signal })
}
export function previewPropertyReading(worldId: string, token: string, propertyValue: string, tick: number, signal: AbortSignal) {
  return request<WikiPropertyReadingDisclosure>(wikiPath(worldId) + '/artifact-disclosures', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token }, signal,
    body: JSON.stringify({ kind: 'property_reading', property_value: propertyValue, tick }) })
}
export type EffectivePropertyDisclosure = {
  source_edit: number; digest: string; requires_author_only: boolean;
  assessment: { subject: { id: string; kind: string }; property: string; about_tick: number; state: string; value: WikiRuleValue | null }
}
export function previewEffectiveProperty(worldId: string, token: string, subject: string, property: string, tick: number, sourceEdit: number, signal: AbortSignal) {
  return request<EffectivePropertyDisclosure>(wikiPath(worldId) + '/artifact-disclosures', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
    body: JSON.stringify({ kind: 'effective_property_assessment', subject_id: subject, property_id: property, tick, expected_edit: sourceEdit }) })
}
export type WikiGrantDisclosure = { kind: 'grant_assessment_disclosure'; version: 1; source_edit: number; digest: string;
  disclosure: { kind: 'grant_assessment'; grant: string; holder: string; ability: string; acquired_at: number; ended_at: number | null;
    assessment_tick: number; acquisition: string; retention: string; status: string; reason: string } }
export type WikiDisclosureGrant = { id: string; ability: string; ability_name: string; acquired_at: number; ended_at: number | null }
export function getDisclosureGrants(worldId: string, holder: string, offset: number, signal: AbortSignal) {
  return request<{ grants: WikiDisclosureGrant[]; more: boolean; next_offset: number }>(wikiPath(worldId) + '/artifact-disclosures?'
    + new URLSearchParams({ holder, offset: String(offset) }), { signal })
}
export type WikiAuthorityDisclosure = { kind: 'authority_definition_disclosure'; version: 1; source_edit: number; digest: string;
  disclosure: { kind: 'definition_revision'; profile: string; revision: string; definition: WikiAuthorityDefinition;
    lineage: { revision: number; supersedes: string | null } } }
export function previewAuthorityDisclosure(worldId: string, token: string, revision: string, signal: AbortSignal) {
  return request<WikiAuthorityDisclosure>(wikiPath(worldId) + '/artifact-disclosures', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token }, body: JSON.stringify({ kind: 'authority_definition', revision }) })
}
export function previewGrantDisclosure(worldId: string, token: string, grant: string, tick: number, signal: AbortSignal) {
  return request<WikiGrantDisclosure>(wikiPath(worldId) + '/artifact-disclosures', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token }, body: JSON.stringify({ kind: 'grant_assessment', grant, tick }) })
}
export function getArtifactKnowledge(worldId: string, actor: string, at: number | null, viewpoint: string | undefined, offset: number, signal: AbortSignal) {
  const params = new URLSearchParams({ offset: String(offset) })
  if (at !== null) params.set('at', String(at))
  if (viewpoint) params.set('view_as', viewpoint)
  return request<{ lessons: WikiArtifactKnowledge[]; more: boolean; next_offset: number }>(
    wikiPath(worldId) + '/entries/' + encodeURIComponent(actor) + '/artifact-knowledge?' + params,
    { signal, headers: positionKnowledgeHeaders },
  )
}
export type WikiKnownOccurrence = { id: string; names: string[] }
export function getKnownOccurrences(worldId: string, actor: string, learnedBy: number, offset: number, signal: AbortSignal) {
  return request<{ kind: 'known_occurrences'; version: 1; occurrences: WikiKnownOccurrence[]; more: boolean; next_offset: number }>(
    wikiPath(worldId) + '/entries/' + encodeURIComponent(actor) + '/artifact-knowledge?' +
    new URLSearchParams({ at: String(learnedBy), view_as: actor, offset: String(offset), occurrences: 'true' }), { signal })
}
export type WikiActorResult = Omit<WikiActivationPreview, 'reasons' | 'effects'> & { kind: 'actor_result'; version: 2;
  effects: { operator: string; source_clause?: string; stage?: string; arguments: Record<string, WikiRuleValue> }[];
  reasons: { code: string; actual?: unknown; expected?: unknown; evidence: { id: string; kind: string }[] }[];
  context: { world: string; actor: string; learned_by: number; tick: number; evidence_version: string };
  visible_dependencies: { id: string; kind: string }[] }
export type ActorReasonPage = {
  kind: 'actor_reason_page'; version: 1; page: number; evidence_version: string
  reasons: WikiActorResult['reasons']; more: boolean
}
export function getActorReasonPage(worldId: string, key: string, page: number, signal: AbortSignal) {
  const query = new URLSearchParams({ request_key: key, page: String(page) })
  return request<ActorReasonPage>(wikiPath(worldId) + '/actor-previews?' + query, { signal })
}
export function previewWikiActor(worldId: string, token: string, actor: string, lesson: string, tick: number, learnedBy: number,
  bindings: Record<string, { id: string; kind: string }>, options: PreviewOptions = {}, inputs: Record<string, WikiRuleValue> = {}, queryMode?: 'response') {
  return request<PreviewReply<WikiActorResult>>(wikiPath(worldId) + '/actor-previews', {
    method: 'POST', headers: previewHeaders(token, options), signal: options.signal,
    body: JSON.stringify({ kind: 'actor_preview', version: 2, actor, definition_observation: lesson, tick, learned_by: learnedBy, bindings,
      ...(Object.keys(inputs).length ? { inputs } : {}), ...(queryMode ? { query_mode: queryMode } : {}) }),
  })
}
export type PreviewReply<T> = T | WikiPreviewWork
type PreviewOptions = { key?: string; signal?: AbortSignal }
function previewHeaders(token: string, options: PreviewOptions) {
  return { 'Content-Type': 'application/json', 'X-CSRFToken': token, ...(options.key ? { 'Idempotency-Key': options.key } : {}) }
}
export function getWikiPreview<T>(worldId: string, workId: string, signal: AbortSignal, historical = false) {
  return request<PreviewReply<T>>(wikiPath(worldId) + '/rule-work/' + encodeURIComponent(workId) + '/preview' + (historical ? '?historical=true' : ''),
    { signal, headers: { 'X-CGS-Retention-Repair-Version': '2' } })
}
export type WikiWorkingHistory = {
  kind: 'canonical_working_history_evidence'; version: 1; id: string; source_edit: number; tick: number
  total_cases: number; next_offset: number | null
  events: { id: string; name: string }[]
  cases: { conditions: { left: string; right: string; upper: number }[]; state: string; result: {
    allowed?: boolean | null; code: string; effects: WikiActivationPreview['effects']; provisional: WikiActivationPreview['effects']
    outputs?: Record<string, WikiRuleValue>
    gates?: { purpose: string; tick: number; assessment: { status: string; rules: {
      status: string; checks: { trait_id: string; actual: string | null; minimum: string; status: string }[]
    }[] } }[]
  } | null }[]
}
export function getWikiWorkingHistory(worldId: string, captureId: string, historical = false, offset = 0, signal?: AbortSignal) {
  const params = new URLSearchParams({ historical: String(historical), offset: String(offset) })
  return request<WikiWorkingHistory>(wikiPath(worldId) + '/preview-histories/' + encodeURIComponent(captureId)
    + '?' + params.toString(), { signal })
}
export function continueWikiPreview<T>(worldId: string, workId: string, token: string, signal: AbortSignal) {
  return request<PreviewReply<T>>(wikiPath(worldId) + '/rule-work/' + encodeURIComponent(workId) + '/preview', {
    method: 'POST', headers: { ...previewHeaders(token, {}), 'X-CGS-Retention-Repair-Version': '2' }, body: '{}', signal,
  })
}

export function cancelWikiRepairPreview(worldId: string, workId: string, token: string) {
  return request<void>(wikiPath(worldId) + '/rule-work/' + encodeURIComponent(workId) + '/preview', {
    method: 'DELETE', headers: { 'X-CSRFToken': token },
  })
}

export function getWiki(worldId: string, location: WikiLocation, signal: AbortSignal) {
  const params = location.at === null ? new URLSearchParams({ overview: 'true' }) : new URLSearchParams({ at: String(location.at) })
  if (location.viewAs) params.set('view_as', location.viewAs)
  const path = location.section === 'timeline' ? '/timeline' : location.entryId ? '/entries/' + encodeURIComponent(location.entryId) : ''
  return request<WikiView>(wikiPath(worldId) + path + '?' + params.toString(), {
    signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion), ...positionKnowledgeHeaders },
  }).then(view => {
    if (view.read_version !== wikiReadVersion) throw new ApiError(426, 'WIKI_READER_UPDATE_REQUIRED')
    return view
  })
}

export function searchWiki(worldId: string, query: string, signal: AbortSignal) {
  return request<{ entries: WikiEntry[] }>(wikiPath(worldId) + '/search?' + new URLSearchParams({ q: query }), { signal })
}

export function uploadMapImage(worldId: string, image: File, key: string, token: string) {
  const body = new FormData()
  body.set('image', image)
  return request<{ upload_id: string }>(wikiPath(worldId) + '/maps/uploads', {
    method: 'POST',
    headers: { 'X-CSRFToken': token, 'Idempotency-Key': key },
    body,
  })
}

export function mapImageUrl(worldId: string, mapId: string) {
  return '/api/v1' + wikiPath(worldId) + '/maps/' + encodeURIComponent(mapId) + '/image'
}

export function saveWikiChange(worldId: string, attempt: WikiAttempt, token: string) {
  return request<WikiSaveReceipt & {
    pending?: { id: string; state: string; processed: number; checks?: number; validation_complete?: boolean;
      publication?: { prepared: number; complete: boolean } | null; lease_generation: number; outstanding?: string | null } }>(wikiPath(worldId) + '/changes', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': token,
      'Idempotency-Key': attempt.key,
    },
    body: JSON.stringify({ expected_edit: attempt.edit, command: attempt.command }),
  })
}

type PreviewArgument = { kind: 'quantity'; decimal: string; unit: string } | { kind: 'ref'; ref: { id: string; kind: string } }
  | { kind: 'text'; value: string } | { kind: 'unknown'; reason: string } | { kind: 'boolean'; value: boolean }
export type WikiActivationPreview = {
  applicability: string
  computation?: string; coverage?: string; outstanding?: string[]
  reasons: { code: string; actual?: unknown; expected?: unknown }[]
  effects: { operator: string; source_clause?: string; arguments: Record<string, PreviewArgument> }[]
  outcome?: { type: string; value: WikiRuleValue } | null
}

export function previewWikiActivation(worldId: string, token: string, edit: number, revision: PreviewDefinition, bindings: Record<string, { id: string; kind: string }>, tick: number, options: PreviewOptions = {}, inputs: Record<string, WikiRuleValue> = {}) {
  const subject = bindings.holder
  return request<PreviewReply<WikiActivationPreview>>(wikiPath(worldId) + '/evaluations/preview', {
    method: 'POST',
    headers: previewHeaders(token, options), signal: options.signal,
    body: JSON.stringify({
      kind: 'preview', version: 1, purpose: 'use', subject,
      definition: previewSelection(revision),
      bindings, ...(Object.keys(inputs).length ? { inputs } : {}),
      overlay: [],
      frame: { world: worldId, branch: worldId, source_edit: edit, perspective: { kind: 'canon' },
        time: { kind: 'constraints', terms: [{ kind: 'exact', tick }] } },
    }),
  })
}

export function previewWikiMechanism(worldId: string, token: string, edit: number, revision: PreviewDefinition,
  subject: { id: string; kind: string }, bindings: Record<string, { id: string; kind: string }>, inputs: Record<string, WikiRuleValue>,
  tick: number, options: PreviewOptions = {}) {
  return request<PreviewReply<WikiActivationPreview>>(wikiPath(worldId) + '/evaluations/preview', {
    method: 'POST', headers: previewHeaders(token, options), signal: options.signal,
    body: JSON.stringify({ kind: 'preview', version: 1, purpose: 'mechanism', subject, bindings, inputs,
      definition: previewSelection(revision), overlay: [],
      frame: { world: worldId, branch: worldId, source_edit: edit, perspective: { kind: 'canon' },
        time: { kind: 'constraints', terms: [{ kind: 'exact', tick }] } } }),
  })
}

export function previewWikiOperational(worldId: string, token: string, edit: number, revision: PreviewDefinition, subjectId: string, tick: number | null, options: PreviewOptions = {}, occurrenceId?: string) {
  const subject = { id: subjectId, kind: revision.definition.roles.subject }
  return request<PreviewReply<WikiRuleResult>>(wikiPath(worldId) + '/evaluations/preview', {
    method: 'POST', headers: previewHeaders(token, options), signal: options.signal,
    body: JSON.stringify({
      kind: 'preview', version: 1, purpose: revision.definition.purpose, subject,
      definition: previewSelection(revision), bindings: { subject, ...(occurrenceId ? { occurrence: { kind: 'occurrence', id: occurrenceId } } : {}) }, overlay: [],
      frame: { world: worldId, branch: worldId, source_edit: edit, perspective: { kind: 'canon' },
        time: tick === null ? { kind: 'undefined' } : { kind: 'constraints', terms: [{ kind: 'exact', tick }] } },
    }),
  })
}

export function previewWikiAuthority(worldId: string, token: string, edit: number, revision: WikiAuthorityRevision, subjectId: string, tick: number | null, options: PreviewOptions = {}) {
  const role = Object.keys(revision.definition.roles)[0]
  const subject = { id: subjectId, kind: revision.definition.roles[role] }
  return request<PreviewReply<WikiRuleResult>>(wikiPath(worldId) + '/evaluations/preview', {
    method: 'POST', headers: previewHeaders(token, options), signal: options.signal,
    body: JSON.stringify({ kind: 'preview', version: 1, purpose: revision.definition.purpose, subject,
      definition: { kind: 'saved', revision: revision.id }, bindings: { [role]: subject }, overlay: [],
      frame: { world: worldId, branch: worldId, source_edit: edit, perspective: { kind: 'canon' },
        time: tick === null ? { kind: 'undefined' } : { kind: 'constraints', terms: [{ kind: 'exact', tick }] } } }),
  })
}

export function getWikiAuthorityPreviewEvidence(worldId: string, requestKey: string, section: WikiAuthorityPreviewEvidence['section'], offset: number, historical: boolean, signal: AbortSignal) {
  return request<PreviewReply<WikiAuthorityPreviewEvidence>>(wikiPath(worldId) + '/authority-preview-keys/' + requestKey + '/evidence?'
    + new URLSearchParams({ section, offset: String(offset), limit: '5', historical: String(historical) }), { signal })
}

export type WikiEventAssociation = { id: string; family_id: string; revision_id: string; bindings: Record<string, { id: string; kind: string }>; active: boolean; inputs_version?: 1; inputs?: Record<string, WikiRuleValue>; rule_entry_id?: string; revision_number?: number }
export type WikiAnalysisIndexes = { ready: boolean; contexts: number; fallbacks: number;
  work: { id: string; source_edit: number; state: string; lease_generation: number; processed: number; phase: string; fallback_count: number } | null }
export type WikiRuleCandidate = { id: string; action: string; rule: WikiRuleRevision; scope_revision: string;
  independent_support?: { candidate: string; result: WikiRuleResult | null }
  inputs_version?: 1; inputs?: Record<string, WikiRuleValue>;
  bindings: Record<string, { id: string; kind: string }>; before: Partial<WikiEventAssociation>;
  evidence: { explanation: string; ambiguous: boolean; scope: WikiRuleResult; result: WikiRuleResult | null;
    scope_bindings: Record<string, { id: string; kind: string } | null>
    event_roles: Record<string, { id: string; kind: string }[]>; snapshots: { id: string; value: string; source: string; citation_id?: string | null }[] };
  previous_decision: string | null }
export type WikiEventDiscovery = { associations: WikiEventAssociation[];
  run: { id: string; source_edit: number; complete: boolean; checked: number; more_candidates: boolean; projected: number } | null;
  candidates: WikiRuleCandidate[]; review_offset?: number; more_reviews?: boolean
  reviews: { id: string; candidate_id: string | null; decision: string; rationale: string;
    before: Partial<WikiEventAssociation>; after: Partial<WikiEventAssociation>; source_edit: number; receipt_id: string | null }[] }
export function getWikiEventRules(worldId: string, eventId: string, offset = 0, reviewOffset = 0) {
  return request<WikiEventDiscovery>(wikiPath(worldId) + `/events/${encodeURIComponent(eventId)}/rules?offset=${offset}&review_offset=${reviewOffset}`)
}
export type WikiAssociationReview = WikiEventDiscovery['reviews'][number] & {
  kind: 'association_review'; version: 1; author_id: string; event_id: string;
  proposal: { bindings: WikiRuleCandidate['bindings']; revision_id: string; scope_revision_id: string } | null
}
export function getWikiAssociationReview(worldId: string, reviewId: string) {
  return request<WikiAssociationReview>(wikiPath(worldId) + '/association-reviews/' + encodeURIComponent(reviewId),
    { headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export type WikiPropertyRecord = { id: string; property_id: string; value: WikiRuleValue; from_tick: number; until_tick: number | null;
  source_id: string; author_only: boolean; supersedes: string | null; replaced: boolean }
type ModifierSupport = { item?: string; status?: string; relationship?: 'equipped_by' | 'worn_by' | 'carried_by';
  combination: 'independent' | 'any_active' }
type PropertyModifierEvidence = { id: string; property_id: string; from_tick: number; until_tick: number | null;
  support?: ModifierSupport; support_state?: 'active' | 'inactive' | 'unknown'
  conditions?: { subject: string; field: string; target: string; state: string; evidence: string[] }[]
  operation: 'add' | 'multiply' | 'replace'; operand: WikiRuleValue; position: number; source_id: string; source_name: string }
export type WikiPropertyModifier = PropertyModifierEvidence & { author_only: boolean; replaced: boolean }
export type WikiPropertyModifierHistoryEntry = WikiPropertyModifier & { source_edit: number; supersedes: string | null }
type PropertyReading = { state: string; value: WikiRuleValue | null }
export type WikiPropertyRead = PropertyReading & { property_id: string; property_name: string; unit_label: string;
  property_sources?: { subject: string; raw: PropertyReading; baseline: PropertyReading; effective: PropertyReading; parents: string[] }[];
  modifier_evidence?: PropertyModifierEvidence[];
  property_issue?: string;
  relationship_evidence?: { id: string; kind: string }[];
  evidence: { id: string; source_id: string; source_name: string; value: WikiRuleValue }[] }
export type WikiResponseResource = {
  invocation_id: string; emission_revision: string; ability_id: string; ability_name?: string; stimulus_id?: string; unit_label?: string
  contact_basis?: string; result: WikiRuleResult; emitted_known?: WikiRuleValue; delivered_known?: WikiRuleValue
  temporal_history?: { kind: 'preview_temporal_capture' | 'response_temporal_proof'; id: string; world: string; profile: string; cases: number; conditional: boolean; state: string }
  possible_contacts?: { contact: WikiResponseResource['contacts'][number]; cases: number[] }[]
  position_assessments?: { subject: { id: string; kind: string }; state: string; position: { value: string } | null; evidence: string[] }[]
  contacts: { id: string; receiver: { id: string; kind: string }; incoming: WikiRuleValue; delivered: WikiRuleValue | null;
    kind: string; parent: string | null; intended: boolean; routes: { interceptor: { id: string }; amount: WikiRuleValue }[] }[]
  receivers: { subject: { id: string }; response_id?: string; response_name?: string; response_revision?: string; response_version?: number;
    model?: { role: 'baseline' | 'detailed'; policy: 'prefer_baseline' | 'prefer_detailed' | 'require_agreement';
      baseline_revision: string; detailed_revision: string; selected_revision: string | null; agreement: boolean | null };
    output_label?: string; state: string; reason?: string; intended?: boolean; delivered: WikiRuleValue;
    before?: WikiRuleValue; delta?: WikiRuleValue; after?: WikiRuleValue; properties?: WikiPropertyRead[] }[]
}
export type WikiResponseTemporalHistory = { kind: 'canonical_response_history_evidence'; version: 1; id: string; source_edit: number; tick: number; historical: boolean;
  events: { id: string; name: string }[]; total_cases: number; next_offset: number | null;
  cases: { conditions: { left: string; right: string; upper: number }[]; state: string; resource: WikiResponseResource | null }[] }
export function getWikiResponsePreviewByKey(worldId: string, key: string, signal: AbortSignal) {
  return request<PreviewReply<WikiResponseResource>>(wikiPath(worldId) + '/response-preview-keys/' + encodeURIComponent(key), { signal })
}
export function getWikiResponseTemporalHistory(history: NonNullable<WikiResponseResource['temporal_history']>, historical = false, offset = 0) {
  const path = history.kind === 'response_temporal_proof' ? '/response-temporal-proofs/' : '/response-preview-histories/'
  return request<WikiResponseTemporalHistory>(wikiPath(history.world) + path + encodeURIComponent(history.id)
    + '?' + new URLSearchParams({ historical: String(historical), offset: String(offset) }).toString())
}
export type WikiResponseHistory = { id: string; check_id: string; source_edit: number; tick: number; resource: WikiResponseResource; archived?: boolean }
export type WikiResponseHistoryPage = { kind: 'response_history_page'; version: 1; base_edit: number;
  history: WikiResponseHistory[]; more: boolean; next_after: string | null }
export type WikiHistoryPageInfo = { kind: 'evaluation_history_page' | 'response_history_page' | 'property_modifier_history_page'; version: 1; base_edit: number; more: boolean; next_after: string | null }
export type WikiHistoryPage<T> = WikiHistoryPageInfo & { history: T[] }
export function getWikiGrantHistory<T>(worldId: string, grantId: string, phase: 'acquisition' | 'retention', at: number,
  baseEdit: number, after: string, signal: AbortSignal, focus = false) {
  return request<WikiHistoryPage<T>>(wikiPath(worldId) + '/grants/' + grantId + '/history?'
    + new URLSearchParams({ phase, at: String(at), base_edit: String(baseEdit), [focus ? 'focus' : 'after']: after }), { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export function getWikiOperationalHistory(worldId: string, entryId: string, baseEdit: number, after: string, signal: AbortSignal, focus = false) {
  return request<WikiHistoryPage<WikiOperationalCheck>>(wikiPath(worldId) + '/entries/' + entryId + '/operational-history?'
    + new URLSearchParams({ base_edit: String(baseEdit), [focus ? 'focus' : 'after']: after }), { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}
export function previewOperationalRepair(worldId: string, finding: string, token: string, expectedEdit: number,
  edits: WikiRepairMeasurementEdit[], variable: string, signal: AbortSignal) {
  return request<WikiOperationalRepairPreview>(wikiPath(worldId) + '/evaluations/' + finding + '/repair-preview', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) },
    body: JSON.stringify({ expected_edit: expectedEdit, edits, ...(variable ? { variable } : {}) }),
  })
}
export function getOperationalRepairHistory(worldId: string, finding: string, signal: AbortSignal) {
  return request<{ kind: 'operational_repair_history'; version: 1; application: WikiOperationalRepairApplication | null }>(
    wikiPath(worldId) + '/evaluations/' + finding + '/repair-history', {
      signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) },
    })
}
export function getWikiUnitHistory(worldId: string, entryId: string, baseEdit: number, signal: AbortSignal,
  more?: { after: string } | { rates_after: string } | { focus: string }) {
  const params = new URLSearchParams({ base_edit: String(baseEdit), ordered_rates: 'true', ...more })
  return request<WikiUnitHistory>(wikiPath(worldId) + '/entries/' + entryId + '/unit-history?' + params,
    { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}

function postOrderedRate<T>(worldId: string, actorId: string, token: string, action: 'review' | 'check', data: object, signal: AbortSignal) {
  return request<T>(wikiPath(worldId) + '/entries/' + actorId + '/ordered-rate-' + action, {
    method: 'POST', signal, body: JSON.stringify(data),
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) },
  })
}

export function reviewOrderedRate(worldId: string, actorId: string, token: string, data: {
  source_id: string; unit_position_lesson_id: string; learned_at: number; author_only: boolean; expected_edit: number
}, signal: AbortSignal) {
  return postOrderedRate<WikiOrderedRateReview>(worldId, actorId, token, 'review', data, signal)
}

export function checkOrderedRate(worldId: string, actorId: string, token: string, data: {
  rate_lesson_id: string; position_lesson_id: string; learned_by: number; amount: string
}, signal: AbortSignal) {
  return postOrderedRate<WikiOrderedRateResult>(worldId, actorId, token, 'check', data, signal)
}

export function getWikiPropertyModifierHistory(worldId: string, entryId: string, baseEdit: number, after: string, signal: AbortSignal, focus = false) {
  const params = new URLSearchParams({ base_edit: String(baseEdit), [focus ? 'focus' : 'after']: after })
  return request<WikiHistoryPage<WikiPropertyModifierHistoryEntry>>(
    wikiPath(worldId) + '/entries/' + entryId + '/modifier-history?' + params,
    { signal, headers: { 'X-CGS-Wiki-Read-Version': String(wikiReadVersion) } })
}

export function getWikiResponseHistory(worldId: string, entryId: string, baseEdit: number, after: string, signal: AbortSignal, focus = false) {
  return request<WikiResponseHistoryPage>(wikiPath(worldId) + '/entries/' + entryId + '/response-history?'
    + new URLSearchParams({ base_edit: String(baseEdit), [focus ? 'focus' : 'after']: after }), { signal })
}
export function previewWikiResponse(worldId: string, token: string, input: { emission_revision: string; targets: string[]; tick: number; expected_edit: number; invocation_id: string }, options: PreviewOptions = {}) {
  return request<PreviewReply<WikiResponseResource>>(wikiPath(worldId) + '/responses/preview', {
    method: 'POST', headers: previewHeaders(token, options), signal: options.signal, body: JSON.stringify(input),
  })
}

const prefix = (accountId: string) => 'cgs.wiki-change.' + accountId + '.'

export function readWikiAttempt(accountId: string, worldId: string): WikiAttempt | null {
  try {
    const stored = JSON.parse(sessionStorage.getItem(prefix(accountId) + worldId) ?? 'null') as WikiAttempt | null
    return stored && typeof stored.key === 'string' && Number.isSafeInteger(stored.edit) &&
      stored.location && (stored.location.at === null || Number.isSafeInteger(stored.location.at)) &&
      typeof stored.location.viewAs === 'string' && typeof stored.location.entryId === 'string' &&
      typeof stored.command?.op === 'string' ? stored : null
  } catch {
    return null
  }
}

export function storeWikiAttempt(accountId: string, worldId: string, attempt: WikiAttempt | null) {
  try {
    const key = prefix(accountId) + worldId
    if (attempt) sessionStorage.setItem(key, JSON.stringify(attempt))
    else sessionStorage.removeItem(key)
    return true
  } catch {
    return false
  }
}

export function clearWikiAttempts(accountId: string) {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const key = sessionStorage.key(i)
      if (key?.startsWith(prefix(accountId))) sessionStorage.removeItem(key)
    }
  } catch {
    // The browser may disable storage.
  }
}
