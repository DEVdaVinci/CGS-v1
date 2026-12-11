import { useEffect, useRef, useState } from 'react'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { cancelWikiRepairPreview, startWikiRepairPreview, wikiHref, type WikiEntry, type WikiGrantEvaluation, type WikiRepairCondition, type WikiRepairPreview, type WikiRetentionRepairGoal } from './wiki-api'
import { TimeInput, type FormActions } from './wiki-forms'
import { RepairEditScope } from './wiki-repair-scope'
import { selectedRepairPlan } from './wiki-repair-plan'
import type { ReplacementCheck, WikiRepairEdit } from './wiki-api'

function ReplacementChoices({ preview, edit, worldId }: { preview: WikiRepairPreview; edit: WikiRepairEdit; worldId: string }) {
  const assignment = edit.subject.id
  const grant = edit.value?.ref?.id
  if (edit.field !== 'assigned_grant' || !grant || edit.effective.kind !== 'constraints') return null
  const at = edit.effective.terms.find(term => term.kind === 'exact')?.tick
  const checks = preview.reasons.filter(reason => reason.code === 'REPLACEMENT_CHECK'
    && reason.evidence?.some(item => item.kind === 'grant' && item.id === grant)
    && reason.evidence?.some(item => item.kind === 'ability_assignment' && item.id === assignment))
  if (!checks.length || at === undefined) return null
  return <fieldset><legend>Replacement checks at time {at}</legend>
    <p>Select the checks that govern this assignment. Unselected requirements remain unverified. Strict save requires every selected check to pass.</p>
    {checks.map(reason => {
      const holder = reason.evidence?.find(item => item.kind === 'character')?.id
      const evaluation = reason.evidence?.find(item => item.kind === 'operational_evaluation')?.id
      if (!holder || !evaluation) return null
      return <div className="wiki-replacement-check" key={reason.id}><a href={wikiHref(worldId, { entryId: holder, at, history: true },
        '#wiki-rule-check-' + evaluation)} target="_blank" rel="noreferrer">{reason.actual.value}</a>
        {(['availability', 'authorization'] as const).map(role => <label key={role}>
          <input type="checkbox" name="replacementCheck" value={JSON.stringify({ assignment, grant, evaluation, role })} />
          Require for {role}</label>)}
      </div>
    })}
  </fieldset>
}

function conditionText(node: WikiRepairCondition, entries: WikiEntry[]): string {
  const name = (id?: string) => entries.find(entry => entry.id === id)?.name ?? 'Record'
  if (node.kind === 'const') return node.value?.kind === 'ref' ? name(node.value.ref?.id)
    : node.value?.kind === 'quantity' ? `${node.value.decimal} ${node.value.unit === 'rating_level' ? 'rating levels' : node.value.unit}`
    : String(node.value?.value ?? 'Unresolved value')
  if (node.operator === 'O02' && node.bindings?.field.value?.value === 'actual_rating')
    return name(node.bindings.qualifier?.value?.ref?.id) + ' rating'
  const args = (node.args ?? []).map(item => conditionText(item, entries))
  const relation = { 'O03.GE': '≥', 'O03.GT': '>', 'O03.LE': '≤', 'O03.LT': '<', 'O03.EQ': '=', 'O03.NE': '≠' }[node.operator ?? '']
  if (relation) return args.join(' ' + relation + ' ')
  if (node.operator === 'O04' || node.operator === 'O05') return '(' + args.join(node.operator === 'O04' ? ' and ' : ' or ') + ')'
  if (node.operator === 'O06') return 'Not (' + args[0] + ')'
  const arithmetic = { O09: '+', O10: '−', O11: '×', O12: '÷' }[node.operator ?? '']
  if (arithmetic) return '(' + args.join(' ' + arithmetic + ' ') + ')'
  if (node.operator === 'O15') return 'If ' + args[0] + ', then ' + args[1] + ', otherwise ' + args[2]
  return 'Additional authored condition'
}

