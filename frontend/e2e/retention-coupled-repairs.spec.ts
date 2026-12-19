import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Page, type Locator } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })
function fixture(mode: 'finite' | 'missing' | 'followup' | 'actor' | 'audit' | 'source-single' | 'source-pair' | 'source-flag' | 'source-actor' | 'inherited-combined' | 'inherited-flag' | 'inherited-actor' | 'inherited-coupled', data: object = {}) {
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
test('combines the two dated requirements with distinct class and own record values', async ({ page, context }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(30_000)
  const started = performance.now(), data = fixture('inherited-coupled'), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  writeFileSync(info.outputPath('coupled-world.json'), JSON.stringify(data, null, 2))
  await openWorld(page, data)
  await time(page, 0)
  const grant = page.locator('#wiki-grant-' + data.grant)
  await page.getByRole('region', { name: 'Consistency findings', exact: true })
    .getByRole('link', { name: 'Ward Step · Retention requirements unmet', exact: true }).first().click()
  await grant.getByRole('button', { name: 'Review retention repairs', exact: true }).click()
  const review = page.getByRole('region', { name: 'Review retention repairs', exact: true })
  const root = review.locator('ul[aria-label="Repair options"] > li > details.wiki-repair-option').first()
  await expect(root.locator(':scope > summary')).toContainText('Correct original records', { timeout: 120_000 })
  await root.locator(':scope > summary').click()
  await root.getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
  await expect(root).toContainText('Sora continuing eligibility from time 1 until time 2 exclusive')
  await expect(root).toContainText('Review the dated conditions together: from time 2 until time 3 exclusive')
  const save = review.getByRole('form', { name: 'Apply reviewed repair', exact: true })
  await expect(save.getByRole('button', { name: 'Apply reviewed repair', exact: true })).toBeDisabled()
  const children = root.locator('ul.wiki-repair-follow-ups > li > details.wiki-repair-option')
  const child = children.filter({ has: page.locator('summary').filter({ hasText: /^Correct original records · Focus ≥ 20/ }) }).first()
  await child.locator(':scope > summary').click()
  await expect(child).toContainText('Original record owner: Sora.')
  await expect(child).toContainText('Recorded value 3 → proposed 20')
  await expect(child.getByRole('list', { name: 'Repair conditions', exact: true })).toContainText('Focus rating ≥ 10')
  await expect(child.getByRole('list', { name: 'Repair conditions', exact: true })).toContainText('Focus rating ≥ 20')
  await expect(child.getByRole('list', { name: 'Repair conditions', exact: true }).getByText('Focus rating ≤ 25 rating levels', { exact: true })).toHaveCount(2)
  await expect(child.getByRole('link', { name: 'Saved feasibility finding', exact: true })).toHaveCount(2)
  await child.getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
  await expect(save.getByRole('button', { name: 'Apply reviewed repair', exact: true })).toBeEnabled()
  const tab = context.waitForEvent('page')
  await child.getByRole('link', { name: 'Review original source record in a new tab', exact: true }).click()
  const original = await tab
  await expect(original.getByRole('heading', { name: 'Sora', exact: true })).toBeVisible()
  await expect(original.locator('#wiki-record-' + data.peer_fact)).toContainText('3 · Unit unspecified')
  await original.screenshot({ path: info.outputPath('dated-own-record-alternate-history.png'), fullPage: true })
  await original.close()
  const fixedTab = context.waitForEvent('page')
  const fixedLink = child.getByRole('link', { name: 'Saved feasibility finding', exact: true }).first()
  const fixedId = new URL((await fixedLink.getAttribute('href'))!, 'http://127.0.0.1:8076').hash
  await fixedLink.click()
  const feasibility = await fixedTab
  await expect(feasibility.getByRole('heading', { name: 'Sora', exact: true })).toBeVisible()
  await expect(feasibility.locator(fixedId)).toContainText('25')
  await feasibility.screenshot({ path: info.outputPath('dated-fixed-condition-alternate-history.png'), fullPage: true })
  await feasibility.close()
  await expect(child.getByRole('radio', { name: 'Choose this option', exact: true }).first()).toBeChecked()
  await review.screenshot({ path: info.outputPath('coupled-dated-conditions-review.png') })
  const before = fixture('audit', data)
  for (const key of ['head', 'receipts', 'facts', 'events', 'boundaries', 'applied_ends', 'applications', 'proofs', 'peer'])
    expect(before[key]).toEqual(data.before[key])
  await apply(page, review, data.source)
  const after = fixture('audit', data)
  expect(after.head).toBe(before.head + 1)
  expect(after.receipts).toBe(before.receipts + 1)
  expect(after.applications[0].edits).toHaveLength(2)
  expect(after.facts.find((row: { id: string }) => row.id === data.fact).value).toBe('10')
  expect(after.facts.find((row: { id: string }) => row.id === data.peer_fact)).toMatchObject({ value: '20', from_tick: 1, until_tick: 3 })
  for (const key of ['events', 'boundaries', 'applied_ends', 'grant', 'acquisition']) expect(after[key]).toEqual(before[key])
  for (const side of [undefined, 'peer'] as const) for (const key of ['retention', 'proofs']) {
    const oldRows = side ? before[side][key] : before[key], newRows = side ? after[side][key] : after[key]
    for (const row of oldRows) expect(newRows.find((item: { id: string }) => item.id === row.id)).toEqual(row)
  }
  expect(after.peer.acquisition).toEqual(before.peer.acquisition)
  for (const row of before.operational) expect(after.operational.find((item: { id: string }) => item.id === row.id)).toEqual(row)
  expect(after.operational.filter((row: { source_edit: number }) => row.source_edit === after.head)).toHaveLength(3)
  await page.reload()
  const history = grant.getByRole('region', { name: 'Continuing repair history', exact: true })
  await expect(history).toContainText('Continuing repair saved')
  await history.getByText('Saved continuing repair changes', { exact: true }).click()
  await expect(history).toContainText('Recorded value 3 → proposed 20')
  await page.screenshot({ path: info.outputPath('coupled-repair-reopened.png'), fullPage: true })
  await character(page, 'Sora')
  const peer = page.locator('#wiki-grant-' + data.peer_grant)
  let currentEvaluation = ''
  for (const tick of [1, 2, 3, 7]) {
    const pending = page.waitForResponse(reply => {
      const url = new URL(reply.url())
      return url.pathname.endsWith('/wiki/entries/' + data.peer_holder) && url.searchParams.get('at') === String(tick)
        && reply.request().method() === 'GET'
    })
    await time(page, tick)
    const response = await pending
    expect(response.status()).toBe(200)
    const body = await response.json()
    const learned = body.article.learned_abilities.find((row: { id: string }) => row.id === data.peer_grant)
    expect(learned.current_retention).toMatchObject({ status: 'passed', source_edit: after.head })
    currentEvaluation = learned.current_retention.evaluation_id
    const current = peer.locator('#wiki-grant-evaluation-' + currentEvaluation)
    await expect(current.locator(':scope > summary')).toHaveText(new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
    await expect(current).toHaveAttribute('open', '')
  }
  await page.reload()
  await expect(peer.locator('#wiki-grant-evaluation-' + currentEvaluation + ' > summary')).toHaveText(
    new RegExp('^Retention requirements met · time .* · review revision ' + after.head + '$'))
  await page.screenshot({ path: info.outputPath('dated-credential-reopened.png'), fullPage: true })
  expect(fixture('audit', data)).toEqual(after)
  writeFileSync(info.outputPath('coupled-storage.json'), JSON.stringify({ before, after }, null, 2))
  expect(errors).toEqual([])
  console.log('COUPLED_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
})

test('reopens the saved dated current findings without another write', async ({ page }, info) => {
  test.skip(!process.env.CGS_E2E_COUPLED_SAVED_WORLD, 'Use the preserved whole-journey world for this read-only audit.')
  test.setTimeout(180_000)
  const data = JSON.parse(readFileSync(process.env.CGS_E2E_COUPLED_SAVED_WORLD!, 'utf8'))
  const before = fixture('audit', data)
  await openWorld(page, data)
  await character(page, 'Sora')
  for (const tick of [1, 2, 3, 7]) {
    const pending = page.waitForResponse(reply => {
      const url = new URL(reply.url())
      return url.pathname.endsWith('/wiki/entries/' + data.peer_holder) && url.searchParams.get('at') === String(tick)
        && reply.request().method() === 'GET'
    })
    await time(page, tick)
    const response = await pending
    expect(response.status()).toBe(200)
    const body = await response.json()
    const grant = body.article.learned_abilities.find((row: { id: string }) => row.id === data.peer_grant)
    expect(grant.current_retention.status).toBe('passed')
    const current = page.locator('#wiki-grant-evaluation-' + grant.current_retention.evaluation_id)
    await expect(current.locator(':scope > summary')).toHaveText(new RegExp('^Retention requirements met · time .* · review revision ' + before.head + '$'))
    await expect(current).toHaveAttribute('open', '')
  }
  await page.screenshot({ path: info.outputPath('dated-current-finding-loaded.png'), fullPage: true })
  expect(fixture('audit', data)).toEqual(before)
  writeFileSync(info.outputPath('read-only-storage.json'), JSON.stringify(before, null, 2))
})
