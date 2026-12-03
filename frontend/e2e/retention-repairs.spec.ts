import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Page, type Locator } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })
function fixture(mode: 'finite' | 'missing' | 'followup' | 'actor' | 'audit', data: object = {}) {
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
for (const mode of ['finite', 'missing', 'followup'] as const) {
  test('saves and reopens the ' + mode + ' continuing repair through normal history', async ({ page }, info) => {
    test.setTimeout(300_000)
    page.setDefaultTimeout(25_000)
    const started = performance.now(), errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    const data = fixture(mode)
    writeFileSync(info.outputPath('retention-world.json'), JSON.stringify(data, null, 2))
    await openWorld(page, data)
    await time(page, 4)
    const grant = page.locator('#wiki-grant-' + data.grant)
    if (mode === 'finite') await page.getByRole('region', { name: 'Consistency findings', exact: true })
      .getByRole('link', { name: 'Ward Step · Retention requirements unmet', exact: true }).click()
    await grant.getByRole('button', { name: 'Review retention repairs', exact: true }).click()
    const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
    await expect(review.locator('summary').first()).toBeVisible({ timeout: 120_000 })
    if (mode === 'followup') {
      await review.getByRole('checkbox', { name: 'Keep ability access', exact: true }).uncheck()
      await review.getByLabel('Check planned assignments from time', { exact: true }).fill('3')
      await review.getByRole('button', { name: 'Update repair preview', exact: true }).click()
      await choose(review, /^End access from time 3 ·/)
      await choose(review, /^Cancel assignment ·/)
      await expect(review).toContainText('Ending access later does not repair earlier eligibility')
    } else {
      await expect(review).toContainText(mode === 'finite' ? 'from time 0 until time 6 exclusive' : 'from time 0 onward')
      await choose(review, /^Continuing credential ≥ 1 ·/)
    }
    await review.screenshot({ path: info.outputPath('retention-reviewed-plan.png') })
    const before = fixture('audit', data)
    for (const key of ['head', 'receipts', 'grant', 'acquisition', 'retention', 'facts', 'assignments', 'events', 'applications'])
      expect(before[key]).toEqual(data.before[key])
    await apply(page, review, data.source, mode === 'followup' ? 'flag' : 'strict')
    let after = fixture('audit', data)
    expect(after.head).toBe(before.head + 1); expect(after.receipts).toBe(before.receipts + 1)
    expect(after.acquisition).toEqual(before.acquisition); expect(after.events).toEqual(before.events)
    for (const original of before.retention) expect(after.retention.find((row: { id: string }) => row.id === original.id)).toEqual(original)
    expect(after.applications).toHaveLength(1)
    expect(after.applications[0].base_evaluation_id).toBe(data.base)
    expect(after.previews.length).toBeGreaterThan(0)
    expect(after.previews.every((row: { original_receipt_id: string | null; attempts: { pid: number; return_code: number; receipt_id: string | null }[] }) =>
      row.original_receipt_id === null && row.attempts.some(attempt => attempt.pid && attempt.return_code === 0 && attempt.receipt_id === null))).toBe(true)
    await page.reload()
    await expect(grant.getByRole('region', { name: 'Continuing repair history' })).toContainText('Continuing repair saved')
    if (mode === 'followup') {
      expect(after.grant.ended_at).toBe(3)
      expect(after.assignments[0].cancelled).toBe(true)
      await page.getByRole('region', { name: 'Consistency findings', exact: true })
        .getByRole('link', { name: 'Required continuing practice · Required commitment unresolved', exact: true }).click()
      await grant.getByRole('button', { name: 'Review remaining assignments', exact: true }).click()
      await choose(review, /^Review assignments after access ended at time 3 ·/)
      await choose(review, /^Cancel assignment ·/)
      await choose(review, /^Keep the assignment and reassign to Sora ·/)
      await apply(page, review, data.source)
      const final = fixture('audit', data)
      expect(final.head).toBe(after.head + 1); expect(final.receipts).toBe(after.receipts + 1)
      expect(final.grant).toEqual(after.grant); expect(final.retention).toEqual(after.retention)
      expect(final.acquisition).toEqual(before.acquisition); expect(final.events).toEqual(before.events)
      expect(final.assignments[0]).toMatchObject({ grant_id: data.replacement, cancelled: false, required: true, tick: 4 })
      expect(final.applications).toHaveLength(2)
      expect(final.applications[1].before_state[0].goal).toBe('access_dependents')
      after = final
      await page.reload()
      await expect(grant.getByRole('region', { name: 'Continuing repair history' })).toContainText('Assignment follow-up saved')
      await expect(grant.getByRole('button', { name: 'Review remaining assignments', exact: true })).toHaveCount(0)
      await character(page, 'Sora'); await time(page, 4)
      await expect(page.locator('#wiki-grant-' + data.replacement)).toContainText('Required continuing practice')
    } else {
      await grant.getByRole('region', { name: 'Continuing repair history' }).getByRole('link', { name: 'Original continuing finding', exact: true }).click()
      const original = page.locator('#wiki-grant-evaluation-' + data.base)
      await expect(original).toBeVisible()
      await expect(original).toContainText(mode === 'finite' ? 'Actual 0' : 'Actual rating unavailable')
      await original.screenshot({ path: info.outputPath('retention-original-finding.png') })
      if (mode === 'finite') {
        await time(page, 6)
        await expect(grant).toBeVisible()
        await expect(page.getByRole('heading', { name: 'Facts at time 6', exact: true })).toBeVisible()
        await expect(grant).toContainText('No retention rule applied')
        await expect(grant.getByRole('button', { name: 'Review retention repairs', exact: true })).toHaveCount(0)
        expect(after.facts.filter((row: { entry_id: string; qualifier_id: string }) => row.entry_id === data.holder && row.qualifier_id === data.trait)
          .map((row: { from_tick: number; until_tick: number | null; value: string }) => [row.from_tick, row.until_tick, row.value]).sort())
          .toEqual([[0, 6, '1'], [6, null, '0']])
      }
    }
    await page.screenshot({ path: info.outputPath('retention-saved-reopened.png'), fullPage: true })
    expect(fixture('audit', data)).toEqual(after)
    writeFileSync(info.outputPath('retention-storage.json'), JSON.stringify({ before, after }, null, 2))
    expect(errors).toEqual([])
    console.log('RETENTION_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
  })
}

test('keeps a private repair unknown until a reviewed replacement assessment is disclosed', async ({ page }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(30_000)
  const started = performance.now(), data = fixture('actor'), errors: string[] = []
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
  await choose(review, /^Private continuing credential ≥ 10 ·/)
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

test('reopens the saved finite boundary without another write', async ({ page }, info) => {
  test.skip(!process.env.CGS_E2E_RETENTION_WORLD, 'Supply the completed finite world artifact for read-only verification')
  test.setTimeout(180_000)
  const data = JSON.parse(readFileSync(process.env.CGS_E2E_RETENTION_WORLD!, 'utf8'))
  expect(data.mode).toBe('finite')
  const before = fixture('audit', data)
  expect(before.applications).toHaveLength(1)
  await openWorld(page, data)
  await time(page, 6)
  const grant = page.locator('#wiki-grant-' + data.grant)
  await expect(grant).toBeVisible({ timeout: 30_000 })
  await expect(page.getByRole('heading', { name: 'Facts at time 6', exact: true })).toBeVisible()
  await expect(grant).toContainText('No retention rule applied')
  await expect(grant.getByRole('region', { name: 'Continuing repair history' })).toContainText('until time 6 exclusive')
  await expect(grant.getByRole('button', { name: 'Review retention repairs', exact: true })).toHaveCount(0)
  const future = before.facts.find((row: { entry_id: string; qualifier_id: string; from_tick: number; value: string }) =>
    row.entry_id === data.holder && row.qualifier_id === data.trait && row.from_tick === 6 && row.value === '0')
  expect(future).toBeDefined()
  await expect(page.locator('#wiki-record-' + future.id)).toBeVisible()
  await page.screenshot({ path: info.outputPath('finite-boundary-loaded.png'), fullPage: true })
  expect(fixture('audit', data)).toEqual(before)
  writeFileSync(info.outputPath('finite-boundary-storage.json'), JSON.stringify(before, null, 2))
})