function RepairOptions({ preview, choices, onChoose, busy, entries, worldId, at, holderId }: { preview: WikiRepairPreview; choices: Record<string, string>;
  entries: WikiEntry[]; worldId: string; at: number; holderId: string;
  onChoose: (issue: string, option: string) => void; busy: boolean }) {
  const reasons = new Map(preview.reasons.map(reason => [reason.id, reason]))
  const issues = new Map(preview.issues.map(issue => [issue.id, issue]))
  const options = new Map(preview.options.map(option => [option.id, option]))
  const shown = new Set<string>()
  function issueBranch(id: string, path: string[]) {
    const issue = issues.get(id)
    if (!issue) return <li key={id}>The linked finding is unavailable in this preview.</li>
    if (shown.has(id)) return <li key={id}>
      {path.includes(id) ? 'This path returns to an earlier finding.' : 'This path shares a finding.'}
      {' '}{reasons.get(issue.reason_ids[0])?.actual.value} The same choice applies to both paths.
      <button type="button" className="button secondary" onClick={() => {
        const target = document.getElementById('repair-issue-' + id)
        for (let parent = target?.parentElement; parent; parent = parent.parentElement) {
          if (parent instanceof HTMLDetailsElement) parent.open = true
        }
        target?.focus()
      }}>Review shared choice</button>
    </li>
    shown.add(id)
    return <li key={id} id={'repair-issue-' + id} tabIndex={-1}>
      {issue.reason_ids.map(id => <div key={id}><p><strong>{reasons.get(id)?.actual.value}</strong></p>
        {reasons.get(id)?.evidence?.filter(item => item.kind === 'trait').map(item => <p key={item.id}>
          Changed rating → {entries.find(entry => entry.id === item.id)?.name ?? 'Rating'} → this check
        </p>)}
        {reasons.get(id)?.evidence?.filter(item => item.kind === 'operational_evaluation').map(item => <p key={item.id}>
          <a href={wikiHref(worldId, { entryId: holderId, at, history: true }, '#wiki-rule-check-' + item.id)}>Saved dependent finding</a>
        </p>)}</div>)}
      {issue.options.map(optionId => {
        const option = options.get(optionId)
        if (!option) return null
        const count = option.cost.distinct_edits
        const unavailable = !count && !option.fixed_issue_ids.length && !option.downstream_issue_ids.length
        const reassignment = option.edits.find(edit => edit.field === 'assigned_grant' && edit.value?.kind === 'ref')
        const replacement = reassignment?.value?.kind === 'ref' ? reassignment.value.ref : undefined
        const replacementTime = reassignment?.effective.kind === 'constraints'
          ? reassignment.effective.terms.find(term => term.kind === 'exact') : undefined
        const qualification = preview.reasons.filter(reason => reason.code === 'REPLACEMENT_CONTINUING_CONTEXT'
          && reason.evidence?.some(item => item.kind === 'grant' && item.id === replacement?.id)
          && reason.evidence?.some(item => item.kind === 'ability_assignment' && item.id === reassignment?.subject.id))
        return <details className="wiki-repair-option" key={optionId}>
          <summary>{option.description} · {count} proposed {count === 1 ? 'change' : 'changes'}
            {option.cost.minimum === 'proved' && ' · Fewest rating changes for these checks'}</summary>
          {unavailable && <p role="status">This rating correction is unavailable under the listed fixed conditions.</p>}
          <label><input type="radio" name={'repair-' + id} checked={choices[id] === optionId} disabled={busy || unavailable}
            onChange={() => onChoose(id, optionId)} /> Choose this option</label>
          <p className="muted">Conditions to verify</p>
          {option.edits.filter(edit => edit.effective.kind === 'source_record').map((edit, index) =>
            <RepairEditScope key={index} edit={edit} worldId={worldId} at={at} ownerName={entries.find(entry => entry.id === edit.subject.id)?.name} />)}
          <ul aria-label="Repair conditions">{option.requirements.map((requirement, index) => <li key={requirement.clause + '.' + index}>
            <p>{conditionText(requirement.condition, entries)}</p>
            {requirement.evidence.filter(evidence => ['operational_evaluation', 'assertion', 'source'].includes(evidence.kind)).map(evidence => {
              const sourceEdit = option.edits.find(edit => edit.effective.kind === 'source_record' && edit.effective.record.id === evidence.id)
              const assessment = requirement.evidence.find(item => item.kind === 'retention_evaluation')
              const finding = evidence.kind === 'assertion' && !sourceEdit && assessment
              const sourceOption = option.edits.some(edit => edit.effective.kind === 'source_record')
              return <p key={evidence.id}><a href={wikiHref(worldId, { entryId: evidence.kind === 'source' ? evidence.id : sourceEdit?.subject.id ?? requirement.subject.id,
                at, history: evidence.kind !== 'source' }, evidence.kind === 'source' ? '' : finding ? '#wiki-grant-evaluation-' + finding.id
                  : '#' + (evidence.kind === 'assertion' ? 'wiki-record-' : 'wiki-rule-check-') + evidence.id)} target={sourceOption ? '_blank' : undefined} rel={sourceOption ? 'noreferrer' : undefined}>
                {evidence.kind === 'source' ? entries.find(entry => entry.id === evidence.id)?.name ?? 'Source'
                  : finding ? 'Captured condition evidence' : evidence.kind === 'assertion' ? 'Captured rating evidence' : 'Saved rule finding'}</a></p>
            })}</li>)}</ul>
          {option.cost.assumptions.map(assumption => <p key={assumption}>{assumption}</p>)}
          {qualification.map(reason => {
            const holder = reason.evidence?.find(item => item.kind === 'character')
            return <aside aria-label="Replacement qualification context" key={reason.id}>
              <p>{reason.actual.value}</p>
              {holder && replacement && replacementTime?.kind === 'exact' && <p>
                <a href={wikiHref(worldId, { entryId: holder.id, at: replacementTime.tick, history: true }, '#wiki-grant-' + replacement.id)}
                  target="_blank" rel="noreferrer">View replacement eligibility history in a new tab</a>
              </p>}
            </aside>
          })}
          {option.downstream_issue_ids.length > 0 && <>
            <p>Follow-up checks for this option</p>
            <ul className="wiki-records wiki-repair-follow-ups">
              {option.downstream_issue_ids.map(child => issueBranch(child, [...path, id]))}
            </ul>
          </>}
          {option.unexamined.map(item => <p className="muted" key={item}>Still to check · {item}</p>)}
        </details>
      })}
      {issue.options.length === 0 && <p>No follow-up option was found in this preview.</p>}
    </li>
  }
  return <ul className="wiki-records" aria-label="Repair options">
    {preview.root_issue_ids.map(id => issueBranch(id, []))}
  </ul>
}

