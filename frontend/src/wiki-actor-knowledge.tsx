import { useEffect, useRef, useState } from 'react'
import { getActorReasonPage, type ActorReasonPage } from './wiki-api'
import { ConditionalValues } from './wiki-conditional-values'
import { ActorPositionLesson } from './wiki-position-knowledge'

const moreReasons = 'More permitted reasons are available.'

function ActorReasons({ result, worldId, requestKey, children }: {
  result: WikiActorResult; worldId: string; requestKey: string
  children: (reasons: WikiActorResult['reasons']) => React.ReactNode
}) {
  const [page, setPage] = useState<ActorReasonPage>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => active.current?.abort(), [])
  async function select(number: number) {
    active.current?.abort()
    setError(false)
    if (number === 1) { setPage(undefined); setLoading(false); return }
    const controller = new AbortController()
    active.current = controller
    setLoading(true)
    try {
      const next = await getActorReasonPage(worldId, requestKey, number, controller.signal)
      if (controller.signal.aborted) return
      if (next.kind !== 'actor_reason_page' || next.version !== 1 || next.page !== number ||
          next.evidence_version !== result.context.evidence_version) throw new Error()
      setPage(next)
    } catch {
      if (!controller.signal.aborted) { setPage(undefined); setError(true) }
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }
  const current = page?.page ?? 1
  return <>
    {result.outstanding?.includes(moreReasons) && <div className="form-actions">
      <button type="button" className="button secondary" disabled={loading || current === 1}
        onClick={() => void select(current - 1)}>Previous reasons</button>
      <span role="status">{loading ? 'Loading permitted reasons…' : 'Reason page ' + current}</span>
      <button type="button" className="button secondary" disabled={loading || page?.more === false}
        onClick={() => void select(current + 1)}>Next reasons</button>
    </div>}
    {error && <p role="alert">This evidence page is unavailable. Run the knowledge check again.</p>}
    {!error && children(page?.reasons ?? result.reasons)}
  </>
}
import { getArtifactKnowledge, getKnownOccurrences, getWiki, isWikiActor, previewWikiActor, wikiHref, type WikiActorResult, type WikiArtifactKnowledge, type WikiArticle, type WikiCommand, type WikiEntry, type WikiField, type WikiKnownOccurrence, type WikiPreviewWork, type WikiRuleRevision, type WikiRuleValue } from './wiki-api'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { ActorInput, emptyActorInput, referenceDomain } from './wiki-actor-inputs'
import { assessmentExplanation, assessmentStatus, GrantAssessmentFields, type GrantLessonFields } from './wiki-grant-knowledge'
import { EffectivePropertyFields, PropertyReadingFields, type EffectivePropertyLessonFields, type PropertyLessonFields } from './wiki-property-knowledge'
import { TemporalAssessmentFields, TemporalConclusion, TemporalEvidence, type TemporalLessonFields } from './wiki-temporal-knowledge'
import { AuthorityLessonPicker, type AuthorityLessonFields } from './wiki-authority-knowledge'
import { authorityReasonLabels } from './wiki-authority-result'
import { OrderedRateCheck, UnitRateLessonPicker, type UnitRateLessonFields } from './wiki-unit-knowledge'

type ActorDraft = { selected: string; tick: string; learnedBy: string; bindings: Record<string, string>; inputs?: Record<string, WikiRuleValue>; key: string; work?: WikiPreviewWork; queryMode?: 'response' }
function queryRoles(lesson?: WikiArtifactKnowledge): Record<string, string> {
  return lesson?.purpose === 'response' && lesson.stimulus ? { receiver: 'entity', delivered: 'quantity:' + lesson.stimulus } : lesson?.roles ?? {}
}
function readDraft(key: string, article: WikiArticle): ActorDraft | undefined {
  try {
    const item = JSON.parse(sessionStorage.getItem(key) ?? 'null') as ActorDraft | null
    const id = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
    if (!item || !article.artifact_knowledge?.some(lesson => lesson.id === item.selected && !lesson.author_only)
      || !id.test(item.key) || typeof item.tick !== 'string' || typeof item.learnedBy !== 'string'
      || ![item.tick, item.learnedBy].every(value => value !== '' && Number.isSafeInteger(Number(value)) && Number(value) >= 0)
      || !item.bindings || Object.keys(item.bindings).length > 128 || !Object.values(item.bindings).every(value => typeof value === 'string' && (value === '' || id.test(value)))) return
    if (item.work && (item.work.kind !== 'actor_work' || item.work.version !== 2 || !id.test(item.work.id)
      || !Array.isArray(item.work.outstanding) || item.work.outstanding.length > 512)) item.work = undefined
    return item
  } catch { return }
}

