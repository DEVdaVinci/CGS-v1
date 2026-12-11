import { expect, test } from '@playwright/test'
import { selectedRepairPlan } from '../src/wiki-repair-plan'
import type { WikiRepairEdit, WikiRepairPreview } from '../src/wiki-api'

const cancellation: WikiRepairEdit = { subject: { kind: 'ability_assignment', id: 'practice' },
  field: 'assignment', action: 'remove', value: null, qualifier: null, effective: { kind: 'constraints', terms: [{ kind: 'exact', tick: 4 }] } }
const replace = (id: string): WikiRepairEdit => ({ ...cancellation, action: 'set', field: 'assigned_grant',
  value: { kind: 'ref', ref: { kind: 'grant', id } } })

function graph(roots: string[], rows: [string, WikiRepairEdit[], string[], string[]][]): WikiRepairPreview {
  return { base_edit: 1, base_evaluation: 'initial', root_issue_ids: roots, reasons: [],
    issues: rows.map(([id]) => ({ id, options: [id], reason_ids: [] })),
    options: rows.map(([id, edits, downstream_issue_ids, fixed_issue_ids]) => ({ id, edits, downstream_issue_ids,
      fixed_issue_ids, description: id, requirements: [], cost: { distinct_edits: edits.length, assumptions: [] }, unexamined: [] })) }
}

test('a follow-up replaces cancellation without losing an independently required choice', () => {
  const tree = graph(['practice'], [['practice', [cancellation], ['commitment'], ['practice']],
    ['commitment', [replace('Sora')], [], ['practice', 'commitment']]])
  expect(selectedRepairPlan(tree, { practice: 'practice' })).toEqual({ edits: [cancellation], missing: 1, conflicts: 0, cycles: 0 })
  expect(selectedRepairPlan(tree, { practice: 'practice', commitment: 'commitment' }))
    .toEqual({ edits: [replace('Sora')], missing: 0, conflicts: 0, cycles: 0 })
})

test('shared paths visit a finding once and a selected cycle remains unresolved', () => {
  const tree = graph(['a', 'b'], [['a', [replace('Sora')], ['shared'], ['a']],
    ['b', [replace('Sora')], ['shared'], ['b']], ['shared', [], [], ['shared']]])
  expect(selectedRepairPlan(tree, { a: 'a', b: 'b' }).missing).toBe(1)
  const choices = { a: 'a', b: 'b', shared: 'shared' }
  expect(selectedRepairPlan(tree, choices)).toEqual({ edits: [replace('Sora')], missing: 0, conflicts: 0, cycles: 0 })
  tree.options[2].downstream_issue_ids = ['a']
  expect(selectedRepairPlan(tree, choices).cycles).toBe(1)
  tree.options[1].edits = [replace('Tarin')]
  expect(selectedRepairPlan(tree, choices).conflicts).toBe(1)
  tree.options[2].fixed_issue_ids = []
  expect(selectedRepairPlan(tree, choices).missing).toBe(1)
})
