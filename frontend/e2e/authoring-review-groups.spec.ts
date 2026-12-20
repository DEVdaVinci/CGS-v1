import { expect, test } from '@playwright/test'
import { buildReviewGroups, type ReviewProposal } from '../src/authoring-review-groups'

function proposal(id: string, source = 'a', start = 0, end = 10, options: Partial<ReviewProposal> = {}): ReviewProposal {
  return {
    id, record_id: 'record-' + id, kind: 'event', group: '', decision: 'pending',
    payload: { title: id, links: [] }, dependencies: [],
    evidence: [{ source_id: source, start, end, quote: 'exact source passage' }],
    ...options,
  }
}

test('review sets preserve each proposal, distinguish separate meanings and cross-source relationships', () => {
  const rows = [
    proposal('event'),
    proposal('alternative', 'a', 0, 10, { kind: 'question', decision: 'open' }),
    proposal('near', 'a', 5, 15),
    proposal('unconnected', 'b', 0, 10),
    proposal('scene', 'c', 100, 120, {
      kind: 'scene', payload: { title: 'scene', links: [{ relation: 'depicts', target: 'record-event' }] },
    }),
    proposal('adjacent', 'a', 15, 25),
  ]
  const groups = buildReviewGroups(rows)
  expect(groups.flatMap(group => group.proposalIds).sort()).toEqual(rows.map(row => row.id).sort())
  const related = groups.find(group => group.proposalIds.includes('event'))!
  expect(related.proposalIds.toSorted()).toEqual(['alternative', 'event', 'near', 'scene'])
  expect(related.pendingCount).toBe(3)
  expect(related.sharedAnchorCount).toBe(1)
  expect(related.sources).toEqual(['a', 'c'])
  expect(related.linkedContext).toContainEqual({ from: 'scene', title: 'scene', relation: 'depicts', target: 'event', targetTitle: 'event' })
  expect(groups.find(group => group.proposalIds.includes('unconnected'))?.proposalIds).toEqual(['unconnected'])
  expect(groups.find(group => group.proposalIds.includes('adjacent'))?.proposalIds).toEqual(['adjacent'])
  const changed = rows.map(row => ({ ...row, decision: 'saved', review_revision: 3 })).reverse()
  expect(buildReviewGroups(changed).map(group => ({ ...group, pendingCount: 0 })))
    .toEqual(groups.map(group => ({ ...group, pendingCount: 0 })))
})

test('large existing joint group stays intact while a popular anchor remains bounded', () => {
  const joint = Array.from({ length: 12 }, (_, index) => proposal('joint-' + index, 'a', 0, 10, { group: 'existing requirement' }))
  const ordinary = Array.from({ length: 29 }, (_, index) => proposal('ordinary-' + index))
  const groups = buildReviewGroups([...joint, ...ordinary])
  expect(groups.flatMap(group => group.proposalIds).sort()).toEqual([...joint, ...ordinary].map(row => row.id).sort())
  const required = groups.find(group => group.jointGroup)!
  expect(required.proposalIds).toHaveLength(12)
  expect(required.jointGroup).toBe('existing requirement')
  const navigation = groups.filter(group => !group.jointGroup)
  expect(navigation.map(group => group.proposalIds.length)).toEqual([8, 8, 8, 5])
  expect(navigation.every(group => group.sharedAnchorCount === 1)).toBeTruthy()
})
