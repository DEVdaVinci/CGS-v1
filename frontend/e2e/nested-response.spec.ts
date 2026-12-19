import { expect, test } from '@playwright/test'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import type { WikiView } from '../src/wiki-api'

test('resumes a shared response save through reload and preserves the exposure ledger', async ({ page }, info) => {
  test.skip(!process.env.CGS_E2E_RESPONSE_FIXTURE, 'Prepare the disposable response workload first.')
  test.setTimeout(360_000)
  page.setDefaultTimeout(15_000)
  const data = JSON.parse(process.env.CGS_E2E_RESPONSE_FIXTURE!) as { world: string; ability: string; receiver: string; edit: number }
  const wiki = `/api/v1/worlds/${data.world}/wiki`
  const article = async (id: string) => (await (await page.request.get(wiki + '/entries/' + id, { params: { overview: 'true' } })).json()) as WikiView
  const changed = () => page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST', { timeout: 60_000 })
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Create world', exact: true })).toBeVisible()
  await page.goto(`/worlds/${data.world}/`)
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Checkpointed signal Ability', exact: true }).click()
  await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
  const form = page.getByRole('form', { name: 'Preview shared response', exact: true })
  await form.getByRole('listbox', { name: 'Intended targets', exact: true }).selectOption([data.receiver])
  await form.getByLabel('Preview at time').fill('0')
  const previewStarted = page.waitForResponse(row => row.url().endsWith('/responses/preview') && row.request().method() === 'POST', { timeout: 60_000 })
  await form.getByRole('button', { name: 'Run response preview', exact: true }).click()
  const previewReply = await previewStarted
  expect(previewReply.status()).toBe(202)
  const previewWork = await previewReply.json()
  expect(previewWork.receipt).toBeNull()
  await expect(form.getByRole('status')).toContainText('Preview pending after')
  await expect(form.getByRole('button', { name: 'Save preview evidence', exact: true })).toBeDisabled()
  expect((await article(data.ability)).edit_counter).toBe(data.edit)
  expect((await article(data.ability)).article?.response_history ?? []).toHaveLength(0)
  await form.screenshot({ path: info.outputPath('transient-preview-pending.png') })
  await page.reload()
  await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
  await expect(form.getByRole('listbox', { name: 'Intended targets', exact: true })).toHaveValues([data.receiver])
  await expect(form.getByRole('status')).toContainText('Preview pending after')
  for (let step = 0; step < 8 && await form.getByRole('button', { name: 'Continue preview', exact: true }).count(); step++) {
    const continued = page.waitForResponse(row => row.url().endsWith('/rule-work/' + previewWork.id + '/preview') && row.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: 'Continue preview', exact: true }).click()
    expect([200, 202]).toContain((await continued).status())
    await expect(form.getByRole('region', { name: 'Shared response result', exact: true }).or(form.getByRole('button', { name: 'Continue preview', exact: true }))).toBeVisible({ timeout: 60_000 })
  }
  await expect(form.getByRole('region', { name: 'Shared response result', exact: true })).toContainText('Known emitted: 512 · Known delivered: 512', { timeout: 60_000 })
  if (process.env.CGS_E2E_QUEUE_CONTAINER) {
    expect(process.env.CGS_E2E_QUEUE_CONTAINER).toMatch(/^cgs-w2-/)
    expect(new URL(page.url()).port).toBe('8076')
    await form.getByRole('listbox', { name: 'Intended targets', exact: true }).selectOption([])
    await form.getByRole('listbox', { name: 'Intended targets', exact: true }).selectOption([data.receiver])
    const nextPreview = page.waitForResponse(row => row.url().endsWith('/responses/preview') && row.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: 'Run response preview', exact: true }).click()
    const queued = await nextPreview
    expect(queued.status()).toBe(202)
    const work = await queued.json()
    const worker = await promisify(execFile)('docker', ['exec', process.env.CGS_E2E_QUEUE_CONTAINER, 'python', 'manage.py', 'process_rule_work', work.id, '--queue', '--steps', '32'], { timeout: 180_000, maxBuffer: 64 * 1024 })
    await info.attach('autonomous-preview-worker', { body: worker.stdout, contentType: 'text/plain' })
    await expect(form.getByRole('region', { name: 'Shared response result', exact: true })).toContainText('Known emitted: 512 · Known delivered: 512', { timeout: 60_000 })
    expect((await article(data.ability)).edit_counter).toBe(data.edit)
    expect((await article(data.ability)).article?.response_history ?? []).toHaveLength(0)
  }
  const initial = changed()
  await form.getByRole('button', { name: 'Save preview evidence', exact: true }).click()
  const reservation = await initial
  expect(reservation.status()).toBe(202)
  const receipt = (await reservation.json()).receipt_id
  const key = reservation.request().headers()['idempotency-key']
  const first = changed()
  await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
  const response = await first
  expect(response.status()).toBe(202)
  const progress = (await response.json()).pending
  expect(progress.processed).toBe(0)
  expect(progress.checks).toBeGreaterThan(0)
  expect(progress.checks).toBeLessThan(256)
  const outside = await article(data.ability)
  expect(outside.edit_counter).toBe(data.edit)
  expect(outside.article?.response_history ?? []).toHaveLength(0)
  await expect(page.getByRole('status').filter({ hasText: 'Validation pending' })).toContainText(`${progress.checks} checking steps finished`)
  await page.getByRole('status').filter({ hasText: 'Validation pending' }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('response-pending.png') })
  await page.reload()
  await expect(page.getByText(`Validation pending · 0 contexts checked · ${progress.checks} checking steps finished. The proposed change is outside canon.`, { exact: true })).toBeVisible()
  let accepted = false
  for (let attempt = 0; attempt < 16 && !accepted; attempt++) {
    const next = changed()
    await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
    const resumed = await next
    const result = await resumed.json()
    expect(resumed.request().headers()['idempotency-key']).toBe(key)
    expect(result.receipt_id).toBe(receipt)
    expect([200, 202]).toContain(resumed.status())
    accepted = resumed.status() === 200
    await expect(page.getByRole('button', { name: 'Continue validation', exact: true }).or(page.getByRole('status').filter({ hasText: 'Wiki change saved.' }))).toBeVisible()
  }
  expect(accepted).toBeTruthy()
  await page.reload()
  const saved = await article(data.ability)
  expect(saved.edit_counter).toBe(data.edit + 1)
  expect(saved.article!.response_history).toHaveLength(1)
  const resource = saved.article!.response_history![0].resource
  expect(resource.contacts).toHaveLength(128)
  expect(resource.receivers).toHaveLength(256)
  expect(resource.emitted_known?.decimal).toBe('512')
  expect(resource.delivered_known?.decimal).toBe('512')
  expect(resource.result.coverage).toBe('partial')
  expect(resource.result.effects).toHaveLength(0)
  const history = page.getByRole('region', { name: 'Shared response history', exact: true })
  await expect(history).toContainText('Known emitted: 512 · Known delivered: 512')
  await history.getByText('Known emitted: 512 · Known delivered: 512 signal marks', { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath('response-reopened.png') })
  await page.getByRole('link', { name: 'Items', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Receiver 0 Item', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Shared response history', exact: true })).toContainText('Known emitted: 512 · Known delivered: 512')
  const receiver = (await article(data.receiver)).article!
  expect(receiver.response_history![0].id).toBe(saved.article!.response_history![0].id)
  expect(receiver.property_values!.every(value => value.value.decimal === '0')).toBeTruthy()
})
