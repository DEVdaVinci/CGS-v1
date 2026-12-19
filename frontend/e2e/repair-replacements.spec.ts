import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })
function fixture(mode: 'direct' | 'followup' | 'audit', data: object = {}) {
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const values = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_REPLACEMENT_MODE: mode, CGS_E2E_REPLACEMENT_DATA: JSON.stringify(data) }
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD', container, 'python', 'manage.py', 'shell'], {
    input: 'import os\nos.environ.update(' + JSON.stringify(values) + ')\n'
      + readFileSync(new URL('./fixtures/wiki_repair_replacements.py', import.meta.url), 'utf8'), encoding: 'utf8', timeout: 180_000,
  })
  return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_REPAIR_REPLACEMENT='))!.slice('CGS_REPAIR_REPLACEMENT='.length))
}
async function openWorld(page: Page, title: string) {
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS!)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
}
for (const mode of ['direct', 'followup'] as const) {
  test('reassigns active access with ' + mode + ' qualification context and reopens saved history', async ({ page }, info) => {
    test.setTimeout(300_000)
    page.setDefaultTimeout(25_000)
    const started = performance.now()
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    const data = fixture(mode)
    writeFileSync(info.outputPath('replacement-world.json'), JSON.stringify(data, null, 2))
    await openWorld(page, data.title)
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira\b/ }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('4')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    if (mode === 'followup') {
      const findings = page.getByRole('region', { name: 'Consistency findings', exact: true })
      await findings.getByRole('link', { name: 'Required practice 1 · Required commitment unresolved', exact: true }).click()
    }
    await page.locator('#wiki-grant-' + data.grant).getByRole('button', { name: 'Review repairs', exact: true }).click()
    const review = page.getByRole('region', { name: 'Review repairs', exact: true })
    await expect(review.locator('summary').first()).toBeVisible()
    await review.getByRole('checkbox', { name: 'Keep ability access', exact: true }).uncheck()
    await review.getByLabel('Check planned assignments from time', { exact: true }).fill('3')
    await review.getByRole('button', { name: 'Update repair preview', exact: true }).click()
    async function choose(title: RegExp) {
      const summary = review.locator('summary').filter({ hasText: title })
      await expect(summary).toHaveCount(1)
      const option = summary.locator('..')
      if (await option.getAttribute('open') === null) await summary.click()
      await option.getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
      return option
    }
    await choose(mode === 'direct' ? /^End access from time 3 ·/ : /^Review assignments after access ended at time 3 ·/)
    if (mode === 'followup') await choose(/^Cancel assignment ·/)
    const selected = await choose(mode === 'direct' ? /^Reassign to Tarin ·/ : /^Keep the assignment and reassign to Tarin ·/)
    const context = selected.getByRole('complementary', { name: 'Replacement qualification context', exact: true })
    await expect(context).toContainText('at time 4 is ' + data.status)
    await expect(context).toContainText('existing assessment unchanged')
    await expect(selected).toContainText('Still to check · Replacement availability at time 4 has not been checked.')
    await expect(selected).toContainText('authorization or stricter eligibility requirement remains to be checked')
    const popupEvent = page.waitForEvent('popup')
    await context.getByRole('link', { name: 'View replacement eligibility history in a new tab', exact: true }).click()
    const popup = await popupEvent
    await expect(popup.locator('#wiki-grant-' + data.candidate)).toBeVisible()
    expect(new URL(popup.url()).searchParams.get('at')).toBe('4')
    await expect(popup.locator('#wiki-grant-evaluation-' + data.retention)).toContainText(mode === 'direct' ? 'Retention requirements unmet' : 'Retention needs evidence')
    await popup.screenshot({ path: info.outputPath('replacement-existing-history.png'), fullPage: true })
    await popup.close()
    await expect(selected.getByRole('radio', { name: 'Choose this option', exact: true }).first()).toBeChecked()
    await selected.screenshot({ path: info.outputPath('replacement-option-context.png') })
    const before = fixture('audit', data)
    expect(before.previews.length).toBeGreaterThanOrEqual(2)
    for (const key of ['head', 'receipts', 'original_grant', 'original_evaluation', 'assignment', 'candidate_acquisition', 'candidate_retention', 'applications'])
      expect(before[key]).toEqual(data.before[key])
    const apply = review.getByRole('form', { name: 'Apply reviewed repair', exact: true })
    await apply.getByRole('combobox', { name: 'Repair source', exact: true }).selectOption(data.source)
    await apply.getByRole('combobox', { name: 'Repair save policy', exact: true }).selectOption('strict')
    const pending = page.waitForResponse(reply => reply.url().endsWith('/wiki/changes') && reply.request().method() === 'POST')
    await apply.getByRole('button', { name: 'Apply reviewed repair', exact: true }).click()
    let reply = await pending
    for (let step = 0; reply.status() === 202 && step < 16; step++) {
      const next = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      reply = await next
    }
    expect(reply.status(), await reply.text()).toBe(200)
    await expect(review).toHaveCount(0)
    const after = fixture('audit', data)
    expect(after.head).toBe(before.head + 1); expect(after.receipts).toBe(before.receipts + 1)
    expect(after.assignment).toMatchObject({ grant_id: data.candidate, cancelled: false, required: true, tick: 4 })
    expect(after.original_grant.ended_at).toBe(3)
    for (const key of ['original_evaluation', 'candidate_acquisition', 'candidate_retention']) expect(after[key]).toEqual(before[key])
    expect(after.applications).toHaveLength(before.applications.length + 1)
    expect(after.previews.map((work: { id: string }) => work.id)).toEqual(before.previews.map((work: { id: string }) => work.id))
    expect(after.previews.every((work: { original_receipt_id: string | null; attempts: { pid: number; return_code: number; receipt_id: string | null }[] }) =>
      work.original_receipt_id === null && work.attempts.some(attempt => attempt.pid && attempt.return_code === 0 && attempt.receipt_id === null))).toBe(true)
    writeFileSync(info.outputPath('replacement-storage.json'), JSON.stringify({ before, after }, null, 2))
    await page.reload()
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Tarin\b/ }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('4')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    const grant = page.locator('#wiki-grant-' + data.candidate)
    await expect(grant).toContainText('Required practice 1')
    await expect(grant.locator('#wiki-grant-evaluation-' + data.retention)).toContainText(mode === 'direct' ? 'Retention requirements unmet' : 'Retention needs evidence')
    await grant.screenshot({ path: info.outputPath('replacement-saved-reopened.png') })
    expect(fixture('audit', data)).toEqual(after)
    writeFileSync(info.outputPath('replacement-storage.json'), JSON.stringify({ before, after }, null, 2))
    expect(errors).toEqual([])
    console.log('REPLACEMENT_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - started))
  })
}
