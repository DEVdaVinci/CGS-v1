import { expect, test } from '@playwright/test'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import type { WikiView } from '../src/wiki-api'

test('resumes checking inside one grant while retaining its original history', async ({ page }, info) => {
  test.skip(!process.env.CGS_E2E_NESTED_FIXTURE, 'Prepare the disposable imported-history fixture first.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(15_000)
  const data = JSON.parse(process.env.CGS_E2E_NESTED_FIXTURE!) as { world: string; title: string; holder: string; ability: string;
    grant: string; rating: string; original_retention: string; edit: number }
  const wiki = `/api/v1/worlds/${data.world}/wiki`
  async function read() { return (await (await page.request.get(wiki + '/entries/' + data.holder, { params: { at: 0 } })).json()) as WikiView }
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Create world', exact: true })).toBeVisible()
  await page.goto(`/worlds/${data.world}/`)
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: 'Characters', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Mira Character', exact: true }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.locator('#wiki-record-' + data.rating).getByRole('button', { name: 'Correct value', exact: true }).click()
  const form = page.getByRole('form', { name: 'Correct value', exact: true })
  await form.getByLabel('Value', { exact: true }).fill('11')
  const start = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  const reserved = await start
  expect(reserved.status()).toBe(202)
  const originalRequest = reserved.request()
  const receipt = (await reserved.json()).receipt_id
  await expect(page.getByRole('status')).toContainText('Validation pending')
  const next = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
  await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
  const first = await next
  expect(first.status()).toBe(202)
  const progress = await first.json()
  expect(progress.receipt_id).toBe(receipt)
  expect(progress.pending.processed).toBe(0)
  expect(progress.pending.checks).toBeGreaterThan(0)
  expect(progress.pending.checks).toBeLessThanOrEqual(256)
  await expect(page.getByRole('status')).toContainText(`${progress.pending.checks} checking steps finished`)
  const pending = await read()
  expect(pending.edit_counter).toBe(data.edit)
  expect(pending.article!.assertions!.find(row => row.id === data.rating)!.value).toBe('10')
  expect(pending.article!.learned_abilities!.find(row => row.id === data.grant)!.retention_evaluations!.map(row => row.id)).toEqual([data.original_retention])
  await page.screenshot({ path: info.outputPath('nested-pending.png') })
  await page.reload()
  await expect(page.getByText(`Validation pending · 0 contexts checked · ${progress.pending.checks} checking steps finished. The proposed change is outside canon.`, { exact: true })).toBeVisible()
  let accepted = false
  if (process.env.CGS_E2E_QUEUE_CONTAINER) {
    expect(process.env.CGS_E2E_QUEUE_CONTAINER).toMatch(/^cgs-w2-/)
    expect(new URL(page.url()).port).toBe('8076')
    const recovered = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST' && response.status() === 200, { timeout: 120_000 })
    const worker = await promisify(execFile)('docker', ['exec', process.env.CGS_E2E_QUEUE_CONTAINER, 'python', 'manage.py', 'process_rule_work', progress.pending.id, '--queue', '--steps', '32'], { timeout: 120_000, maxBuffer: 64 * 1024 })
    await info.attach('autonomous-queue-worker', { body: worker.stdout, contentType: 'text/plain' })
    const completed = await recovered
    expect(completed.request().headers()['idempotency-key']).toBe(originalRequest.headers()['idempotency-key'])
    expect((await completed.json()).receipt_id).toBe(receipt)
    await expect(page.getByRole('status').filter({ hasText: 'Wiki change saved.' })).toBeVisible()
    await page.getByRole('status').scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('queue-completed.png') })
    accepted = true
  }
  for (let i = 0; i < 8 && !accepted; i++) {
    const resumed = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
    const response = await resumed
    const result = await response.json()
    expect(response.request().headers()['idempotency-key']).toBe(originalRequest.headers()['idempotency-key'])
    expect(result.receipt_id).toBe(receipt)
    accepted = response.status() === 200
    await expect(page.getByRole('button', { name: 'Continue validation', exact: true }).or(page.getByRole('status').filter({ hasText: 'Wiki change saved.' }))).toBeVisible()
  }
  expect(accepted).toBeTruthy()
  await page.reload()
  await expect(page.locator('#wiki-record-' + data.rating).getByText('11', { exact: true })).toBeVisible()
  const saved = await read()
  expect(saved.edit_counter).toBe(data.edit + 1)
  const retention = saved.article!.learned_abilities!.find(row => row.id === data.grant)!.retention_evaluations!
  expect(retention).toHaveLength(2)
  expect(retention.find(row => row.id === data.original_retention)!.rules[0].checks[1].actual).toBe('10')
  const current = retention.find(row => row.id !== data.original_retention)!
  expect([current.from_tick, current.until_tick, current.status, current.rules[0].checks[1].actual]).toEqual([0, null, 'passed', '11'])
  await page.locator('#wiki-record-' + data.rating).scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('nested-reopened.png') })
})
