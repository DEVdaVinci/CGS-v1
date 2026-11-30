import { expect, test } from '@playwright/test'
import type { WikiView } from '../src/wiki-api'

test('checkpoints event bindings and resumes explicit discovery from Timeline and an article', async ({ page }, info) => {
  test.skip(!process.env.CGS_E2E_DISCOVERY_FIXTURE, 'Prepare the disposable wide-scope fixture first.')
  test.setTimeout(240_000)
  page.setDefaultTimeout(15_000)
  const fixture = JSON.parse(process.env.CGS_E2E_DISCOVERY_FIXTURE!) as { world: string; edit: number }
  const wiki = `/api/v1/worlds/${fixture.world}/wiki`
  const read = async () => (await (await page.request.get(wiki + '/timeline')).json()) as WikiView
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Create world', exact: true })).toBeVisible()
  await page.goto(`/worlds/${fixture.world}/`)
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const form = page.getByRole('form', { name: 'New event', exact: true })
  await form.getByLabel('Event name').fill('Checkpointed bindings')
  await form.getByLabel('Event time', { exact: true }).fill('0')
  for (const label of ['Performed by', 'Places']) {
    for (const checkbox of await form.getByRole('group', { name: label, exact: true }).getByRole('checkbox').all()) await checkbox.check()
  }
  const changed = () => page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
  const reservation = changed()
  await form.getByRole('button', { name: 'Save event', exact: true }).click()
  const reserved = await reservation
  expect(reserved.status()).toBe(202)
  const originalKey = reserved.request().headers()['idempotency-key']
  const receipt = (await reserved.json()).receipt_id
  const step = changed()
  await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
  const partial = await step
  expect(partial.status()).toBe(202)
  const progress = (await partial.json()).pending
  expect(progress.processed).toBe(0)
  expect(progress.checks).toBeGreaterThan(0)
  expect(progress.checks).toBeLessThan(256)
  expect((await read()).timeline).toHaveLength(0)
  await expect(page.getByRole('status')).toContainText(`${progress.checks} checking steps finished`)
  await page.screenshot({ path: info.outputPath('event-pending.png') })
  await page.reload()
  await expect(page.getByText(`Validation pending · 0 contexts checked · ${progress.checks} checking steps finished. The proposed change is outside canon.`, { exact: true })).toBeVisible()
  async function finish(key: string, expectedReceipt: string) {
    for (let attempt = 0; attempt < 16; attempt++) {
      const next = changed()
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      const response = await next
      const result = await response.json()
      expect(response.request().headers()['idempotency-key']).toBe(key)
      expect(result.receipt_id).toBe(expectedReceipt)
      expect([200, 202]).toContain(response.status())
      await expect(page.getByRole('button', { name: 'Continue validation', exact: true }).or(page.getByRole('status').filter({ hasText: 'Wiki change saved.' }))).toBeVisible()
      if (response.status() === 200) return
    }
    throw new Error('Discovery validation remained pending after 16 continuations')
  }
  await finish(originalKey, receipt)
  const first = (await read()).timeline!.find(row => row.name === 'Checkpointed bindings')!
  expect(first.rule_discovery!.run!.checked).toBe(256)
  expect(first.rule_discovery!.run!.complete).toBeFalsy()
  await page.reload()
  const event = page.getByRole('article', { name: 'Checkpointed bindings', exact: true })
  await event.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  const continuation = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  const started = changed()
  await continuation.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  const pending = await started
  expect(pending.status()).toBe(202)
  const nextReceipt = (await pending.json()).receipt_id
  await finish(pending.request().headers()['idempotency-key'], nextReceipt)
  const completed = (await read()).timeline!.find(row => row.id === first.id)!
  expect(completed.rule_discovery!.run!.id).toBe(first.rule_discovery!.run!.id)
  expect([completed.rule_discovery!.run!.checked, completed.rule_discovery!.run!.complete]).toEqual([324, true])
  expect((await read()).edit_counter).toBe(fixture.edit + 2)
  await page.reload()
  await event.getByRole('link', { name: 'Traveler 0', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const alternate = page.getByRole('article', { name: 'Checkpointed bindings', exact: true })
  await expect(alternate).toContainText('Discovery batch complete · 324 contexts inspected')
  await alternate.getByRole('region', { name: 'Event rule discovery', exact: true }).screenshot({ path: info.outputPath('event-reopened.png') })
})