export function GrantRepairReview({ evaluation, worldId, baseEdit, at, onClose, entries, onSave, busy, token, holderId, canSave = true, retention, initialGoal }: FormActions & {
  initialGoal?: string
  evaluation: WikiGrantEvaluation; worldId: string; token: string; baseEdit: number; at: number | null; onClose: () => void; entries: WikiEntry[]
  canSave?: boolean
  holderId: string
  retention?: { from_tick: number; until_tick: number | null; goal: WikiRetentionRepairGoal }
}) {
  const [inputs, setInputs] = useState<{ at: number; keepAccess: boolean; ratings: Record<string, string>; page: number; goals: string[]; allowedRatings?: string[] }>({
    at: Math.max(at ?? 0, evaluation.learned_at), keepAccess: retention?.goal !== 'access_dependents', ratings: {}, page: 1, goals: initialGoal ? [initialGoal] : [] })
  const [goals, setGoals] = useState<string[]>(inputs.goals)
  const [ratingDraft, setRatingDraft] = useState<Record<string, string>>({})
  const [ratingTraits, setRatingTraits] = useState<string[]>([])
  const [protectedRatings, setProtectedRatings] = useState<string[]>([])
  const [cancelling, setCancelling] = useState(false)
  const [cancelError, setCancelError] = useState('')
  const work = usePreviewWork<WikiRepairPreview>(worldId)
  const { result: preview, error } = work
  const [choices, setChoices] = useState<Record<string, string>>({})
  const [source, setSource] = useState('')
  const [policy, setPolicy] = useState<'strict' | 'flag'>('strict')
  // Keep only request identities. The service reauthorizes and checks the pinned edit on every return.
  const requestKeys = useRef(new Map<string, string>())
  const [returned, setReturned] = useState(false)
  const state = JSON.stringify([worldId, evaluation.id, baseEdit, retention?.goal, inputs.at, inputs.keepAccess,
    inputs.page, inputs.goals, inputs.allowedRatings, Object.entries(inputs.ratings).sort()])
  async function cancelPreview(id: string) {
    setCancelling(true)
    setCancelError('')
    try {
      await cancelWikiRepairPreview(worldId, id, token)
      onClose()
    } catch {
      setCancelError('CGS could not confirm cancellation. Try again or check the current preview status.')
    } finally {
      setCancelling(false)
    }
  }
  useEffect(() => {
    work.reset(); setChoices({})
    const earlier = requestKeys.current.get(state)
    const requestKey = earlier ?? crypto.randomUUID()
    requestKeys.current.set(state, requestKey)
    setReturned(Boolean(earlier))
    void work.run((key, signal) => startWikiRepairPreview(worldId, evaluation.id, {
      baseEdit, at: inputs.at, keepAccess: inputs.keepAccess, retentionGoal: retention?.goal,
      proposedRatings: inputs.ratings, routePage: inputs.page, operationalGoals: inputs.goals, allowedRatings: inputs.allowedRatings,
    }, key, token, signal), requestKey)
    return work.reset
  }, [state, inputs])
  useEffect(() => {
    if (!preview) return
    if (preview.rating_scope) {
      setRatingTraits(preview.rating_scope)
      return
    }
    const traits = new Set<string>()
    for (const option of preview.options) for (const requirement of option.requirements) {
      if (requirement.evidence.some(item => item.kind === 'operational_evaluation')) continue
      const pending = [requirement.condition]
      while (pending.length) {
        const node = pending.pop()!
        if (node.operator === 'O02' && node.bindings?.field.value?.value === 'actual_rating') {
          const id = node.bindings.qualifier?.value?.ref?.id
          if (id) traits.add(id)
        }
        pending.push(...(node.args ?? []), ...Object.values(node.bindings ?? {}))
      }
    }
    setRatingTraits([...traits])
  }, [preview])
  const { edits, missing, conflicts, cycles } = selectedRepairPlan(preview, choices)
  const allowedRatings = protectedRatings.length ? ratingTraits.filter(id => !protectedRatings.includes(id)).sort() : undefined
  const proposed = Object.fromEntries(Object.entries(ratingDraft).filter(([id, value]) => !protectedRatings.includes(id) && value.trim() !== ''))
  const selectable = preview?.reasons.filter(row => ['AVAILABLE_COMPLIANCE_GOAL', 'SELECTED_COMPLIANCE_GOAL'].includes(row.code)) ?? []
  const goalsChanged = JSON.stringify(goals) !== JSON.stringify(inputs.goals)
  const ratingsChanged = goalsChanged || JSON.stringify(allowedRatings) !== JSON.stringify(inputs.allowedRatings)
    || JSON.stringify(Object.entries(proposed).sort()) !== JSON.stringify(Object.entries(inputs.ratings).sort())
  const compatible = !preview || preview.base_evaluation === evaluation.id &&
    (retention ? preview.kind === 'retention_repair_tree' && preview.goal === retention.goal : preview.kind !== 'retention_repair_tree')
  return <section aria-label={retention ? 'Review retention repairs' : 'Review repairs'} className="wiki-form">
    <h2>{retention ? 'Review retention repairs' : 'Review repairs'}</h2>
    {retention ? <p>{retention.goal === 'access_dependents' ? 'Review the remaining assignments after access ended.'
      : `Compare continuing eligibility from time ${retention.from_tick}${retention.until_tick === null ? ' onward' : ` until time ${retention.until_tick} exclusive`}.`}
      {' '}Acquisition, earlier findings and actual events remain in History.</p>
      : <p>Compare changes for the acquisition check at time {evaluation.learned_at}. This preview preserves the recorded finding and actual events.</p>}
    <form onSubmit={event => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      work.reset()
      setInputs({ at: Number(values.get('tick')), keepAccess: values.has('keep_access'), page: 1, goals, ratings: proposed, allowedRatings })
    }}>
      <TimeInput name="tick" label="Check planned assignments from time" day={inputs.at} />
      {retention?.goal !== 'access_dependents' && <label><input name="keep_access" type="checkbox" defaultChecked /> Keep ability access</label>}
      {selectable.length > 0 && <fieldset disabled={busy || work.busy}><legend>Additional checks to satisfy</legend>
        <p>Choose saved compliance checks for this holder and time. Update the preview to compare changes that satisfy the selected checks together.</p>
        {selectable.map(reason => {
          const id = reason.evidence?.find(ref => ref.kind === 'operational_evaluation')?.id
          return id && <div key={id}><label><input type="checkbox" checked={goals.includes(id)}
            onChange={event => setGoals(event.currentTarget.checked ? [...goals, id].sort() : goals.filter(row => row !== id))} />
            {reason.actual.value}</label>{' '}
            <a target="_blank" rel="noreferrer" href={wikiHref(worldId, { entryId: holderId, at: evaluation.learned_at, history: true },
              '#wiki-rule-check-' + id)}>Review saved check</a></div>
        })}
      </fieldset>}
      {ratingTraits.length > 0 && <fieldset disabled={busy || work.busy}><legend>Try specific rating values</legend>
        <p>Leave a value blank to use an admissible example. Each route uses a supplied value when it changes that rating. Update the preview before choosing the repair.</p>
        {ratingTraits.map(id => <div key={id}><label className="field">Proposed {entries.find(entry => entry.id === id)?.name ?? 'rating'}
          <input inputMode="decimal" value={ratingDraft[id] ?? ''} pattern="-?[0-9]{1,15}(\.[0-9]{1,9})?"
            disabled={protectedRatings.includes(id)}
            onChange={event => { const value = event.currentTarget.value; setRatingDraft(current => ({ ...current, [id]: value })) }} /></label>
          {!retention && <label><input type="checkbox" checked={protectedRatings.includes(id)} onChange={event => {
            const keep = event.currentTarget.checked
            setProtectedRatings(current => keep ? [...current, id] : current.filter(item => item !== id))
          }} /> Keep {entries.find(entry => entry.id === id)?.name ?? 'this rating'} unchanged</label>}</div>)}
      </fieldset>}
      <div className="wiki-repair-actions">
        <button className="button secondary" type="submit" disabled={busy}>Update repair preview</button>
        <button className="button secondary" type="button" disabled={busy} onClick={onClose}>Close repair review</button>
      </div>
    </form>
    <PreviewProgress work={work.work} busy={work.busy} onContinue={() => work.resume(token)} onRestart={() => {
      requestKeys.current.delete(state)
      setInputs({ ...inputs })
    }} />
    {work.work && <button className="button secondary" type="button" disabled={work.busy || cancelling}
      onClick={() => { if (work.work) void cancelPreview(work.work.id) }}>Cancel pending repair preview</button>}
    {cancelError && <p role="alert">{cancelError}</p>}
    {returned && preview && <p role="status">Returned to a previously checked plan at revision {preview.base_edit}. Review the choices again before saving.</p>}
    {ratingsChanged && <p role="status">{goalsChanged ? 'Update the repair preview to check the selected goals together.'
      : 'Update the repair preview to check the proposed rating values before applying a correction.'}</p>}
    {!compatible ? <p role="alert">This saved repair needs its compatible assessment reader. Reopen the finding before choosing changes.</p>
      : error ? <p role="alert">{error}</p> : preview ? <>
      {preview.reasons.filter(reason => ['MORE_RATING_ROUTES', 'LAST_RATING_ROUTES'].includes(reason.code)).map(reason =>
        <nav key={reason.id} aria-label="Joint rating routes">
          <p>{reason.actual.value} Changing pages clears the selected plan.</p>
          <button type="button" className="button secondary" disabled={busy || ratingsChanged || inputs.page === 1}
            onClick={() => setInputs({ ...inputs, page: inputs.page - 1 })}>Previous combinations</button>
          <button type="button" className="button secondary" disabled={busy || ratingsChanged || reason.code === 'LAST_RATING_ROUTES'}
            onClick={() => setInputs({ ...inputs, page: inputs.page + 1 })}>Next combinations</button>
        </nav>)}
      <RepairOptions preview={preview} choices={choices} busy={busy || ratingsChanged} entries={entries} worldId={worldId} at={evaluation.learned_at} holderId={holderId}
        onChoose={(issue, option) => setChoices(current => ({ ...current, [issue]: option }))} />
      {edits.length > 0 && <form aria-label={canSave ? 'Apply reviewed repair' : 'Selected repair changes'} onSubmit={event => {
        event.preventDefault()
        if (canSave && !ratingsChanged && !conflicts && !cycles && (policy === 'flag' || missing === 0)) {
          const checks: ReplacementCheck[] = new FormData(event.currentTarget).getAll('replacementCheck').map(value => JSON.parse(String(value)))
          const selected = { base_evaluation: preview.base_evaluation, edits, policy,
            ...(checks.length ? { replacement_checks: checks } : {}),
            ...(source ? { source: { id: source, kind: 'source' as const } } : {}) }
          onSave(retention ? { ...selected, op: 'apply_retention_repair', goal: retention.goal,
            version: checks.length ? 3 : preview.version === 2 ? 2 : 1 } : inputs.goals.length || checks.length
              ? { ...selected, op: 'apply_repair', version: 2, ...(inputs.goals.length ? { operational_goals: inputs.goals } : {}) }
              : { ...selected, op: 'apply_repair', version: 1 })
        }
      }}>
        <h3>Review selected changes</h3>
        <p>{edits.length} distinct {edits.length === 1 ? 'change' : 'changes'} in the selected plan.</p>
        {conflicts > 0 && <p role="alert">The selected paths propose different values for the same record and time. Choose compatible changes before saving.</p>}
        {cycles > 0 && <p role="alert">A selected follow-up returns to an earlier finding. Choose a path that resolves the dependency before saving.</p>}
        <p>{edits.some(edit => edit.effective.kind === 'source_record')
          ? 'Original-record corrections use each named record’s existing scope. Review any history affected beyond the selected continuing interval and choose supporting evidence.'
          : retention ? 'Rating corrections cover the whole reviewed interval and require evidence for that interval. Neighboring dates and original findings are preserved.'
          : 'Exact-time rating corrections change only that tick. Other dates retain their prior values. Earlier findings remain in History.'}</p>
        <ul>{edits.map((edit, index) => <li key={index}>
          {edit.field === 'actual_rating' ? entries.find(entry => entry.id === edit.subject.id)?.name : {
            ability_access: 'End ability access', assigned_grant: 'Reassign planned assignment', assignment: 'Cancel planned assignment',
          }[edit.field] ?? 'Reviewed change'}
          {edit.qualifier && <> · Set {entries.find(entry => entry.id === edit.qualifier?.id)?.name}</>}
          {edit.value?.decimal && ` → ${edit.value.decimal}`}
          {' · '}<RepairEditScope edit={edit} worldId={worldId} at={evaluation.learned_at} ownerName={entries.find(entry => entry.id === edit.subject.id)?.name} />
          <ReplacementChoices key={edit.subject.id + edit.value?.ref?.id} preview={preview} edit={edit} worldId={worldId} />
        </li>)}</ul>
        {missing > 0 && <p role="status">{missing} {missing === 1 ? 'repair goal or dependent choice remains' : 'repair goals or dependent choices remain'} unresolved.</p>}
        {canSave && <><label className="field">Repair source<select value={source} disabled={busy}
          required={edits.some(edit => edit.field === 'actual_rating')} onChange={event => setSource(event.currentTarget.value)}>
          <option value="">Choose evidence for the correction</option>
          {entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
        </select></label>
        <label className="field">Repair save policy<select value={policy} disabled={busy}
          onChange={event => setPolicy(event.currentTarget.value as 'strict' | 'flag')}>
          <option value="strict">Block contradictions or incomplete goals</option>
          <option value="flag">Save and flag unresolved findings</option>
        </select></label>
        <button className="button primary" type="submit" disabled={busy || ratingsChanged || conflicts > 0 || cycles > 0 || (policy === 'strict' && missing > 0)}>
          Apply reviewed repair
        </button></>}
      </form>}
      <p className="muted">Coverage: the conditions and dependent findings explicitly reported here. Other dependent checks remain unverified. Fewer edits may be possible.</p>
    </> : <p role="status">Checking repair options…</p>}
  </section>
}
