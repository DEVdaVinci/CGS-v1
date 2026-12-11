import { expect, test } from '@playwright/test'
import { type Draft, type Edit, type Fact } from '../src/draft-api'

test('a staged search retains its fact while a replacement and explicit restoration keep distinct identities', async ({ page }) => {
  test.setTimeout(90_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('button', { name: 'Create world' }).click()
  const worldName = 'Draft reference ' + crypto.randomUUID().slice(0, 8)
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: worldName }).click()
  await page.getByRole('link', { name: 'Edit draft' }).click()
  await expect(page.getByText('Draft · Revision 0')).toBeVisible()
  const draftUrl = page.url()
  const url = new URL(draftUrl)
  const api = '/api/v1' + url.pathname.replace(/\/$/, '')
  const token = (await (await page.request.get('/api/v1/session')).json()).csrf_token
  const placeId = crypto.randomUUID()
  const factId = crypto.randomUUID()
  const replacementId = crypto.randomUUID()
  const fact: Fact = {
    id: factId, kind: 'truth', subject_id: placeId, predicate: 'sealed_entrance',
    value: { kind: 'boolean', value: true }, visibility: 'author', source_ref_ids: [],
    effective_from_tick: 0, effective_until_tick: null,
  }
  const addFact = (value: Fact): Edit => ({ op: 'add', pointer: '/facts/' + value.id, value })
  const apply = async (expected_revision: number, edits: Edit[], status = 200) => {
    const reply = await page.request.post(api + '/edits', {
      headers: { 'X-CSRFToken': token, 'Idempotency-Key': crypto.randomUUID() },
      data: { mode: 'manual', expected_revision, edits },
    })
    expect(reply.status(), await reply.text()).toBe(status)
    return reply.json()
  }
  const read = async (suffix = '') => (await (await page.request.get(api + suffix)).json()) as Draft

  await apply(0, [
    { op: 'add', pointer: '/entities/' + placeId, value: { id: placeId, kind: 'place', name: 'Archive' } },
    addFact(fact),
  ])
  await page.reload()
  await page.getByRole('button', { name: 'Rules', exact: true }).click()
  await expect(page.getByText('Draft · Revision 1')).toBeVisible()
  await page.getByRole('button', { name: 'Add rule' }).click()
  const rule = page.getByRole('form', { name: 'Rule setup' })
  await rule.getByLabel('Rule template').selectOption('search')
  await rule.getByLabel('Rule name').fill('Find the sealed entrance')
  await rule.getByLabel('Search site').selectOption(placeId)
  await rule.getByLabel('sealed entrance · Truth · tick 0').check()

  await apply(1, [{ op: 'remove', pointer: '/facts/' + factId }])
  const refused = await apply(2, [addFact({ ...fact, predicate: 'revealed_exit' })], 422)
  expect(refused.field_errors[0].code).toBe('IDENTITY_ALREADY_ISSUED')
  await apply(2, [addFact({ ...fact, id: replacementId, predicate: 'revealed_exit' })])
  await rule.getByRole('button', { name: 'Save rule' }).click()
  await expect(page.getByRole('alert')).toContainText('Another save changed this draft')
  await page.getByRole('button', { name: 'Load revision 3' }).click()
  await expect(page.getByText('Draft · Revision 3')).toBeVisible()
  await expect(rule.getByLabel('Rule name')).toHaveValue('Find the sealed entrance')
  await rule.getByRole('button', { name: 'Save rule' }).click()
  await expect.poll(async () => {
    const current = await read()
    return current.revision > 3 || (await page.getByRole('alert').textContent({ timeout: 1000 }).catch(() => '') ?? '').includes('Review the staged values')
  }).toBe(true)
  const unchanged = await read()
  expect(unchanged.revision, 'Unexpected persisted rules: ' + Object.values(unchanged.source.rules).map((saved) => saved.name).join(', ')).toBe(3)
  await expect(page.getByRole('alert')).toContainText('Review the staged values')
  await expect(rule.getByLabel('sealed entrance · Truth · tick 0')).toBeChecked()
  await expect(rule.getByLabel('revealed exit · Truth · tick 0')).toHaveCount(0)
  expect(Object.keys(unchanged.source.rules)).toHaveLength(0)

  await rule.getByRole('button', { name: 'Cancel' }).click()
  await page.getByRole('button', { name: 'Add rule' }).click()
  await rule.getByLabel('Rule template').selectOption('search')
  await rule.getByLabel('Rule name').fill('Find the revealed exit')
  await rule.getByLabel('Search site').selectOption(placeId)
  await rule.getByLabel('revealed exit · Truth · tick 0').check()
  await rule.getByRole('button', { name: 'Save rule' }).click()
  await expect(page.getByText('Draft · Revision 4')).toBeVisible()
  await page.reload()
  await expect(page.getByText('Find the revealed exit', { exact: true })).toBeVisible()
  const saved = Object.values((await read()).source.rules)[0]
  expect(saved.template).toBe('search')
  if (saved.template === 'search') expect(saved.parameters?.discovery_fact_ids).toEqual([replacementId])

  for (const [revision, identity, predicate] of [[1, factId, 'sealed_entrance'], [3, replacementId, 'revealed_exit']] as const) {
    const old = await read('?revision=' + revision)
    expect(old.source.facts[identity].predicate).toBe(predicate)
  }
  const prior = page.getByRole('link', { name: 'Previous revision' })
  expect(new URL(await prior.getAttribute('href') ?? '', draftUrl).searchParams.get('draft')).toEqual((await read()).draft_id)
  await page.getByRole('button', { name: 'Restore removed facts or rules', exact: true }).click()
  const restore = page.getByRole('form', { name: 'Restore removed facts or rules', exact: true })
  await restore.getByRole('spinbutton', { name: 'Saved draft revision' }).fill('1')
  await restore.getByRole('button', { name: 'View revision', exact: true }).click()
  await restore.getByRole('checkbox', { name: 'sealed entrance · Archive · time 0' }).check()
  await restore.getByRole('button', { name: 'Restore selected records', exact: true }).click()
  await expect(page.getByText('Draft · Revision 5')).toBeVisible()
  const reopened = await read()
  expect(reopened.source.facts[factId]).toEqual(fact)
  expect(reopened.source.facts[replacementId].predicate).toBe('revealed_exit')
  expect(reopened.source.rules[saved.id]).toEqual(saved)
})

