import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Page, type Locator } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })
function fixture(mode: 'finite' | 'missing' | 'followup' | 'actor' | 'audit' | 'source-single' | 'source-pair' | 'source-flag' | 'source-actor' | 'source-root' | 'source-root-preserve', data: object = {}) {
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
test('repairs both original producers from the earliest continuing finding', async ({ page, context }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(30_000)
  const started = performance.now(), data = fixture('source-root'), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  writeFileSync(info.outputPath('root-world.json'), JSON.stringify(data, null, 2))
  await openWorld(page, data)
  await time(page, 0)
  const grant = page.locator('#wiki-grant-' + data.grant)
  await page.getByRole('region', { name: 'Consistency findings', exact: true })
    .getByRole('link', { name: 'Ward Step · Retention requirements unmet', exact: true }).first().click()
  await grant.getByRole('button', { name: 'Review retention repairs', exact: true }).click()
  const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
  const option = await choose(review, /^Correct original records · Focus ≥ 10.*2 proposed changes$/)
  await expect(option).toContainText('Also preserve continuing eligibility from time 4 until time 8 exclusive.')
  await expect(option).toContainText('Also preserve continuing eligibility from time 8 until time 11 exclusive.')
  await expect(option.getByLabel('Original record scope')).toHaveCount(2)
  await expect(option.getByText('Recorded value 5 → proposed 10', { exact: true })).toHaveCount(2)
  const later = data.before.facts.find((row: { field: string; opened_by_id: string | null }) => row.field === 'actual_rating' && row.opened_by_id !== null)
  const tab = context.waitForEvent('page')
  const originalLink = option.locator('a[href*="' + later.id + '"]').filter({ hasText: 'Review original source record in a new tab' })
  await originalLink.click()
  const original = await tab
  await expect(original.getByRole('heading', { name: 'Mira', exact: true })).toBeVisible()
  await expect(original.locator('#wiki-record-' + later.id)).toContainText('5 · Unit unspecified')
  await original.screenshot({ path: info.outputPath('later-producer-alternate-history.png'), fullPage: true })
  await original.close()
  await expect(option.getByRole('radio', { name: 'Choose this option', exact: true })).toBeChecked()
  await review.screenshot({ path: info.outputPath('earliest-root-source-review.png') })
  const before = fixture('audit', data)
  for (const key of ['head', 'receipts', 'facts', 'events', 'boundaries', 'applied_ends', 'applications', 'retention', 'proofs'])
    expect(before[key]).toEqual(data.before[key])
  await apply(page, review, data.source)
  const after = fixture('audit', data)
  expect(after.head).toBe(before.head + 1)
  expect(after.receipts).toBe(before.receipts + 1)
  expect(after.applications[0].edits).toHaveLength(2)
  for (const id of [data.fact, later.id]) expect(after.facts.find((row: { id: string }) => row.id === id).value).toBe('10')
  for (const key of ['events', 'boundaries', 'applied_ends', 'grant', 'acquisition', 'operational']) expect(after[key]).toEqual(before[key])
  for (const key of ['retention', 'proofs']) for (const row of before[key])
    expect(after[key].find((item: { id: string }) => item.id === row.id)).toEqual(row)
  await page.reload()
  const history = grant.getByRole('region', { name: 'Continuing repair history', exact: true })
  await expect(history).toContainText('Continuing repair saved')
  await history.getByText('Saved continuing repair changes', { exact: true }).click()
  await expect(history.getByText('Recorded value 5 → proposed 10', { exact: true })).toHaveCount(2)
  await page.screenshot({ path: info.outputPath('earliest-root-repair-reopened.png'), fullPage: true })
  let currentEvaluation = ''
  for (const tick of [3, 4, 7, 8, 10]) {
    const pending = page.waitForResponse(reply => {
      const url = new URL(reply.url())
      return url.pathname.endsWith('/wiki/entries/' + data.holder) && url.searchParams.get('at') === String(tick)
        && reply.request().method() === 'GET'
    })
    await time(page, tick)
    const response = await pending
    expect(response.status()).toBe(200)
    const body = await response.json(), learned = body.article.learned_abilities.find((row: { id: string }) => row.id === data.grant)
    expect(learned.current_retention).toMatchObject({ status: 'passed', source_edit: after.head })
    currentEvaluation = learned.current_retention.evaluation_id
    const current = grant.locator('#wiki-grant-evaluation-' + currentEvaluation)
    await expect(current.locator(':scope > summary')).toHaveText(new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
    await expect(current).toHaveAttribute('open', '')
  }
  await page.reload()
  await expect(grant.locator('#wiki-grant-evaluation-' + currentEvaluation + ' > summary')).toHaveText(
    new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
  await page.screenshot({ path: info.outputPath('root-history-current-findings.png'), fullPage: true })
  expect(fixture('audit', data)).toEqual(after)
  writeFileSync(info.outputPath('root-storage.json'), JSON.stringify({ before, after }, null, 2))
  expect(errors).toEqual([])
  console.log('ROOT_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
})

test('preserves the higher passed period while correcting only the later producer', async ({ page, context }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(30_000)
  const started = performance.now(), data = fixture('source-root-preserve'), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  writeFileSync(info.outputPath('preservation-world.json'), JSON.stringify(data, null, 2))
  await openWorld(page, data)
  await time(page, 5)
  const grant = page.locator('#wiki-grant-' + data.grant)
  await grant.getByRole('button', { name: 'Review retention repairs', exact: true }).click()
  const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
  const option = review.locator('ul[aria-label="Repair options"] > li > details.wiki-repair-option')
    .filter({ has: page.locator('a[href*="' + data.fact + '"]') })
    .filter({ has: page.locator('summary').filter({ hasText: /^Correct original records · Focus ≥ 10.*1 proposed change$/ }) })
  await expect(option).toHaveCount(1, { timeout: 120_000 })
  await option.locator(':scope > summary').click()
  await option.getByRole('radio', { name: 'Choose this option', exact: true }).check()
  await expect(option).toContainText('Recorded value 3 → proposed 10')
  await expect(option).not.toContainText('Recorded value 20 → proposed 10')
  await expect(option).toContainText('Also preserve continuing eligibility from time 0 until time 2 exclusive.')
  const condition = option.getByRole('list', { name: 'Repair conditions', exact: true }).locator('li')
    .filter({ hasText: 'Focus rating ≥ 15' })
  await expect(condition).toHaveCount(1)
  const tab = context.waitForEvent('page')
  await condition.getByRole('link', { name: 'Captured condition evidence', exact: true }).first().click()
  const original = await tab
  await expect(original.getByRole('heading', { name: 'Mira', exact: true })).toBeVisible()
  const earlier = original.locator('#wiki-grant-evaluation-' + data.earlier_evaluation)
  await expect(earlier).toBeVisible()
  if (await earlier.getAttribute('open') === null) await earlier.locator(':scope > summary').click()
  await expect(earlier).toContainText('Actual 20 · Required ≥ 15')
  await original.screenshot({ path: info.outputPath('higher-passed-condition-alternate-history.png'), fullPage: true })
  await original.close()
  await expect(option.getByRole('radio', { name: 'Choose this option', exact: true })).toBeChecked()
  await review.screenshot({ path: info.outputPath('higher-passed-period-review.png') })
  const before = fixture('audit', data)
  for (const key of ['head', 'receipts', 'facts', 'retention', 'proofs', 'events', 'boundaries', 'applied_ends', 'applications'])
    expect(before[key]).toEqual(data.before[key])
  await apply(page, review, data.source)
  const after = fixture('audit', data)
  expect(after.head).toBe(before.head + 1)
  expect(after.receipts).toBe(before.receipts + 1)
  expect(after.applications[0].edits).toHaveLength(1)
  expect(after.facts.find((row: { id: string }) => row.id === data.fact).value).toBe('10')
  expect(after.facts.find((row: { id: string }) => row.id === data.earlier_fact)).toEqual(before.facts.find((row: { id: string }) => row.id === data.earlier_fact))
  for (const key of ['events', 'boundaries', 'applied_ends', 'grant', 'acquisition', 'operational']) expect(after[key]).toEqual(before[key])
  for (const key of ['retention', 'proofs']) for (const row of before[key])
    expect(after[key].find((item: { id: string }) => item.id === row.id)).toEqual(row)
  let currentEvaluation = ''
  for (const tick of [0, 1, 2, 4, 7, 8, 10]) {
    const pending = page.waitForResponse(reply => {
      const url = new URL(reply.url())
      return url.pathname.endsWith('/wiki/entries/' + data.holder) && url.searchParams.get('at') === String(tick)
        && reply.request().method() === 'GET'
    })
    await time(page, tick)
    const response = await pending
    expect(response.status()).toBe(200)
    const body = await response.json(), learned = body.article.learned_abilities.find((row: { id: string }) => row.id === data.grant)
    expect(learned.current_retention).toMatchObject({ status: 'passed', source_edit: after.head })
    currentEvaluation = learned.current_retention.evaluation_id
    await expect(grant.locator('#wiki-grant-evaluation-' + currentEvaluation + ' > summary')).toHaveText(
      new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
  }
  await page.reload()
  await expect(grant.locator('#wiki-grant-evaluation-' + currentEvaluation + ' > summary')).toHaveText(
    new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
  await page.screenshot({ path: info.outputPath('higher-passed-period-reopened.png'), fullPage: true })
  expect(fixture('audit', data)).toEqual(after)
  writeFileSync(info.outputPath('preservation-storage.json'), JSON.stringify({ before, after }, null, 2))
  expect(errors).toEqual([])
  console.log('ROOT_PRESERVATION_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
})
