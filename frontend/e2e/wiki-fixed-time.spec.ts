import { writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('authors an ordinary exact-time rule and reopens its original sourced history after a date correction', async ({ page }, info) => {
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  if (!process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  const asset = (await root!.text()).match(/\/static\/cgs\/assets\/index-[\w-]+\.js/)?.[0]
  expect(asset).toBe(process.env.CGS_E2E_EXPECTED_ASSET)
  expect((await page.request.get(asset!)).status()).toBe(200)
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Fixed-time sourced rule ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  const world = new URL(page.url()).pathname.split('/')[2]
  const wiki = `/api/v1/worlds/${world}/wiki`
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  const door = await write({ op: 'create_entry', kind: 'place', name: 'Door' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Canonical maintenance account' })
  const closed = await write({ op: 'record_fact', entry_id: door, field: 'status', value: 'Closed', from_tick: 0 })
  const opening = await write({ op: 'record_event', name: 'Opening', tick: 2 })
  const basis = { basis: 'world_authored_canon', source_id: source }
  await write({ ...basis, op: 'record_canonical_history', intent: 'canonical_history', event_id: opening,
    entry_id: door, field: 'status', value: 'Open', declaration: 'value', persistence: 'standing', end_assertion_id: closed })
  await write({ ...basis, op: 'record_history_coverage', entry_id: door, field: 'status', selection: 'slot',
    scope: 'all_producers', initial_state_complete: false, from: { kind: 'event', event_id: opening }, through: { kind: 'tick', tick: 10 } })
  await page.reload()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
  await rules.getByRole('button', { name: 'New operational rule', exact: true }).click()
  const editor = page.getByRole('form', { name: 'New operational rule', exact: true })
  await editor.getByLabel('Rule belongs to').selectOption(door)
  await editor.getByLabel('Subject type').selectOption('place')
  await editor.getByLabel('Result meaning').selectOption('compliance')
  await editor.getByLabel('Rule source').selectOption(source)
  const condition = editor.getByRole('group', { name: 'Condition', exact: true })
  await condition.getByRole('combobox', { name: 'Expression', exact: true }).first().selectOption('O03.EQ')
  await condition.getByRole('group', { name: 'Operand 1', exact: true }).getByRole('combobox', { name: 'Field', exact: true }).selectOption('status')
  const operand = condition.getByRole('group', { name: 'Operand 2', exact: true })
  await operand.getByRole('combobox', { name: 'Expression', exact: true }).selectOption('text')
  await operand.getByLabel('Text value').fill('Open')
  await editor.getByRole('button', { name: 'Save operational rule', exact: true }).click()
  await expect(editor).toHaveCount(0)
  await rules.getByRole('button', { name: 'Evaluate rule', exact: true }).click()
  const preview = page.getByRole('form', { name: 'Evaluate operational rule', exact: true })
  await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(door)
  await preview.getByLabel('Evaluate at time').fill('7')
  await preview.getByRole('button', { name: 'Preview rule', exact: true }).click()
  await expect(preview.getByRole('region', { name: 'Rule result', exact: true })).toContainText('Passed', { timeout: 60_000 })
  await preview.getByRole('button', { name: 'Save finding', exact: true }).click()
  await expect(preview).toHaveCount(0)
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: /^Places/ }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Door\b/ }).click()
  const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
  await expect(findings).toContainText('passed · time 7')
  await expect(findings.getByRole('region', { name: 'Captured case 1', exact: true })).toContainText('Actual Open · Required Open')
  await findings.screenshot({ path: info.outputPath('original-fixed-time-proof.png') })
  const read = async () => (await page.request.get(wiki + '/entries/' + door, { params: { overview: '1' } })).json()
  const before = await read()
  edit = before.edit_counter
  const original = before.article.rule_evaluations[0]
  expect(original.snapshots[0].version).toBe(2)
  expect(original.snapshots[0].definition.registry).toBe('00000000-0000-4000-8000-000000000019')
  await write({ op: 'edit_event', event_id: opening, name: 'Opening', date_precision: 'exact', tick: 9 })
  await page.reload()
  await expect(findings).toContainText('failed · time 7')
  const archived = findings.locator('#wiki-rule-check-' + original.id)
  await archived.locator(':scope > summary').click()
  await expect(archived).toContainText('Actual Open · Required Open')
  await findings.screenshot({ path: info.outputPath('corrected-and-original-proof.png') })
  const bookmark = new URL(page.url()); bookmark.hash = 'wiki-rule-check-' + original.id
  await page.goto(bookmark.href)
  await page.reload()
  await expect(archived).toHaveAttribute('open', '')
  await expect(archived).toContainText('Actual Open · Required Open')
  const after = await read()
  expect(after.article.rule_evaluations.find((row: { id: string }) => row.id === original.id).snapshots).toEqual(original.snapshots)
  expect(after.article.rule_evaluations[0].status).toBe('failed')
  edit = after.edit_counter
  const hall = await write({ op: 'create_entry', kind: 'place', name: 'Hall' })
  const call = (operator: string, args: unknown[] = [], bindings: Record<string, unknown> = {}) =>
    ({ kind: 'call', operator, args, bindings, clause: crypto.randomUUID() })
  const constant = (value: object) => ({ kind: 'const', value })
  const lookup = call('O07', [], { subject: { kind: 'role', name: 'subject' },
    field: constant({ kind: 'text', value: 'located_in' }), target: constant({ kind: 'ref', ref: { id: hall, kind: 'place' } }),
    coverage: constant({ kind: 'boolean', value: true }) })
  const definition = { ...original.snapshots[0].definition, family: crypto.randomUUID(),
    expression: call('O04', [call('O06', [original.snapshots[0].definition.expression]), call('O06', [lookup])]) }
  const mixedRevision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, definition, policy: 'flag' })
  const mixedId = await write({ op: 'record_rule_evaluation', revision_id: mixedRevision, subject_id: door, tick: 7, policy: 'flag' })
  await page.reload()
  const mixed = findings.locator('#wiki-rule-check-' + mixedId)
  await expect(mixed.getByRole('list', { name: 'Captured lookup scope', exact: true })).toContainText('Target Hall · time 7 · No matching link · Scoped completeness: true')
  await mixed.screenshot({ path: info.outputPath('captured-scoped-lookup.png') })
  const mixedSaved = (await read()).article.rule_evaluations.find((row: { id: string }) => row.id === mixedId)
  expect(mixedSaved.status).toBe('passed')
  await write({ op: 'record_fact', entry_id: door, field: 'located_in', value: hall, from_tick: 0 })
  await page.reload()
  await expect(findings.locator(':scope > details').first()).toContainText('failed · time 7')
  await mixed.locator(':scope > summary').click()
  await expect(mixed).toContainText('No matching link · Scoped completeness: true')
  const final = await read()
  expect(final.article.rule_evaluations.find((row: { id: string }) => row.id === mixedId).snapshots).toEqual(mixedSaved.snapshots)
  expect(errors).toEqual([])
  writeFileSync(info.outputPath('saved-and-reopened.json'), JSON.stringify({ world, asset, original, after, mixedSaved, final }, null, 2))
})
