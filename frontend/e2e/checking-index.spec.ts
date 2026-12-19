import { expect, test } from '@playwright/test'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import type { WikiView } from '../src/wiki-api'

test('rebuilds checking indexes with durable progress, retry and stale-source recovery', async ({ page }, info) => {
  test.setTimeout(360_000)
  page.setDefaultTimeout(15_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Checking index ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const request = { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() }, timeout: 60_000 }
    for (let i = 0; i < 32; i++) {
      const response = await page.request.post(wiki + '/changes', request)
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      if (response.status() === 202) continue
      edit = result.edit_counter
      return result.record_id as string
    }
    throw new Error('Fixture save remained pending after 32 same-key continuations')
  }
  async function read() { return (await (await page.request.get(wiki)).json()) as WikiView }
  const owner = await write({ op: 'create_entry', name: 'Constant author check', kind: 'requirement' })
  const subject = await write({ op: 'create_entry', name: 'Subject', kind: 'item' })
  const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    entry: owner, family: crypto.randomUUID(), purpose: 'compliance', result_domain: 'compliance', roles: { subject: 'item' },
    registry: '00000000-0000-4000-8000-000000000019', source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: { kind: 'const', value: { kind: 'boolean', value: true } },
  } })
  const ids: string[] = []
  for (let i = 0; i < 257; i++) ids.push(await write({ op: 'record_rule_evaluation', revision_id: revision, subject_id: subject, tick: 0, policy: 'flag' }))
  const originalEdit = edit
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  const panel = page.getByRole('region', { name: 'Rule checking setup', exact: true })
  await expect(panel).toContainText('Ready for targeted rechecks')
  const attempts: { key: string; receipt: string; work: string }[] = []
  await page.route('**/api/v1/worlds/*/wiki/changes', async route => {
    if (route.request().postDataJSON().command.op !== 'rebuild_analysis_indexes') return route.continue()
    const response = await route.fetch({ timeout: 60_000 })
    const body = await response.json()
    attempts.push({ key: route.request().headers()['idempotency-key'], receipt: body.receipt_id, work: body.record_id })
    if (attempts.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })
  await panel.getByRole('button', { name: 'Rebuild checking index', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('couldn’t confirm', { timeout: 60_000 })
  await page.reload()
  await page.getByRole('button', { name: 'Retry save', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Rule checking setup updated.' })).toBeVisible()
  expect(attempts).toHaveLength(2)
  expect(attempts[0]).toEqual(attempts[1])
  await expect(panel).toContainText('Setup pending', { timeout: 60_000 })
  const initial = await read()
  expect(initial.analysis_indexes!.work!.processed).toBeGreaterThan(0)
  expect(initial.analysis_indexes!.work!.processed).toBeLessThanOrEqual(256)
  expect((await read()).edit_counter).toBe(originalEdit)
  await panel.screenshot({ path: info.outputPath('pending-index-rebuild.png') })
  // An intervening authored edit fences the old cursor. The UI starts a fresh rebuild.
  await write({ op: 'create_entry', name: 'An intervening author edit', kind: 'source' })
  await page.reload()
  await expect(panel).toContainText('Setup stale')
  await panel.getByRole('button', { name: 'Restart index rebuild', exact: true }).click()
  await expect(panel).toContainText('Setup pending', { timeout: 60_000 })
  if (process.env.CGS_E2E_WATCH_WORKER === '1') {
    const replacement = (await read()).analysis_indexes!.work!
    expect(replacement.id).not.toBe(initial.analysis_indexes!.work!.id)
    console.log('W2_REPLACEMENT_INDEX', replacement.id)
    await expect.poll(async () => (await read()).analysis_indexes?.ready, {
      intervals: [1000, 2000], timeout: 180_000,
    }).toBe(true)
    await page.reload()
  } else if (process.env.CGS_E2E_QUEUE_CONTAINER) {
    expect(process.env.CGS_E2E_QUEUE_CONTAINER).toMatch(/^cgs-w2-/)
    expect(new URL(page.url()).port).toBe('8076')
    const work = (await read()).analysis_indexes!.work!
    const output = await promisify(execFile)('docker', ['exec', process.env.CGS_E2E_QUEUE_CONTAINER, 'python', 'manage.py', 'process_rule_work', work.id, '--queue', '--steps', '32'], { timeout: 180_000, maxBuffer: 64 * 1024 })
    await info.attach('autonomous-index-worker', { body: output.stdout, contentType: 'text/plain' })
  } else {
    for (let i = 0; i < 32 && !(await read()).analysis_indexes?.ready; i++) {
      const response = page.waitForResponse(row => row.url().endsWith('/wiki/changes') && row.request().method() === 'POST', { timeout: 60_000 })
      await panel.getByRole('button', { name: 'Continue index rebuild', exact: true }).click()
      await response
      await expect(page.getByRole('status').filter({ hasText: 'Rule checking setup updated.' })).toBeVisible()
    }
  }
  await expect(panel).toContainText('Setup complete · 257 contexts processed', { timeout: 60_000 })
  await expect(panel).toContainText('Ready for targeted rechecks')
  const ready = await read()
  expect(ready.edit_counter).toBe(originalEdit! + 1)
  expect(ready.analysis_indexes?.contexts).toBe(257)
  expect(ready.analysis_indexes?.ready).toBeTruthy()
  const saved = (await (await page.request.get(wiki + '/entries/' + owner, { params: { overview: 'true' } })).json()) as WikiView
  expect(saved.article!.rule_evaluations).toHaveLength(257)
  expect(saved.article!.rule_evaluations!.map(row => row.id)).toEqual(expect.arrayContaining(ids))
  await panel.screenshot({ path: info.outputPath('completed-index-rebuild.png') })
})
