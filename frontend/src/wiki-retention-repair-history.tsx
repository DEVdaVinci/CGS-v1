import { useEffect, useRef, useState } from 'react'
import { ApiError } from './api'
import { getWikiRetentionRepairHistory, wikiHref, type WikiEntry, type WikiRetentionRepairHistory } from './wiki-api'
import { RepairEditScope } from './wiki-repair-scope'
import type { SavedReplacementCheck } from './wiki-api'

export function ReplacementHistory({ checks, worldId }: { checks?: SavedReplacementCheck[]; worldId: string }) {
  return <>{checks?.map(row => {
    const view = { entryId: row.holder, at: row.tick, history: true }
    return <span key={[row.assignment, row.role, row.evaluation].join('.')}>
      {' · '}Replacement {row.role} at time {row.tick}{' · '}
      <a href={wikiHref(worldId, view, '#wiki-rule-check-' + row.evaluation)}>Original check</a>
      {' → '}<a href={wikiHref(worldId, view, '#wiki-rule-check-' + row.after)}>Reviewed {row.role} · {row.status}</a>
    </span>
  })}</>
}

export function RetentionRepairHistory({ initial, worldId, grantId, holderId, entries }: {
  initial: WikiRetentionRepairHistory; worldId: string; grantId: string; holderId: string; entries: WikiEntry[]
}) {
  const [page, setPage] = useState(initial), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => {
    active.current?.abort(); active.current = undefined
    setPage(initial); setError(''); setBusy(false)
    if (initial.state === 'compatible_reader_required') {
      const controller = new AbortController()
      active.current = controller; setBusy(true)
      void getWikiRetentionRepairHistory(worldId, grantId, initial.base_edit, undefined, controller.signal).then(next => {
        if (!controller.signal.aborted) setPage(next)
      }).catch(() => { if (!controller.signal.aborted) setError('Could not load the compatible continuing-repair history.') })
        .finally(() => { if (!controller.signal.aborted) { active.current = undefined; setBusy(false) } })
    }
    return () => active.current?.abort()
  }, [initial, worldId, grantId])
  async function older() {
    if (!page.next || active.current) return
    const controller = new AbortController()
    active.current = controller; setBusy(true); setError('')
    try {
      const next = await getWikiRetentionRepairHistory(worldId, grantId, page.base_edit, page.next, controller.signal)
      if (!controller.signal.aborted) setPage(current => {
        const ids = new Set(current.repairs.map(row => row.id))
        return { ...next, repairs: [...current.repairs, ...next.repairs.filter(row => !ids.has(row.id))] }
      })
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof ApiError && failure.code === 'STALE_WIKI'
        ? 'The Wiki changed. Reopen this ability before loading more repairs.' : 'Could not load the saved continuing repairs.')
    } finally { if (!controller.signal.aborted) { active.current = undefined; setBusy(false) } }
  }
  if (page.state === 'compatible_reader_required') return <p role="status">{busy ? 'Loading the compatible continuing-repair history…'
    : error || 'Retained continuing repairs need their compatible upgraded reader. An empty list here does not mean there were no repairs.'}</p>
  if (!page.repairs.length) return null
  return <section aria-label="Continuing repair history">
    {page.repairs.map(repair => <div key={repair.id} id={'wiki-retention-repair-' + repair.id}>
      <p>{repair.goal === 'access_dependents' ? 'Assignment follow-up saved' : 'Continuing repair saved'} · revision {repair.source_edit}
        {' · '}{repair.policy === 'strict' ? 'Strict save' : 'Save and flag policy'}
        {' · from time '}{repair.from_tick}{repair.until_tick === null ? ' onward' : ` until time ${repair.until_tick} exclusive`}</p>
      <p><a href={wikiHref(worldId, { entryId: holderId, at: repair.from_tick, history: true }, '#wiki-grant-evaluation-' + repair.base_evaluation_id)}>Original continuing finding</a>
        {repair.source_id && <> · <a href={wikiHref(worldId, { entryId: repair.source_id })}>{entries.find(entry => entry.id === repair.source_id)?.name ?? 'Repair source'}</a></>}</p>
      <ReplacementHistory checks={repair.replacement_checks} worldId={worldId} />
      <details><summary>Saved continuing repair changes</summary><ul>{repair.edits.map((edit, index) => <li key={index}>
        {edit.field === 'actual_rating' ? `Set ${entries.find(entry => entry.id === edit.qualifier?.id)?.name ?? 'rating'} to ${edit.value?.decimal ?? 'the reviewed value'}`
          : { ability_access: 'End ability access', assigned_grant: 'Reassign planned assignment', assignment: 'Cancel planned assignment' }[edit.field] ?? 'Reviewed change'}
        {' · '}<RepairEditScope edit={edit} worldId={worldId} at={repair.from_tick} ownerName={entries.find(entry => entry.id === edit.subject.id)?.name} />
      </li>)}</ul></details>
    </div>)}
    {page.next && <button className="button secondary" type="button" disabled={busy} onClick={() => void older()}>{busy ? 'Loading continuing repairs…' : 'Load older continuing repairs'}</button>}
    {error && <p role="alert">{error}</p>}
  </section>
}
