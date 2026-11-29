import { useEffect, useState } from 'react'
import { ApiError } from './api'
import { getWikiGrantRepairs, type WikiGrantEvaluation, type WikiRepairPreview } from './wiki-api'
import { TimeInput } from './wiki-forms'

function RepairOptions({ preview }: { preview: WikiRepairPreview }) {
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

export function GrantRepairReview({ evaluation, worldId, baseEdit, at, onClose }: {
  evaluation: WikiGrantEvaluation; worldId: string; baseEdit: number; at: number | null; onClose: () => void
}) {
  const [inputs, setInputs] = useState({ at: Math.max(at ?? 0, evaluation.learned_at), keepAccess: true })
  const [preview, setPreview] = useState<WikiRepairPreview>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    getWikiGrantRepairs(worldId, evaluation.id, baseEdit, inputs.at, inputs.keepAccess, controller.signal)
      .then(setPreview, error => {
        if (!controller.signal.aborted) {
          setError(error instanceof ApiError ? error.message : 'The repair preview could not be loaded.')
        }
      })
    return () => controller.abort()
  }, [worldId, evaluation.id, baseEdit, inputs])
  return <section aria-label="Review repairs" className="wiki-form">
    <h2>Review repairs</h2>
    <p>Compare changes for the acquisition check at time {evaluation.learned_at}. This preview preserves the recorded finding and actual events.</p>
    <form onSubmit={event => {
      event.preventDefault()
      const values = new FormData(event.currentTarget)
      setPreview(undefined)
      setError('')
      setInputs({ at: Number(values.get('tick')), keepAccess: values.has('keep_access') })
    }}>
      <TimeInput name="tick" label="Check planned assignments from time" day={inputs.at} />
      <label><input name="keep_access" type="checkbox" defaultChecked /> Keep ability access</label>
      <div className="wiki-repair-actions">
        <button className="button secondary" type="submit">Update repair preview</button>
        <button className="button secondary" type="button" onClick={onClose}>Close repair review</button>
      </div>
    </form>
    {error ? <p role="alert">{error}</p> : preview ? <>
      <RepairOptions preview={preview} />
      <p className="muted">This preview checks acquisition rules and recorded assignments. Other downstream effects and the fewest changes for a complete repair remain open.</p>
    </> : <p role="status">Checking repair options…</p>}
  </section>
}
