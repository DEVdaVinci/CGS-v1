import { useEffect, useRef, useState } from 'react'
import { getArtifactKnowledge, getWiki, isWikiActor, previewWikiActor, wikiHref, type WikiActorResult, type WikiArtifactKnowledge, type WikiArticle, type WikiCommand, type WikiEntry, type WikiPreviewWork, type WikiRuleRevision } from './wiki-api'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'

type ActorDraft = { selected: string; tick: string; learnedBy: string; bindings: Record<string, string>; key: string; work?: WikiPreviewWork }
function readDraft(key: string, article: WikiArticle): ActorDraft | undefined {
  try {
    const item = JSON.parse(sessionStorage.getItem(key) ?? 'null') as ActorDraft | null
    const id = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
    if (!item || !article.artifact_knowledge?.some(lesson => lesson.id === item.selected && !lesson.author_only)
      || !id.test(item.key) || typeof item.tick !== 'string' || typeof item.learnedBy !== 'string'
      || ![item.tick, item.learnedBy].every(value => value !== '' && Number.isSafeInteger(Number(value)) && Number(value) >= 0)
      || !item.bindings || Object.keys(item.bindings).length > 128 || !Object.values(item.bindings).every(value => typeof value === 'string' && id.test(value))) return
    if (item.work && (item.work.kind !== 'actor_work' || item.work.version !== 2 || !id.test(item.work.id)
      || !Array.isArray(item.work.outstanding) || item.work.outstanding.length > 512)) item.work = undefined
    return item
  } catch { return }
}

