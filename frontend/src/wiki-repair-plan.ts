import type { WikiRepairEdit, WikiRepairPreview } from './wiki-api'

function slot(edit: WikiRepairEdit) {
  const { subject, field, qualifier, effective } = edit
  const scope = effective.kind === 'source_record' ? effective.record.id
    : effective.terms.map(term => [term.kind, term.tick, 'inclusive' in term && term.inclusive]).sort()
  return JSON.stringify([subject.id, field === 'assigned_grant' ? 'assignment' : field, qualifier?.id, scope])
}

/** A shared issue is one choice. Only a follow-up fixing its parent can replace a cancellation. */
export function selectedRepairPlan(preview: WikiRepairPreview | null | undefined, choices: Record<string, string>) {
  const options = new Map(preview?.options.map(option => [option.id, option]))
  const issues = new Map(preview?.issues.map(issue => [issue.id, issue]))
  const selected = new Map<string, { edit: WikiRepairEdit; issue: string }>()
  const visited = new Set<string>(), fixed = new Set<string>(), missing = new Set<string>()
  const conflicts = new Set<string>(), cycles = new Set<string>()
  const active = new Set<string>()
  function collect(id: string) {
    if (active.has(id)) {
      cycles.add(id)
      return
    }
    if (visited.has(id)) return
    visited.add(id)
    const option = options.get(choices[id])
    if (!option || !issues.get(id)?.options.includes(option.id)) {
      missing.add(id)
      return
    }
    for (const issue of option.fixed_issue_ids) fixed.add(issue)
    for (const edit of option.edits) {
      const key = slot(edit)
      const prior = selected.get(key)
      if (prior) {
        const old = prior.edit
        if (old.field === edit.field && old.action === edit.action && JSON.stringify(old.value) === JSON.stringify(edit.value)) continue
        if (!(old.field === 'assignment' && old.action === 'remove' && edit.field === 'assigned_grant'
          && edit.action === 'set' && option.fixed_issue_ids.includes(prior.issue))) {
          conflicts.add(key)
          continue
        }
      }
      selected.set(key, { edit, issue: id })
    }
    active.add(id)
    for (const child of option.downstream_issue_ids) collect(child)
    active.delete(id)
  }
  for (const root of preview?.root_issue_ids ?? []) collect(root)
  for (const id of visited) if (!fixed.has(id)) missing.add(id)
  return { edits: Array.from(selected.values(), row => row.edit), missing: missing.size, conflicts: conflicts.size, cycles: cycles.size }
}
