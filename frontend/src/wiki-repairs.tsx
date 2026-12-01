import { useEffect, useState } from 'react'
import { PreviewProgress, usePreviewWork } from './wiki-preview-work'
import { getWikiGrantRepairs, type WikiEntry, type WikiGrantEvaluation, type WikiRepairPreview } from './wiki-api'
import { TimeInput, type FormActions } from './wiki-forms'

function RepairOptions({ preview, choices, onChoose, busy }: { preview: WikiRepairPreview; choices: Record<string, string>;
  onChoose: (issue: string, option: string) => void; busy: boolean }) {
  const reasons = new Map(preview.reasons.map(reason => [reason.id, reason.actual.value]))
  const issues = new Map(preview.issues.map(issue => [issue.id, issue]))
  const options = new Map(preview.options.map(option => [option.id, option]))
  function issueBranch(id: string, path: string[]) {
    const issue = issues.get(id)
    if (!issue || path.includes(id)) return null
    return <li key={id}>
      {issue.reason_ids.map(reason => <p key={reason}><strong>{reasons.get(reason)}</strong></p>)}
      {issue.options.map(optionId => {
        const option = options.get(optionId)
        if (!option) return null
        const count = option.cost.distinct_edits
        return <details className="wiki-repair-option" key={optionId}>
          <summary>{option.description} · {count} proposed {count === 1 ? 'change' : 'changes'}</summary>
          <label><input type="radio" name={'repair-' + id} checked={choices[id] === optionId} disabled={busy}
            onChange={() => onChoose(id, optionId)} /> Choose this option</label>
          <p className="muted">Conditions to verify</p>
          {option.cost.assumptions.map(assumption => <p key={assumption}>{assumption}</p>)}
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

export function GrantRepairReview({ evaluation, worldId, baseEdit, at, onClose, entries, onSave, busy, token, canSave = true }: FormActions & {
  evaluation: WikiGrantEvaluation; worldId: string; token: string; baseEdit: number; at: number | null; onClose: () => void; entries: WikiEntry[]
  canSave?: boolean
}) {
  const [inputs, setInputs] = useState({ at: Math.max(at ?? 0, evaluation.learned_at), keepAccess: true })
  const work = usePreviewWork<WikiRepairPreview>(worldId)
  const { result: preview, error } = work
  const [choices, setChoices] = useState<Record<string, string>>({})
  const [source, setSource] = useState('')
  const [policy, setPolicy] = useState<'strict' | 'flag'>('strict')
  useEffect(() => {
    work.reset(); setChoices({})
    void work.run((key, signal) => getWikiGrantRepairs(worldId, evaluation.id, baseEdit, inputs.at, inputs.keepAccess, signal, key))
    return work.reset
  }, [worldId, evaluation.id, baseEdit, inputs])
  const selected = new Map<string, WikiRepairPreview['options'][number]['edits'][number]>()
  let missing = 0
  function collect(issueId: string, visited: string[]) {
    if (!preview || visited.includes(issueId)) return
    const option = preview.options.find(item => item.id === choices[issueId])
    if (!option) { missing += 1; return }
    for (const edit of option.edits) selected.set(JSON.stringify(edit), edit)
    for (const child of option.downstream_issue_ids) collect(child, [...visited, issueId])
  }
  for (const root of preview?.root_issue_ids ?? []) collect(root, [])
  const edits = [...selected.values()]
  return <section aria-label="Review repairs" className="wiki-form">
    <h2>Review repairs</h2>
    <p>Compare changes for the acquisition check at time {evaluation.learned_at}. This preview preserves the recorded finding and actual events.</p>
    <form onSubmit={event => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      work.reset()
      setInputs({ at: Number(values.get('tick')), keepAccess: values.has('keep_access') })
    }}>
      <TimeInput name="tick" label="Check planned assignments from time" day={inputs.at} />
      <label><input name="keep_access" type="checkbox" defaultChecked /> Keep ability access</label>
      <div className="wiki-repair-actions">
        <button className="button secondary" type="submit" disabled={busy}>Update repair preview</button>
        <button className="button secondary" type="button" disabled={busy} onClick={onClose}>Close repair review</button>
      </div>
    </form>
    <PreviewProgress work={work.work} busy={work.busy} onContinue={() => work.resume(token)} onRestart={() => setInputs({ ...inputs })} />
    {error ? <p role="alert">{error}</p> : preview ? <>
      <RepairOptions preview={preview} choices={choices} busy={busy}
        onChoose={(issue, option) => setChoices(current => ({ ...current, [issue]: option }))} />
      {edits.length > 0 && <form aria-label={canSave ? 'Apply reviewed repair' : 'Selected repair changes'} onSubmit={event => {
        event.preventDefault()
        if (canSave) onSave({ op: 'apply_repair', version: 1, base_evaluation: preview.base_evaluation, edits, policy,
          ...(source ? { source: { id: source, kind: 'source' as const } } : {}) })
      }}>
        <h3>Review selected changes</h3>
        <p>Exact-time rating corrections change only that tick. Other dates retain their prior values. Earlier findings remain in History.</p>
        <ul>{edits.map((edit, index) => <li key={index}>
          {edit.field === 'actual_rating' ? entries.find(entry => entry.id === edit.subject.id)?.name : {
            ability_access: 'End ability access', assigned_grant: 'Reassign planned assignment', assignment: 'Cancel planned assignment',
          }[edit.field] ?? 'Reviewed change'}
          {edit.qualifier && <> · Set {entries.find(entry => entry.id === edit.qualifier?.id)?.name}</>}
          {edit.value?.decimal && ` → ${edit.value.decimal}`}
          {' · '}{edit.effective.terms.map(term => `${term.kind === 'lower' ? 'from' : 'at'} time ${term.tick}`).join(', ')}
        </li>)}</ul>
        {missing > 0 && <p role="status">{missing} dependent choices remain unresolved.</p>}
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
        <button className="button primary" type="submit" disabled={busy || (policy === 'strict' && missing > 0)}>
          Apply reviewed repair
        </button></>}
      </form>}
      <p className="muted">Coverage: acquisition rules and the listed assignments. Other dependent checks remain unverified. Fewer edits may be possible.</p>
    </> : <p role="status">Checking repair options…</p>}
  </section>
}