export function ActorKnowledge({ worldId, accountId, token, article, entries, fields, at, viewpoint, onSave, busy, authorityEnabled = false, sourceEdit, propertyPolicies }: {
  worldId: string; accountId: string; token: string; article: WikiArticle; entries: WikiEntry[]; fields: WikiField[]; at: number | null;
  viewpoint?: string; onSave?: (command: WikiCommand) => void; busy: boolean
  authorityEnabled?: boolean; sourceEdit?: number; propertyPolicies?: WikiRuleRevision[]
}) {
  const [teaching, setTeaching] = useState(false), [kind, setKind] = useState<'definition_revision' | 'authority_definition' | 'quest_award' | 'grant_assessment' | 'property_value' | 'temporal_assessment' | 'effective_property_assessment' | 'unit_conversion_revision'>('definition_revision')
  const [authorityFields, setAuthorityFields] = useState<AuthorityLessonFields>()
  const [grantFields, setGrantFields] = useState<GrantLessonFields>()
  const [propertyFields, setPropertyFields] = useState<PropertyLessonFields>(), [protectedReading, setProtectedReading] = useState(false)
  const [effectiveFields, setEffectiveFields] = useState<EffectivePropertyLessonFields>()
  const [temporalFields, setTemporalFields] = useState<TemporalLessonFields>()
  const [unitRateFields, setUnitRateFields] = useState<UnitRateLessonFields>()
  const [owner, setOwner] = useState(''), [revision, setRevision] = useState(''), [award, setAward] = useState('')
  const [rules, setRules] = useState<WikiRuleRevision[]>([]), [loading, setLoading] = useState(false), [error, setError] = useState('')
  const [learned, setLearned] = useState(String(at ?? 0)), [note, setNote] = useState(''), [source, setSource] = useState(''), [privateLesson, setPrivateLesson] = useState(false)
  const storageKey = `cgs.wiki-actor-preview.${accountId}.${worldId}.${article.entry.id}.${viewpoint ?? 'author'}.${at ?? 'overview'}`
  const [draft] = useState(() => readDraft(storageKey, article))
  const [selected, setSelected] = useState(draft?.selected ?? ''), [tick, setTick] = useState(draft?.tick ?? String(at ?? 0)), [learnedBy, setLearnedBy] = useState(draft?.learnedBy ?? String(at ?? 0))
  const [bindings, setBindings] = useState<Record<string, string>>(draft?.bindings ?? {})
  const [inputs, setInputs] = useState<Record<string, WikiRuleValue>>(draft?.inputs ?? {})
  const [requestKey, setRequestKey] = useState(() => draft && !draft.work && draft.queryMode !== 'response'
    && article.artifact_knowledge?.find(item => item.id === draft.selected)?.purpose === 'response' ? crypto.randomUUID() : draft?.key ?? crypto.randomUUID())
  const preview = usePreviewWork<WikiActorResult>(worldId, draft?.work)
  function resetPreview() { preview.reset(); setRequestKey(crypto.randomUUID()) }
  useEffect(() => {
    try { sessionStorage.setItem(storageKey, JSON.stringify({ selected, tick, learnedBy, bindings, inputs, key: requestKey, work: preview.work,
      queryMode: article.artifact_knowledge?.find(item => item.id === selected)?.purpose === 'response' ? 'response' : undefined })) }
    catch { /* The server retains the captured request even if browser storage is unavailable. */ }
  }, [storageKey, selected, tick, learnedBy, bindings, inputs, requestKey, preview.work, article.artifact_knowledge])
  const [extra, setExtra] = useState<WikiArtifactKnowledge[]>([]), [more, setMore] = useState(Boolean(article.more_artifact_knowledge)), [paging, setPaging] = useState(false)
  const pageRequest = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => pageRequest.current?.abort(), [])
  const lessons = [...(article.artifact_knowledge ?? []), ...extra], lesson = lessons.find(item => item.id === selected)
  const roles = queryRoles(lesson)
  const [inputContext, setInputContext] = useState<{ at: number; entries: WikiEntry[] }>()
  const contextTime = Number(learnedBy)
  const needsOccurrence = Object.values(roles).includes('occurrence')
  const [occurrenceContext, setOccurrenceContext] = useState<{ at: number; rows: WikiKnownOccurrence[]; more: boolean; offset: number }>()
  const [occurrencePaging, setOccurrencePaging] = useState(false)
  const occurrenceRequest = useRef<AbortController | undefined>(undefined)
  const inputContextReady = (inputContext?.at === contextTime || viewpoint === article.entry.id && at === contextTime)
    && (!needsOccurrence || occurrenceContext?.at === contextTime)
  const knownInputs = inputContext?.at === contextTime ? inputContext.entries : viewpoint === article.entry.id && at === contextTime ? entries : []
  useEffect(() => {
    if (!selected || learnedBy === '' || !Number.isSafeInteger(contextTime) || contextTime < 0) return
    if (viewpoint === article.entry.id && at === contextTime) { setInputContext({ at: contextTime, entries }); return }
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void getWiki(worldId, { section: 'all', entryId: '', at: contextTime, viewAs: article.entry.id }, controller.signal)
        .then(view => { if (!controller.signal.aborted) setInputContext({ at: contextTime, entries: view.entries }) })
        .catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load known inputs.') })
    }, 200)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [selected, contextTime, worldId, article.entry.id, viewpoint, at, entries])
  useEffect(() => {
    occurrenceRequest.current?.abort()
    if (!selected || !needsOccurrence || learnedBy === '' || !Number.isSafeInteger(contextTime) || contextTime < 0) {
      setOccurrenceContext(undefined); return
    }
    const controller = new AbortController(); occurrenceRequest.current = controller
    setOccurrenceContext(undefined); setOccurrencePaging(false)
    void getKnownOccurrences(worldId, article.entry.id, contextTime, 0, controller.signal).then(page => {
      if (!controller.signal.aborted) setOccurrenceContext({ at: contextTime, rows: page.occurrences, more: page.more, offset: page.next_offset })
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load disclosed occurrences.') })
    return () => controller.abort()
  }, [selected, needsOccurrence, contextTime, learnedBy, worldId, article.entry.id])
  async function moreOccurrences() {
    if (!occurrenceContext || occurrenceContext.at !== contextTime) return
    const controller = new AbortController(); occurrenceRequest.current?.abort(); occurrenceRequest.current = controller
    setOccurrencePaging(true)
    try {
      const page = await getKnownOccurrences(worldId, article.entry.id, contextTime, occurrenceContext.offset, controller.signal)
      if (!controller.signal.aborted) setOccurrenceContext({ at: contextTime,
        rows: [...new Map([...occurrenceContext.rows, ...page.occurrences].map(item => [item.id, item])).values()], more: page.more, offset: page.next_offset })
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load more disclosed occurrences.') }
    finally { if (!controller.signal.aborted) setOccurrencePaging(false) }
  }
  async function loadMore() {
    const controller = new AbortController()
    pageRequest.current?.abort(); pageRequest.current = controller
    setPaging(true); setError('')
    try {
      const page = await getArtifactKnowledge(worldId, article.entry.id, at, viewpoint, lessons.length, controller.signal)
      if (!controller.signal.aborted) { setExtra([...extra, ...page.lessons]); setMore(page.more) }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load more lessons.') }
    finally { if (!controller.signal.aborted) setPaging(false) }
  }
  const name = (id?: string) => knownInputs.find(item => item.id === id)?.name ?? entries.find(item => item.id === id)?.name ?? 'Recorded entry'
  function valueText(value: unknown): string {
    if (!value || typeof value !== 'object') return ''
    const atom = value as WikiRuleValue
    if (atom.kind === 'quantity') return atom.decimal + ' ' + (atom.unit_label ?? (atom.unit === 'rating_level' ? 'rating levels' : knownInputs.find(item => item.id === atom.unit)?.name ?? entries.find(item => item.id === atom.unit)?.name ?? atom.unit))
    if (atom.kind === 'ref') return name(atom.ref?.id)
    if (atom.kind === 'collection') return '[' + (atom.members ?? []).map(valueText).join(', ') + ']'
    if (atom.kind === 'unknown') return 'unknown'
    return atom.value === undefined ? '' : String(atom.value)
  }
  function pairs(value?: unknown): Record<string, WikiRuleValue> {
    if (!value || typeof value !== 'object' || !('kind' in value) || value.kind !== 'collection') return {}
    const members = (value as WikiRuleValue).members ?? []
    return Object.fromEntries(members.flatMap((item, index) => index % 2 || item.kind !== 'text' || !members[index + 1] ? [] : [[String(item.value), members[index + 1]]]))
  }
  function hasQuantityRequirement(value: unknown) {
    return Boolean(value && typeof value === 'object' && 'kind' in value && value.kind === 'quantity')
  }
  const namedOutputs = pairs(preview.result?.outcome?.type === 'mechanism_outputs' ? preview.result.outcome.value
    : preview.result?.reasons.find(item => item.code === 'NAMED_OUTPUTS')?.actual)
  const reasonLabels: Record<string, string> = { ...authorityReasonLabels,
    AUTHORITY_LINEAGE_UNRESOLVED: 'The predecessor has not been taught. Its governing effect could change the conclusion.',
    AUTHORITY_LINEAGE_INVARIANT: 'The conclusion is unchanged across the compatible effects of the untaught predecessor.',
    AUTHORITY_RELATIVE_GAP_VALUE: 'The conclusion is unchanged across the compatible effects of the untaught predecessor.',
    AUTHORITY_RELATIVE_GAP_ABSENT: 'This rule is outside its effective period under the permitted timing evidence.',
    AUTHORITY_RELATIVE_GAP_CONFLICT: 'The disclosed timing reports conflict. An authority conclusion cannot be established.',
    AUTHORITY_RELATIVE_GAP_UNDETERMINED: 'The predecessor or the rule’s effective period remains unresolved from permitted evidence.',
    AUTHORITY_MIXED_WAIVER_VALUE: 'The conclusion is unchanged across the compatible waiver effects, with no unresolved amendment authority.',
    AUTHORITY_MIXED_WAIVER_ABSENT: 'This rule is outside its effective period under the permitted timing evidence.',
    AUTHORITY_MIXED_WAIVER_CONFLICT: 'The disclosed timing reports conflict. An authority conclusion cannot be established.',
    AUTHORITY_MIXED_WAIVER_UNDETERMINED: 'The untaught waiver, its amendment authority or the rule’s effective period remains unresolved from permitted evidence.',
    AUTHORITY_JOINT_WAIVER_VALUE: 'Every combination of waiver effects allowed by these lessons gives the same answer.',
    AUTHORITY_JOINT_WAIVER_ABSENT: 'The rule does not apply at this time under the disclosed evidence.',
    AUTHORITY_JOINT_WAIVER_CONFLICT: 'The disclosed timing reports conflict. The rule’s effect cannot be established.',
    AUTHORITY_JOINT_WAIVER_UNDETERMINED: 'These lessons leave the combined waiver effects, amendment authority or timing unresolved.',
    AUTHORITY_JOINT_MODIFIER_VALUE: 'The result holds across the possible effects of the disclosed rules and exceptions.',
    AUTHORITY_JOINT_MODIFIER_ABSENT: 'This rule is outside its effective period under the disclosed timing evidence.',
    AUTHORITY_JOINT_MODIFIER_CONFLICT: 'The disclosed timing reports conflict. The rule’s effect cannot be established.',
    AUTHORITY_JOINT_MODIFIER_UNDETERMINED: 'The lessons leave more than one possible effect of a waiver, replacement or priority.',
    AUTHORITY_JOURNAL_ORDER_PROVEN: 'The conclusion agrees across every governing order supported by the taught revisions.',
    AUTHORITY_JOURNAL_ORDER_OUTSIDE: 'The question is outside its effective period under the permitted history.',
    AUTHORITY_JOURNAL_ORDER_UNRESOLVED: 'The taught revisions or permitted authority evidence do not establish one conclusion.',
    LAW_CLASS_SCOPE_MATCH: 'Permitted evidence places the subject in the governing Class.',
    LAW_CLASS_SCOPE_OUTSIDE: 'Permitted evidence places the subject outside the governing Class.',
    LAW_CLASS_SCOPE_UNRESOLVED: 'The actor needs permitted evidence about membership in the governing Class.',
    LAW_SCOPE_OUTSIDE: 'The law is outside scope across the histories supported by the actor’s evidence.',
    LAW_ADOPTION_PROVEN: 'The taught issuing evidence establishes adoption of this law.',
    LAW_ADOPTION_REJECTED: 'The taught issuing evidence rules out this amendment.',
    LAW_ADOPTION_UNRESOLVED: 'The taught records leave adoption of this amendment unresolved.',
    LAW_POWER_NOT_YET_ISSUED: 'The disclosed power was issued after the authority check.',
    DISCLOSED_AWARD_MET: 'A disclosed award meets the award route.',
    GRANT_KNOWLEDGE_REQUIRED: 'No dated grant assessment has been disclosed for this holder and ability.',
    GRANT_ASSESSMENT_PASSED: 'The disclosed grant assessment permits this dated activation check.',
    GRANT_ASSESSMENT_FAILED: 'The disclosed grant assessment does not permit activation.',
    GRANT_ASSESSMENT_UNRESOLVED: 'The disclosed grant assessment is unresolved or conflicts with independent evidence.',
    ACTIVATION_READY: 'Activation can propose these changes from the captured knowledge.',
    NAMED_OUTPUTS: 'The activation exposes these named outputs.',
    AWARD_KNOWLEDGE_UNRESOLVED: 'No sufficient award knowledge is recorded.', CONDITION_MET: 'Required condition met.',
    CONDITION_UNMET: 'Required condition unmet.', INPUT_UNRESOLVED: 'Required evidence is unresolved.',
    MECHANISM_READY: 'The mechanism can propose these changes from the captured knowledge.',
    MECHANISM_KNOWLEDGE_REQUIRED: 'A required mechanism body has not been learned.', BALANCE_UNRESOLVED: 'The required resource balance is unknown.',
    OPERATION_PROPOSED: 'Proposed step. No authored state changed.', PROVISIONAL_STEP: 'Provisional preceding step; excluded from the effects bundle.',
    INSUFFICIENT_RESOURCE: 'The known resource balance is insufficient.', PAYMENT_AUTHORITY_REQUIRED: 'Payment authority is unresolved.',
    MECHANISM_INPUT_UNRESOLVED: 'A mechanism input is unresolved.', OPERATION_INPUT_UNRESOLVED: 'An operation input is unresolved.',
    UNIT_CONVERSION_APPLIED: 'Applied a taught unit conversion.',
    UNIT_CONVERSION_MISSING: 'No taught rate matches these unit versions and this context.',
    UNIT_CONVERSION_OUTSIDE: 'The taught rate is outside its effective period.',
    UNIT_CONVERSION_CONFLICT: 'More than one taught rate applies in this context.',
    UNIT_CONVERSION_UNRESOLVED: 'The taught rate cannot be established.',
    MECHANISM_OUTPUT_UNRESOLVED: 'A required named output is unresolved.', MECHANISM_PROPOSED: 'The reused mechanism produced its named outputs.',
    MECHANISM_CALCULATION_UNSUPPORTED: 'The mechanism could not complete its required calculation.',
    STAGE_CALCULATION_UNSUPPORTED: 'A stage calculation could not produce an exact supported result.',
    STAGE_PREDICATE_UNSUPPORTED: 'A stage condition could not be calculated.',
    WORKING_REFERENCE_UNRESOLVED: 'The relevant relationship history is incomplete.',
    CONDITIONAL_RESPONSE_READY: 'The taught response predicts this change for the supplied delivered amount.',
    PROPERTY_READING_REQUIRED: 'A required point property reading has not been learned.',
    PROPERTY_READING_CONFLICT: 'Permitted point readings conflict.', PROPERTY_READING_TYPE_UNRESOLVED: 'The reading and taught property unit do not agree.',
    PROPERTY_PROFILE_KNOWLEDGE_REQUIRED: 'A required property definition has not been learned.',
    PROPERTY_PROFILE_CONFLICT: 'The permitted property definitions conflict.', DELIVERY_INPUT_UNRESOLVED: 'The given delivered amount is unresolved.',
    RECEIVER_OUTSIDE_PROFILE: 'This receiver is outside the taught response property profile.',
    TEMPORAL_KNOWLEDGE_CONFLICT: 'The disclosed temporal assessments conflict for this question.' }
  useEffect(() => {
    if (!owner || !teaching || kind !== 'definition_revision') return
    const controller = new AbortController()
    setLoading(true); setError(''); setRevision(''); setRules([])
    void getWiki(worldId, { section: 'definitions', entryId: owner, at: null, viewAs: '' }, controller.signal).then(view => {
      const item = view.article
      if (!controller.signal.aborted && item) setRules([...(item.acquisition_rules ?? []), ...(item.retention_rules ?? []),
        ...(item.activation_rules ?? []), ...(item.operational_rules ?? []), ...(item.mechanism_rules ?? []), ...(item.library_definitions ?? [])])
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load definitions.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [owner, teaching, kind, worldId])
  function choose(id: string) {
    resetPreview(); setSelected(id)
    const chosen = lessons.find(item => item.id === id)
    setBindings(Object.fromEntries(Object.entries(queryRoles(chosen)).filter(([, type]) => referenceDomain(type)).map(([role, type]) =>
      [role, type.replace(/^ref:/, '') === 'character' ? article.entry.id : ''])))
    setInputs(Object.fromEntries(Object.entries(queryRoles(chosen)).filter(([, type]) => !referenceDomain(type)).map(([role, type]) => [role, emptyActorInput(type)])))
    setLearnedBy(String(Math.max(at ?? 0, chosen?.learned_at ?? 0)))
  }
  return <section className="wiki-block" aria-label="Rule and award knowledge">
    <h2>Rule, award, property and temporal knowledge</h2>
    <p className="muted">Each lesson records what was disclosed and when. Knowing an article does not teach its rules or property values.</p>
    {lessons.length ? <ul className="wiki-records">{lessons.map(item => <li className="wiki-record" key={item.id} id={'wiki-record-' + item.id}>
      <div><strong>{item.kind === 'definition_revision' ? name(item.entry) + ' · ' + item.purpose : item.kind === 'quest_award'
        ? name(item.ability) + ' · Award from ' + name(item.issuer) : item.kind === 'grant_assessment'
          ? name(item.ability) + ' · Grant assessment at time ' + item.assessment_tick : item.kind === 'property_reading'
            ? name(item.subject?.id) + ' · ' + name(item.property) + ' reading at time ' + item.about_tick : item.kind === 'effective_property_assessment'
              ? name(item.subject?.id) + ' · Effective ' + name(item.property) + ' at time ' + item.about_tick : item.kind === 'temporal_assessment'
              ? 'Temporal state assessment' : item.kind === 'unit_conversion' && item.rate
                ? item.rate.from_label + ' → ' + item.rate.to_label + ' conversion' : 'Lesson needs a compatible reader'}</strong>
        <p>Learned at time {item.learned_at}{item.author_only ? ' · Author only' : ''}</p>
        {item.learning_note && <p>{item.learning_note}</p>}
        {item.lineage && <p>Captured family revision {item.lineage.revision}{item.lineage.supersedes ? ' · Prior revision reference: ' + item.lineage.supersedes : ' · Initial recorded revision'}</p>}
        {item.learning_source_id && <p>Learning source: {name(item.learning_source_id)}</p>}
        {item.kind === 'unit_conversion' && item.rate && <>
          <p>× {item.rate.numerator}/{item.rate.denominator}
            {item.rate.position_mode === 'reviewed' ? ' · Reviewed named position' : ' · Effective from ' + item.rate.from_tick}
            {item.rate.until_tick == null ? '' : ' until ' + item.rate.until_tick}
            {item.rate.context_ids.length > 0 && ' · ' + item.rate.context_ids.map(name).join(', ')}</p>
          {item.rate.position_mode === 'reviewed' && !item.author_only && <OrderedRateCheck worldId={worldId}
            token={token} actorId={article.entry.id} rateLesson={item} lessons={lessons} initialTime={at ?? item.learned_at} />}
        </>}
        {item.kind === 'property_reading' && <p>Captured {valueText(item.value)}.</p>}
        {item.kind === 'effective_property_assessment' && <p>{item.state === 'value' ? valueText(item.value) : 'Assessment ' + item.state}</p>}
        {item.kind === 'temporal_assessment' && item.assessment && <>
          <TemporalConclusion assessment={item.assessment} entries={entries} fields={fields} />
          <p>{item.orders?.length ?? 0} ordering records and {item.coverages?.length ?? 0} coverage records disclosed.</p>
          <TemporalEvidence orders={item.orders ?? []} coverages={item.coverages ?? []} occurrences={item.occurrences ?? []}
            positions={item.positions} entries={entries} fields={fields} />
          {item.assessment.query.step_id && !item.author_only && <ActorPositionLesson worldId={worldId}
            actor={article.entry.id} learnedBy={at ?? item.learned_at} lesson={item} entries={entries} fields={fields} />}
          {item.supersedes && <p><a href={'#wiki-record-' + item.supersedes}>Replaces the earlier temporal assessment</a></p>}
        </>}
        {item.kind === 'quest_award' && item.effective && <p>Effective from {item.effective.from_tick}{item.effective.until_tick === null ? '' : ' until ' + item.effective.until_tick}</p>}
        {item.kind === 'grant_assessment' && <>
          <p>Holder: {name(item.holder)} · Acquired at {item.acquired_at}{item.ended_at === null ? '' : ` · Ended at ${item.ended_at}`}</p>
          <p>Assessment: {item.status}. Acquisition: {assessmentStatus(item.acquisition)}. Continuing eligibility: {assessmentStatus(item.retention)}.</p>
          <p>{assessmentExplanation(item.reason)}</p>
          {item.supersedes && <p><a href={'#wiki-record-' + item.supersedes}>Replaces the earlier disclosed assessment</a></p>}
        </>}
      </div>
      {item.kind === 'definition_revision' && !item.author_only && item.purpose !== 'instrument' && <button type="button" className="button secondary" disabled={busy} onClick={() => choose(item.id)}>Check from this knowledge</button>}
    </li>)}</ul> : <p>No artifact lessons recorded at this time.</p>}
    {more && <button type="button" className="button secondary" disabled={paging || busy} onClick={() => void loadMore()}>{paging ? 'Loading lessons…' : 'Load more lessons'}</button>}
    {error && <p role="alert">{error}</p>}
    {onSave && <><button type="button" className="button secondary" disabled={busy} onClick={() => {
      setGrantFields(undefined); setPropertyFields(undefined); setEffectiveFields(undefined); setTemporalFields(undefined); setProtectedReading(false)
      setUnitRateFields(undefined)
      if (kind === 'property_value' || kind === 'effective_property_assessment' || kind === 'unit_conversion_revision') setKind('definition_revision')
      setTeaching(!teaching)
    }}>Record rule or award knowledge</button><button type="button" className="button secondary" disabled={busy} onClick={() => {
      setGrantFields(undefined); setPropertyFields(undefined); setTemporalFields(undefined); setProtectedReading(false); setKind('property_value'); setTeaching(true)
    }}>Record property reading</button>{sourceEdit !== undefined && <button type="button" className="button secondary" disabled={busy}
      onClick={() => { setUnitRateFields(undefined); setProtectedReading(false); setKind('unit_conversion_revision'); setTeaching(true) }}>
      Record unit conversion knowledge</button>}</>}
    {teaching && onSave && <form className="wiki-form" aria-label="Record artifact knowledge" onSubmit={event => {
      event.preventDefault()
      if (kind === 'authority_definition' && !authorityFields) return
      if (kind === 'grant_assessment' && !grantFields) return
      if (kind === 'property_value' && (!propertyFields || protectedReading && !privateLesson)) return
      if (kind === 'effective_property_assessment' && (!effectiveFields || protectedReading && !privateLesson)) return
      if (kind === 'temporal_assessment' && (!temporalFields || protectedReading && !privateLesson)) return
      if (kind === 'unit_conversion_revision' && (!unitRateFields || protectedReading && !privateLesson)) return
      const captured = kind === 'authority_definition' ? authorityFields : kind === 'grant_assessment' ? grantFields
        : kind === 'property_value' ? propertyFields : kind === 'temporal_assessment' ? temporalFields
        : kind === 'effective_property_assessment' ? effectiveFields : kind === 'unit_conversion_revision' ? unitRateFields : undefined
      onSave({ op: 'record_artifact_observation', observer_id: article.entry.id, source_kind: kind,
        source_id: captured?.source_id ?? (kind === 'definition_revision' ? revision : award), learned_at: Number(learned), learning_note: note,
        learning_source_id: source || null, author_only: privateLesson, ...captured })
      setTeaching(false)
    }}>
      <label className="field">Lesson type<select value={kind} onChange={event => { setAuthorityFields(undefined); setGrantFields(undefined); setPropertyFields(undefined); setEffectiveFields(undefined); setTemporalFields(undefined); setUnitRateFields(undefined); setProtectedReading(false); setKind(event.currentTarget.value as typeof kind) }}>
        <option value="definition_revision">Rule definition</option>{authorityEnabled && <option value="authority_definition">Authority definition</option>}<option value="quest_award">Quest award</option><option value="grant_assessment">Grant and dated assessment</option><option value="property_value">Dated property reading</option>
        {propertyPolicies?.some(row => row.definition.purpose === 'property' && row.definition.format_version === 5) && <option value="effective_property_assessment">Effective property assessment</option>}
        <option value="temporal_assessment">Temporal state assessment</option>
        {sourceEdit !== undefined && <option value="unit_conversion_revision">Unit conversion</option>}</select></label>
      {kind === 'authority_definition' && sourceEdit !== undefined ? <AuthorityLessonPicker worldId={worldId} token={token} sourceEdit={sourceEdit} entries={entries} onChange={setAuthorityFields} /> : kind === 'definition_revision' ? <>
        <label className="field">Definition article<select required value={owner} onChange={event => setOwner(event.currentTarget.value)}>
          <option value="">Choose an article</option>{entries.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="field">Captured definition<select required value={revision} disabled={loading} onChange={event => setRevision(event.currentTarget.value)}>
          <option value="">{loading ? 'Loading definitions…' : 'Choose a definition'}</option>{rules.map(item => <option key={item.id} value={item.id}>{item.definition.purpose} · revision {item.revision}</option>)}</select></label>
      </> : kind === 'unit_conversion_revision' && sourceEdit !== undefined ? <UnitRateLessonPicker worldId={worldId}
        sourceEdit={sourceEdit} entries={entries} actorId={article.entry.id} token={token} lessons={lessons}
        learnedAt={learned} authorOnly={privateLesson} onChange={setUnitRateFields} onProtectionChange={setProtectedReading} />
        : kind === 'temporal_assessment' ? <TemporalAssessmentFields worldId={worldId} token={token} observer={article.entry.id}
        entries={entries} fields={fields} lessons={lessons} onChange={setTemporalFields} onProtectionChange={setProtectedReading} />
        : kind === 'effective_property_assessment' && sourceEdit !== undefined ? <EffectivePropertyFields worldId={worldId}
          token={token} observer={article.entry.id} entries={entries} declarations={propertyPolicies ?? []} at={at ?? 0}
          sourceEdit={sourceEdit} onChange={setEffectiveFields} onProtectionChange={setProtectedReading} />
        : kind === 'property_value' ? <PropertyReadingFields worldId={worldId} token={token} observer={article.entry.id}
        entries={entries} at={at ?? 0} onChange={setPropertyFields} onProtectionChange={setProtectedReading} /> : kind === 'grant_assessment' ? <GrantAssessmentFields worldId={worldId} token={token} observer={article.entry.id}
        entries={entries} lessons={lessons} at={at ?? 0} onChange={setGrantFields} /> : <label className="field">Award to disclose<select required value={award} onChange={event => setAward(event.currentTarget.value)}>
        <option value="">Choose an award</option>{article.quest_awards?.map(item => <option key={item.id} value={item.id}>{name(item.ability_id)} · {name(item.issuer_id)} · from {item.from_tick}</option>)}</select></label>}
      <label className="field">Learned at time<input type="number" min={kind === 'grant_assessment' ? grantFields?.assessment_tick ?? 0 : kind === 'property_value' ? propertyFields?.about_tick ?? 0 : kind === 'effective_property_assessment' ? effectiveFields?.about_tick ?? 0 : 0} max="9007199254740991" required value={learned} onChange={event => setLearned(event.currentTarget.value)} /></label>
      <label className="field">Learning source<select value={source} onChange={event => setSource(event.currentTarget.value)}><option value="">No source article</option>
        {entries.filter(item => item.kind === 'source').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="field">How they learned it<input maxLength={500} value={note} onChange={event => setNote(event.currentTarget.value)} /></label>
      <label><input type="checkbox" checked={privateLesson} onChange={event => setPrivateLesson(event.currentTarget.checked)} /> Author only</label>
      {error && <p role="alert">{error}</p>}
      <button type="submit" className="button primary" disabled={busy || loading || kind === 'grant_assessment' && !grantFields
        || kind === 'authority_definition' && !authorityFields
        || kind === 'property_value' && (!propertyFields || protectedReading && !privateLesson)
        || kind === 'effective_property_assessment' && (!effectiveFields || protectedReading && !privateLesson)
        || kind === 'temporal_assessment' && (!temporalFields || protectedReading && !privateLesson)
        || kind === 'unit_conversion_revision' && (!unitRateFields || protectedReading && !privateLesson)}>Save knowledge</button>
    </form>}
    {lesson && <form className="wiki-form" aria-label="Check actor knowledge" onSubmit={event => {
      event.preventDefault()
      void preview.run((key, signal) => previewWikiActor(worldId, token, article.entry.id, selected, Number(tick), Number(learnedBy),
        Object.fromEntries(Object.entries(roles).filter(([role, type]) => referenceDomain(type) && !inputs[role]).map(([role, type]) =>
          [role, { id: bindings[role], kind: type === 'entity' ? knownInputs.find(item => item.id === bindings[role])?.kind ?? 'entity' : type.replace(/^ref:/, '') }])),
        { key, signal }, inputs, lesson.purpose === 'response' ? 'response' : undefined), requestKey)
    }}>
      <h3>Check as {article.entry.name}</h3>
      {lesson.purpose === 'response' && <p>Conditional response: given the delivered amount below, predict the change for this known receiver. Actual arrival and interception require their own evidence.</p>}
      <label className="field">Rule time<input type="number" min="0" max="9007199254740991" required value={tick} onChange={event => { setTick(event.currentTarget.value); resetPreview() }} /></label>
      <label className="field">Knowledge as of time<input type="number" min="0" max="9007199254740991" required value={learnedBy} onChange={event => { setLearnedBy(event.currentTarget.value); resetPreview() }} /></label>
      {Object.entries(roles).map(([role, type]) => referenceDomain(type) && lesson.purpose !== 'mechanism' ? <label className="field" key={role}>Bind {role}<select required value={bindings[role] ?? ''}
        onChange={event => { setBindings({ ...bindings, [role]: event.currentTarget.value }); resetPreview() }}>
        <option value="">{type === 'occurrence' ? 'Choose a disclosed occurrence' : 'Choose a known entry'}</option>
        {type === 'occurrence' ? (occurrenceContext?.at === contextTime ? occurrenceContext.rows : []).map(item =>
          <option key={item.id} value={item.id}>{item.names.length ? item.names.join(' / ') : 'Occurrence in a taught definition · ' + item.id.slice(0, 8)}</option>)
          : knownInputs.filter(item => type === 'entity' || (type.replace(/^ref:/, '') === 'character' ? isWikiActor(item) : item.kind === type.replace(/^ref:/, ''))).map(item =>
          <option key={item.id} value={item.id}>{item.name}</option>)}</select></label> : <ActorInput key={role} label={'Input ' + role} domain={type} entries={knownInputs}
            value={inputs[role] ?? (referenceDomain(type) ? { kind: 'ref', ref: { id: bindings[role] ?? '', kind: type.replace(/^ref:/, '') } } : emptyActorInput(type))}
            onChange={value => { resetPreview(); if (referenceDomain(type) && value.kind === 'ref') {
              setBindings({ ...bindings, [role]: value.ref?.id ?? '' }); setInputs(current => Object.fromEntries(Object.entries(current).filter(([name]) => name !== role)))
            } else setInputs({ ...inputs, [role]: value }) }} />)}
      {!inputContextReady && <p role="status">Loading known inputs for this knowledge time…</p>}
      {needsOccurrence && occurrenceContext?.more && <button type="button" className="button secondary" disabled={occurrencePaging}
        onClick={() => void moreOccurrences()}>{occurrencePaging ? 'Loading occurrences…' : 'Load more known occurrences'}</button>}
      <button type="submit" className="button primary" disabled={preview.busy || busy || Boolean(preview.work) || !inputContextReady}>Run knowledge check</button>
      <PreviewProgress work={preview.work} busy={preview.busy} onContinue={() => preview.resume(token)} onRestart={resetPreview} />
      {preview.error && <p role="alert">{preview.error}</p>}
      {preview.result && <div aria-label="Actor knowledge result">
        <h3>{preview.result.computation === 'exhausted' ? 'Knowledge check incomplete — a limit was reached'
          : preview.result.computation !== 'complete' ? 'This knowledge check could not complete'
          : preview.result.reasons[0]?.code === 'MECHANISM_READY'
          ? 'Mechanism proposals from permitted knowledge' : preview.result.reasons[0]?.code === 'ACTIVATION_READY' ? 'Activation proposed from permitted knowledge'
          : preview.result.reasons[0]?.code === 'CONDITIONAL_RESPONSE_READY' ? 'Conditional response from permitted knowledge'
          : preview.result.outcome?.value.kind === 'unknown' || preview.result.reasons[0]?.code === 'MECHANISM_OUTPUT_UNRESOLVED'
          ? 'Unknown from permitted knowledge' : preview.result.outcome?.value.kind === 'boolean' ? preview.result.outcome.value.value ? 'Condition met from permitted knowledge'
            : lesson.purpose === 'mechanism' ? 'Mechanism conditions unmet from permitted knowledge' : 'Condition unmet from permitted knowledge' : 'Knowledge check complete'}</h3>
        <p>Rule time {preview.result.context.tick} · Knowledge as of {preview.result.context.learned_by} · {preview.result.applicability}</p>
        {preview.result.effects.length > 0 && <section aria-label="Proposed mechanism effects"><h4>Proposed effects</h4><ol>
          {preview.result.effects.map((effect, index) => <li key={index}>
            {effect.arguments.before && effect.arguments.after ? <p>
              {valueText(effect.arguments.holder ?? effect.arguments.subject)}{' · '}
              {valueText(effect.arguments.resource ?? effect.arguments.property ?? effect.arguments.field)}: {valueText(effect.arguments.before)} → {valueText(effect.arguments.after)}
            </p> : <p>{Object.entries(effect.arguments).map(([key, value]) => key.replaceAll('_', ' ') + ': ' + valueText(value)).join(' · ')}</p>}
          </li>)}
        </ol></section>}
        {Object.keys(namedOutputs).length > 0 &&
          <section aria-label="Known mechanism outputs"><h4>Named outputs</h4><ul>{Object.entries(namedOutputs).map(([key, value]) =>
            <li key={key}>{key}: {valueText(value)}</li>)}</ul></section>}
        <ActorReasons key={requestKey} result={preview.result} worldId={worldId} requestKey={requestKey}>{reasons => <>
        {reasons.some(item => item.code.startsWith('STAGE_') && pairs(item.actual).stage_name) && <section aria-label="Known stage outcomes"><h4>Stage outcomes</h4><ul>
          {reasons.filter(item => item.code.startsWith('STAGE_') && pairs(item.actual).stage_name).map((item, index) => { const data = pairs(item.actual); return <li key={index}>
            {valueText(data.stage_name)} · {item.code.slice(6).toLowerCase().replaceAll('_', ' ')}
            <ul>{Object.entries(pairs(data.outputs)).map(([key, value]) => <li key={key}>{key}: {valueText(value)}</li>)}</ul>
          </li> })}
        </ul></section>}
        <ConditionalValues reasons={reasons} describe={valueText} />
        <ul aria-label="Permitted reasons">{reasons.filter(item => item.code !== 'CONDITIONAL_VALUE_ALTERNATIVES' &&
          (!item.code.startsWith('STAGE_') || !pairs(item.actual).stage_name)).map((reason, index) => <li key={index}>
          <p>{reasonLabels[reason.code] ?? 'Review this condition.'}
            {hasQuantityRequirement(reason.expected) && <>
              {valueText(reason.actual) && <> Actual {valueText(reason.actual)}.</>}
              {' '}Required {valueText(reason.expected)}.</>}</p>
          {reason.code === 'MECHANISM_PROPOSED' && <ul>{Object.entries(pairs(reason.actual)).map(([key, value]) => <li key={key}>{key}: {valueText(value)}</li>)}</ul>}
          {Boolean(reason.evidence?.length) && <ul>{reason.evidence.map(item => <li key={item.id}>
            <a className="wiki-reference" href={item.kind === 'event_report' ? wikiHref(worldId, {
              section: 'timeline', entryId: '', at: preview.result!.context.learned_by, viewAs: article.entry.id, history: true,
            }, '#wiki-record-' + item.id) : preview.result!.context.learned_by === at ? '#wiki-record-' + item.id : wikiHref(worldId, {
              section: article.entry.kind === 'person' ? 'characters' : 'organisms', entryId: article.entry.id,
              at: preview.result!.context.learned_by, viewAs: article.entry.id, history: true,
            }, '#wiki-record-' + item.id)}>
              {item.kind === 'artifact_observation' ? 'View disclosed lesson' : item.kind === 'event_report' ? 'View event report' : item.kind === 'belief' ? 'View belief' : 'View observation'}</a>
          </li>)}</ul>}
        </li>)}</ul></>}</ActorReasons>
        {preview.result.outstanding?.filter(item => item !== moreReasons).map(item => <p key={item}>{item}</p>)}
        <p className="muted">No resources spent or authored state changed.</p>
      </div>}
    </form>}
  </section>
}
