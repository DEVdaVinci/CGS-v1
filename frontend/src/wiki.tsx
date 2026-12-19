import { UnitHistoryPanel } from './wiki-unit-history'
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, request, type SignedInSession } from './api'
import { WorkspaceLink } from './home-masthead'
import { interpretSaveWork, unavailableSaveStatus, type WikiSaveReceipt, type WikiSaveStop } from './wiki-save-work'
import {
  assertionIntervalText, causalPhases, getWiki, getWikiWork, getWikiGrantHistory, isWikiActor, readWikiAttempt, saveWikiChange, storeWikiAttempt, wikiHistoryPanels, wikiHref,
  type WikiArticle, type WikiAttempt, type WikiCommand, type WikiEntry, type WikiEntryTemplate, type WikiKind,
  type WikiFinding, type WikiGrantEvaluation, type WikiLearnedAbility, type WikiHistoryPanel, type WikiLinkedFact, type WikiLocation, type WikiSection, type WikiRetentionRepairGoal,
  type WikiLibraryPurpose, type WikiPropertyRecord, type WikiPropertyModifier, type WikiRuleRevision, type WikiRuleCandidate, type WikiEvent, type WikiValue, type WikiView, type WikiAuthorityRevision, type WikiOperationalCheck,
} from './wiki-api'
import { fieldName, formatFieldValue, kindLabel, type ArticleEdit, WikiCalendarForm, WikiEditForm, WikiEntryForm, WikiEventForm, WikiEventReportForm, WikiEvidenceForm } from './wiki-forms'
import { WikiGroupForm, WikiOrganizeForm } from './wiki-event-outline'
import { isLayoutEdit, WikiLayoutForm, WikiLayoutPanel, type LayoutEdit } from './wiki-layout'
import { AcquisitionRuleForm, AcquisitionRules } from './wiki-rating-rules'
import { ActivationPreview, ActivationRuleForm } from './wiki-activation'
import { DraftPreview } from './wiki-draft-preview'
import { ComposedActivationForm, RouteChoices, StatusSupportEnabled } from './wiki-action-composition'
import { PositionHistory } from './wiki-position'
import { SignalHistory } from './wiki-signals'
import { GrantRepairReview } from './wiki-repairs'
import { ReplacementHistory, RetentionRepairHistory } from './wiki-retention-repair-history'
import { OperationalChecks, OperationalPreview, OperationalRuleForm, OperationalRules } from './wiki-operational-rules'
import { OperationalRepairReview } from './wiki-operational-repairs'
import { LibraryDefinitionForm, PropertyModifierForm, PropertyValueForm, SharedLibraryPanel, SharedResponsePreview } from './wiki-shared-responses'
import { DiscoveryScopeForm, DiscoveryScopes, RuleDiscoveryReview } from './wiki-rule-discovery'
import { WikiCheckingIndex } from './wiki-checking-index'
import { ActorKnowledge } from './wiki-actor-knowledge'
import { CanonicalHistoryPanel } from './wiki-history-authoring'
import { OlderChecks, useEvaluationHistory } from './wiki-history'
import { GrantTemporalProof } from './wiki-grant-proof'
import { AuthorityConclusion } from './wiki-authority-result'
import { AuthorityEditor, AuthorityPanel, AuthorityPreview } from './wiki-authority'
import { ContinuityAtEvent, ContinuityBuilder } from './wiki-continuity'
import { type MapView, WikiMapImageForm, WikiMapPanel } from './wiki-map'
import { CharacterEventReports, WikiTimeline, type TimelineEdit } from './wiki-timeline'
import {
  entryLabel, sectionFor, sections, wikiHomeCreate, WikiDirectory, WikiHistoryControls, WikiHome, WikiIntroductionForm, WikiNavigation, WikiSearch,
} from './wiki-workspace'

const validId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const panelKeys = Object.keys(wikiHistoryPanels) as WikiHistoryPanel[]
const panelId = (panel: WikiHistoryPanel) => 'wiki-history-' + panel
const mechanismChoices = (view: WikiView) => [...new Map([...(view.mechanisms ?? []), ...(view.article?.mechanism_dependencies ?? [])].map(row => [row.id, row])).values()]
const temporalStateText = (state: string) => ({
  present: 'Established at this time', absent: 'Established absent at this time',
  undetermined: 'Not determined at this time', conflict: 'Conflicting evidence',
  conditional_conflict: 'Conflicting in some possible histories',
}[state] ?? 'Not determined at this time')

type AuthoringOrigin = { id: string; title: string; kind: string; session_id: string; revision: number }

function AuthoringOrigins({ worldId, kind, id, onAuthError }: {
  worldId: string; kind: 'entry' | 'event'; id: string; onAuthError: (error: unknown) => boolean
}) {
  const key = `${worldId}/${kind}/${id}`
  const [result, setResult] = useState<{ key: string; records: AuthoringOrigin[] }>()
  useEffect(() => {
    const controller = new AbortController()
    if (validId.test(worldId) && validId.test(id)) {
      const query = new URLSearchParams({ world: worldId, kind, id })
      void request<{ records: AuthoringOrigin[] }>('/authoring/origins?' + query.toString(), { signal: controller.signal }).then(value => {
        if (!controller.signal.aborted) setResult({ key, records: Array.isArray(value?.records) ? value.records.filter(record =>
          validId.test(record.id) && validId.test(record.session_id) && typeof record.title === 'string' &&
          Number.isInteger(record.revision) && record.revision > 0) : [] })
      }, error => {
        if (controller.signal.aborted) return
        onAuthError(error)
        setResult({ key, records: [] })
      })
    }
    return () => controller.abort()
  }, [worldId, kind, id, key, onAuthError])
  const records = result?.key === key ? result.records : []
  if (!records.length) return null
  return <section className="wiki-block" aria-label="Related authoring material">
    <p><strong>Related authoring material</strong></p>
    <ul>{records.map(record => <li key={record.id}><a className="wiki-reference" href={'/authoring/?' + new URLSearchParams({
      session: record.session_id, record: record.id,
    }).toString()}>Open authoring draft — {record.title}</a> <small className="muted">· Revision {record.revision}</small></li>)}</ul>
  </section>
}

function TemporalFamilyEvidence({ article, display }: { article: WikiArticle; display: Display }) {
  const evidence = article.family_assessment
  if (!evidence) return null
  return <section className="wiki-block" aria-label="Family evidence scope">
    <h3>Family evidence scope</h3>
    <p className="muted">{evidence.parent_coverage === 'complete' ? 'The parent collection is accounted for at this time.'
      : 'The recorded parent collection may be incomplete.'} Other relatives may be unrecorded.</p>
    {(['parents', 'children', 'siblings'] as const).map(kind => {
      const unresolved = evidence[kind].filter(row => !['present', 'absent'].includes(row.state))
      return unresolved.length > 0 && <div key={kind}><h4>{kind[0].toUpperCase() + kind.slice(1)} needing evidence</h4>
        <ul>{unresolved.map(row => <li key={row.entry_id}><EntryReference {...display} id={row.entry_id} />
          {' · '}{temporalStateText(row.state)}</li>)}</ul></div>
    })}
  </section>
}

function supportsHistoryPanel(entry: WikiEntry, panel: WikiHistoryPanel) {
  if (panel === 'health') return isWikiActor(entry)
  return !wikiHistoryPanels[panel].placeOnly || entry.kind === 'place'
}

type RuleEdit =
  | { kind: 'mechanism-definition'; revision?: WikiRuleRevision }
  | { kind: 'mechanism-preview'; revision: WikiRuleRevision }
  | { kind: 'discovery-scope'; rule: WikiRuleRevision; scope?: WikiRuleRevision; direct?: boolean }
  | { kind: 'rule-review'; event: WikiEvent; candidate?: WikiRuleCandidate }
  | { kind: 'library-definition'; purpose: WikiLibraryPurpose; revision?: WikiRuleRevision }
  | { kind: 'property-value'; record?: WikiPropertyRecord }
  | { kind: 'property-modifier'; record?: WikiPropertyModifier }
  | { kind: 'shared-preview'; emission: WikiRuleRevision }
  | { kind: 'operational-rule'; revision?: WikiRuleRevision }
  | { kind: 'operational-preview'; revision: WikiRuleRevision }
  | { kind: 'operational-repair'; finding: WikiOperationalCheck }
  | { kind: 'authority-definition'; instrument: boolean; revision?: WikiAuthorityRevision }
  | { kind: 'authority-preview'; revision: WikiAuthorityRevision }
  | { kind: 'acquisition-rule'; revision?: WikiRuleRevision; purpose?: 'acquisition' | 'retention' }
  | { kind: 'activation-rule'; revision?: WikiRuleRevision }
  | { kind: 'activation-preview'; revision: WikiRuleRevision }
  | { kind: 'grant-repairs'; evaluation: WikiGrantEvaluation; holder: string; initialGoal?: string;
      retention?: { from_tick: number; until_tick: number | null; goal: WikiRetentionRepairGoal } }
type RulePreview = Extract<RuleEdit, { kind: 'mechanism-preview' | 'activation-preview' | 'operational-preview' | 'operational-repair' | 'authority-preview' | 'shared-preview' | 'grant-repairs' }>
type WikiEdit = ArticleEdit | TimelineEdit | LayoutEdit | RuleEdit
  | { kind: 'create'; fixedTemplate?: WikiEntryTemplate; ownerId?: string; chooser?: { label: string; types: WikiEntryTemplate[] } }
  | { kind: 'calendar' } | { kind: 'world-introduction' }
  | { kind: 'map-image'; map?: WikiEntry }

function initialLocation(): WikiLocation {
  const params = new URLSearchParams(window.location.search)
  const rawAt = params.get('at')
  const at = rawAt && /^\d+$/.test(rawAt) && Number.isSafeInteger(Number(rawAt)) ? Number(rawAt) : null
  const entry = params.get('entry') ?? ''
  const viewpoint = params.get('view_as') ?? ''
  const eventId = params.get('event') ?? ''
  const entryId = validId.test(entry) ? entry : ''
  const viewAs = validId.test(viewpoint) ? viewpoint : ''
  const requested = params.get('section')
  const section = requested === 'library' ? 'library'
    : sections.find((item) => item.key === requested)?.key ?? (entryId ? 'all' : 'overview')
  const history = params.get('tab') === 'history'
  const requestedPanel = params.get('panel')
  return {
    // Older character-view bookmarks could omit their original zero date.
    at: at ?? (viewAs ? 0 : null),
    entryId,
    viewAs,
    section,
    eventId: validId.test(eventId) ? eventId : '',
    history,
    historyPanel: history && entryId && !viewAs ? panelKeys.find((panel) => panel === requestedPanel) : undefined,
  }
}

function wikiMode(key: string, build?: boolean) {
  try {
    if (build !== undefined) sessionStorage.setItem(key, build ? 'build' : 'read')
    return sessionStorage.getItem(key) !== 'read'
  } catch {
    return build ?? true
  }
}

type Display = {
  worldId: string
  view: WikiView
  openEntry: (id: string, at?: number | null) => void
  entryHref: (id: string, at?: number | null) => string
  navigationLocked: boolean
}

function fieldLabel(view: WikiView, key: string, kind?: WikiKind) {
  if (key === 'located_in' && kind === 'place') return 'Part of'
  if (key === 'located_in' && kind === 'group') return 'Legacy location'
  if (key === 'located_in' && kind) return 'Location at this time'
  const field = view.fields.find((item) => item.key === key)
  return field ? (kind ? fieldName(field, kind) : field.label) : key
}

function entryName(view: WikiView, id: string) {
  return view.entries.find((entry) => entry.id === id)?.name
}

function EntryReference({ id, at, view, openEntry, entryHref, navigationLocked }: Display & { id: string; at?: number | null }) {
  const name = entryName(view, id)
  return name ? (
    <WorkspaceLink className="wiki-reference" href={entryHref(id, at)} disabled={navigationLocked}
      onFollow={() => openEntry(id, at)}>{name}</WorkspaceLink>
  ) : <span>Unavailable entry</span>
}

function recordHref(display: Display, currentEntry: string, destination: string, record: string) {
  const article = currentEntry === destination ? '' : display.entryHref(destination, display.view.at ?? 0)
  return article + '#wiki-record-' + record
}

function ValueText({ field, value, unit, ...display }: Display & { field: string; value: WikiValue; unit?: string | null }) {
  const definition = display.view.fields.find((item) => item.key === field)
  if (definition?.target_kinds.length && typeof value === 'string') return <EntryReference {...display} id={value} />
  const text = formatFieldValue(definition, value)
  return <><span>{text}</span>
    {unit ? ' ' + unit : definition?.uses_unit && <small className="muted"> · Unit unspecified</small>}
  </>
}

function times(from: number | null, until: number | null) {
  if (from === null) return 'At the captured temporal scope'
  return until === null ? 'From time ' + from : 'From time ' + from + ' until time ' + until
}

function findingExplanation(finding: WikiFinding) {
  if (finding.details && 'kind' in finding.details && finding.details.kind === 'temporal_finding_scope') {
    if (finding.details.state === 'conflicting_temporal_evidence') {
      return 'The recorded temporal declarations cannot hold together. Review their dates, bounds and ordering evidence.'
    }
    const outcome = finding.code === 'LIFESPAN_CONFLICT' ? 'The recorded end precedes the start.'
      : finding.code === 'DATE_OUTSIDE_WINDOW' ? 'The exact date is outside the recorded date window.'
      : finding.code === 'PROBABILITY_OUTSIDE_RANGE' ? 'The success probability is outside the recorded range.'
      : 'The recorded values conflict.'
    return outcome + (finding.details.state === 'proven_overlap'
      ? ' Their periods overlap in every supported history.'
      : ' Their periods may overlap. Review the occurrence bounds and ordering evidence.')
  }
  const interval = times(finding.from_tick, finding.until_tick)
  const details = finding.details
  if (details && 'actual_kind' in details) {
    const allowed = details.allowed_kinds.map((kind) => kindLabel[kind]).join(', ')
    return kindLabel[details.actual_kind] + ' is outside the permitted types (' + allowed + '). ' + interval + '.'
  }
  if (details && 'maximum_count' in details) {
    return 'This party has ' + details.actual_count + ' active relationships of this type. The limit is '
      + details.maximum_count + '. ' + interval + '.'
  }
  switch (finding.code) {
    case 'CANON_CONFLICT': return 'Conflicting canon values. ' + interval + '.'
    case 'LIFESPAN_CONFLICT': return 'The recorded end precedes the start. Both dates apply ' + interval.toLowerCase() + '.'
    case 'DATE_OUTSIDE_WINDOW': return 'The exact date is outside the recorded date window. Both apply ' + interval.toLowerCase() + '.'
    case 'PROBABILITY_OUTSIDE_RANGE': return 'The success probability is outside the recorded range. Both apply ' + interval.toLowerCase() + '.'
    case 'OBSERVATION_SOURCE_UNRESOLVED': return 'The source no longer proves this observation at its recorded time. The captured observation is preserved.'
    default: return 'The source of a recorded observation changed. Review the recorded evidence.'
  }
}

function findingEvidenceLabel(view: WikiView, article: WikiArticle, finding: WikiFinding, id: string, index: number) {
  const fact = article.assertions?.find((candidate) => candidate.id === id)
  if (fact) {
    const field = view.fields.find((candidate) => candidate.key === fact.field)
    const value = field?.target_kinds.length && typeof fact.value === 'string'
      ? entryName(view, fact.value) ?? 'Unavailable entry'
      : String(formatFieldValue(field, fact.value))
    const text = value.length > 64 ? value.slice(0, 63) + '…' : value
    return fieldLabel(view, fact.field) + ' · ' + text + (fact.unit ? ' ' + fact.unit : '') + ' · ' + assertionIntervalText(fact)
  }
  const field = finding.record_fields?.[id]
  const owner = finding.record_entries?.[id]
  if (field && owner) return fieldLabel(view, field) + ' in ' + (entryName(view, owner) ?? 'linked article')
  const observation = article.observations.find((candidate) => candidate.id === id)
  if (observation) return 'Observation · ' + fieldLabel(view, observation.field) + ' · Learned at time ' + observation.learned_at
  return 'Record ' + (index + 1)
}

