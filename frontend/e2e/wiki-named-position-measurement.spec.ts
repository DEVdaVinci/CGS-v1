import { expect, test } from '@playwright/test'

test('retains the reviewed named-position measurement’s exact unit after its declaration changes', async ({ page, baseURL }, info) => {
  test.setTimeout(120_000)
  const target = new URL(baseURL!)
  if (target.hostname !== '127.0.0.1' || target.port === '8000') throw new Error('Use an isolated E08 target.')
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()

  const title = 'Named position measurement ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', {
      data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }
  const door = await write({ op: 'create_entry', kind: 'person', name: 'Measured witness' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Canonical inspection record' })
  const resource = await write({ op: 'create_entry', kind: 'resource', name: 'River currency' })
  const citation = await write({ op: 'create_entry', kind: 'source', name: 'Original mint ledger' })
  const unit = await write({ op: 'record_fact', entry_id: resource, field: 'unit', value: 'tokens', from_tick: 0,
    citation_id: citation })
  const actor = await write({ op: 'create_entry', kind: 'person', name: 'Inspection witness' })
  const event = await write({ op: 'record_event', name: 'Measurement inspection', date_precision: 'exact', tick: 10 })
  const basis = { basis: 'world_authored_canon', source_id: source, policy: 'flag' }
  const first = await write({ ...basis, op: 'record_event_step', event_id: event, name: 'Before the inspection', ordinal: 1 })
  const flash = await write({ ...basis, op: 'record_event_step', event_id: event, name: 'Inspection flash', ordinal: 2 })
  const last = await write({ ...basis, op: 'record_event_step', event_id: event, name: 'Unselected inspection close', ordinal: 3 })
  await write({ ...basis, op: 'record_history_coverage', entry_id: door, field: 'resource_amount', qualifier_id: resource, selection: 'slot',
    scope: 'all_producers', initial_state_complete: true,
    from: { kind: 'event_step', event_id: event, step_id: first },
    through: { kind: 'event_step', event_id: event, step_id: last } })
  await write({ ...basis, op: 'record_canonical_history', intent: 'canonical_history', event_id: event,
    step_id: flash, entry_id: door, field: 'resource_amount', qualifier_id: resource, value: '8', declaration: 'value', persistence: 'instant' })

  await page.reload()
  const entries = page.getByRole('navigation', { name: 'Wiki entries' })
  const history = page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true })
  await page.getByRole('link', { name: /^Characters\b/ }).first().click()
  await entries.getByRole('link', { name: /^Measured witness\b/ }).click()
  await history.click()
  const panel = page.getByRole('region', { name: 'Canonical history', exact: true })
  await panel.getByRole('button', { name: 'Assess canonical state', exact: true }).click()
  await panel.getByRole('combobox', { name: 'Assessment occurrence', exact: true }).selectOption(event)
  await panel.getByRole('combobox', { name: 'Assessment occurrence position', exact: true }).selectOption(flash)
  await panel.getByRole('combobox', { name: 'History field', exact: true }).selectOption('resource_amount')
  await panel.getByRole('combobox', { name: 'Slot qualifier', exact: true }).selectOption(resource)
  await panel.getByRole('button', { name: 'Assess state', exact: true }).click()
  const result = panel.getByRole('region', { name: 'State assessment result' })
  await expect(result.getByText('8', { exact: true })).toBeVisible({ timeout: 30_000 })
  const review = result.getByRole('button', { name: 'Review as actor lesson', exact: true })
  await review.click()
  const teaching = panel.getByRole('form', { name: 'Review named position lesson', exact: true })
  await teaching.getByRole('button', { name: 'Review captured disclosure', exact: true }).click()
  const disclosure = teaching.getByRole('region', { name: 'Reviewed named position' })
  await expect(disclosure.getByText(/Measurement inspection.*Inspection flash/)).toBeVisible()
  await expect(disclosure.getByText('8 tokens', { exact: true })).toBeVisible()
  await expect(disclosure.getByText(/Unselected inspection close|Original mint ledger/)).toHaveCount(0)
  await teaching.getByRole('combobox', { name: 'Actor', exact: true }).selectOption(actor)
  await teaching.getByRole('spinbutton', { name: 'Learned at time', exact: true }).fill('20')
  await teaching.getByRole('textbox', { name: 'How they learned it', exact: true }).fill('Attended the flash')
  await teaching.getByRole('checkbox', { name: 'Teach this reviewed conclusion', exact: true }).check()
  await teaching.screenshot({ path: info.outputPath('candidate-author-measured-position.png') })

  const saving = page.waitForResponse(response => response.url().endsWith('/changes') && response.request().method() === 'POST')
  await teaching.getByRole('button', { name: 'Save position lesson', exact: true }).click()
  const saved = await saving
  expect(saved.status(), await saved.text()).toBe(200)
  const receipt = await saved.json()
  const lesson = receipt.record_id
  edit = receipt.edit_counter
  await write({ op: 'correct_fact', assertion_id: unit, value: 'marks' })
  await page.getByRole('link', { name: /^Characters\b/ }).first().click()
  await entries.getByRole('link', { name: /^Inspection witness\b/ }).click()
  await history.click()
  async function viewpoint(at: number) {
    await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(actor)
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill(String(at))
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Rule and award knowledge', exact: true })).toBeVisible()
  }
  const actorPanel = page.getByRole('region', { name: 'Rule and award knowledge', exact: true })
  await viewpoint(19)
  await expect(actorPanel.getByText('Attended the flash', { exact: true })).toHaveCount(0)
  await viewpoint(20)
  await expect(actorPanel.getByText('Attended the flash', { exact: true })).toBeVisible()
  await page.reload()
  const check = actorPanel.getByRole('form', { name: 'Check taught position', exact: true })
  await expect(check.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true })).toHaveValue('20')
  const checking = page.waitForResponse(response => response.url().includes('/actor-position-lessons/' + actor + '/' + lesson))
  await check.getByRole('button', { name: 'Check taught position', exact: true }).click()
  const checked = await checking
  expect(checked.status(), await checked.text()).toBe(200)
  const actorResult = check.getByRole('region', { name: 'Permitted named position result', exact: true })
  await expect(actorResult.getByText(/Measurement inspection.*Inspection flash/)).toBeVisible()
  await expect(actorResult.getByText('8 tokens', { exact: true })).toBeVisible()
  await expect(actorResult.getByRole('link', { name: 'View permitted lesson', exact: true })).toHaveAttribute('href', '#wiki-record-' + lesson)
  await expect(actorPanel.getByText(/Unselected inspection close|Canonical inspection record/)).toHaveCount(0)
  await actorPanel.screenshot({ path: info.outputPath('candidate-actor-measured-position.png') })
})
