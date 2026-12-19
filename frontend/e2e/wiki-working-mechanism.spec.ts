import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('a saved mechanism pages complete correlated cases and preserves its independent named output', async ({ page }, info) => {
  test.setTimeout(300_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  function fixture(world?: string) {
    const script = readFileSync(new URL('./fixtures/wiki_working_mechanism.py', import.meta.url), 'utf8')
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: "import os\nos.environ['CGS_E2E_ALLOW_FIXTURES']='1'\n" + (world ? `os.environ['CGS_WORKING_WORLD']='${world}'\n` : '') + script,
      encoding: 'utf8', timeout: 120_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_WORKING_MECHANISM='))!.slice('CGS_WORKING_MECHANISM='.length))
  }
  const before = fixture(), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.request.get('/')
  expect(root.status()).toBe(200)
  expect(await root.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(before.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: before.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Reserve survey Mental process', exact: true }).click()
  async function run() {
    await page.getByRole('button', { name: 'Preview mechanism', exact: true }).click()
    const form = page.getByRole('form', { name: 'Preview mechanism', exact: true })
    await form.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: 'Mira' })
    await form.getByLabel('Use at time').fill('7')
    await form.getByRole('button', { name: 'Run preview', exact: true }).click()
    const result = form.getByRole('region', { name: 'Proposed activation effects' })
    await expect(async () => {
      const continuation = form.getByRole('button', { name: 'Continue preview', exact: true })
      if (await continuation.isVisible() && await continuation.isEnabled()) await continuation.click()
      await expect(result).toContainText('The named mechanism outputs are ready', { timeout: 1000 })
    }).toPass({ timeout: 150_000, intervals: [1000, 2000] })
    await expect(result.getByRole('region', { name: 'Mechanism outputs', exact: true })).toContainText('fixed: 7 mark')
    await expect(result.getByRole('region', { name: 'Mechanism outputs', exact: true })).toContainText('balance_1: Unresolved')
    await result.getByRole('button', { name: 'Show captured proposal histories', exact: true }).click()
    const histories = result.getByRole('region', { name: 'Captured proposal histories', exact: true })
    await expect(histories).toContainText('5 of 8 cases')
    await histories.getByRole('button', { name: 'Show more captured cases', exact: true }).click()
    await expect(histories).toContainText('8 of 8 cases')
    await expect(histories.getByRole('button', { name: 'Show more captured cases', exact: true })).toHaveCount(0)
    await expect(histories).toContainText('before: 5')
    await expect(histories).toContainText('before: 10')
    return form
  }
  let form = await run()
  await form.screenshot({ path: info.outputPath('mechanism-paged-histories.png') })
  await form.getByRole('button', { name: 'Close', exact: true }).click()
  await page.reload()
  form = await run()
  await form.screenshot({ path: info.outputPath('reopened-mechanism-histories.png') })
  const after = fixture(before.world)
  expect(after.canonical).toEqual(before.canonical)
  expect(after.work.every((work: { cases: number; state: string }) => work.state === 'complete' && work.cases === 8)).toBe(true)
  writeFileSync(info.outputPath('mechanism-history-browser.json'), JSON.stringify({ before, after }, null, 2))
  expect(errors).toEqual([])
})
