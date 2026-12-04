import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Page, type Locator } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })
function fixture(mode: 'finite' | 'missing' | 'followup' | 'actor' | 'audit' | 'source-single' | 'source-pair' | 'source-flag' | 'source-actor', data: object = {}) {
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  if (mode === 'finite' && process.env.CGS_E2E_RETENTION_WORLD) {
    const saved = JSON.parse(readFileSync(process.env.CGS_E2E_RETENTION_WORLD, 'utf8'))
    expect(saved.mode).toBe('finite')
    const current = fixture('audit', saved)
    for (const key of ['head', 'receipts', 'grant', 'acquisition', 'retention', 'facts', 'assignments', 'events', 'applications'])
      expect(current[key]).toEqual(saved.before[key])
    return saved
  }
  const values = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_RETENTION_MODE: mode, CGS_E2E_RETENTION_DATA: JSON.stringify(data) }
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD', container, 'python', 'manage.py', 'shell'], {
    input: 'import os\nos.environ.update(' + JSON.stringify(values) + ')\n'
      + readFileSync(new URL('./fixtures/wiki_retention_repairs.py', import.meta.url), 'utf8'), encoding: 'utf8', timeout: 180_000,
  })
  return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_RETENTION_REPAIR='))!.slice('CGS_RETENTION_REPAIR='.length))
}
async function openWorld(page: Page, data: { title: string; holder_name: string }) {
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS!)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(data.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: data.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await character(page, data.holder_name)
}
async function character(page: Page, name: string) {
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: new RegExp('^' + name + '\\b') }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
}
async function time(page: Page, tick: number, actor?: string) {
  if (actor !== undefined) await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(actor)
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill(String(tick))
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
}
async function choose(review: Locator, title: RegExp) {
  const summary = review.locator('summary').filter({ hasText: title })
  await expect(summary).toHaveCount(1, { timeout: 120_000 })
  const option = summary.locator('..')
  if (await option.getAttribute('open') === null) await summary.click()
  await option.getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
  return option
}
async function apply(page: Page, review: Locator, source: string, policy: 'strict' | 'flag' = 'strict') {
  const form = review.getByRole('form', { name: 'Apply reviewed repair', exact: true })
  await form.getByRole('combobox', { name: 'Repair source', exact: true }).selectOption(source)
  await form.getByRole('combobox', { name: 'Repair save policy', exact: true }).selectOption(policy)
  const pending = page.waitForResponse(reply => reply.url().endsWith('/wiki/changes') && reply.request().method() === 'POST')
  await form.getByRole('button', { name: 'Apply reviewed repair', exact: true }).click()
  let reply = await pending
  for (let step = 0; reply.status() === 202 && step < 24; step++) {
    const next = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
    reply = await next
  }
  expect(reply.status(), await reply.text()).toBe(200)
  await expect(review).toHaveCount(0)
}
for (const mode of ['source-single', 'source-pair', 'source-flag'] as const) {
  test('reviews and reopens ' + mode + ' without moving uncertain occurrences', async ({ page, context }, info) => {
    test.setTimeout(300_000)
    page.setDefaultTimeout(30_000)
    const started = performance.now(), data = fixture(mode), errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    writeFileSync(info.outputPath('source-world.json'), JSON.stringify(data, null, 2))
    await openWorld(page, data)
    await time(page, mode === 'source-pair' ? 5 : 0)
    const grant = page.locator('#wiki-grant-' + data.grant)
    if (mode === 'source-single') await page.getByRole('region', { name: 'Consistency findings', exact: true })
      .getByRole('link', { name: 'Ward Step · Retention requirements unmet', exact: true }).first().click()
    await grant.getByRole('button', { name: 'Review retention repairs', exact: true }).click()
    const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
    const option = await choose(review, new RegExp('^Correct original records · Focus ≥ 10 · ' + (mode === 'source-pair' ? '2 proposed changes' : '1 proposed change') + '$'))
    await expect(option).toContainText('between times 4 and 8')
    await expect(review).toContainText('This can affect history outside the selected continuing interval.')
    const sourceTab = context.waitForEvent('page')
    await option.locator('a[href*="' + data.fact + '"]')
      .filter({ hasText: 'Review original source record in a new tab' }).click()
    const record = await sourceTab
    await expect(record.locator('#wiki-record-' + data.fact)).toBeVisible()
    await expect(record.locator('#wiki-record-' + data.fact)).toContainText('5')
    await record.screenshot({ path: info.outputPath('original-source-history.png'), fullPage: true })
    await record.close()
    const before = fixture('audit', data)
    for (const key of ['head', 'receipts', 'facts', 'events', 'boundaries', 'applied_ends', 'applications', 'proofs'])
      expect(before[key]).toEqual(data.before[key])
    if (mode === 'source-flag') await expect(review.getByRole('form', { name: 'Apply reviewed repair' })
      .getByRole('button', { name: 'Apply reviewed repair', exact: true })).toBeDisabled()
    await review.screenshot({ path: info.outputPath('reviewed-original-record-scope.png') })
    await apply(page, review, data.source, mode === 'source-flag' ? 'flag' : 'strict')
    const after = fixture('audit', data)
    expect(after.head).toBe(before.head + 1)
    expect(after.receipts).toBe(before.receipts + 1)
    for (const key of ['events', 'boundaries', 'applied_ends', 'grant', 'acquisition']) expect(after[key]).toEqual(before[key])
    for (const key of ['retention', 'proofs']) for (const original of before[key])
      expect(after[key].find((row: { id: string }) => row.id === original.id)).toEqual(original)
    expect(after.boundaries.length).toBeGreaterThan(0)
    expect(after.applications).toHaveLength(1)
    expect(after.applications[0].before_state[0].version).toBe(2)
    expect(after.applications[0].edits).toHaveLength(mode === 'source-pair' ? 2 : 1)
    expect(after.applications[0].edits.every((edit: { action: string }) => edit.action === 'correct_source')).toBe(true)
    for (const edit of after.applications[0].edits) {
      const original = before.facts.find((row: { id: string }) => row.id === edit.effective.record.id)
      const saved = after.facts.find((row: { id: string }) => row.id === original.id)
      expect(saved.value).toBe('10')
      for (const key of ['from_tick', 'until_tick', 'opened_by_id', 'closed_by_id']) expect(saved[key]).toEqual(original[key])
    }
    await page.reload()
    const history = grant.getByRole('region', { name: 'Continuing repair history', exact: true })
    await expect(history).toContainText('Continuing repair saved')
    await history.getByText('Saved continuing repair changes', { exact: true }).click()
    await expect(history).toContainText('Correct the named original record throughout its existing scope.')
    await expect(history).toContainText('between times 4 and 8')
    await history.getByRole('link', { name: 'Original continuing finding', exact: true }).click()
    await expect(page.locator('#wiki-grant-evaluation-' + data.base)).toBeVisible()
    await page.screenshot({ path: info.outputPath('source-repair-saved-reopened.png'), fullPage: true })
    if (mode === 'source-flag') {
      await time(page, 11)
      await expect(grant).toContainText('Retention needs evidence')
      await expect(grant.getByRole('button', { name: 'Review retention repairs', exact: true })).toBeVisible()
    }
    expect(fixture('audit', data)).toEqual(after)
    writeFileSync(info.outputPath('source-storage.json'), JSON.stringify({ before, after }, null, 2))
    expect(errors).toEqual([])
    console.log('SOURCE_REPAIR_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
  })
}

test('keeps a private repair unknown until a reviewed replacement assessment is disclosed', async ({ page }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(30_000)
  const started = performance.now(), data = fixture('source-actor'), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  writeFileSync(info.outputPath('retention-world.json'), JSON.stringify(data, null, 2))
  await openWorld(page, data)
  const panel = page.getByRole('region', { name: 'Rule and award knowledge', exact: true })
  async function check(expected: string) {
    await panel.locator('#wiki-record-' + data.use_lesson).getByRole('button', { name: 'Check from this knowledge', exact: true }).click()
    const form = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
    await form.getByRole('spinbutton', { name: 'Rule time', exact: true }).fill('0')
    const pending = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST')
    await form.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
    const reply = await pending, body = await reply.json()
    expect([200, 202]).toContain(reply.status())
    await expect(form.getByRole('heading', { name: expected, exact: true })).toBeVisible({ timeout: 120_000 })
    if (reply.status() === 200) return body
    const saved = await page.request.get(`/api/v1/worlds/${data.world}/wiki/rule-work/${body.id}/preview`)
    expect(saved.status()).toBe(200)
    return saved.json()
  }
  await time(page, 6, data.holder)
  const failed = await check('Condition unmet from permitted knowledge')
  expect(failed.outcome.value).toEqual({ kind: 'boolean', value: false })
  await time(page, 6, '')
  await page.locator('#wiki-grant-' + data.grant).getByRole('button', { name: 'Review retention repairs', exact: true }).click()
  const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
  await choose(review, /^Correct original records · Private continuing credential ≥ 10 ·/)
  await apply(page, review, data.source)
  await page.reload()
  const repaired = fixture('audit', data)
  expect(repaired.facts.find((row: { id: string }) => row.id === data.fact)).toMatchObject({ value: '10', author_only: true })
  await time(page, 6, data.holder)
  expect(await check('Condition unmet from permitted knowledge')).toEqual(failed)
  await expect(page.getByRole('main')).not.toContainText('Private continuing credential')
  await page.screenshot({ path: info.outputPath('private-repair-not-disclosed.png'), fullPage: true })
  await time(page, 7, '')
  await panel.getByRole('button', { name: 'Record rule or award knowledge', exact: true }).click()
  const teach = panel.getByRole('form', { name: 'Record artifact knowledge', exact: true })
  await teach.getByRole('combobox', { name: 'Lesson type', exact: true }).selectOption('grant_assessment')
  await teach.getByRole('combobox', { name: 'Grant to disclose', exact: true }).selectOption(data.grant)
  await teach.getByRole('spinbutton', { name: 'Assessment time', exact: true }).fill('0')
  await teach.getByRole('button', { name: 'Review disclosure', exact: true }).click()
  await expect(teach.getByRole('region', { name: 'Grant disclosure review', exact: true })).toContainText('Assessment at time 0: passed.')
  await teach.getByRole('combobox', { name: 'Replaces earlier assessment', exact: true }).selectOption(data.assessment)
  await teach.getByRole('spinbutton', { name: 'Learned at time', exact: true }).fill('7')
  await teach.getByRole('combobox', { name: 'Learning source', exact: true }).selectOption(data.private)
  await teach.getByRole('textbox', { name: 'How they learned it', exact: true }).fill('Reviewed continuing qualification correction.')
  await teach.screenshot({ path: info.outputPath('review-replacement-assessment.png') })
  await teach.getByRole('button', { name: 'Save knowledge', exact: true }).click()
  await expect(panel.getByText('Reviewed continuing qualification correction.', { exact: true })).toBeVisible()
  await page.reload()
  await time(page, 6, data.holder)
  expect(await check('Condition unmet from permitted knowledge')).toEqual(failed)
  await time(page, 7, data.holder)
  const canon = fixture('audit', data)
  const ready = await check('Activation proposed from permitted knowledge')
  expect(ready.outcome.value).toEqual({ kind: 'boolean', value: true })
  expect(ready.effects[0].arguments.after.decimal).toBe('8')
  for (const privateId of [data.private, data.trait, data.fact, repaired.applications[0].id]) expect(JSON.stringify(ready)).not.toContain(privateId)
  expect(JSON.stringify(ready)).not.toContain('source_edit')
  expect(fixture('audit', data)).toEqual(canon)
  await page.reload()
  expect(await check('Activation proposed from permitted knowledge')).toEqual(ready)
  await expect(page.getByRole('main')).not.toContainText('Private award ledger')
  await page.screenshot({ path: info.outputPath('replacement-assessment-reopened.png'), fullPage: true })
  writeFileSync(info.outputPath('retention-disclosure.json'), JSON.stringify({ failed, ready, repaired, canon }, null, 2))
  expect(errors).toEqual([])
  console.log('RETENTION_ACTOR_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
})
