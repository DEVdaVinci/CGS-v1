import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('fresh author qualification uses shared history while the populated old preview reopens unchanged', async ({ page }, info) => {
  test.setTimeout(180_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  function storage() {
    const script = readFileSync(new URL('./fixtures/wiki_author_rating_preview.py', import.meta.url), 'utf8')
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: "import os\nos.environ['CGS_E2E_ALLOW_FIXTURES']='1'\n" + script, encoding: 'utf8', timeout: 60_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_AUTHOR_RATING='))!.slice('CGS_AUTHOR_RATING='.length))
  }
  const before = storage()
  const errors: string[] = []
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
  await page.getByRole('link', { name: /^Characters/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('7')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  const grant = page.locator('#wiki-grant-' + before.grant)
  await expect(grant.locator('summary').first()).toContainText('Acquisition requirements met')
  const session = await (await page.request.get('/api/v1/session')).json()
  const api = `/api/v1/worlds/${before.world}/wiki`
  const headers = { 'X-CSRFToken': session.csrf_token }
  const first = await page.request.post(api + '/evaluations/preview', { data: before.request, headers })
  expect(first.status()).toBe(200)
  const result = await first.json()
  expect(result.outcome.value).toEqual({ kind: 'boolean', value: true })
  expect(result.reasons.find((row: { code: string }) => row.code === 'MINIMUM_MET').actual.decimal).toBe('10')
  const repeated = await page.request.post(api + '/evaluations/preview', { data: before.request, headers })
  expect(repeated.status()).toBe(200)
  expect(await repeated.text()).toBe(await first.text())
  const legacy = api + '/rule-work/' + before.legacy_work
  expect((await (await page.request.get(legacy)).json()).state).toBe('historical')
  const currentRead = await page.request.get(legacy + '/preview')
  expect(currentRead.status()).toBe(409)
  expect((await currentRead.json()).code).toBe('PREVIEW_PROVIDER_CHANGED')
  const historical = await page.request.get(legacy + '/preview', { params: { historical: 'true' } })
  expect(historical.status()).toBe(200)
  expect(await historical.json()).toEqual(before.original)
  const replay = await page.request.post(api + '/evaluations/preview', {
    data: before.request, headers: { ...headers, 'Idempotency-Key': before.legacy_key },
  })
  expect(replay.status()).toBe(200)
  expect(await replay.json()).toEqual(before.original)
  const after = storage()
  expect(after.canonical).toEqual(before.canonical)
  expect(after.original).toEqual(before.original)
  expect(after.current).toHaveLength(1)
  expect(after.current[0].capture.kind).toBe('canonical_rating_expression_question')
  expect(after.current[0].capture).not.toHaveProperty('grant')
  expect(after.current[0].result).toEqual(result)
  for (const attempt of after.current[0].attempts) {
    expect(attempt.receipt_id).toBeNull()
    expect(attempt.return_code).toBe(0)
    expect(attempt.profile.memory_bytes).toBe(536_870_912)
    expect(attempt.peak_memory_bytes).toBeLessThan(attempt.profile.memory_bytes)
  }
  await page.reload()
  await expect(page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true })).toBeVisible()
  await expect(grant.locator('summary').first()).toContainText('Acquisition requirements met')
  await expect(grant).toContainText('Earlier check · Acquisition needs evidence')
  expect(errors).toEqual([])
  await page.screenshot({ path: info.outputPath('reopened-grant-after-provider-upgrade.png'), fullPage: true })
  const artifact = JSON.stringify({ before, after, result })
  writeFileSync(info.outputPath('author-rating-upgrade.json'), artifact)
  await test.info().attach('author-rating-upgrade.json', { body: artifact, contentType: 'application/json' })
})