function LastSightings({ article, display }: { article: WikiArticle; display: Display }) {
  const sightings = article.last_sightings ?? []
  if (!sightings.length) return null
  return <section className="wiki-block" aria-label="Latest recorded sightings">
    <h2>Latest recorded sightings</h2>
    <ul className="wiki-records">{sightings.map((item) => <li className="wiki-record" key={item.id}>
      <div>
        <strong><ValueText {...display} field={item.field} value={item.value} /></strong>
        <p className="muted">
          <EntryReference {...display} id={item.observer_id} />
          {' · About time ' + item.about_tick + ' · Learned at time ' + item.learned_at}
        </p>
        <a href={'#wiki-record-' + item.id}>View observation</a>
      </div>
    </li>)}</ul>
  </section>
}

function Observations({ article, display }: { article: WikiArticle; display: Display }) {
  const viewpoint = display.view.viewpoint
  return (
    <section className="wiki-block" aria-label={viewpoint ? 'Character knowledge' : 'Recorded observations'}>
      <h2>{viewpoint ? 'Character knowledge' : 'Recorded observations'}</h2>
      {Boolean(article.sensor_samples?.length) && <>
        <h3>Delivered sensor readings</h3>
        {article.sensor_samples?.map(row => {
          const field = display.view.fields.find(item => item.key === row.field)
          return <p className="wiki-record" key={row.id}><EntryReference {...display} id={row.entry_id} />
            {' · '}{field?.label}{row.qualifier_id && <> · <EntryReference {...display} id={row.qualifier_id} /></>}
            {' · '}{field?.target_kinds.length ? <EntryReference {...display} id={String(row.value)} /> : formatFieldValue(field, row.value)}
            {' '}{row.unit} · Captured at {row.about_tick} · Learned at {row.learned_at}</p>
        })}
      </>}
      {article.observations.length === 0 ? (
        <p className="muted">{viewpoint ? 'No recorded knowledge of this entry at this time.' : 'No observations recorded.'}</p>
      ) : (
        <ul className="wiki-records">
          {article.observations.map((item) => (
            <li className="wiki-record" key={item.id} id={'wiki-record-' + item.id}>
              <div>
                <strong>{fieldLabel(display.view, item.field)}</strong>
                {' · '}<EntryReference {...display} id={item.entry_id} />
                {item.qualifier_id && <> · <EntryReference {...display} id={item.qualifier_id} /></>}
                <div><ValueText {...display} field={item.field} value={item.value} unit={item.unit} /></div>
                <p className="muted">
                  {viewpoint ? 'Learned' : (entryName(display.view, item.observer_id) ?? 'Character') + ' learned'} at time {item.learned_at}
                  {item.about_tick === null ? ' · About time unspecified' : ' · About time ' + item.about_tick}
                  {item.speaker_id ? ' · Statement by ' + (entryName(display.view, item.speaker_id) ?? 'a character') : ''}
                  {item.author_only ? ' · Author only' : ''}
                </p>
                {item.learning_note && <p className="wiki-prose"><strong>How they learned it</strong> {item.learning_note}</p>}
                {item.learning_source_id && <p>Learning source <EntryReference {...display} id={item.learning_source_id} at={null} /></p>}
                {item.source_id && <a href={recordHref(display, article.entry.id, item.entry_id, item.source_id)}>
                  {item.source_kind === 'claim' ? 'Source claim' : 'Source fact'}
                </a>}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function Propositions({ article, display, edit }: { article: WikiArticle; display: Display; edit?: (value: ArticleEdit) => void }) {
  const records = article.propositions ?? []
  const goal = article.entry.kind === 'goal' || article.entry.kind === 'milestone'
  const label = goal ? 'Desired state' : 'Beliefs'
  const canRecord = isWikiActor(article.entry) || goal
  if (!canRecord && !records.length) return null
  function evidenceHref(holderId: string, evidenceId: string) {
    const destination = article.observations.some((observation) => observation.id === evidenceId) ? article.entry.id : holderId
    return recordHref(display, article.entry.id, destination, evidenceId)
  }
  return (
    <section className="wiki-block" aria-label={label}>
      <div className="wiki-card-heading">
        <h2>{label}</h2>
        {edit && canRecord && <button className="button secondary" type="button"
          onClick={() => edit({ kind: 'proposition' })}>{goal ? 'Record desired state' : 'Record belief'}</button>}
      </div>
      {!records.length && <p className="muted">{goal ? 'No desired state recorded.' : 'No beliefs recorded for this time.'}</p>}
      {records.length > 0 && <ul className="wiki-records">{records.map((record) => (
        <li className="wiki-record" key={record.id} id={'wiki-record-' + record.id}>
          <div>
            <strong>{record.kind === 'desired_state' ? 'Desired state' : 'Belief'}</strong>
            {' · '}<EntryReference {...display} id={record.holder_id} />
            <p><EntryReference {...display} id={record.subject_id} /> · {fieldLabel(display.view, record.field)}
              {record.qualifier_id && <> · <EntryReference {...display} id={record.qualifier_id} /></>}
              {' · '}<ValueText {...display} field={record.field} value={record.value} unit={record.unit} /></p>
            <p className="muted">{times(record.from_tick, record.until_tick)}
              {record.about_tick === null ? '' : ' · About time ' + record.about_tick}
              {record.confidence === undefined ? '' : ' · Confidence ' + record.confidence}
              {record.author_only ? ' · Author only' : ''}</p>
            {record.source && <p className="muted">{record.source}</p>}
            {record.evidence_id && <a href={evidenceHref(record.holder_id, record.evidence_id)}>Recorded evidence</a>}
            {record.additional_evidence_ids?.length ? <ul aria-label="Additional observations">
              {record.additional_evidence_ids.map((id) => {
                const observation = article.observations.find((item) => item.id === id)
                return <li key={id}><a href={evidenceHref(record.holder_id, id)}>
                  {observation ? (entryName(display.view, observation.entry_id) ?? 'Observation')
                    + ' · Learned at time ' + observation.learned_at : 'Additional observation'}
                </a></li>
              })}
            </ul> : null}
          </div>
          {edit && record.holder_id === article.entry.id && <div className="form-actions">
            <button className="button secondary" type="button"
              onClick={() => edit({ kind: 'proposition', record })}>{goal ? 'Correct desired state' : 'Correct belief'}</button>
            {record.kind === 'belief' && <button className="button secondary" type="button"
              onClick={() => edit({ kind: 'belief-change', record })}>Record belief change</button>}
          </div>}
        </li>
      ))}</ul>}
    </section>
  )
}

function CausalAccounts({ article, display, edit }: {
  article: WikiArticle; display: Display; edit?: (value: ArticleEdit) => void
}) {
  const accounts = article.causal_accounts ?? []
  const canRecord = edit && isWikiActor(article.entry) && display.view.at !== null
  if (!canRecord && !accounts.length) return null
  return <section className="wiki-block" aria-label="Causal accounts">
    <div className="wiki-card-heading">
      <h2>Causal accounts</h2>
      {canRecord && <button type="button" className="button secondary" onClick={() => edit({ kind: 'causal-account' })}>
        Record causal account
      </button>}
    </div>
    {!accounts.length && <p className="muted">No causal accounts recorded for this time.</p>}
    {accounts.map((account) => <article className="wiki-fact-section" key={account.id} aria-label={account.title}>
      <div className="wiki-card-heading">
        <h3>{account.title}</h3>
        {edit && <button type="button" className="button secondary" onClick={() => edit({ kind: 'causal-account', account })}>
          Correct causal account
        </button>}
      </div>
      <p className="muted">{times(account.from_tick, account.until_tick)}{account.author_only ? ' · Author only' : ''}</p>
      {account.applicability && <p className="wiki-prose">{account.applicability}</p>}
      {account.citation_id && <p>Source <EntryReference {...display} id={account.citation_id} /></p>}
      <ol className="wiki-records">{account.terms.map(({ phase, belief }) => (
        <li key={phase + belief.id} className="wiki-record">
          <div>
            <strong>{causalPhases[phase]}</strong>
            <p><EntryReference {...display} id={belief.subject_id} /> · {fieldLabel(display.view, belief.field)}
              {belief.qualifier_id && <> · <EntryReference {...display} id={belief.qualifier_id} /></>}
              {' · '}<ValueText {...display} field={belief.field} value={belief.value} unit={belief.unit} /></p>
            <small className="muted">Belief {times(belief.from_tick, belief.until_tick).toLowerCase()}</small>
          </div>
        </li>
      ))}</ol>
    </article>)}
  </section>
}

function Family({ family, display, onEdit }: {
  family: NonNullable<WikiArticle['family']>; display: Display; onEdit?: (edit: ArticleEdit) => void
}) {
  return (
    <section className="wiki-block" aria-label="Family">
      <div className="wiki-card-heading">
        <h2>Family at time {display.view.at}</h2>
        {onEdit && <div className="form-actions">
          <button className="button secondary" type="button" onClick={() => onEdit({ kind: 'fact', field: 'parent' })}>Add parent</button>
          <button className="button secondary" type="button" onClick={() => onEdit({ kind: 'fact', field: 'sibling' })}>Add sibling</button>
        </div>}
      </div>
      <dl className="wiki-facts">
        <div><dt>Parents</dt><dd>{family.parents.length ? <ul className="wiki-records">
          {family.parents.map((id) => <li key={id}><EntryReference {...display} id={id} /></li>)}
        </ul> : <span className="muted">None recorded</span>}</dd></div>
        <div><dt>Children</dt><dd>{family.children.length ? <ul className="wiki-records">
          {family.children.map((id) => <li key={id}><EntryReference {...display} id={id} /></li>)}
        </ul> : <span className="muted">None recorded</span>}</dd></div>
        <div><dt>Siblings</dt><dd>{family.siblings.length ? <ul className="wiki-records">
          {family.siblings.map((relative) => <li key={relative.entry_id}>
            <EntryReference {...display} id={relative.entry_id} />
            {relative.declared && <small className="wiki-default-source">Recorded sibling</small>}
            {relative.shared_parent_ids.length > 0 && <small className="wiki-default-source">
              Shared parent {relative.shared_parent_ids.map((id) => <EntryReference {...display} id={id} key={id} />)}
            </small>}
          </li>)}
        </ul> : <span className="muted">None recorded</span>}</dd></div>
      </dl>
    </section>
  )
}

function ArticleOverview({ article, display, onEditVariant }: {
  article: WikiArticle; display: Display; onEditVariant?: () => void
}) {
  const { view } = display
  const sections = article.sections ?? []
  const variants = article.variant_ids ?? []
  const identityFields = [
    'alias', 'epithet', 'title', 'species', 'character_class', 'nationality', 'parent', 'sibling',
    'birth_tick', 'birth_window', 'death_tick', 'death_window', 'birthplace', 'origin',
    'creation_tick', 'creation_window', 'destruction_tick', 'destruction_window', 'extinction_tick', 'extinction_window',
    'role_category', 'definition_issuer', 'status_duration',
    'source_medium', 'source_tick', 'source_creator', 'source_custodian', 'source_person', 'source_locator',
  ]
  const identity = identityFields.flatMap((key) => {
    const records = article.assertions?.filter((fact) => fact.field === key && article.overview_assertion_ids?.includes(fact.id)) ?? []
    if (!view.fields.find((field) => field.key === key)?.many) return records.length === 1 ? records : []
    return Array.from(new Map(records.map((fact) => [JSON.stringify([fact.qualifier_id, fact.value]), fact])).values())
  })
  const isMap = article.entry.kind === 'map'
  return (
    <div className={isMap ? 'wiki-article-overview wiki-article-overview--map' : 'wiki-article-overview'}>
      {!isMap && <aside className="wiki-infobox" aria-label="Article facts">
        <h3>At a glance</h3>
        <dl>
          <div><dt>Type</dt><dd>{entryLabel(article.entry)}</dd></div>
          {article.variant_of_id && <div>
            <dt>Variant of</dt><dd><EntryReference {...display} id={article.variant_of_id} at={null} /></dd>
          </div>}
          {identity.map((fact) => <div key={fact.id}>
            <dt>{fieldLabel(view, fact.field, article.entry.kind)}
              {fact.qualifier_id && <> · <EntryReference {...display} id={fact.qualifier_id} /></>}
            </dt>
            <dd><ValueText {...display} field={fact.field} value={fact.value} unit={fact.unit} />
              <small>{assertionIntervalText(fact)}</small>
              {fact.citation_id && <small><EntryReference {...display} id={fact.citation_id} at={null} /></small>}
            </dd>
          </div>)}
        </dl>
        {onEditVariant && <button className="button secondary" type="button" onClick={onEditVariant}>
          Edit variant relationship
        </button>}
      </aside>}
      <div className="wiki-article-prose">
        {article.overview ? <p className="wiki-prose wiki-lead">{article.overview}</p>
          : !isMap && <p className="muted">
            {article.assertions?.some((fact) => fact.field === 'description')
              ? 'The recorded descriptions are available in History.' : 'No overview written yet.'}
          </p>}
        {sections.length > 0 && <nav className="wiki-toc" aria-label="Article contents">
          <h3>Contents</h3>
          <ol>{sections.map((item) => <li key={item.id}><a href={'#section-' + item.id}>{item.heading}</a></li>)}</ol>
        </nav>}
        {sections.map((item) => <section className="wiki-prose-section" id={'section-' + item.id} key={item.id}>
          <h3>{item.heading}</h3>
          {item.body && <p className="wiki-prose">{item.body}</p>}
        </section>)}
        {variants.length > 0 && <section className="wiki-prose-section" aria-label="Character variants">
          <h3>Character variants</h3>
          <ul>{variants.map((id) => <li key={id}><EntryReference {...display} id={id} at={null} /></li>)}</ul>
        </section>}
      </div>
    </div>
  )
}

function PlaceHierarchy({ article, display }: { article: WikiArticle; display: Display }) {
  const path = article.place_path ?? []
  const territories = article.enclosing_territories ?? []
  return <section className="wiki-block" aria-label="Place hierarchy">
    <h2>Place hierarchy</h2>
    {path.length > 0 && <ol className="wiki-place-path" aria-label="Enclosing places">
      {path.map((id, index) => <li key={id}>
        {index > 0 && <span aria-hidden="true">›</span>}
        <EntryReference {...display} id={id} at={display.view.at} />
      </li>)}
      <li><span aria-hidden="true">›</span>{article.entry.name}</li>
    </ol>}
    {!path.length && !article.place_path_needs_review && <p className="muted">No enclosing places recorded at this time.</p>}
    {article.place_path_needs_review && <p className="muted">{article.place_assessment
      ? article.place_assessment.state === 'conflict' ? 'Conflicting containment evidence.'
        : article.place_assessment.state === 'conditional_conflict' ? 'Containment conflicts in some possible histories.'
          : 'The full enclosing path is not determined at this time.'
      : 'Review the recorded parent links to complete this path.'}</p>}
    {territories.length > 0 && <section className="wiki-fact-section" aria-label="Enclosing territories">
      <h3>Enclosing territories</h3>
      <ul className="wiki-records">{territories.map(({ place_id, territory_id }) => <li key={place_id + territory_id}>
        <EntryReference {...display} id={territory_id} at={display.view.at} /> · Recorded on{' '}
        <EntryReference {...display} id={place_id} at={display.view.at} />
      </li>)}</ul>
    </section>}
    {article.place_assessment && <section aria-label="Territory evidence scope">
      <p className="muted">Other enclosing territories may be unrecorded.</p>
      {article.place_assessment.territories.filter(row => !['present', 'absent', 'not_on_path'].includes(row.state)).map(row =>
        <p key={row.place_id + row.territory_id}><EntryReference {...display} id={row.territory_id} />
          {' · Via '}<EntryReference {...display} id={row.place_id} />{' · '}{temporalStateText(row.state)}</p>)}
    </section>}
  </section>
}

const grantStatus = {
  passed: 'Acquisition requirements met',
  failed: 'Acquisition requirements unmet',
  unresolved: 'Acquisition needs evidence',
  outside: 'No acquisition rule applied',
}

const retentionStatus = {
  passed: 'Retention requirements met', failed: 'Retention requirements unmet',
  unresolved: 'Retention needs evidence', outside: 'No retention rule applied',
}

function currentGrantEvaluation(grant: WikiLearnedAbility) {
  if (!grant.current_acquisition) return grant.evaluations?.[0]
  return grant.evaluations?.find(evaluation => evaluation.id === grant.current_acquisition?.evaluation_id)
}

function grantPhaseStatus(grant: WikiLearnedAbility, phase: 'acquisition' | 'retention') {
  return phase === 'acquisition'
    ? grant.current_acquisition?.status ?? grant.evaluations?.[0]?.status
    : grant.current_retention?.status ?? grant.retention_evaluations?.[0]?.status
}

function GrantEvaluation({ evaluation, display, archived, holder, purpose = 'acquisition' }: {
  evaluation: WikiGrantEvaluation
  display: Display
  archived: boolean
  holder: string
  purpose?: 'acquisition' | 'retention'
}) {
  const { view } = display
  function evidenceHref(entry: string, fact: string) {
    if (entry === holder) return '#wiki-record-' + fact
    const link = new URL(display.entryHref(entry, evaluation.learned_at), window.location.origin)
    link.searchParams.set('tab', 'history')
    link.hash = 'wiki-record-' + fact
    return link.pathname + link.search + link.hash
  }
  return <details open={!archived} id={'wiki-grant-evaluation-' + evaluation.id}>
    <summary>{archived ? 'Earlier check · ' : ''}{(purpose === 'retention' ? retentionStatus : grantStatus)[evaluation.status]} · time {evaluation.learned_at} · review revision {evaluation.source_edit}</summary>
    {evaluation.source && <p className="muted">Grant source {evaluation.source}</p>}
    {evaluation.rules.map((rule) => (
      <div key={rule.revision_id}>
        {!view.viewpoint && rule.mode === 'authority' && rule.authority && <section>
          <p>Authority criterion across captured histories: {rule.status}.</p>
          {('cases' in rule.authority ? rule.authority.cases : [rule.authority]).map((conclusion, index) =>
            <AuthorityConclusion key={index} conclusion={conclusion} entries={view.entries} />)}
        </section>}
        {rule.quest_award && <p><strong>Eligible through quest award.</strong>{' '}
          Issued by <EntryReference {...display} id={rule.quest_award.issuer_id} at={rule.quest_award.from_tick} />
          {' · Evidence '}<EntryReference {...display} id={rule.quest_award.source_id} at={null} />
        </p>}
        {rule.mode === 'any' && <p>
          <strong>At least one rating must meet its minimum.</strong>{' '}
          {{ passed: 'One or more alternatives met.', failed: 'No alternative met.', unresolved: 'An alternative needs evidence.' }[rule.rating_status ?? rule.status]}
        </p>}
        <ul>
        {rule.checks.map((check) => (
          <li key={check.clause}>
            <strong>{entryName(view, check.trait_id)}</strong>{' · '}
            {{ passed: 'Passed', failed: 'Failed', unresolved: 'Unresolved' }[check.status]}{' · '}
            {check.actual === null ? rule.temporal?.varying_actuals.includes(check.clause) ? 'Actual varies across captured histories' : 'Actual rating unavailable' : `Actual ${check.actual}`} · Required ≥ {check.minimum}
            {check.evidence === undefined ? <p className="muted">Rating evidence was not captured in this evaluation.</p>
              : check.evidence.length === 0 ? <p className="muted">No recorded rating evidence at this time.</p>
              : <ul aria-label="Rating evidence">
                {check.evidence.map(fact => (
                  <li key={fact.id}>
                    <a href={evidenceHref(fact.entry_id, fact.id)}>Rating fact for {entryName(view, fact.entry_id)}</a>
                    {' · Captured '}{fact.value}{' · '}{times(fact.from_tick, fact.until_tick)}
                    {fact.source && <> · {fact.source}</>}
                    {fact.citation_id && <> · <EntryReference {...display} id={fact.citation_id} at={null} /></>}
                  </li>
                ))}
              </ul>}
          </li>
        ))}
        </ul>
      </div>
    ))}
    {evaluation.temporal_proof_id && <GrantTemporalProof worldId={display.worldId} proofId={evaluation.temporal_proof_id}
      at={evaluation.learned_at} entries={view.entries} entryHref={display.entryHref} />}
  </details>
}

function GrantHistory({ learned, display, holder, at, onReview }: { learned: WikiLearnedAbility; display: Display; holder: string; at: number;
  onReview?: (evaluation: NonNullable<WikiLearnedAbility['retention_evaluations']>[number], goal: WikiRetentionRepairGoal) => void }) {
  type Retention = NonNullable<WikiLearnedAbility['retention_evaluations']>[number]
  const identity = display.worldId + '.' + learned.id + '.' + at
  const acquisition = useEvaluationHistory(identity + '.acquisition', learned.evaluations, learned.evaluation_history_pages?.acquisition,
    (base, after, signal, focus) => getWikiGrantHistory<WikiGrantEvaluation>(display.worldId, learned.id, 'acquisition', at, base, after, signal, focus), 'wiki-grant-evaluation-')
  const retention = useEvaluationHistory(identity + '.retention', learned.retention_evaluations, learned.evaluation_history_pages?.retention,
    (base, after, signal, focus) => getWikiGrantHistory<Retention>(display.worldId, learned.id, 'retention', at, base, after, signal, focus), 'wiki-grant-evaluation-')
  function goalFor(evaluation: Retention): WikiRetentionRepairGoal | undefined {
    const current = learned.current_retention ? learned.current_retention.evaluation_id : learned.retention_evaluations?.[0]?.id
    if (evaluation.id !== current) return
    if (evaluation.status === 'failed' || evaluation.status === 'unresolved') return 'continuing_eligibility'
    if (evaluation.status === 'outside' && learned.ended_at !== null && learned.ended_at !== undefined &&
      learned.assignments?.some(row => row.tick >= learned.ended_at! && (!row.cancelled || row.required))) return 'access_dependents'
  }
  return <>
    {learned.current_acquisition?.status === 'unresolved' && !learned.current_acquisition.evaluation_id &&
      <p role="status">Current acquisition needs evidence. Earlier checks remain available in History.</p>}
    {acquisition.rows.map(evaluation => <GrantEvaluation key={evaluation.id} evaluation={evaluation} display={display} holder={holder}
      archived={evaluation.id !== currentGrantEvaluation(learned)?.id} />)}
    <OlderChecks label="Load older acquisition checks" history={acquisition} />
    {learned.current_retention?.status === 'unresolved' && !learned.current_retention.evaluation_id &&
      <p role="status">Continuing eligibility is unresolved. Current retention evidence is unavailable for this time. Earlier checks remain available in History.</p>}
    {retention.rows.map((evaluation, index) => {
      const goal = goalFor(evaluation)
      return <div key={evaluation.id}>
      <p className="muted">Retention interval · {times(evaluation.from_tick, evaluation.until_tick)}</p>
      <GrantEvaluation evaluation={{ ...evaluation, learned_at: evaluation.from_tick, source: '' }} purpose="retention" display={display} holder={holder}
        archived={index > 0 || evaluation.id !== (learned.current_retention ? learned.current_retention.evaluation_id : learned.retention_evaluations?.[0]?.id)} />
      {onReview && goal && <button type="button" className="button secondary" onClick={() => onReview(evaluation, goal)}>
        {goal === 'access_dependents' ? 'Review remaining assignments' : 'Review retention repairs'}</button>}
    </div>})}
    <OlderChecks label="Load older retention checks" history={retention} />
  </>
}

function Article({ article, display, breadcrumbs, history, historyPanel, historyControls, historyHref, onShowHistory, onShowOverview, onEdit, onPreview, onTimeline, onCreateRelated, onLayoutEdit, mapPanel, knowledgePanel, canonicalPanel, authoringOrigins }: {
  article: WikiArticle; display: Display; onEdit?: (edit: ArticleEdit | RuleEdit) => void
  onPreview?: (preview: RulePreview) => void
  breadcrumbs: ReactNode
  history: boolean; historyPanel?: WikiHistoryPanel; historyControls: ReactNode
  historyHref: (panel: WikiHistoryPanel) => string; onShowHistory: (panel?: WikiHistoryPanel) => void; onShowOverview: () => void
  onTimeline: (eventId: string) => void
  onCreateRelated: (type: WikiEntryTemplate, ownerId: string) => void
  onLayoutEdit?: (edit: LayoutEdit) => void
  mapPanel?: ReactNode
  knowledgePanel?: ReactNode
  canonicalPanel?: ReactNode
  authoringOrigins?: ReactNode
}) {
  const { view } = display
  const isPlace = article.entry.kind === 'place'
  const isActor = isWikiActor(article.entry)
  const edit = display.navigationLocked ? undefined : onEdit
  const preview = display.navigationLocked ? undefined : onPreview
  const values = (article.values ?? []).filter((item) => item.state !== 'unknown' || item.temporal || item.field === 'death_tick')
  const summary = values.find((item) => item.field === 'description')
  const specificType = values.find((item) => ['place_type', 'group_type', 'item_type', 'ability_type', 'role_category'].includes(item.field))
  const articleKind = !article.entry.catalog_type && specificType?.state === 'value'
    ? specificType.value : entryLabel(article.entry)
  const firstLocation = isActor ? article.assertions?.find((fact) => fact.field === 'located_in') : undefined
  const facts = values.filter((item) => item.state === 'conflict' || (
    item.field !== 'description' && item.field !== 'place_type' && item.field !== 'parent' && item.field !== 'sibling'
  ))
  const factSections = new Map(
    view.fields.filter((field) => field.kinds.includes(article.entry.kind)).map((field) => [field.section || 'Overview', field.key]),
  )
  const related = new Map<string, WikiLinkedFact[]>()
  const healthRecords: WikiLinkedFact[] = []
  for (const item of article.incoming_links ?? []) {
    if (article.family && item.field === 'parent') continue
    if (item.field === 'health_subject') {
      healthRecords.push(item)
      continue
    }
    const list = related.get(item.label) ?? []
    list.push(item)
    related.set(item.label, list)
  }
  return (
    <>
      {breadcrumbs}
      <header className="wiki-article-title">
        <div>
          <p className="muted">{articleKind}{article.entry.author_only ? ' · Author only' : ''}</p>
          <h1>{article.entry.name}</h1>
        </div>
        {edit && (
          <div className="form-actions wiki-article-tools">
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'overview' })}>Edit overview</button>
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'sections' })}>Edit sections</button>
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'rename' })}>Rename</button>
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'fact' })}>Record fact</button>
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'event' })}>Record dated change</button>
            <button className="button secondary" type="button" onClick={() => edit({ kind: 'claim' })}>Record claim</button>
            {(article.entry.kind === 'relation' || article.entry.kind === 'relation_def') && (
              <button className="button secondary" type="button" onClick={() => onCreateRelated('rel_term', article.entry.id)}>New term set</button>
            )}
            {!article.entry.author_only && view.entries.some((entry) => isWikiActor(entry) && entry.id !== article.entry.id) &&
              <button className="button secondary" type="button" onClick={() => edit({ kind: 'discovery' })}>Record discovery</button>}
          </div>
        )}
      </header>
      {authoringOrigins}
      {!view.viewpoint && <nav className="wiki-article-tabs" aria-label="Article views">
        <button className="button secondary" type="button" aria-pressed={!history} disabled={display.navigationLocked} onClick={onShowOverview}>Overview</button>
        <button className="button secondary" type="button" aria-pressed={history} disabled={display.navigationLocked} onClick={() => onShowHistory()}>History</button>
      </nav>}
      {!view.viewpoint && <nav className="wiki-article-jumps" aria-label="Article navigation">
        {panelKeys.filter((key) => supportsHistoryPanel(article.entry, key)).map((key) => (
          <WorkspaceLink key={key} href={historyHref(key)} disabled={display.navigationLocked}
            aria-current={history && historyPanel === key ? 'location' : undefined}
            onFollow={() => onShowHistory(key)}>{wikiHistoryPanels[key].label}</WorkspaceLink>
        ))}
      </nav>}
      {article.entry.classification_needs_review && <p className="notice wiki-message">
        Review this item's dated vehicle classifications in History.
      </p>}
      {!view.viewpoint && (!history || !article.image_map) && mapPanel}
      {!history && !view.viewpoint && <ArticleOverview article={article} display={display}
        onEditVariant={edit && isWikiActor(article.entry)
          ? () => edit({ kind: 'variant-origin', originId: article.variant_of_id ?? undefined }) : undefined} />}
      {!view.viewpoint && article.acquisition_rules && (
        <AcquisitionRules rules={article.acquisition_rules} entries={view.entries}
          onEdit={edit && (revision => edit({ kind: 'acquisition-rule', revision }))} />
      )}
      {!view.viewpoint && article.retention_rules && (
        <AcquisitionRules purpose="retention" rules={article.retention_rules} entries={view.entries}
          onEdit={edit && (revision => edit({ kind: 'acquisition-rule', purpose: 'retention', revision }))} />
      )}
      {!view.viewpoint && article.operational_rules && <OperationalRules rules={article.operational_rules} entries={view.entries}
        onEdit={edit && (revision => edit({ kind: 'operational-rule', revision }))}
        onPreview={preview && (revision => preview({ kind: 'operational-preview', revision }))} />}
      {!view.viewpoint && view.edit_counter !== undefined && <AuthorityPanel worldId={display.worldId} sourceEdit={view.edit_counter} entryId={article.entry.id} entries={view.entries}
        enactmentEnabled={view.authority_enactment_authoring} worldLawEnabled={view.world_law_authoring}
        onEdit={view.authority_authoring && edit ? (instrument, revision) => edit({ kind: 'authority-definition', instrument, revision }) : undefined}
        onPreview={preview && (revision => preview({ kind: 'authority-preview', revision }))} />}
      {!view.viewpoint && article.rule_evaluations && <OperationalChecks worldId={display.worldId} fields={view.fields} entryId={article.entry.id} checks={article.rule_evaluations} historyPage={article.rule_evaluations_page}
        onRepair={preview && (finding => preview({ kind: 'operational-repair', finding }))}
        repairActions={preview && (check => article.learned_abilities?.map(grant => {
          const evaluation = currentGrantEvaluation(grant)
          if (!evaluation || grant.learned_at !== check.tick || !['failed', 'unresolved'].includes(evaluation.status)
            || !evaluation.rules.some(rule => rule.checks.some(item => check.repair_traits?.includes(item.trait_id)))) return null
          return <button key={grant.id} className="button secondary" type="button"
            onClick={() => preview({ kind: 'grant-repairs', holder: article.entry.id, evaluation, initialGoal: check.id })}>
            Review with {view.entries.find(item => item.id === grant.ability_id)?.name ?? 'ability'} acquisition at time {grant.learned_at}
          </button>
        }))}
        entries={view.entries} entryHref={display.entryHref} onOccurrence={onTimeline} />}
      {!view.viewpoint && <DiscoveryScopes rules={[...(article.operational_rules ?? []), ...(article.acquisition_rules ?? []),
        ...(article.retention_rules ?? []), ...(article.activation_rules ?? [])]} scopes={article.discovery_scopes ?? []} entries={view.entries}
        onEdit={edit && ((rule, scope, direct) => edit({ kind: 'discovery-scope', rule, scope, direct }))} />}
      {!view.viewpoint && <section className="wiki-block" aria-label="Reusable mechanisms">
        <div className="wiki-card-heading"><h2>Reusable mechanisms</h2>
          {edit && <button type="button" className="button secondary" onClick={() => edit({ kind: 'mechanism-definition' })}>New reusable mechanism</button>}
        </div>
        {(article.mechanism_rules ?? []).map(revision => <div key={revision.id} className="wiki-card-heading">
          <p>Revision {revision.revision} · {Object.keys(revision.definition.outputs ?? {}).join(', ') || 'Ordered effects'}</p>
          {edit && <button type="button" className="button secondary" onClick={() => edit({ kind: 'mechanism-definition', revision })}>Edit reusable mechanism</button>}
          {preview && <button type="button" className="button secondary" onClick={() => preview({ kind: 'mechanism-preview', revision })}>Preview mechanism</button>}
        </div>)}
      </section>}
      {!view.viewpoint && <SharedLibraryPanel worldId={display.worldId} entry={article.entry} library={view.shared_library ?? []}
        values={article.property_values ?? []} modifiers={article.property_modifiers ?? []}
        modifierHistory={article.property_modifiers_history}
        history={article.response_history ?? []} historyPage={article.response_history_page} entries={view.entries} href={display.entryHref}
        onDefine={edit && ((purpose, revision) => edit({ kind: 'library-definition', purpose, revision }))}
        onValue={edit && (record => edit({ kind: 'property-value', record }))}
        onModifier={view.property_policy_authoring && edit ? record => edit({ kind: 'property-modifier', record }) : undefined}
        onPreview={preview && (emission => preview({ kind: 'shared-preview', emission }))} />}
      {!view.viewpoint && article.activation_rules && (
        <section className="wiki-block" aria-label="Activation rules">
          <div className="wiki-card-heading">
            <h2>Activation rules</h2>
            {edit && <button className="button secondary" type="button" onClick={() => edit({ kind: 'activation-rule' })}>
              New activation rule
            </button>}
          </div>
          {article.activation_rules.length === 0 && <p className="muted">No activation rules recorded.</p>}
          {article.activation_rules.map(revision => <div className="wiki-card-heading" key={revision.id}>
            <p>Revision {revision.revision} · Ordered activation effects</p>
            {edit && <button className="button secondary" type="button"
              onClick={() => edit({ kind: 'activation-rule', revision })}>Edit activation composition</button>}
            {preview && <button className="button secondary" type="button"
              onClick={() => preview({ kind: 'activation-preview', revision })}>Preview activation</button>}
          </div>)}
        </section>
      )}
      {(history || view.viewpoint) && <div className="wiki-history-start">
        {!view.viewpoint && view.at === null && historyPanel && wikiHistoryPanels[historyPanel].needsDate &&
          <p className="muted">Choose a time to view {wikiHistoryPanels[historyPanel].label.toLowerCase()}.</p>}
        {historyControls}
      </div>}
      {!view.viewpoint && history && (
        <>
          {isActor && <section className="wiki-block wiki-history-target" id={panelId('health')} tabIndex={-1} aria-label="Health records">
            <div className="wiki-card-heading">
              <h2>Health records</h2>
              {edit && <button type="button" className="button secondary"
                onClick={() => onCreateRelated('health_case', article.entry.id)}>New health record</button>}
            </div>
            {view.at === null ? <p className="muted">Choose a time to see which records apply.</p>
              : healthRecords.length ? <ul className="wiki-records">{healthRecords.map((link) => (
                <li key={link.id} className="wiki-record">
                  <div><EntryReference {...display} id={link.entry_id} />
                    <p className="muted">{link.assessment ? temporalStateText(link.state) : 'Started at time ' + link.from_tick}</p>
                  </div>
                </li>
              ))}</ul> : <p className="muted">No health records at this time.</p>}
          </section>}
          {view.at !== null && <>
          {summary?.state === 'value' && <section className="wiki-block" aria-label="Description at the selected time">
            <h2>Description at time {view.at}</h2><p className="wiki-prose">{summary.value}</p>
          </section>}
          <section className="wiki-block wiki-history-target" id={panelId('facts')} tabIndex={-1} aria-label="Facts at the selected time">
            <h2>Facts at time {view.at}</h2>
            {Array.from(factSections, ([section, firstField]) => {
              const group = facts.filter((item) =>
                (view.fields.find((field) => field.key === item.field)?.section || 'Overview') === section)
              const identity = section === 'Identity and classification' && article.age_years !== undefined
              const showGoal = section === 'Mind and goals' && isActor
              const locationHistory = section === 'Spatial relationships' ? firstLocation : undefined
              if (!group.length && !edit && !identity && !locationHistory) return null
              return <section className="wiki-fact-section" aria-label={section} key={section}>
                <div className="wiki-card-heading">
                  <h3>{section}</h3>
                  {edit && <div className="form-actions">
                    {showGoal && <button type="button" className="button secondary" onClick={() => onCreateRelated('goal', article.entry.id)}>New goal</button>}
                    <button type="button" className="button secondary" onClick={() => edit({ kind: 'fact', field: firstField })}>Add fact</button>
                  </div>}
                </div>
                <dl className="wiki-facts">
                  {identity && <div><dt>Age</dt><dd>{article.age_years === null ? 'Unknown at this time' : article.age_years + ' years'}</dd></div>}
                  {group.map((item) => (
                    <div key={[item.field, item.qualifier_id, item.member_value, item.state === 'value' ? item.value : item.state].join(':')}>
                      <dt>{item.field === 'actual_rating' && item.default_sources?.length
                        ? 'Power rating default' : fieldLabel(view, item.field, article.entry.kind)}
                        {item.qualifier_id && <> · <EntryReference {...display} id={item.qualifier_id} /></>}
                        {item.state !== 'value' && item.member_value !== undefined && <> · <ValueText {...display} field={item.field} value={item.member_value} /></>}
                      </dt>
                      <dd>{item.state === 'value' ? <ValueText {...display} field={item.field} value={item.value} unit={item.unit} />
                        : item.state === 'conflict' ? <span className="wiki-conflict">
                          {item.default_candidates ? 'Conflicting inherited values' : 'Conflicting values'}
                        </span>
                        : item.state === 'conditional_conflict' ? <span className="wiki-conflict">Conflicting in some possible histories</span>
                        : <span className="muted">Unknown at this time</span>}
                        {item.default_candidates ? <>
                          <ul className="wiki-default-candidates" aria-label="Contributing defaults">
                            {item.default_candidates.map((candidate) => <li key={JSON.stringify([candidate.value, candidate.unit])}>
                              <ValueText {...display} field={item.field} value={candidate.value} unit={candidate.unit} />
                              <small className="wiki-default-source">From {candidate.source_ids.map((id) => (
                                <EntryReference {...display} id={id} at={view.at} key={id} />
                              ))}</small>
                            </li>)}
                          </ul>
                          {edit && <button type="button" className="button secondary"
                            onClick={() => edit({ kind: 'fact', field: item.field, qualifierId: item.qualifier_id })}>Record override</button>}
                        </> : item.default_sources?.length ? <small className="wiki-default-source">From {item.default_sources.map((id) =>
                          <EntryReference {...display} id={id} at={view.at} key={id} />)}</small> : null}
                      </dd>
                    </div>
                  ))}
                </dl>
                {locationHistory && <a href={'#wiki-record-' + locationHistory.id}>Location history</a>}
              </section>
            })}
          </section>
          </>}
          <div className="wiki-history-target" id={panelId('relationships')} tabIndex={-1}>
          {(historyPanel === 'relationships' || Boolean(article.relationship_history?.length)) && <h2>Relationships</h2>}
          {article.relationship_history && (
            article.relationship_history.length ? <ul className="wiki-records" aria-label="Recorded relationships">
              {article.relationship_history.map((link) => (
                <li className="wiki-record" key={link.id}>
                  <div>
                    <strong>{fieldLabel(view, link.field)}</strong> · <EntryReference {...display} id={link.other_id} />
                    {link.qualifier_id && <> · <EntryReference {...display} id={link.qualifier_id} /></>}
                    <p className="muted">
                      {link.outgoing ? 'From this article' : 'To this article'} · {link.kind === 'fact'
                        ? link.effective_interval ? assertionIntervalText({ effective_interval: link.effective_interval }) : times(link.start!, link.end)
                        : link.tick !== null ? 'Claim at time ' + link.tick : link.start !== null
                          ? 'Claim between time ' + link.start + ' and ' + link.end : 'Claim · date unknown'}
                    </p>
                    {link.citation_id && <p>Source article <EntryReference {...display} id={link.citation_id} at={null} /></p>}
                    {link.anchor_event_id && <button type="button" className="wiki-reference"
                      disabled={display.navigationLocked} onClick={() => onTimeline(link.anchor_event_id!)}>
                      Related event
                    </button>}
                  </div>
                </li>
              ))}
            </ul> : historyPanel === 'relationships' && <p className="muted">No relationships recorded.</p>
          )}
          {article.family && <Family family={article.family} display={display} onEdit={edit} />}
          <TemporalFamilyEvidence article={article} display={display} />
          {article.incoming_assessment && <p className="muted">Incoming relationships were checked against their full recorded forward state. Other links may be unrecorded.</p>}
          {historyPanel === 'relationships' && view.at !== null && !article.family && !related.size && <p className="muted">
            No incoming links recorded at this time. Outgoing links appear under Facts and state.
          </p>}
          {Array.from(related, ([label, links]) => (
            <section className="wiki-block" key={label} aria-label={label}>
              <h2>{label}</h2>
              <ul className="wiki-records">{links.map((link) => (
                <li key={link.id} className="wiki-record">
                  <div><EntryReference {...display} id={link.entry_id} />
                    {link.qualifier_id && <> · <EntryReference {...display} id={link.qualifier_id} /></>}
                    <p className="muted">
                      {link.field === 'term_for' && (link.assessment && link.scope_state && link.scope_state !== 'value'
                        ? link.scope_state === 'conflict' ? 'Conflicting party scopes' : 'Party scope not determined'
                        : link.scope_conflict ? 'Conflicting party scopes' : link.party_scope ?? 'Party scope unspecified') + ' · '}
                      {link.assessment && link.order_state && link.order_state !== 'value'
                        ? link.order_state === 'conflict' ? 'Conflicting order · ' : 'Order not determined · '
                        : link.order_conflict ? 'Conflicting order · ' : link.order === null ? 'Order unspecified · '
                        : link.order !== undefined ? 'Position ' + link.order + ' · ' : ''}
                      {link.order_shared && 'Shared with another entry · '}
                      {link.assessment ? temporalStateText(link.state)
                        : 'Linked ' + times(link.from_tick, link.until_tick).toLowerCase() + (link.source ? ' · ' + link.source : '')}
                    </p>
                  </div>
                </li>
              ))}</ul>
            </section>
          ))}
          </div>
          {view.at !== null && <>
          {article.learned_abilities && (
            <section className="wiki-block" aria-label="Learned abilities">
              <div className="wiki-card-heading">
                <h2>Learned abilities</h2>
                {edit && <div className="form-actions">
                  <button type="button" className="button secondary" onClick={() => edit({ kind: 'learn' })}>Record learned ability</button>
                  <button type="button" className="button secondary" onClick={() => edit({ kind: 'quest-award' })}>Record quest award</button>
                </div>}
              </div>
              {Boolean(article.quest_awards?.length) && <>
                <h3>Quest awards at this time</h3>
                <ul className="wiki-records">
                  {article.quest_awards?.map(award => <li key={award.id}>
                    <EntryReference {...display} id={award.ability_id} at={award.from_tick} />
                    {' · Issued by '}<EntryReference {...display} id={award.issuer_id} at={award.from_tick} />
                    {' · Evidence '}<EntryReference {...display} id={award.source_id} at={null} />
                  </li>)}
                </ul>
              </>}
              {article.learned_abilities.length ? (
                <ul className="wiki-records">
                  {article.learned_abilities.map((learned) => (
                    <li key={learned.id} className={'wiki-record' + (learned.evaluations?.some(row => row.temporal_proof_id) || learned.retention_evaluations?.some(row => row.temporal_proof_id) ? ' wiki-grant-history-record' : '')} id={'wiki-grant-' + learned.id}>
                      <div>
                        <button type="button" className="wiki-reference" disabled={display.navigationLocked}
                          onClick={() => display.openEntry(learned.ability_id)}>{entryName(view, learned.ability_id)}</button>
                        <p className="muted">Learned at time {learned.learned_at}{learned.source ? ' · ' + learned.source : ''}</p>
                        <GrantHistory learned={learned} display={display} holder={article.entry.id} at={view.at ?? 0}
                          onReview={preview ? (evaluation, goal) => preview({ kind: 'grant-repairs', holder: article.entry.id,
                            evaluation: { ...evaluation, learned_at: evaluation.from_tick, source: '' },
                            retention: { from_tick: evaluation.from_tick, until_tick: evaluation.until_tick, goal } }) : undefined} />
                        {learned.retention_repair_history && <RetentionRepairHistory initial={learned.retention_repair_history}
                          worldId={display.worldId} grantId={learned.id} holderId={article.entry.id} entries={view.entries} />}
                        {learned.ended_at !== null && learned.ended_at !== undefined && <p>Access ended at time {learned.ended_at}. Acquisition history is preserved.</p>}
                        {learned.repairs?.map(repair => <p key={repair.id}>
                          Reviewed repair saved · revision {repair.source_edit}{' · '}
                          <a href={'#wiki-grant-evaluation-' + repair.base_evaluation_id}>Original finding</a>
                          <ReplacementHistory checks={repair.replacement_checks} worldId={display.worldId} />
                          {repair.operational_goals?.map(goal => <span key={goal.before}>
                            {' · '}<a href={wikiHref(display.worldId, { entryId: article.entry.id, at: learned.learned_at, history: true },
                              '#wiki-rule-check-' + goal.before)}>Original compliance check</a>
                            {' → '}<a href={wikiHref(display.worldId, { entryId: article.entry.id, at: learned.learned_at, history: true },
                              '#wiki-rule-check-' + goal.after)}>Reviewed check · {goal.status}</a>
                          </span>)}
                          {repair.feasibility_review?.checks.map(goal => <span key={goal.before}>
                            {' · '}<a href={wikiHref(display.worldId, { entryId: article.entry.id, at: learned.learned_at, history: true },
                              '#wiki-rule-check-' + goal.before)}>Original feasibility check</a>
                            {' → '}<a href={wikiHref(display.worldId, { entryId: article.entry.id, at: learned.learned_at, history: true },
                              '#wiki-rule-check-' + goal.after)}>Reviewed feasibility · {goal.status}</a>
                          </span>)}
                          {repair.feasibility_review?.complete === false && <> · Other feasibility checks need review</>}
                          {repair.source_id && <> · <EntryReference {...display} id={repair.source_id} at={null} /></>}
                        </p>)}
                        {learned.assignments?.map(assignment => <p key={assignment.id}>
                          {assignment.name} · Planned for time {assignment.tick}{assignment.required ? ' · Required' : ''}
                          {assignment.cancelled ? ' · Cancelled' : ''}
                        </p>)}
                      </div>
                      {edit && <div className="wiki-repair-actions">
                        <button type="button" className="button secondary" onClick={() => edit({ kind: 'learn', learned })}>Correct ability record</button>
                        <button type="button" className="button secondary" onClick={() => edit({ kind: 'ability-assignment', learned })}>Record planned assignment</button>
                      </div>}
                      {preview && currentGrantEvaluation(learned) && ['failed', 'unresolved'].includes(grantPhaseStatus(learned, 'acquisition') ?? '') &&
                        <button type="button" className="button secondary"
                          onClick={() => {
                            const evaluation = currentGrantEvaluation(learned)
                            if (evaluation) preview({ kind: 'grant-repairs', evaluation, holder: article.entry.id })
                          }}>Review repairs</button>}
                    </li>
                  ))}
                </ul>
              ) : <p className="muted">No abilities learned by time {view.at}.</p>}
            </section>
          )}
          {isPlace && <div className="wiki-history-target" id={panelId('hierarchy')} tabIndex={-1}>
          <PlaceHierarchy article={article} display={display} />
          {article.contents && (
            <section className="wiki-block" aria-label="Here at the selected time">
              <h2>Here at time {view.at}</h2>
              {article.incoming_assessment && <>
                <p className="muted">Only established locations appear below. Other occupants or parts may be unrecorded.</p>
                {article.incoming_assessment.links.filter(row => row.field === 'located_in' && row.assessment &&
                  !['present', 'absent'].includes(row.state)).map(row => <p key={row.id}>
                    <EntryReference {...display} id={row.entry_id} />{' · '}{row.assessment && temporalStateText(row.state)}</p>)}
              </>}
              <div className="wiki-place-contents">
                {[{ title: 'Parts', items: article.parts ?? [] }, { title: 'Occupants', items: article.occupants ?? [] }].map(({ title, items }) => (
                  <section key={title} aria-label={title}>
                    <h3>{title}</h3>
                    {items.length ? <ul className="wiki-contents">{items.map((item) => (
                      <li key={item.id}><EntryReference {...display} id={item.id} /> <span className="muted">{kindLabel[item.kind]}</span></li>
                    ))}</ul> : <p className="muted">None recorded at this time.</p>}
                  </section>
                ))}
              </div>
            </section>
          )}
          </div>}
          {article.layout && <div className="wiki-history-target" id={panelId('layout')} tabIndex={-1}>
            <WikiLayoutPanel layout={article.layout} entries={view.entries}
            onEdit={display.navigationLocked ? undefined : onLayoutEdit}
            onOpen={(id) => { if (!display.navigationLocked) display.openEntry(id) }} />
          </div>}
          </>}
          {isPlace && view.at === null && !historyPanel &&
            <p className="muted wiki-block">Choose a date above to view or edit the measured layout.</p>}
          {article.legacy_location_review && <p className="notice wiki-message">
            Review this group's legacy location. The old record may describe headquarters or physical whereabouts.
          </p>}
          <section className="wiki-block wiki-history-target" id={panelId('findings')} tabIndex={-1} aria-label="Consistency findings">
            <h2>Consistency findings</h2>
            {article.rule_evaluations?.filter((check, index, rows) =>
              rows.findIndex(row => row.check_id === check.check_id) === index && ['failed', 'unresolved'].includes(check.status)
            ).map(check => <p key={check.id}><a href={'#wiki-rule-check-' + check.id}>
              {entryName(view, check.entry_id)} · {check.status === 'failed' ? 'Operational requirement unmet' : 'Operational check needs evidence'} · time {check.tick}
            </a></p>)}
            {article.learned_abilities?.filter((grant) =>
              (grant.ended_at === null || grant.ended_at === undefined || (view.at !== null && view.at < grant.ended_at)) &&
              ['failed', 'unresolved'].includes(grantPhaseStatus(grant, 'acquisition') ?? '')
            ).map((grant) => (
              <p key={grant.id}>
                <a href={'#wiki-grant-' + grant.id}>
                  {entryName(view, grant.ability_id)} · {grantStatus[grantPhaseStatus(grant, 'acquisition') ?? 'unresolved']}
                </a>
              </p>
            ))}
            {article.learned_abilities?.filter(grant =>
              (grant.ended_at === null || grant.ended_at === undefined || (view.at !== null && view.at < grant.ended_at)) &&
              ['failed', 'unresolved'].includes(grantPhaseStatus(grant, 'retention') ?? '')
            ).map(grant => <p key={'retention-' + grant.id}>
              <a href={'#wiki-grant-' + grant.id}>
                {entryName(view, grant.ability_id)} · {retentionStatus[grantPhaseStatus(grant, 'retention') ?? 'unresolved']}
              </a>
            </p>)}
            {article.learned_abilities?.flatMap(grant => (grant.assignments ?? []).filter(assignment =>
              (assignment.cancelled && assignment.required) || (!assignment.cancelled && grant.ended_at !== null &&
                grant.ended_at !== undefined && assignment.tick >= grant.ended_at)
            ).map(assignment => <p key={assignment.id}><a href={'#wiki-grant-' + grant.id}>
              {assignment.name} · {assignment.cancelled ? 'Required commitment unresolved' : 'Assignment has no active grant'}
            </a></p>))}
            {(article.findings ?? []).length === 0 ? <p className="muted">No findings from the current timeline and evidence checks.</p> : (
              <ul className="wiki-findings">
                {article.findings?.map((finding) => (
                  <li key={finding.id}>
                    <strong>{fieldLabel(view, finding.field)}. </strong>
                    {findingExplanation(finding)}
                    {finding.details && 'relationship_type_id' in finding.details && <p>Relationship type <EntryReference {...display}
                      id={finding.details.relationship_type_id} at={finding.from_tick} /></p>}
                    <div className="wiki-finding-evidence">
                      {finding.record_ids.map((id, index) => {
                        const owner = finding.record_entries?.[id]
                        const prefix = owner && owner !== article.entry.id ? display.entryHref(owner, finding.from_tick) : ''
                        return <a key={id} href={prefix + '#wiki-record-' + id}>
                          {findingEvidenceLabel(view, article, finding, id, index)}
                        </a>
                      })}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className="wiki-block" aria-label="Fact history">
            <h2>Fact history</h2>
            {(article.assertions ?? []).length === 0 ? <p className="muted">No canonical facts recorded.</p> : (
              <ul className="wiki-records">
                {article.assertions?.map((fact) => (
                  <li className="wiki-record" key={fact.id} id={'wiki-record-' + fact.id}>
                    <div>
                      <strong>{fieldLabel(view, fact.field)}</strong>
                      <div><ValueText {...display} field={fact.field} value={fact.value} unit={fact.unit} /></div>
                      {fact.unit_review_required && <p className="muted">Recorded unit version needs review.</p>}
                      <p className="muted">{assertionIntervalText(fact)}{fact.author_only ? ' · Author only' : ''}</p>
                      {fact.history_declaration && <p>Canonical history declaration · standing evidence</p>}
                      {fact.effective_interval.end.kind === 'occurrence' && <button type="button" className="wiki-reference"
                        disabled={display.navigationLocked} onClick={() => {
                          if (fact.effective_interval.end.kind === 'occurrence') onTimeline(fact.effective_interval.end.id)
                        }}>View ending occurrence · {fact.effective_interval.end.name}</button>}{' '}
                      {fact.citation_id && <p>Source article <EntryReference {...display} id={fact.citation_id} at={null} /></p>}
                      {fact.source && <p className="muted">Source: {fact.source}</p>}
                      {fact.event_id && <button type="button" className="wiki-reference" disabled={display.navigationLocked}
                        onClick={() => { if (fact.event_id) onTimeline(fact.event_id) }}>View event</button>}
                    </div>
                    {edit && (
                      <div className="form-actions">
                        <button className="button secondary" type="button" onClick={() => edit({ kind: 'correct', fact })}>Correct value</button>
                        <button className="button secondary" type="button" onClick={() => edit({
                          kind: 'observe', source: fact, sourceKind: 'assertion', privateSource: article.entry.author_only,
                        })}>Record observation</button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
          <div className="wiki-history-target" id={panelId('events')} tabIndex={-1}>
          <WikiTimeline key={article.entry.id} worldId={display.worldId} events={article.events ?? []} enclosing={article.event_ancestors ?? []}
            entryHref={display.entryHref}
            entries={view.entries} fields={view.fields} onFocus={onTimeline}
            onOpen={display.navigationLocked ? undefined : display.openEntry}
            onCorrectDate={edit && ((event) => edit({ kind: 'correct-date', event }))}
            onRuleReview={edit && ((event, candidate) => edit({ kind: 'rule-review', event, candidate }))} />
          </div>
          <section className="wiki-block wiki-history-target" id={panelId('evidence')} tabIndex={-1} aria-label="Attributed claims">
            <h2>Attributed claims</h2>
            {(article.claims ?? []).length === 0 ? <p className="muted">No claims recorded.</p> : (
              <ul className="wiki-records">
                {article.claims?.map((claim) => (
                  <li className="wiki-record" key={claim.id} id={'wiki-record-' + claim.id}>
                    <div>
                    <strong>{fieldLabel(view, claim.field)}</strong>
                    {claim.qualifier_id && <> · <EntryReference {...display} id={claim.qualifier_id} /></>}
                      <div><ValueText {...display} field={claim.field} value={claim.value} unit={claim.unit} /></div>
                      {claim.unit_review_required && <p className="muted">Recorded unit version needs review.</p>}
                      <p className="muted">{claim.speaker_id ? entryName(view, claim.speaker_id) : 'Unknown speaker'}
                        {claim.tick !== null ? ' at time ' + claim.tick : claim.start_tick !== null
                          ? ' · Possible time ' + claim.start_tick + ' to ' + claim.end_tick : ' · Statement date unknown'}
                        {claim.author_only ? ' · Author only' : ''}
                      </p>
                      {claim.citation_id && <p>Source article <EntryReference {...display} id={claim.citation_id} at={null} /></p>}
                      {claim.additional_citation_ids?.length ? <ul aria-label="Additional source articles">
                        {claim.additional_citation_ids.map((id) => <li key={id}><EntryReference {...display} id={id} at={null} /></li>)}
                      </ul> : null}
                      {claim.source && <p className="muted">Source: {claim.source}</p>}
                      {claim.anchor_event_id && <button type="button" className="wiki-reference"
                        disabled={display.navigationLocked} onClick={() => onTimeline(claim.anchor_event_id!)}>
                        {article.events?.find((event) => event.id === claim.anchor_event_id)?.name ?? 'Related event'}
                      </button>}
                    </div>
                    {edit && <div className="form-actions">
                      <button className="button secondary" type="button" onClick={() => edit({ kind: 'correct-claim', claim })}>Correct claim</button>
                      <button className="button secondary" type="button" onClick={() => edit({
                        kind: 'observe', source: claim, sourceKind: 'claim', privateSource: article.entry.author_only,
                      })}>Record observation</button>
                    </div>}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
      {(history || view.viewpoint) && <>
        <Propositions article={article} display={display} edit={edit} />
        <CausalAccounts article={article} display={display} edit={edit} />
        <LastSightings article={article} display={display} />
        <Observations article={article} display={display} />
        {knowledgePanel}
        {canonicalPanel}
      </>}
      {!view.viewpoint && history && Boolean(article.discoveries?.length) && (
        <section className="wiki-block" aria-label="Recorded discoveries">
          <h2>Recorded discoveries</h2>
          <ul className="wiki-records">{article.discoveries?.map((discovery) => <li key={discovery.observer_id} className="wiki-record">
            <div><EntryReference {...display} id={discovery.observer_id} />
              <p className="muted">Learned at time {discovery.learned_at}{discovery.source && ' · ' + discovery.source}</p>
            </div>
            {edit && <button className="button secondary" type="button"
              onClick={() => edit({ kind: 'discovery', discovery })}>Edit discovery</button>}
          </li>)}</ul>
        </section>
      )}
    </>
  )
}

function timeOfChange(command: WikiCommand) {
  switch (command.op) {
    case 'record_fact':
    case 'record_proposition':
    case 'record_causal_account':
    case 'save_layout':
    case 'save_waypoint':
    case 'save_connection':
      return command.from_tick
    case 'record_claim':
    case 'record_event':
    case 'correct_event_date':
      return command.tick
    case 'record_observation':
    case 'deliver_signal':
    case 'record_artifact_observation':
    case 'record_learned_ability':
    case 'correct_learned_ability':
      return command.learned_at
    case 'set_discovery':
      return command.learned_at
    default:
      return null
  }
}

export function Wiki({ account, worldId, onAuthError }: {
  account: SignedInSession; worldId: string; onAuthError: (error: unknown) => boolean
}) {
  const modeKey = 'cgs.wiki-mode.' + account.account_id + '.' + worldId
  const [attempt, setAttempt] = useState(() => readWikiAttempt(account.account_id, worldId))
  const [location, setLocation] = useState(() => attempt?.location ?? initialLocation())
  const [refresh, setRefresh] = useState(0)
  const [returnToSearch, setReturnToSearch] = useState('')
  const [result, setResult] = useState<{ key: string; view?: WikiView; error?: 'unavailable' | 'connection' | 'reader' } | null>(null)
  const [editing, setEditing] = useState<WikiEdit | null>(null)
  const [saving, setSaving] = useState(false)
  const sending = useRef(false)
  const [saveError, setSaveError] = useState('')
  const [saveStorage, setSaveStorage] = useState<'unsent' | 'previous' | null>(null)
  const [endingReview, setEndingReview] = useState<{ id: string; entry_id: string }>()
  useEffect(() => { if (!saveError) setEndingReview(undefined) }, [saveError])
  const [validationProgress, setValidationProgress] = useState<number | null>(() => attempt?.stop ? null : attempt?.validation?.processed ?? null)
  const [workStatus, setWorkStatus] = useState<{ id: string; canContinue: boolean; notice?: string }>()
  const [stale, setStale] = useState(() => attempt?.stop?.state === 'stale')
  const staleDraft = useCallback(() => setStale(true), [])
  const draftRefresh = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => draftRefresh.current?.abort(), [editing, worldId, location])
  const [notice, setNotice] = useState('')
  const [buildMode, setBuildMode] = useState(() => wikiMode(modeKey))
  const [pinEditing, setPinEditing] = useState(false)
  const [eventTime, setEventTime] = useState('')
  const content = useRef<HTMLDivElement>(null)
  const focusContent = useRef(false)
  const mapViews = useRef(new Map<string, MapView>())
  const pinGuard = useRef(false)
  const homeRequested = useRef(new URLSearchParams(window.location.search).get('edit_home') === '1')
  const createRequested = useRef(new URLSearchParams(window.location.search).get('create'))

  const { at, entryId, viewAs } = location
  const timeline = location.section === 'timeline'
  const key = JSON.stringify([at, viewAs, timeline, entryId, refresh])
  const view = result?.key === key ? result.view : undefined
  const failure = result?.key === key ? result.error : undefined
  const indexWork = view?.analysis_indexes?.work
  const activeArticle = view?.article
  const requestedSection = location.section ?? (entryId ? 'all' : 'overview')
  const section = requestedSection === 'library' ? (activeArticle ? sectionFor(activeArticle.entry) : 'library')
    : activeArticle && requestedSection === 'overview' ? sectionFor(activeArticle.entry) : requestedSection
  const directory = sections.find((item) => item.key === section)
  const showingHistory = Boolean(location.history || at !== null)
  const stop = view?.can_edit ? attempt?.stop : undefined
  const endingSource = endingReview ?? stop?.related
  const activeAttempt = Boolean(view?.can_edit && attempt && (!stop || stop.state === 'published' || stop.state === 'unavailable'))
  const navigationLocked = Boolean(editing || pinEditing || activeAttempt || saving)
  const canBuild = Boolean(view?.can_edit && buildMode)
  const canSubmitReviewedDraft = Boolean(canBuild && attempt && stop?.state === 'stale' &&
    !stop.receiptPending && !stale && attempt.command.op !== 'rebuild_analysis_indexes')
  const canAnalyze = Boolean(view && !view.viewpoint && view.edit_counter !== undefined)
  const rememberAttempt = useCallback((next: WikiAttempt | null) => {
    const stored = storeWikiAttempt(account.account_id, worldId, next)
    setAttempt(next)
    return stored
  }, [account.account_id, worldId])
  const clearAttempt = useCallback(() => {
    rememberAttempt(null)
    setSaveStorage(null)
  }, [rememberAttempt])

  useEffect(() => {
    if (!indexWork || !['pending', 'running'].includes(indexWork.state) || saving) return
    const controller = new AbortController()
    let timer: number | undefined
    async function poll() {
      try {
        const state = await getWikiWork(worldId, indexWork!.id, controller.signal)
        if (controller.signal.aborted) return
        if (['published', 'stale', 'failed'].includes(state.state)) {
          setRefresh(previous => previous + 1)
          return
        }
      } catch (error) {
        if (controller.signal.aborted || onAuthError(error)) return
      }
      if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [indexWork?.id, indexWork?.state, worldId, saving, onAuthError])

  useEffect(() => {
    const controller = new AbortController()
    void getWiki(worldId, { at, viewAs, entryId, section: timeline ? 'timeline' : undefined }, controller.signal).then((data) => {
      if (!controller.signal.aborted) {
        setResult({ key, view: data })
      }
    }, (error: unknown) => {
      if (controller.signal.aborted || onAuthError(error)) return
      const unavailable = error instanceof ApiError && error.status === 404
      if (unavailable && viewAs && entryId) {
        setNotice('That article is unavailable in this character’s viewpoint.')
        setLocation((previous) => ({ ...previous, entryId: '', history: false }))
        return
      }
      setResult({ key, error: unavailable ? 'unavailable'
        : error instanceof ApiError && error.code === 'WIKI_READER_UPDATE_REQUIRED' ? 'reader' : 'connection' })
    })
    return () => controller.abort()
  }, [worldId, at, viewAs, entryId, timeline, key, onAuthError])

  useEffect(() => {
    // An older Library link needs its loaded entry to select the new directory.
    const normalizedSection = requestedSection === 'library' && !view ? 'library' : section
    const state = pinGuard.current ? window.history.state : null
    window.history.replaceState(state, '', wikiHref(worldId, { ...location, section: normalizedSection }, window.location.hash))
  }, [worldId, location, requestedSection, section, view])

  useEffect(() => {
    function restoreLocation() {
      const next = initialLocation()
      const current = { ...location, section }
      if (pinGuard.current) {
        if (!window.history.state?.cgsPinEdit) {
          window.history.pushState({ cgsPinEdit: true }, '', wikiHref(worldId, current))
          if (!attempt && !saving) setSaveError('Save or cancel the pin before leaving this map.')
        }
        return
      }
      if (wikiHref(worldId, next) === wikiHref(worldId, current)) return
      if (navigationLocked) {
        window.history.pushState(null, '', wikiHref(worldId, current))
        if (!attempt && !saving) setSaveError('Save or cancel the current edit before leaving this page.')
        return
      }
      setSaveError('')
      setNotice('')
      setEventTime('')
      focusContent.current = true
      setLocation(next)
    }
    window.addEventListener('popstate', restoreLocation)
    return () => window.removeEventListener('popstate', restoreLocation)
  }, [worldId, attempt, location, navigationLocked, saving, section])

  useEffect(() => {
    if (!pinEditing) return
    const protectPin = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', protectPin)
    return () => window.removeEventListener('beforeunload', protectPin)
  }, [pinEditing])

  useEffect(() => {
    if (!view || (!homeRequested.current && !createRequested.current)) return
    const launch = wikiHomeCreate.find(({ key, section: destination }) => key === createRequested.current && section === destination)
    const edit = homeRequested.current && section === 'overview' ? { kind: 'world-introduction' } as const : launch?.edit
    homeRequested.current = false
    createRequested.current = null
    if (edit && view.can_edit && !view.viewpoint && !entryId && at === null && !navigationLocked) {
      setBuildMode(wikiMode(modeKey, true))
      setEditing(edit)
      focusContent.current = true
    }
  }, [at, entryId, modeKey, navigationLocked, section, view])

  useEffect(() => {
    if (view && focusContent.current) {
      focusContent.current = false
      content.current?.focus({ preventScroll: true })
    }
  }, [view, location, editing])

  useEffect(() => {
    if (!view || editing) return
    const hash = window.location.hash
    if (/^#(?:section|wiki-record)-/.test(hash)) {
      document.getElementById(hash.slice(1))?.scrollIntoView()
      return
    }
    const panel = location.historyPanel
    if (!panel || view.viewpoint || !activeArticle || !supportsHistoryPanel(activeArticle.entry, panel)) return
    const target = wikiHistoryPanels[panel].needsDate && at === null
      ? content.current?.querySelector<HTMLInputElement>('.wiki-history-start input[name="at"]')
      : document.getElementById(panelId(panel))
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({ block: 'start' })
  }, [activeArticle, at, editing, location, view])

  function navigate(next: WikiLocation) {
    setNotice('')
    setSaveError('')
    focusContent.current = true
    const url = wikiHref(worldId, next)
    if (url !== window.location.pathname + window.location.search + window.location.hash) {
      window.history.pushState(null, '', url)
      window.scrollTo(0, 0)
    }
    setLocation(next)
  }

  const sectionLocation = (next: WikiSection) => ({ section: next, entryId: '', viewAs, at: viewAs ? at : null })
  const sectionHref = (next: WikiSection) => wikiHref(worldId, sectionLocation(next))
  const articleLocation = (entry: WikiEntry, destination: WikiSection, time: number | null = null) =>
    ({ at: viewAs ? at : time, viewAs, entryId: entry.id, section: destination })
  const articleHref = (entry: WikiEntry, destination: WikiSection, time: number | null = null) =>
    wikiHref(worldId, articleLocation(entry, destination, time))

  function selectSection(next: WikiSection) {
    if (navigationLocked || (section === next && !entryId && !location.eventId)) return
    if (next === 'timeline') setEventTime('')
    navigate(sectionLocation(next))
  }

  function openArticle(entry: WikiEntry, destination: WikiSection, time: number | null = null) {
    if (navigationLocked) return
    navigate(articleLocation(entry, destination, time))
  }

  function entryHref(id: string, time: number | null = at) {
    const selected = view?.entries.find((entry) => entry.id === id)
    return selected ? articleHref(selected, section === 'all' ? 'all' : sectionFor(selected), time) : sectionHref('all')
  }

  function openEntry(id: string, time: number | null = at) {
    const selected = view?.entries.find((entry) => entry.id === id)
    if (selected) openArticle(selected, section === 'all' ? 'all' : sectionFor(selected), time)
  }

  function beginEdit(edit: WikiEdit) {
    setNotice('')
    setSaveError('')
    focusContent.current = true
    setEditing(edit)
  }

  function changePinEditing(active: boolean) {
    if (pinGuard.current === active) return
    pinGuard.current = active
    setPinEditing(active)
    if (active) {
      // Keep a Back press in the current document even when the map was opened by a full page load.
      window.history.pushState({ cgsPinEdit: true }, '', window.location.href)
    } else {
      setSaveError('')
      if (window.history.state?.cgsPinEdit) window.history.back()
    }
  }

  function stopSave(pending: WikiAttempt, reason: WikiSaveStop) {
    if (!rememberAttempt({ ...pending, stop: reason })) setSaveStorage('previous')
    setValidationProgress(null)
    setWorkStatus(undefined)
    setNotice('')
    if (reason.state === 'stale') setStale(true)
  }

  function finishSave(pending: WikiAttempt, saved: WikiSaveReceipt) {
    setValidationProgress(null)
    setWorkStatus(undefined)
    clearAttempt()
    setEditing(null)
    changePinEditing(false)
    focusContent.current = true
    const command = pending.command
    if (command.op === 'create_image_map' || command.op === 'attach_map_image') {
      navigate({ at: null, entryId: saved.record_id, section: 'maps', viewAs: '' })
    } else if (command.op === 'create_entry') {
      const created: WikiEntry = {
        id: saved.record_id, name: command.name, kind: command.kind, catalog_type: command.catalog_type,
      }
      const from = pending.location.section
      const destination = !from || from === 'overview' || from === 'all' ? 'all'
        : from === 'items' && created.kind === 'item' ? 'items' : sectionFor(created)
      navigate({
        ...pending.location, entryId: created.id, section: destination, eventId: '',
        at: command.initial_at ?? null, history: false,
      })
    } else {
      const savedTime = command.op === 'change_belief' ? command.from_tick : pending.location.at ?? timeOfChange(command)
      const focusEvent = pending.location.section === 'timeline' && (
        command.op === 'record_event' || command.op === 'record_event_group' || command.op === 'edit_event'
        || command.op === 'organize_event' || command.op === 'correct_event_date'
      )
      const reportEvent = command.op === 'record_event_report' || command.op === 'correct_event_report' ? command.event_id : ''
      const history = pending.location.history || command.op === 'record_claim' || command.op === 'correct_claim'
      navigate({ ...pending.location, at: savedTime, history, eventId: focusEvent ? saved.record_id : reportEvent || pending.location.eventId })
    }
    setNotice(command.op === 'rebuild_analysis_indexes' ? 'Rule checking setup updated.' : 'Wiki change saved.')
    setRefresh((previous) => previous + 1)
  }

  async function send(pending: WikiAttempt) {
    if (sending.current) return
    if (!rememberAttempt(pending)) {
      setSaveStorage(attempt?.key !== pending.key || saveStorage === 'unsent' ? 'unsent' : 'previous')
      setNotice('')
      setSaveError('')
      return
    }
    sending.current = true
    setSaveStorage(null)
    setSaving(true)
    setSaveError('')
    setNotice('')
    try {
      const saved = await saveWikiChange(worldId, pending, account.csrf_token)
      if (saved.pending) {
        if (pending.stop?.receiptPending) {
          setSaveError('The save receipt is still being finalized. Check it again to confirm the outcome.')
          return
        }
        const checks = saved.pending.checks ?? saved.pending.processed
        const publication = saved.pending.validation_complete ? saved.pending.publication?.prepared ?? 0 : undefined
        const acknowledged = { ...pending, stop: undefined, validation: {
          processed: saved.pending.processed, checks, publication, workId: saved.pending.id, receiptId: saved.receipt_id,
        } }
        if (!rememberAttempt(acknowledged)) setSaveStorage('previous')
        setValidationProgress(saved.pending.processed)
        setNotice(pending.command.op === 'rebuild_analysis_indexes'
          ? `Rule checking setup pending · ${saved.pending.processed} contexts indexed. Authored records are unchanged.${saved.pending.outstanding ? ' ' + saved.pending.outstanding : ''}`
          : publication === undefined
          ? `Validation pending · ${saved.pending.processed} contexts checked${checks !== saved.pending.processed ? ` · ${checks} checking steps finished` : ''}. This proposed change has not been saved to canon.${saved.pending.outstanding ? ' ' + saved.pending.outstanding : ''}`
          : `Validation complete · preparing saved results · ${publication} items ready. The proposed change is outside canon.${saved.pending.outstanding ? ' ' + saved.pending.outstanding : ''}`)
        return
      }
      finishSave(pending, saved)
    } catch (error) {
      if (onAuthError(error)) return
      if (error instanceof ApiError && ['PUBLICATION_AUTHORIZATION_CHANGED', 'PUBLICATION_AUTHORIZATION_UNVERIFIED'].includes(error.code)) {
        stopSave(pending, { state: 'stale',
          message: 'Publication authorization could not be confirmed. When access is available, review the submitted draft and submit it again.' })
      } else if (error instanceof ApiError && error.code === 'VALIDATION_LEASE_CHANGED') {
        setSaveError('The validation lease changed. Retry the same save to recover its current progress.')
      } else if (error instanceof ApiError && (
        pending.command.op === 'create_image_map' || (pending.command.op === 'create_entry' && pending.command.kind === 'map')
      ) && error.fieldErrors.some(field => field.code === 'RULE_REQUIREMENT_FAILED')) {
        stopSave(pending, {
          state: 'failed', requirementFailed: true,
          message: error.fieldErrors.map(field => field.message).join(' '),
        })
      } else if (error instanceof ApiError && (pending.validation?.workId || pending.retainedDraft) &&
          (error.status === 422 || ['STALE_VALIDATION_WORK', 'STALE_WIKI'].includes(error.code) ||
            error.status === 403 || error.status === 404)) {
        const sourceChanged = ['STALE_VALIDATION_WORK', 'STALE_WIKI'].includes(error.code)
        stopSave(pending, {
          state: sourceChanged ? 'stale' : error.status === 422 ? 'failed' : 'unavailable',
          message: error.fieldErrors.map(field => field.message).join(' ') || (
            sourceChanged ? 'The Wiki changed during validation. Your submitted draft was retained.'
            : error.status === 422 ? 'Validation rejected this save. Review the submitted draft before trying again.'
            : unavailableSaveStatus.message),
          related: error.fieldErrors.find(field => field.related_record?.kind === 'history_boundary')?.related_record,
        })
        if (error.status === 403 || error.status === 404) setRefresh(previous => previous + 1)
      } else if (error instanceof ApiError && error.status < 500) {
        setValidationProgress(null)
        clearAttempt()
        if (error.status === 404 || error.status === 403) {
          setEditing(null)
          changePinEditing(false)
          setResult(null)
          setRefresh((previous) => previous + 1)
        } else if (error.code === 'STALE_WIKI') {
          setStale(true)
          setSaveError('The Wiki changed in another tab. Reload and review the latest records before retrying this edit.')
        } else if (error.code === 'STALE_DISCOVERY_WORK') {
          setSaveError('The source changed. Choose “Start new analysis from current source” to check this event again.')
        } else if (error.code === 'STALE_ANALYSIS_WORK') {
          setSaveError('This setup source or work lease changed. Reload current progress and restart the rebuild if its source is stale.')
        } else if (error.code === 'STALE_VALIDATION_WORK') {
          setStale(true)
          setSaveError('The validation source changed. Reload the current Wiki and review the proposed edit before submitting it again.')
        } else {
          setSaveError(error.fieldErrors.map((item) => item.message).join(' ') || 'CGS couldn’t save this change.')
          const related = error.fieldErrors.find(item => item.related_record?.kind === 'history_boundary')?.related_record
          setEndingReview(related)
        }
      } else {
        setSaveError('CGS couldn’t confirm the save. Retry to recover the same request.')
      }
    } finally {
      sending.current = false
      setSaving(false)
    }
  }

  useEffect(() => {
    const pending = attempt
    const workId = pending?.validation?.workId
    if (!pending || !workId || pending.stop || saving || !view?.can_edit) return
    const controller = new AbortController()
    let timer: number | undefined
    async function poll(current: WikiAttempt, id: string) {
      try {
        const work = await getWikiWork(worldId, id, controller.signal)
        if (controller.signal.aborted || sending.current) return
        const decision = interpretSaveWork(work, {
          expectedReceipt: current.validation?.receiptId,
          usesBatchReceipts: current.command.op === 'rebuild_analysis_indexes',
        })
        if (decision.kind === 'committed') {
          finishSave(current, decision.receipt)
          return
        }
        if (decision.kind === 'stopped') {
          stopSave(current, decision.stop)
          return
        }
        setWorkStatus({ id, canContinue: decision.canContinue, notice: decision.notice })
      } catch (error) {
        if (controller.signal.aborted || onAuthError(error)) return
        if (error instanceof ApiError && error.status < 500) {
          stopSave(current, unavailableSaveStatus)
          if (error.status === 403 || error.status === 404) setRefresh(previous => previous + 1)
          return
        }
      }
      timer = window.setTimeout(() => void poll(current, id), 2000)
    }
    void poll(pending, workId)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [attempt, saving, worldId, onAuthError, view?.can_edit])

  function save(command: WikiCommand) {
    if (!canBuild || view?.edit_counter === undefined || activeAttempt || saving || stale) return
    void send({ command, edit: view.edit_counter, key: crypto.randomUUID(), location: { ...location, section } })
  }

  function submitReviewedDraft() {
    if (!canSubmitReviewedDraft || !attempt || saving || view?.edit_counter === undefined) return
    void send({ command: attempt.command, edit: view.edit_counter, key: crypto.randomUUID(),
      location: attempt.location, retainedDraft: true })
  }

  async function refreshDraftSource() {
    if (saving || !stale) return
    const controller = new AbortController()
    draftRefresh.current = controller
    setSaving(true)
    try {
      const latest = await getWiki(worldId, { at, viewAs, entryId, section: timeline ? 'timeline' : undefined }, controller.signal)
      if (controller.signal.aborted) return
      if (!latest.can_edit || latest.viewpoint || latest.edit_counter === undefined) {
        setSaveError('The current Wiki cannot be edited. No draft changes were saved.')
        return
      }
      // Keep the editor mounted and its original supersedes ID intact. The
      // revision writer still rejects a concurrently replaced definition.
      setResult({ key, view: latest })
      setStale(false)
      setSaveError('')
      setNotice(stop?.state === 'stale'
        ? 'Wiki refreshed. Review the submitted draft before submitting it again.'
        : 'Draft retained. Review the latest Wiki and preview again before saving. The save will recheck the current rules.')
    } catch (error) {
      if (!controller.signal.aborted && !onAuthError(error)) setSaveError('Could not refresh the Wiki. Your draft is still here.')
    } finally {
      if (draftRefresh.current === controller) setSaving(false)
    }
  }

  function showOverview() {
    navigate({ ...location, at: null, viewAs: '', history: false, historyPanel: undefined })
  }

  const actions = {
    onSave: save,
    busy: Boolean(activeAttempt || saving || stale),
    onCancel: () => { setEditing(null); changePinEditing(false); setSaveError(''); setStale(false); focusContent.current = true },
  }
  const catalogActions = canBuild && <div className="form-actions wiki-catalog-actions">
    {!editing && <label className="field">World rule policy<select value={view?.rule_policy ?? 'flag'} disabled={navigationLocked}
      onChange={event => save({ op: 'set_rule_policy', policy: event.currentTarget.value as 'strict' | 'flag' })}>
      <option value="flag">Save and flag</option><option value="strict">Block contradictions</option>
    </select></label>}
    {section === 'maps' && <button className="button primary" type="button" disabled={navigationLocked}
      onClick={() => beginEdit({ kind: 'map-image' })}>New map</button>}
    {directory?.create?.map(({ type, label }, index) => <button key={type}
      className={index === 0 && section !== 'maps' && !directory.chooser ? 'button primary' : 'button secondary'}
      type="button" disabled={navigationLocked}
      onClick={() => beginEdit({ kind: 'create', fixedTemplate: type })}>{label}</button>)}
    {directory?.chooser && <button className="button primary" type="button" disabled={navigationLocked}
      onClick={() => beginEdit({ kind: 'create', chooser: directory.chooser })}>{directory.chooser.label}</button>}
    {section === 'all' && <button className="button secondary" type="button" disabled={navigationLocked}
      onClick={() => beginEdit({ kind: 'create' })}>Create article</button>}
  </div>

  return (
    <>
      {!view && <a className="back-link" href={'/worlds/' + worldId + '/'}>← Back to world</a>}
      {!view && !failure && <p className="muted" role="status">Loading Wiki…</p>}
      {failure && (
        <section className="error-state">
          <h1>{failure === 'unavailable' ? 'Wiki unavailable'
            : failure === 'reader' ? 'Wiki reader update required' : 'Couldn’t load the Wiki'}</h1>
          {failure === 'reader' && <p>Reopen the Wiki with the current app to read its saved history.</p>}
          <button className="button secondary" type="button" onClick={() => {
            if (failure === 'reader') { window.location.reload(); return }
            if (failure === 'unavailable') navigate({ at: null, viewAs: '', entryId: '' })
            setRefresh((previous) => previous + 1)
          }}>{failure === 'unavailable' ? 'Open Wiki home' : failure === 'reader' ? 'Reload Wiki' : 'Try again'}</button>
        </section>
      )}
      {view && (
        <div className="wiki-workspace">
          <header className="wiki-workspace-header">
            <div className="wiki-world-title">
              <WorkspaceLink href={'/worlds/' + worldId + '/'} disabled={navigationLocked}>← Back to world</WorkspaceLink>
              <p>{view.world_name}</p>
            </div>
            {view.can_edit && !view.viewpoint && <WikiSearch worldId={worldId} revision={refresh} disabled={navigationLocked} onAuthError={onAuthError}
              previous={returnToSearch} onRemember={setReturnToSearch}
              hrefFor={(entry) => articleHref(entry, sectionFor(entry), at)} onOpen={(entry) => openArticle(entry, sectionFor(entry), at)} />}
            <div className="form-actions wiki-workspace-actions">
              {view.can_edit && <div className="wiki-mode" role="group" aria-label="Wiki mode">
                <button className="button secondary" type="button" aria-pressed={!buildMode} disabled={navigationLocked}
                  onClick={() => setBuildMode(wikiMode(modeKey, false))}>Read</button>
                <button className="button secondary" type="button" aria-pressed={buildMode} disabled={navigationLocked}
                  onClick={() => setBuildMode(wikiMode(modeKey, true))}>Build</button>
              </div>}
              {canBuild && <button className="button primary" type="button" disabled={navigationLocked}
                onClick={() => beginEdit({ kind: 'create' })}>New entry</button>}
              {canBuild && !navigationLocked && <a className="button secondary" href={'/authoring/?' + new URLSearchParams({
                world: worldId, ...(entryId ? { entry: entryId } : location.eventId ? { event: location.eventId } : {}),
              }).toString()}>Add from ideas</a>}
              {view.viewpoint && <button className="button secondary" type="button" onClick={showOverview}>Exit character view</button>}
            </div>
          </header>
          {view.viewpoint && <p className="notice wiki-message">Viewing as {view.viewpoint.name} at time {view.at}.</p>}
          {pinEditing && <p className="notice wiki-message" role="status">Save or cancel the pin to leave this map.</p>}
          {notice && <p className={'notice wiki-message' + (validationProgress === null ? ' success' : '')} role="status">{notice}</p>}
          {saveError && <p className="error-message wiki-message" role="alert">{saveError}</p>}
          {saveStorage && <p className="error-message wiki-message" role="alert">{saveStorage === 'unsent'
            ? 'The draft is unsent because CGS could not store its retry information. Keep this page open and retry when browser storage is available.'
            : 'CGS could not store the latest save information. Keep this page open to retain the current draft and status.'}</p>}
          {endingSource && <p className="wiki-message"><a className="wiki-reference" target="_blank" rel="noreferrer"
            href={wikiHref(worldId, { at: null, viewAs: '', entryId: endingSource.entry_id, history: true }) + '#wiki-boundary-' + endingSource.id}>
            Review the exact ending in subject History (opens in a new tab)</a></p>}
          {attempt && stop && !saving && <div className="wiki-message">
            <p className={stop.state === 'published' ? 'notice' : 'error-message'} role={stop.state === 'published' ? 'status' : 'alert'}>
              {stop.message}
            </p>
            {stop.state !== 'published' && <>
              <p>Your draft is available for review.</p>
              <details><summary>Submitted draft details</summary>
                <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(attempt.command, null, 2)}</pre>
              </details>
            </>}
            <div className="form-actions">
              {(stop.state === 'published' || stop.receiptPending) &&
                <button className="button primary" type="button" onClick={() => void send(attempt)}>Check save receipt</button>}
              {canSubmitReviewedDraft &&
                <button className="button primary" type="button" onClick={submitReviewedDraft}>Submit reviewed draft</button>}
              {stop.state === 'unavailable' && <button className="button secondary" type="button"
                onClick={() => rememberAttempt({ ...attempt, stop: undefined })}>Check save status</button>}
              {stop.state === 'failed' && stop.requirementFailed && view.can_edit && !stale &&
                (attempt.command.op === 'create_image_map' || (attempt.command.op === 'create_entry' && attempt.command.kind === 'map')) &&
                attempt.command.policy !== 'flag' && <button className="button secondary" type="button" onClick={() => {
                  const command = attempt.command
                  if (command.op === 'create_entry' || command.op === 'create_image_map') {
                    void send({ command: { ...command, policy: 'flag' }, edit: attempt.edit, location: attempt.location,
                      key: crypto.randomUUID() })
                  }
                }}>Save this map with a flag</button>}
              <button className="button secondary" type="button" onClick={() => {
                clearAttempt()
                setStale(false)
                setSaveError('')
              }}>{stop.state === 'published' ? 'Dismiss receipt notice' : 'Discard submitted draft'}</button>
            </div>
          </div>}
          {attempt && !stop && view.can_edit && !saving && (
            <div className="wiki-message form-actions">
              {!saveError && !saveStorage && validationProgress === null && <p className="notice">A previous save is unconfirmed.</p>}
              {!notice && validationProgress !== null && <p className="notice">{attempt.command.op === 'rebuild_analysis_indexes'
                ? `Rule checking setup pending · ${validationProgress} contexts indexed. Authored records are unchanged.`
                : attempt.validation?.publication !== undefined
                ? `Validation complete · preparing saved results · ${attempt.validation.publication} items ready. The proposed change is outside canon.`
                : `Validation pending · ${validationProgress} contexts checked${attempt.validation?.checks !== undefined && attempt.validation.checks !== validationProgress ? ` · ${attempt.validation.checks} checking steps finished` : ''}. The proposed change is outside canon.`}</p>}
              {workStatus?.id === attempt.validation?.workId && workStatus?.notice && <p role="status">{workStatus.notice}</p>}
              <button className="button primary" type="button"
                disabled={workStatus?.id === attempt.validation?.workId && workStatus?.canContinue === false}
                onClick={() => void send(attempt)}>{validationProgress === null ? 'Retry save' : 'Continue validation'}</button>
              {saveStorage === 'unsent' && <button className="button secondary" type="button" onClick={clearAttempt}>Return to draft</button>}
            </div>
          )}
          {stale && (stop?.state === 'stale' || editing?.kind === 'activation-rule' || editing?.kind === 'operational-rule') &&
            <button className="button primary wiki-message" type="button" disabled={saving} onClick={refreshDraftSource}>
              Refresh and keep draft
            </button>}
          {stale && (
            <button className="button secondary wiki-message" type="button" disabled={saving} onClick={() => {
              if (stop) clearAttempt()
              actions.onCancel()
              setRefresh((previous) => previous + 1)
            }}>Reload and discard edit</button>
          )}
          <div className="wiki-workspace-body">
            <WikiNavigation section={section} disabled={navigationLocked} hrefFor={sectionHref} onSelect={selectSection} />
            <div className="wiki-workspace-content" tabIndex={-1} ref={content} aria-label="Wiki content">
              {section === 'definitions' && !activeArticle && canBuild && !editing && view.analysis_indexes &&
                <WikiCheckingIndex status={view.analysis_indexes} disabled={navigationLocked} onSave={actions.onSave} />}
              {editing?.kind === 'map-image' ? (
                <div className="wiki-article">
                  <WikiMapImageForm {...actions} map={editing.map} worldId={worldId} token={account.csrf_token}
                    onAuthError={onAuthError} />
                </div>
              ) : editing?.kind === 'create' ? (
                <div className="wiki-article">
                  <WikiEntryForm {...actions} fixedTemplate={editing.fixedTemplate} chooser={editing.chooser} ownerId={editing.ownerId}
                    entries={view.entries} fields={view.fields} />
                </div>
              ) : editing?.kind === 'world-introduction' ? (
                <div className="wiki-article">
                  <WikiIntroductionForm {...actions} home={view.world_home} entries={view.entries} coverIds={view.home_cover_ids ?? []} />
                </div>
              ) : section === 'overview' ? (
                <WikiHome worldId={worldId} worldName={view.world_name} home={view.world_home} entries={view.entries}
                  canCreate={canBuild} disabled={navigationLocked}
                  sectionHref={sectionHref} entryHref={(entry) => articleHref(entry, sectionFor(entry))} onSelect={selectSection}
                  onEntry={(entry) => openArticle(entry, sectionFor(entry))}
                  actions={canBuild && <button className="button secondary" type="button" disabled={navigationLocked}
                    onClick={() => beginEdit({ kind: 'world-introduction' })}>Edit world home</button>} />
              ) : timeline ? (
                <div className="wiki-article">
                  {!editing && <h1 className="wiki-page-title">Timeline</h1>}
                  {!editing && canBuild && <div className="form-actions wiki-section-actions">
                    <button className="button primary" type="button" disabled={navigationLocked}
                      onClick={() => beginEdit({ kind: 'new-event' })}>New event</button>
                    <button className="button secondary" type="button" disabled={navigationLocked}
                      onClick={() => beginEdit({ kind: 'new-group' })}>New group</button>
                    <button className="button secondary" type="button" disabled={navigationLocked}
                      onClick={() => beginEdit({ kind: 'calendar' })}>Calendar settings</button>
                  </div>}
                  {!editing && <details className="wiki-timeline-view" open={at !== null ? true : undefined}>
                    <summary>State and viewpoint</summary>
                    <WikiHistoryControls timeline location={location} entries={view.entries} viewpoint={view.viewpoint}
                      disabled={navigationLocked} onChange={(time, observer) => navigate({
                        ...location, at: time, viewAs: observer, eventId: observer ? '' : location.eventId,
                      })} />
                  </details>}
                  {editing?.kind === 'calendar' && <WikiCalendarForm {...actions} daysPerYear={view.days_per_year ?? null} />}
                  {editing?.kind === 'rule-review' && <RuleDiscoveryReview {...actions} event={editing.event} candidate={editing.candidate} entries={view.entries} />}
                  {(editing?.kind === 'new-event' || (editing?.kind === 'edit-event' && editing.event.node_kind !== 'group')) && (
                    <WikiEventForm {...actions} worldId={worldId} fields={view.fields} entries={view.entries} ruleOptions={view.operational_rules?.filter(rule => ['compliance', 'feasibility'].includes(rule.definition.purpose))}
                      at={editing.kind === 'edit-event' ? view.at : null} events={view.timeline}
                      event={editing.kind === 'edit-event' ? editing.event : undefined}
                      parents={view.timeline?.filter((event) => event.node_kind === 'group')}
                      parentId={editing.kind === 'new-event' ? editing.parentId : undefined}
                      action={editing.kind === 'new-event' && editing.action} />
                  )}
                  {(editing?.kind === 'new-group' || (editing?.kind === 'edit-event' && editing.event.node_kind === 'group')) && (
                    <WikiGroupForm {...actions} worldId={worldId} fields={view.fields}
                      at={editing.kind === 'edit-event' ? view.at : null} entries={view.entries} events={view.timeline ?? []}
                      parentId={editing.kind === 'new-group' ? editing.parentId : undefined}
                      event={editing.kind === 'edit-event' ? editing.event : undefined} />
                  )}
                  {editing?.kind === 'organize' && <WikiOrganizeForm {...actions} event={editing.event} events={view.timeline ?? []} />}
                  {editing?.kind === 'correct-date' && <WikiEvidenceForm {...actions} edit={editing} entries={view.entries} at={view.at} />}
                  {editing?.kind === 'event-report' && <WikiEventReportForm {...actions}
                    event={editing.event} report={editing.report} entries={view.entries} at={view.at} />}
                  {!editing && (view.viewpoint ? <CharacterEventReports reports={view.event_reports ?? []}
                    entries={view.entries} at={view.at} entryHref={entryHref} onOpen={navigationLocked ? undefined : openEntry} /> : (
                    <WikiTimeline worldId={worldId} events={view.timeline ?? []} entries={view.entries} fields={view.fields} reports={view.event_reports}
                      historyPanel={!view.viewpoint ? event =>
                        <>{view.can_edit && !navigationLocked && event.node_kind === 'occurrence' &&
                          <AuthoringOrigins key={'origin:' + event.id + ':' + refresh} worldId={worldId} kind="event" id={event.id} onAuthError={onAuthError} />}
                        {view.edit_counter !== undefined && view.history_authoring && <>{view.continuity_authoring && <ContinuityAtEvent key={'identity:' + event.id + ':' + view.edit_counter}
                          view={view} event={event} {...actions} busy={!canBuild || navigationLocked} />}
                        <CanonicalHistoryPanel key={event.id + ':' + view.edit_counter} worldId={worldId} accountId={account.account_id}
                          token={account.csrf_token} sourceEdit={view.edit_counter!} entries={view.entries} fields={view.fields}
                          event={event} events={view.timeline} policy={view.rule_policy ?? 'flag'} busy={navigationLocked}
                          onSave={canBuild ? save : undefined} /></>}</> : undefined}
                      entryHref={entryHref}
                      eventTime={eventTime} onEventTimeChange={setEventTime}
                      currentEvent={location.eventId} onEdit={canBuild && !navigationLocked ? beginEdit : undefined}
                      onRuleReview={canBuild && !navigationLocked ? ((event, candidate) => beginEdit({ kind: 'rule-review', event, candidate })) : undefined}
                      onFocus={(eventId) => navigate({ ...location, eventId })}
                      onOpen={navigationLocked ? undefined : openEntry} />
                  ))}
                </div>
              ) : (
                <>
                  {editing?.kind === 'operational-rule' && view.edit_counter !== undefined &&
                    <DraftPreview onStale={staleDraft} worldId={worldId} token={account.csrf_token} edit={view.edit_counter} entries={view.entries} fields={view.fields} at={view.at}>
                      {onDraft => <OperationalRuleForm {...actions} onDraft={onDraft}
                        unitWorkspace={view.edit_counter === undefined ? undefined : { worldId, sourceEdit: view.edit_counter }}
                        entries={view.entries} fields={view.fields} entry={activeArticle?.entry} revision={editing.revision} at={view.at} />}
                    </DraftPreview>}
                  {editing?.kind === 'authority-definition' && view.edit_counter !== undefined && <AuthorityEditor {...actions}
                    worldId={worldId} sourceEdit={view.edit_counter} entries={view.entries} fields={view.fields} entry={activeArticle?.entry}
                    enactmentEnabled={view.authority_enactment_authoring} worldLawEnabled={view.world_law_authoring}
                    revision={editing.revision} instrument={editing.instrument} at={view.at} />}
                  {editing?.kind === 'authority-preview' && view.edit_counter !== undefined && <AuthorityPreview {...actions}
                    worldId={worldId} token={account.csrf_token} edit={view.edit_counter} entries={view.entries} revision={editing.revision} at={view.at} canSave={canBuild} />}
                  {editing?.kind === 'operational-preview' && view.edit_counter !== undefined && <OperationalPreview {...actions}
                    canSave={canBuild}
                    revision={editing.revision} entries={view.entries} worldId={worldId} token={account.csrf_token}
                    edit={view.edit_counter} at={view.at} />}
                  {editing?.kind === 'operational-repair' && view.edit_counter !== undefined && <OperationalRepairReview {...actions}
                    key={editing.finding.id + ':' + view.edit_counter} canSave={canBuild} finding={editing.finding} entries={view.entries}
                    worldId={worldId} token={account.csrf_token} edit={view.edit_counter} entryHref={entryHref} />}
                  {editing?.kind === 'discovery-scope' && <DiscoveryScopeForm {...actions} rule={editing.rule} scope={editing.scope} direct={editing.direct}
                    policy={view.rule_policy} entries={view.entries} fields={view.fields} at={view.at} />}
                  {editing?.kind === 'rule-review' && <RuleDiscoveryReview {...actions} event={editing.event} candidate={editing.candidate} entries={view.entries} />}
                  {editing?.kind === 'library-definition' && activeArticle && <LibraryDefinitionForm {...actions}
                    entry={activeArticle.entry} purpose={editing.purpose} revision={editing.revision}
                    entries={view.entries} library={view.shared_library ?? []} at={view.at} propertyPolicies={view.property_policy_authoring}
                    responseModels={view.response_model_authoring} />}
                  {editing?.kind === 'property-value' && activeArticle && <PropertyValueForm {...actions}
                    entry={activeArticle.entry} record={editing.record} entries={view.entries} library={view.shared_library ?? []} at={view.at} />}
                  {editing?.kind === 'property-modifier' && activeArticle && <PropertyModifierForm {...actions}
                    entry={activeArticle.entry} record={editing.record} entries={view.entries} library={view.shared_library ?? []} at={view.at}
                    supportEnabled={view.modifier_support_authoring} />}
                  {editing?.kind === 'shared-preview' && view.edit_counter !== undefined && <SharedResponsePreview {...actions}
                    canSave={canBuild}
                    emission={editing.emission} worldId={worldId} accountId={account.account_id} token={account.csrf_token} edit={view.edit_counter}
                    entries={view.entries} at={view.at} href={entryHref} />}
                  {activeArticle && (
                    <div className="wiki-article">
                      {editing && isLayoutEdit(editing) && activeArticle?.layout && <WikiLayoutForm {...actions} edit={editing}
                        entry={activeArticle.entry} layout={activeArticle.layout} entries={view.entries} at={view.at} />}
                      {editing?.kind === 'acquisition-rule' && activeArticle &&
                        <AcquisitionRuleForm {...actions} ability={activeArticle.entry} entries={view.entries}
                          at={view.at} revision={editing.revision} purpose={editing.purpose} />}
                      <RouteChoices.Provider value={activeArticle?.route_choices}>
                      <StatusSupportEnabled.Provider value={Boolean(view.modifier_support_authoring)}>
                      {editing?.kind === 'activation-rule' && activeArticle && view.edit_counter !== undefined &&
                        <DraftPreview onStale={staleDraft} worldId={worldId} token={account.csrf_token} edit={view.edit_counter} entries={view.entries} fields={view.fields} at={view.at}>
                          {onDraft => <ActivationRuleForm {...actions} onDraft={onDraft} ability={activeArticle.entry} entries={view.entries} fields={view.fields} at={view.at} revision={editing.revision} mechanisms={mechanismChoices(view)} />}
                        </DraftPreview>}
                      {editing?.kind === 'mechanism-definition' && activeArticle &&
                        <ComposedActivationForm {...actions} purpose="mechanism" ability={activeArticle.entry} entries={view.entries} fields={view.fields} at={view.at} revision={editing.revision} mechanisms={mechanismChoices(view)} />}
                      </StatusSupportEnabled.Provider>
                      </RouteChoices.Provider>
                      {editing?.kind === 'mechanism-preview' && view.edit_counter !== undefined &&
                        <ActivationPreview recent={activeArticle?.recent_proposals} revision={editing.revision} worldId={worldId} token={account.csrf_token}
                          edit={view.edit_counter} entries={view.entries} fields={view.fields} at={view.at} onCancel={actions.onCancel} />}
                      {editing?.kind === 'activation-preview' && view.edit_counter !== undefined &&
                        <ActivationPreview recent={activeArticle?.recent_proposals} revision={editing.revision} worldId={worldId} token={account.csrf_token}
                          edit={view.edit_counter} entries={view.entries} fields={view.fields} at={view.at} onCancel={actions.onCancel} />}
                      {editing?.kind === 'grant-repairs' && view.edit_counter !== undefined &&
                        <GrantRepairReview key={[worldId, editing.evaluation.id, editing.initialGoal].join('.')} initialGoal={editing.initialGoal} {...actions} canSave={canBuild} evaluation={editing.evaluation} worldId={worldId} entries={view.entries}
                          token={account.csrf_token} baseEdit={view.edit_counter} at={view.at} holderId={editing.holder} retention={editing.retention} onClose={actions.onCancel} />}
                      {editing && !isLayoutEdit(editing) && editing.kind !== 'new-event' && editing.kind !== 'new-group'
                        && editing.kind !== 'acquisition-rule' && editing.kind !== 'activation-rule'
                        && editing.kind !== 'mechanism-definition' && editing.kind !== 'mechanism-preview'
                        && editing.kind !== 'activation-preview' && editing.kind !== 'grant-repairs'
                        && editing.kind !== 'operational-rule' && editing.kind !== 'operational-preview' && editing.kind !== 'operational-repair'
                        && editing.kind !== 'authority-definition' && editing.kind !== 'authority-preview'
                        && editing.kind !== 'library-definition' && editing.kind !== 'property-value' && editing.kind !== 'property-modifier' && editing.kind !== 'shared-preview'
                        && editing.kind !== 'discovery-scope' && editing.kind !== 'rule-review'
                        && editing.kind !== 'organize' && editing.kind !== 'calendar' && activeArticle && (
                        <WikiEditForm edit={editing} {...actions} worldId={worldId} entry={activeArticle.entry} fields={view.fields}
                          ruleOptions={view.operational_rules?.filter(rule => ['compliance', 'feasibility'].includes(rule.definition.purpose))}
                          entries={view.entries} at={view.at} overview={activeArticle.overview} sections={activeArticle.sections}
                          observations={activeArticle.observations} propositions={activeArticle.propositions} relatedEvents={activeArticle.events} />
                      )}
                      {!editing && activeArticle && (
                        <Article article={activeArticle} onEdit={canBuild ? beginEdit : undefined} onPreview={canAnalyze ? beginEdit : undefined}
                          authoringOrigins={view.can_edit && !view.viewpoint && !navigationLocked && <AuthoringOrigins
                            key={'origin:' + activeArticle.entry.id + ':' + refresh} worldId={worldId} kind="entry" id={activeArticle.entry.id} onAuthError={onAuthError} />}
                          canonicalPanel={!view.viewpoint && showingHistory && view.edit_counter !== undefined && <>
                            {['resource', 'trait'].includes(activeArticle.entry.kind) && <UnitHistoryPanel
                              key={activeArticle.entry.id + ':' + view.edit_counter} workspace={{ worldId, sourceEdit: view.edit_counter }}
                              entry={activeArticle.entry} entries={view.entries} events={activeArticle.events ?? []}
                              onSave={canBuild ? save : undefined} busy={navigationLocked} />}
                            <SignalHistory key={'signal/' + activeArticle.entry.id + '/' + view.edit_counter + '/' + view.at}
                              article={activeArticle} entries={view.entries} fields={view.fields} at={view.at} href={entryHref}
                              busy={navigationLocked} onSave={canBuild ? save : undefined} />
                            {view.at !== null && <PositionHistory key={[activeArticle.entry.id, view.at, view.edit_counter].join('/')}
                              article={activeArticle} at={view.at} entries={view.entries} href={entryHref}
                              busy={navigationLocked} onSave={canBuild ? save : undefined} />}
                            {
                            (view.history_authoring || activeArticle.assertions?.some(row => row.history_declaration || row.applied_transition_end)) &&
                            <CanonicalHistoryPanel key={activeArticle.entry.id + ':' + view.edit_counter} worldId={worldId} accountId={account.account_id}
                              token={account.csrf_token} sourceEdit={view.edit_counter} entries={view.entries} fields={view.fields}
                              subject={activeArticle.entry} events={activeArticle.events} policy={view.rule_policy ?? 'flag'} busy={navigationLocked}
                              onSave={canBuild && view.history_authoring ? save : undefined} />}</>}
                          knowledgePanel={isWikiActor(activeArticle.entry) && (!view.viewpoint || view.viewpoint.id === activeArticle.entry.id) &&
                            <ActorKnowledge key={activeArticle.entry.id + ':' + (view.viewpoint?.id ?? 'author') + ':' + view.at + ':' + JSON.stringify(activeArticle.artifact_knowledge)} worldId={worldId} accountId={account.account_id} token={account.csrf_token}
                              article={activeArticle} entries={view.entries} fields={view.fields} at={view.at} viewpoint={view.viewpoint?.id} onSave={canBuild ? save : undefined} busy={navigationLocked}
                              authorityEnabled={view.authority_knowledge_authoring} sourceEdit={view.edit_counter}
                              propertyPolicies={view.property_policy_authoring ? view.shared_library : undefined} />}
                          breadcrumbs={<nav className="wiki-breadcrumbs" aria-label="Article location">
                            <WorkspaceLink className="wiki-reference" href={sectionHref('overview')} disabled={navigationLocked}
                              onFollow={() => selectSection('overview')}>World overview</WorkspaceLink>
                            <span aria-hidden="true">/</span>
                            <WorkspaceLink className="wiki-reference" href={sectionHref(section)} disabled={navigationLocked}
                              onFollow={() => selectSection(section)}>{directory?.label ?? 'Library'}</WorkspaceLink>
                          </nav>}
                          history={showingHistory}
                          historyPanel={location.historyPanel}
                          historyHref={(panel) => wikiHref(worldId, { ...location, section, history: true, historyPanel: panel })}
                          historyControls={<WikiHistoryControls location={location} entries={view.entries} viewpoint={view.viewpoint}
                            disabled={navigationLocked} onChange={(time, observer) => navigate({
                              ...location, section, at: time, viewAs: observer, history: true,
                              entryId: observer && activeArticle.entry.author_only ? '' : entryId,
                              historyPanel: observer ? undefined : location.historyPanel,
                            })} />}
                          onShowHistory={(panel) => navigate({ ...location, section, history: true, historyPanel: panel })}
                          onShowOverview={showOverview}
                          display={{ worldId, view, navigationLocked, openEntry, entryHref }}
                          onTimeline={(eventId) => {
                            setEventTime('')
                            navigate({ ...location, section: 'timeline', entryId: '', eventId })
                          }}
                          onCreateRelated={(fixedTemplate, ownerId) => beginEdit({ kind: 'create', fixedTemplate, ownerId })}
                          onLayoutEdit={canBuild ? beginEdit : undefined}
                          mapPanel={activeArticle.entry.kind === 'map' && <WikiMapPanel key={activeArticle.entry.id}
                            entry={activeArticle.entry} map={activeArticle.image_map} worldId={worldId} entries={view.entries}
                            busy={actions.busy} onSave={canBuild ? save : undefined}
                            onAttach={canBuild ? () => beginEdit({ kind: 'map-image', map: activeArticle.entry }) : undefined}
                            initialView={mapViews.current.get(activeArticle.entry.id)}
                            onViewChange={(mapView) => mapViews.current.set(activeArticle.entry.id, mapView)}
                            onEditing={changePinEditing} placeHref={(id) => entryHref(id, null)}
                            onOpenPlace={(id) => openEntry(id, null)} />}
                        />
                      )}
                    </div>
                  )}
                  {!editing && !activeArticle && section === 'definitions' && !view.viewpoint &&
                    <OperationalRules rules={view.operational_rules ?? []} entries={view.entries}
                      onEdit={canBuild ? revision => beginEdit({ kind: 'operational-rule', revision }) : undefined}
                      onPreview={canAnalyze && !navigationLocked ? revision => beginEdit({ kind: 'operational-preview', revision }) : undefined} />}
                  {!editing && !activeArticle && section === 'definitions' && !view.viewpoint && view.edit_counter !== undefined &&
                    <AuthorityPanel worldId={worldId} sourceEdit={view.edit_counter} entries={view.entries}
                      enactmentEnabled={view.authority_enactment_authoring} worldLawEnabled={view.world_law_authoring}
                      onEdit={canBuild && view.authority_authoring ? (instrument, revision) => beginEdit({ kind: 'authority-definition', instrument, revision }) : undefined}
                      onPreview={canAnalyze && !navigationLocked ? revision => beginEdit({ kind: 'authority-preview', revision }) : undefined} />}
                  {!editing && !activeArticle && section === 'definitions' && !view.viewpoint && view.continuity_authoring &&
                    <ContinuityBuilder key={view.edit_counter} worldId={worldId} view={view} {...actions} busy={!canBuild || navigationLocked} />}
                  {!editing && <WikiDirectory key={section} section={section} entries={view.entries} currentId={entryId}
                    disabled={navigationLocked} actions={catalogActions} hrefFor={(entry) => articleHref(entry, section)}
                    onOpen={(entry) => openArticle(entry, section)} onPlaces={() => selectSection('places')} />}
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </>
  )
}