export function ActorKnowledge({ worldId, accountId, token, article, entries, at, viewpoint, onSave, busy }: {
  worldId: string; accountId: string; token: string; article: WikiArticle; entries: WikiEntry[]; at: number | null;
  viewpoint?: string; onSave?: (command: WikiCommand) => void; busy: boolean
}) {
  const [teaching, setTeaching] = useState(false), [kind, setKind] = useState<'definition_revision' | 'quest_award'>('definition_revision')
  const [owner, setOwner] = useState(''), [revision, setRevision] = useState(''), [award, setAward] = useState('')
  const [rules, setRules] = useState<WikiRuleRevision[]>([]), [loading, setLoading] = useState(false), [error, setError] = useState('')
  const [learned, setLearned] = useState(String(at ?? 0)), [note, setNote] = useState(''), [source, setSource] = useState(''), [privateLesson, setPrivateLesson] = useState(false)
  const storageKey = `cgs.wiki-actor-preview.${accountId}.${worldId}.${article.entry.id}.${viewpoint ?? 'author'}.${at ?? 'overview'}`
  const [draft] = useState(() => readDraft(storageKey, article))
  const [selected, setSelected] = useState(draft?.selected ?? ''), [tick, setTick] = useState(draft?.tick ?? String(at ?? 0)), [learnedBy, setLearnedBy] = useState(draft?.learnedBy ?? String(at ?? 0))
  const [bindings, setBindings] = useState<Record<string, string>>(draft?.bindings ?? {})
  const [requestKey, setRequestKey] = useState(draft?.key ?? crypto.randomUUID())
  const preview = usePreviewWork<WikiActorResult>(worldId, draft?.work)
  function resetPreview() { preview.reset(); setRequestKey(crypto.randomUUID()) }
  useEffect(() => {
    try { sessionStorage.setItem(storageKey, JSON.stringify({ selected, tick, learnedBy, bindings, key: requestKey, work: preview.work })) }
    catch { /* The server retains the captured request even if browser storage is unavailable. */ }
  }, [storageKey, selected, tick, learnedBy, bindings, requestKey, preview.work])
  const [extra, setExtra] = useState<WikiArtifactKnowledge[]>([]), [more, setMore] = useState(Boolean(article.more_artifact_knowledge)), [paging, setPaging] = useState(false)
  const pageRequest = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => pageRequest.current?.abort(), [])
  const lessons = [...(article.artifact_knowledge ?? []), ...extra], lesson = lessons.find(item => item.id === selected)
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
  const name = (id?: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'
  function valueText(value: unknown): string {
    if (!value || typeof value !== 'object') return ''
    const atom = value as { kind: string; decimal?: string; unit?: string; value?: string | boolean }
    if (atom.kind === 'quantity') return atom.decimal + ' ' + (atom.unit === 'rating_level' ? 'rating levels' : atom.unit)
    if (atom.kind === 'unknown') return 'unknown'
    return atom.value === undefined ? '' : String(atom.value)
  }
  function hasQuantityRequirement(value: unknown) {
    return Boolean(value && typeof value === 'object' && 'kind' in value && value.kind === 'quantity')
  }
  const reasonLabels: Record<string, string> = { DISCLOSED_AWARD_MET: 'A disclosed award meets the award route.',
    AWARD_KNOWLEDGE_UNRESOLVED: 'No sufficient award knowledge is recorded.', CONDITION_MET: 'Required condition met.',
    CONDITION_UNMET: 'Required condition unmet.', INPUT_UNRESOLVED: 'Required evidence is unresolved.' }
  useEffect(() => {
    if (!owner || !teaching || kind !== 'definition_revision') return
    const controller = new AbortController()
    setLoading(true); setError(''); setRevision(''); setRules([])
    void getWiki(worldId, { section: 'definitions', entryId: owner, at: null, viewAs: '' }, controller.signal).then(view => {
      const item = view.article
      if (!controller.signal.aborted && item) setRules([...(item.acquisition_rules ?? []), ...(item.retention_rules ?? []),
        ...(item.activation_rules ?? []), ...(item.operational_rules ?? []), ...(item.mechanism_rules ?? [])])
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load definitions.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [owner, teaching, kind, worldId])
  function choose(id: string) {
    resetPreview(); setSelected(id)
    const chosen = lessons.find(item => item.id === id)
    setBindings(Object.fromEntries(Object.entries(chosen?.roles ?? {}).map(([role, type]) =>
      [role, type === 'character' ? article.entry.id : ''])))
    setLearnedBy(String(Math.max(at ?? 0, chosen?.learned_at ?? 0)))
  }
  return <section className="wiki-block" aria-label="Rule and award knowledge">
    <h2>Rule and award knowledge</h2>
    <p className="muted">Knowing an article does not teach its rules or awards. Each lesson records what was disclosed and when.</p>
    {lessons.length ? <ul className="wiki-records">{lessons.map(item => <li className="wiki-record" key={item.id} id={'wiki-record-' + item.id}>
      <div><strong>{item.kind === 'definition_revision' ? name(item.entry) + ' · ' + item.purpose : item.kind === 'quest_award'
        ? name(item.ability) + ' · Award from ' + name(item.issuer) : 'Lesson needs a compatible reader'}</strong>
        <p>Learned at time {item.learned_at}{item.author_only ? ' · Author only' : ''}</p>
        {item.learning_note && <p>{item.learning_note}</p>}
        {item.learning_source_id && <p>Learning source: {name(item.learning_source_id)}</p>}
        {item.kind === 'quest_award' && item.effective && <p>Effective from {item.effective.from_tick}{item.effective.until_tick === null ? '' : ' until ' + item.effective.until_tick}</p>}
      </div>
      {item.kind === 'definition_revision' && !item.author_only && <button type="button" className="button secondary" disabled={busy} onClick={() => choose(item.id)}>Check from this knowledge</button>}
    </li>)}</ul> : <p>No rule or award lessons recorded at this time.</p>}
    {more && <button type="button" className="button secondary" disabled={paging || busy} onClick={() => void loadMore()}>{paging ? 'Loading lessons…' : 'Load more lessons'}</button>}
    {error && <p role="alert">{error}</p>}
    {onSave && <button type="button" className="button secondary" disabled={busy} onClick={() => setTeaching(!teaching)}>Record rule or award knowledge</button>}
    {teaching && onSave && <form className="wiki-form" aria-label="Record artifact knowledge" onSubmit={event => {
      event.preventDefault()
      onSave({ op: 'record_artifact_observation', observer_id: article.entry.id, source_kind: kind,
        source_id: kind === 'definition_revision' ? revision : award, learned_at: Number(learned), learning_note: note,
        learning_source_id: source || null, author_only: privateLesson })
      setTeaching(false)
    }}>
      <label className="field">Lesson type<select value={kind} onChange={event => setKind(event.currentTarget.value as typeof kind)}>
        <option value="definition_revision">Rule definition</option><option value="quest_award">Quest award</option></select></label>
      {kind === 'definition_revision' ? <>
        <label className="field">Definition article<select required value={owner} onChange={event => setOwner(event.currentTarget.value)}>
          <option value="">Choose an article</option>{entries.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className="field">Captured definition<select required value={revision} disabled={loading} onChange={event => setRevision(event.currentTarget.value)}>
          <option value="">{loading ? 'Loading definitions…' : 'Choose a definition'}</option>{rules.map(item => <option key={item.id} value={item.id}>{item.definition.purpose} · revision {item.revision}</option>)}</select></label>
      </> : <label className="field">Award to disclose<select required value={award} onChange={event => setAward(event.currentTarget.value)}>
        <option value="">Choose an award</option>{article.quest_awards?.map(item => <option key={item.id} value={item.id}>{name(item.ability_id)} · {name(item.issuer_id)} · from {item.from_tick}</option>)}</select></label>}
      <label className="field">Learned at time<input type="number" min="0" max="9007199254740991" required value={learned} onChange={event => setLearned(event.currentTarget.value)} /></label>
      <label className="field">Learning source<select value={source} onChange={event => setSource(event.currentTarget.value)}><option value="">No source article</option>
        {entries.filter(item => item.kind === 'source').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="field">How they learned it<input maxLength={500} value={note} onChange={event => setNote(event.currentTarget.value)} /></label>
      <label><input type="checkbox" checked={privateLesson} onChange={event => setPrivateLesson(event.currentTarget.checked)} /> Author only</label>
      {error && <p role="alert">{error}</p>}
      <button type="submit" className="button primary" disabled={busy || loading}>Save knowledge</button>
    </form>}
    {lesson && <form className="wiki-form" aria-label="Check actor knowledge" onSubmit={event => {
      event.preventDefault()
      void preview.run((key, signal) => previewWikiActor(worldId, token, article.entry.id, selected, Number(tick), Number(learnedBy),
        Object.fromEntries(Object.entries(lesson.roles ?? {}).map(([role, type]) => [role, { id: bindings[role], kind: type }])), { key, signal }), requestKey)
    }}>
      <h3>Check as {article.entry.name}</h3>
      <label className="field">Rule time<input type="number" min="0" max="9007199254740991" required value={tick} onChange={event => { setTick(event.currentTarget.value); resetPreview() }} /></label>
      <label className="field">Knowledge as of time<input type="number" min="0" max="9007199254740991" required value={learnedBy} onChange={event => { setLearnedBy(event.currentTarget.value); resetPreview() }} /></label>
      {Object.entries(lesson.roles ?? {}).map(([role, type]) => <label className="field" key={role}>Bind {role}<select required value={bindings[role] ?? ''}
        onChange={event => { setBindings({ ...bindings, [role]: event.currentTarget.value }); resetPreview() }}>
        <option value="">Choose a known entry</option>{entries.filter(item => type === 'character' ? isWikiActor(item) : item.kind === type).map(item =>
          <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>)}
      <button type="submit" className="button primary" disabled={preview.busy || busy || Boolean(preview.work)}>Run knowledge check</button>
      <PreviewProgress work={preview.work} busy={preview.busy} onContinue={() => preview.resume(token)} onRestart={resetPreview} />
      {preview.error && <p role="alert">{preview.error}</p>}
      {preview.result && <div aria-label="Actor knowledge result">
        <h3>{preview.result.computation === 'unsupported' ? 'This check needs a compatible actor reader' : preview.result.outcome?.value.kind === 'unknown'
          ? 'Unknown from permitted knowledge' : preview.result.outcome?.value.kind === 'boolean' ? preview.result.outcome.value.value ? 'Condition met from permitted knowledge' : 'Condition unmet from permitted knowledge' : 'Knowledge check complete'}</h3>
        <p>Rule time {preview.result.context.tick} · Knowledge as of {preview.result.context.learned_by} · {preview.result.applicability}</p>
        <ul>{preview.result.reasons.map((reason, index) => <li key={index}>
          <p>{reasonLabels[reason.code] ?? 'Review this condition.'}
            {hasQuantityRequirement(reason.expected) && <>
              {valueText(reason.actual) && <> Actual {valueText(reason.actual)}.</>}
              {' '}Required {valueText(reason.expected)}.</>}</p>
          {Boolean(reason.evidence?.length) && <ul>{reason.evidence.map(item => <li key={item.id}>
            <a className="wiki-reference" href={preview.result!.context.learned_by === at ? '#wiki-record-' + item.id : wikiHref(worldId, {
              section: article.entry.kind === 'person' ? 'characters' : 'organisms', entryId: article.entry.id,
              at: preview.result!.context.learned_by, viewAs: article.entry.id, history: true,
            }, '#wiki-record-' + item.id)}>
              {item.kind === 'artifact_observation' ? 'View disclosed lesson' : item.kind === 'belief' ? 'View belief' : 'View observation'}</a>
          </li>)}</ul>}
        </li>)}</ul>
        {preview.result.outstanding?.map(item => <p key={item}>{item}</p>)}
        <p className="muted">No resources spent or authored state changed.</p>
      </div>}
    </form>}
  </section>
}