test('capped entry issues reopen against the exact historical snapshot', async ({ page }) => {
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('button', { name: 'Create world' }).click()
  const worldName = 'Draft diagnostics ' + crypto.randomUUID().slice(0, 8)
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: worldName }).click()
  await page.getByRole('link', { name: 'Edit draft' }).click()
  await expect(page.getByText('Draft · Revision 0')).toBeVisible()
  const url = new URL(page.url())
  const api = '/api/v1' + url.pathname.replace(/\/$/, '')
  const token = (await (await page.request.get('/api/v1/session')).json()).csrf_token
  const targetId = 'ffffffff' + crypto.randomUUID().substring(8)
  const base = (await (await page.request.get(api)).json()) as Draft
  const lotsOfEntries: Edit[] = Array.from({ length: 38 }, () => {
    const id = '00000000' + crypto.randomUUID().substring(8)
    return { op: 'add', pointer: '/entities/' + id, value: { id, kind: 'place' } }
  })
  const headers = () => ({ 'X-CSRFToken': token, 'Idempotency-Key': crypto.randomUUID() })
  const first = await page.request.post(api + '/edits', {
    headers: headers(),
    data: {
      mode: 'manual', expected_revision: 0,
      edits: [...lotsOfEntries, { op: 'add', pointer: '/entities/' + targetId, value: { id: targetId, kind: 'place', name: 'Pinned chamber' } }],
    },
  })
  expect(first.status(), await first.text()).toBe(200)
  const historical = (await (await page.request.get(api + '?revision=1')).json()) as Draft
  expect(historical.problems).toHaveLength(100)
  expect(historical.problems.some((problem) => problem.pointer?.includes(targetId))).toBe(false)
  const second = await page.request.post(api + '/edits', {
    headers: headers(),
    data: {
      mode: 'manual', expected_revision: 1, edits: [
        { op: 'add', pointer: '/entities/' + targetId + '/bounds', value: { x_min_cm: 0, x_max_cm: 100, y_min_cm: 0, y_max_cm: 100 } },
      ],
    },
  })
  expect(second.status(), await second.text()).toBe(200)
  const recordPath = api + '/' + base.draft_id + '/revisions/1/records/entities/' + targetId
  url.searchParams.set('revision', '1')
  url.searchParams.set('draft', base.draft_id)
  url.searchParams.set('entry', targetId)
  const exactReply = page.waitForResponse((response) => new URL(response.url()).pathname === recordPath && response.ok())
  await page.goto(url.href)
  const detail = await (await exactReply).json()
  expect(detail.reference).toEqual({
    world_id: url.pathname.split('/')[2], draft_id: base.draft_id, revision: 1, collection: 'entities', record_id: targetId,
  })
  await expect(page.getByText('Historical draft · Revision 1')).toBeVisible()
  await expect(page.getByText('Add bounds before publication.')).toBeVisible()
  await page.getByRole('link', { name: 'Latest draft' }).click()
  await expect(page.getByText('Draft · Revision 2')).toBeVisible()
  await expect(page.getByText('Add parent place id before publication.')).toBeVisible()
  await expect(page.getByText('Add bounds before publication.')).toHaveCount(0)
})
