import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('saved activation previews retain correlated histories and reopen from the learned ability', async ({ page }, info) => {
  test.setTimeout(240_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  function storage() {
    const script = readFileSync(new URL('./fixtures/wiki_working_history.py', import.meta.url), 'utf8')
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: "import os\nos.environ['CGS_E2E_ALLOW_FIXTURES']='1'\n" + script, encoding: 'utf8', timeout: 60_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_WORKING_HISTORY='))!.slice('CGS_WORKING_HISTORY='.length))
  }
  const before = storage(), errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.request.get('/')
  expect(root.status()).toBe(200)
  expect(await root.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  for (const [index, fixture] of before.entries()) {
    if (index) await page.goto('/')
    await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(fixture.title)
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await page.getByRole('link', { name: fixture.title, exact: true }).click()
    await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
    const wikiUrl = page.url()
    await page.getByRole('link', { name: /^Definitions/ }).first().click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Ward Step Ability', exact: true }).click()
    const activation = page.getByRole('region', { name: 'Activation rules' })
    async function run() {
      await activation.getByRole('button', { name: 'Preview activation', exact: true }).click()
      const form = page.getByRole('form', { name: 'Preview activation', exact: true })
      await form.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: fixture.holder_name })
      await form.getByLabel('Use at time').fill('7')
      await form.getByRole('button', { name: 'Run preview', exact: true }).click()
      const result = form.getByRole('region', { name: 'Proposed activation effects' })
      await expect(result).toContainText('The proposed ordered effects are eligible', { timeout: 90_000 })
      await expect(result).toContainText(index ? 'Focus reserve: Unresolved → Unresolved' : 'Focus reserve: 10 → 4')
      await result.getByRole('button', { name: 'Show captured proposal histories', exact: true }).click()
      const histories = result.getByRole('region', { name: 'Captured proposal histories', exact: true })
      await expect(histories).toContainText(index ? 'Case 2: Eligible' : 'Case 1: Eligible')
      await expect(histories).toContainText(index ? 'after: 1' : 'after: 4')
      if (index) { await expect(histories).toContainText('after: 6'); await expect(histories).toContainText('Training completion') }
      return form
    }
    let form = await run()
    await form.screenshot({ path: info.outputPath(index ? 'paired-proposal-histories.png' : 'exact-proposal-history.png') })
    await form.getByRole('button', { name: 'Close', exact: true }).click()
    await page.reload()
    // The affected alternate entry is the holder's saved learned-ability link.
    await page.goto(`${wikiUrl}?entry=${fixture.holder}`)
    await page.getByRole('button', { name: 'History', exact: true }).click()
    await page.getByLabel('View state at time').fill('7')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await page.getByRole('button', { name: 'Ward Step', exact: true }).click()
    form = await run()
    await form.screenshot({ path: info.outputPath(index ? 'reopened-paired-proposals.png' : 'reopened-exact-proposal.png') })
    await form.getByRole('button', { name: 'Close', exact: true }).click()
  }
  const after = storage()
  for (let index = 0; index < before.length; index++) {
    expect(after[index].canonical).toEqual(before[index].canonical)
    expect(after[index].original).toEqual(before[index].original)
    expect(after[index].current.every((work: { capture: { kind: string } }) => work.capture?.kind === 'canonical_working_frame_question')).toBe(true)
  }
  writeFileSync(info.outputPath('working-history-browser.json'), JSON.stringify({ before, after }, null, 2))
  expect(errors).toEqual([])
})
