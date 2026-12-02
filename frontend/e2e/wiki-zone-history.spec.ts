import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('canonical zone histories preserve earlier browser drafts and reopen conditional saved evidence', async ({ page }, info) => {
  test.setTimeout(240_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  function storage() {
    const source = readFileSync(new URL('./fixtures/wiki_zone_history.py', import.meta.url), 'utf8')
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: "import os\nos.environ['CGS_E2E_ALLOW_FIXTURES']='1'\n" + source, encoding: 'utf8', timeout: 60_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_ZONE_HISTORY='))!.slice('CGS_ZONE_HISTORY='.length))
  }
  const before = storage(), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.request.get('/')
  expect(root.status()).toBe(200)
  expect(await root.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  const asset = await page.request.get('/static/cgs/assets/' + process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(asset.status()).toBe(200)
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(before.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: before.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  const emission = before.request.emission_revision
  const ability = before.entries.find((row: any) => row.kind === 'ability' && row.name === 'Fireball').id
  const key = `cgs.wiki-preview.${before.account}.${before.world}.${emission}`
  const oldDraft = { edit: before.canonical.head, targets: before.request.targets, tick: '7', invocation: before.request.invocation_id, key: before.old_key }
  await page.evaluate(({ key, oldDraft }) => sessionStorage.setItem(key, JSON.stringify(oldDraft)), { key, oldDraft })
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Fireball Ability', exact: true }).click()
  await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
  let form = page.getByRole('form', { name: 'Preview shared response', exact: true })
  await expect(form.getByLabel('Preview at time')).toHaveValue('7')
  await form.getByRole('button', { name: 'Open earlier response preview', exact: true }).click()
  const historical = form.getByRole('region', { name: 'Earlier response preview', exact: true })
  await expect(historical.getByRole('region', { name: 'Response for Ceramic tile', exact: true })).toContainText('Proposed increment +4')
  await form.getByRole('button', { name: 'Run response preview', exact: true }).click()
  const current = form.locator(':scope > section[aria-label="Shared response result"]')
  await expect(current.getByRole('region', { name: 'Excluded direct zone contacts' })).toContainText('Ceramic tile', { timeout: 90_000 })
  await expect(current.getByRole('region', { name: 'Response for Ceramic tile', exact: true })).toHaveCount(0)
  await current.getByRole('button', { name: 'Show captured response histories', exact: true }).click()
  await expect(current.getByRole('region', { name: 'Captured response histories' })).toContainText('1 of 1 cases')
  expect(await page.evaluate(({ key, oldKey }) => JSON.parse(sessionStorage.getItem(key + '.earlier.' + oldKey)!), { key, oldKey: before.old_key })).toEqual(oldDraft)
  await form.screenshot({ path: info.outputPath('earlier-and-current-zone-preview.png') })
  await form.getByRole('button', { name: 'Close preview', exact: true }).click()
  await page.reload()
  await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
  form = page.getByRole('form', { name: 'Preview shared response', exact: true })
  await form.getByRole('button', { name: 'Run response preview', exact: true }).click()
  await expect(form.getByRole('region', { name: 'Excluded direct zone contacts' })).toContainText('Ceramic tile')
  await form.getByRole('button', { name: 'Close preview', exact: true }).click()
  const after = storage()
  expect(after.canonical).toEqual(before.canonical)
  expect(after.original).toEqual(before.original)

  // Author a separate disposable bounded-history world from these declarations.
  // The original exact reproducer above stays byte-for-byte unchanged.
  await page.goto('/')
  const title = 'Conditional zone histories ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  const newWikiUrl = page.url(), api = '/api/v1' + new URL(newWikiUrl).pathname.replace(/\/$/, '')
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  const ids = new Map<string, string>()
  function remap(value: any): any {
    if (typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)) {
      if (!ids.has(value)) ids.set(value, crypto.randomUUID())
      return ids.get(value)
    }
    if (Array.isArray(value)) return value.map(remap)
    if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, key === 'registry' ? item : remap(item)]))
    return value
  }
  for (const row of before.entries) ids.set(row.id, await write({ op: 'create_entry', kind: row.kind, name: row.name }))
  const facts = new Map<string, string>()
  for (const row of before.facts) facts.set(row.entry_id, await write(remap({ op: 'record_fact', entry_id: row.entry_id,
    field: row.field, value: row.value, from_tick: row.from_tick, until_tick: row.until_tick })))
  for (const row of before.definitions) ids.set(row.id, await write({ op: 'save_definition_revision', version: 1,
    supersedes: null, definition: remap(row.definition), policy: 'strict' }))
  for (const row of before.values) await write(remap({ op: 'record_property_value', ...row }))
  const entry = (name: string) => before.entries.find((row: any) => row.name === name).id
  const event = await write({ op: 'record_event', name: 'Tile departure', date_precision: 'bounded', tick: null, start_tick: 4, end_tick: 8 })
  const basis = { basis: 'world_authored_canon', source_id: ids.get(entry('Property ledger')) }
  await write({ ...basis, op: 'record_canonical_history', intent: 'canonical_history', event_id: event,
    entry_id: ids.get(entry('Ceramic tile')), field: 'located_in', qualifier_id: null, value: ids.get(entry('Outside hall')),
    declaration: 'value', persistence: 'standing', end_assertion_id: facts.get(entry('Ceramic tile')) })
  await write({ ...basis, op: 'record_history_coverage', entry_id: ids.get(entry('Ceramic tile')), field: 'located_in', qualifier_id: null,
    selection: 'slot', scope: 'all_producers', initial_state_complete: false, from: { kind: 'event', event_id: event }, through: { kind: 'tick', tick: 10 } })
  await page.goto(newWikiUrl + '?entry=' + ids.get(ability))
  await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
  form = page.getByRole('form', { name: 'Preview shared response', exact: true })
  await form.getByRole('listbox', { name: 'Intended targets' }).selectOption([ids.get(entry('Ceramic tile'))!])
  await form.getByLabel('Preview at time').fill('7')
  await form.getByRole('button', { name: 'Run response preview', exact: true }).click()
  await expect(form).toContainText('No unconditional effects bundle is available.', { timeout: 90_000 })
  await expect(form.getByRole('region', { name: 'Possible exposure' })).toContainText('Ceramic tile')
  await form.getByRole('button', { name: 'Show captured response histories', exact: true }).click()
  await expect(form.getByRole('region', { name: 'Captured response histories' })).toContainText('2 of 2 cases')
  await form.screenshot({ path: info.outputPath('conditional-zone-preview.png') })
  await form.getByRole('button', { name: 'Save preview evidence', exact: true }).click()
  await expect(form).toHaveCount(0, { timeout: 90_000 })
  await page.reload()
  let history = page.getByRole('region', { name: 'Shared response history' })
  await expect(history).toContainText('No unconditional effects bundle is available.')
  await history.getByRole('button', { name: 'Show captured response histories', exact: true }).click()
  await expect(history).toContainText('2 of 2 cases')
  await history.screenshot({ path: info.outputPath('reopened-saved-zone-history.png') })
  await history.getByRole('link', { name: 'Warming', exact: true }).first().click()
  await expect(page.getByRole('heading', { name: 'Warming', exact: true })).toBeVisible()
  const responseHistory = page.getByRole('region', { name: 'Shared response history' })
  await expect(responseHistory).toContainText('No unconditional effects bundle is available.')
  await responseHistory.getByRole('button', { name: 'Show captured response histories', exact: true }).click()
  await expect(responseHistory).toContainText('2 of 2 cases')
  await responseHistory.screenshot({ path: info.outputPath('response-article-zone-history.png') })
  const saved = await (await page.request.get(api + '/entries/' + ids.get(ability), { params: { overview: 'true' } })).json()
  expect(saved.article.response_history[0].resource.temporal_history.kind).toBe('response_temporal_proof')
  expect(saved.article.response_history[0].resource.result.effects).toEqual([])
  writeFileSync(info.outputPath('zone-history-browser.json'), JSON.stringify({ before, after, newWorld: newWikiUrl, saved }, null, 2))
  expect(errors).toEqual([])
})
