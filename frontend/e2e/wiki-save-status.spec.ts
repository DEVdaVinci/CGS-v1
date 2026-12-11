import { expect, test, type Page } from '@playwright/test'
import { interpretSaveWork, type WikiSaveWork } from '../src/wiki-save-work'

async function openWorldWiki(page: Page) {
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Save status ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  return '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
}

async function beginCorrection(page: Page) {
  const wiki = await openWorldWiki(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', {
      data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }
  const subject = await write({ op: 'create_entry', kind: 'item', name: 'Delivery vehicle' })
  const fact = await write({ op: 'record_fact', entry_id: subject, field: 'mass_kg', value: '20', from_tick: 0 })
  await page.reload()
  await page.getByRole('link', { name: 'Items', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Delivery vehicle Item', exact: true }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.locator('#wiki-record-' + fact).getByRole('button', { name: 'Correct value', exact: true }).click()
  const form = page.getByRole('form', { name: 'Correct value', exact: true })
  await form.getByLabel('Value', { exact: true }).fill('200')
  return { wiki, subject, fact, edit, form }
}

test('a save stays unsent when its retry information cannot be stored', async ({ page }) => {
  const { wiki, subject, fact, edit, form } = await beginCorrection(page)
  let submissions = 0
  await page.route('**' + wiki + '/changes', async route => {
    submissions++
    await route.continue()
  })
  await page.evaluate(() => {
    const original = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (this === sessionStorage && key.startsWith('cgs.wiki-change.')) {
        throw new DOMException('Synthetic storage quota failure', 'QuotaExceededError')
      }
      original.call(this, key, value)
    }
    window.addEventListener('cgs-test-restore-storage', () => { Storage.prototype.setItem = original }, { once: true })
  })
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('The draft is unsent')
  await expect(form.getByLabel('Value', { exact: true })).toHaveValue('200')
  await page.evaluate(() => { window.dispatchEvent(new Event('cgs-test-restore-storage')) })
  const original = await (await page.request.get(wiki + '/entries/' + subject, { params: { at: 0 } })).json()
  expect(original.edit_counter).toBe(edit)
  expect(original.article.assertions.find((row: { id: string }) => row.id === fact).value).toBe('20')
  expect(submissions).toBe(0)
  const posted = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
  await page.getByRole('button', { name: 'Retry save', exact: true }).click()
  expect((await posted).status()).toBe(200)
  await page.reload()
  await expect(page.locator('#wiki-record-' + fact)).toContainText('200')
  expect(submissions).toBe(1)
})

test('a rejected queued save stops polling, reports the receipt reason, and keeps its draft across reload', async ({ page }, info) => {
  // Force only the queue responses. The article and original saved fact are real.
  const { wiki, subject, fact, edit, form } = await beginCorrection(page)
  const receipt = crypto.randomUUID()
  const workId = crypto.randomUUID()
  const submissions: string[] = []
  let rejectedReads = 0
  await page.route('**' + wiki + '/changes', async route => {
    submissions.push(route.request().headers()['idempotency-key'])
    await route.fulfill({ status: 202, json: {
      receipt_id: receipt, record_id: workId, edit_counter: edit,
      pending: { id: workId, state: 'pending', processed: 0, lease_generation: 0 },
    } })
  })
  await page.route('**' + wiki + '/rule-work/' + workId, async route => {
    rejectedReads++
    await route.fulfill({ json: {
      kind: 'work_status', version: 1, id: workId, receipt, source_edit: edit,
      state: 'failed', continuation_available: false, outstanding: [],
      save_outcome: { kind: 'rejected', status: 422, error: {
        code: 'VALIDATION_FAILED', message: 'Review the Wiki change.',
        field_errors: [{ code: 'RULE_CONFLICT', message: 'Mass exceeds the 100 kg vehicle limit.' }],
      } },
    } })
  })
  await page.clock.install()
  const firstStatus = page.waitForResponse(response => response.url().endsWith('/rule-work/' + workId))
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  await firstStatus
  await expect(page.getByRole('alert')).toContainText('Mass exceeds the 100 kg vehicle limit.', { timeout: 3500 })
  await expect(page.getByRole('button', { name: 'Continue validation', exact: true })).toHaveCount(0)
  await expect(form.getByLabel('Value', { exact: true })).toHaveValue('200')
  // Advance past the normal poll interval and confirm no retry or follow-up poll.
  await page.clock.runFor(2200)
  expect({ submissions: submissions.length, rejectedReads }).toEqual({ submissions: 1, rejectedReads: 1 })
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Mass exceeds the 100 kg vehicle limit.')
  await page.getByText('Submitted draft details', { exact: true }).click()
  await expect(page.getByText(/"value": "200"/)).toBeVisible()
  expect(submissions).toHaveLength(1)
  await page.screenshot({ path: info.outputPath('rejected-save-recovered.png') })
  const article = await (await page.request.get(wiki + '/entries/' + subject, { params: { at: 0 } })).json()
  expect(article.edit_counter).toBe(edit)
  expect(article.article.assertions.find((row: { id: string }) => row.id === fact).value).toBe('20')

  await page.unroute('**' + wiki + '/changes')
  await page.locator('#wiki-record-' + fact).getByRole('button', { name: 'Correct value', exact: true }).click()
  await form.getByLabel('Value', { exact: true }).fill('50')
  const changed = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  const reply = await changed
  expect(reply.status()).toBe(200)
  expect(reply.request().headers()['idempotency-key']).not.toBe(submissions[0])
  await expect(page.locator('#wiki-record-' + fact)).toContainText('50')
})

test('an expired worker lease still allows explicit continuation of the same pending save', async ({ page }) => {
  const { wiki, edit, form } = await beginCorrection(page)
  const receipt = crypto.randomUUID()
  const workId = crypto.randomUUID()
  const keys: string[] = []
  await page.route('**' + wiki + '/changes', async route => {
    keys.push(route.request().headers()['idempotency-key'])
    await route.fulfill({ status: 202, json: {
      receipt_id: receipt, record_id: workId, edit_counter: edit,
      pending: { id: workId, state: 'pending', processed: 0, lease_generation: 1 },
    } })
  })
  await page.route('**' + wiki + '/rule-work/' + workId, route => route.fulfill({ json: {
    kind: 'work_status', version: 1, id: workId, receipt, source_edit: edit,
    state: 'expired', continuation_available: true, outstanding: ['One context remains.'],
  } }))
  const firstStatus = page.waitForResponse(response => response.url().endsWith('/rule-work/' + workId))
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  await firstStatus
  const continueValidation = page.getByRole('button', { name: 'Continue validation', exact: true })
  await expect(continueValidation).toBeEnabled()
  expect(keys).toHaveLength(1)
  await continueValidation.click()
  await expect.poll(() => keys.length).toBe(2)
  expect(keys[1]).toBe(keys[0])
})

test('a stale save checks its original receipt and resubmits the reviewed draft with a fresh key', async ({ page }) => {
  const { wiki, subject, fact, edit, form } = await beginCorrection(page)
  const receipt = crypto.randomUUID()
  const work = crypto.randomUUID()
  const saves: { key: string; edit: number; command: unknown }[] = []
  const release = Promise.withResolvers<void>()
  await page.route('**' + wiki + '/changes', async route => {
    const request = route.request()
    const payload = request.postDataJSON()
    saves.push({ key: request.headers()['idempotency-key'], edit: payload.expected_edit, command: payload.command })
    if (saves.length === 1) {
      await route.fulfill({ status: 202, json: { receipt_id: receipt, record_id: work, edit_counter: edit,
        pending: { id: work, state: 'pending', processed: 0, lease_generation: 0 } } })
    } else if (saves.length === 2) {
      await route.fulfill({ status: 409, json: {
        code: 'STALE_VALIDATION_WORK', message: 'The source changed.', field_errors: [],
      } })
    } else {
      await route.continue()
    }
  })
  await page.route('**' + wiki + '/rule-work/' + work, async route => {
    await release.promise
    await route.fulfill({ json: { kind: 'work_status', version: 1, id: work, receipt, source_edit: edit,
      state: 'stale', continuation_available: false, receipt_pending: true, outstanding: [] } })
  })
  const first = page.waitForResponse(response => response.url().endsWith('/wiki/changes'))
  await form.getByRole('button', { name: 'Save correction', exact: true }).click()
  expect((await first).status()).toBe(202)
  const token = (await (await page.request.get('/api/v1/session')).json()).csrf_token
  const other = await page.request.post(wiki + '/changes', {
    data: { expected_edit: edit, command: { op: 'create_entry', kind: 'place', name: 'Competing save' } },
    headers: { 'X-CSRFToken': token, 'Idempotency-Key': crypto.randomUUID() },
  })
  release.resolve()
  expect(other.status()).toBe(200)
  const checkReceipt = page.getByRole('button', { name: 'Check save receipt', exact: true })
  await expect(checkReceipt).toBeVisible()
  await page.reload()
  await expect(checkReceipt).toBeVisible()
  await page.getByText('Submitted draft details', { exact: true }).click()
  await expect(page.getByText(/"value": "200"/)).toBeVisible()
  await checkReceipt.click()
  await expect(checkReceipt).toHaveCount(0)
  expect(saves[1]).toEqual(saves[0])
  await page.getByRole('button', { name: 'Refresh and keep draft', exact: true }).click()
  const submit = page.getByRole('button', { name: 'Submit reviewed draft', exact: true })
  await expect(submit).toBeVisible()
  await expect(page.getByRole('status')).toContainText('Wiki refreshed. Review the submitted draft before submitting it again.')
  await expect(page.getByRole('alert')).not.toContainText('Refresh and review the submitted draft')
  expect(saves).toHaveLength(2)
  const last = page.waitForResponse(response => response.url().endsWith('/wiki/changes'))
  await submit.click()
  expect((await last).status()).toBe(200)
  expect(saves[2]).toMatchObject({ edit: edit + 1, command: saves[0].command })
  expect(saves[2].key).not.toBe(saves[0].key)
  const saved = await (await page.request.get(wiki + '/entries/' + subject, { params: { at: 0 } })).json()
  expect(saved.edit_counter).toBe(edit + 2)
  expect(saved.article.assertions.find((row: { id: string }) => row.id === fact).value).toBe('200')
})

test('distinguishes stale work, a finished lease, and a verified publication', () => {
  const progress: WikiSaveWork = { state: 'expired', receipt: 'receipt-1', continuation_available: true, outstanding: [] }
  expect(interpretSaveWork(progress).kind).toBe('active')
  expect(interpretSaveWork({ ...progress, state: 'expired', continuation_available: false }))
    .toMatchObject({ kind: 'stopped', stop: { state: 'expired' } })
  expect(interpretSaveWork({ ...progress, state: 'stale', continuation_available: false }))
    .toMatchObject({ kind: 'stopped', stop: { state: 'stale' } })
  expect(interpretSaveWork({ ...progress, state: 'published', continuation_available: false }))
    .toMatchObject({ kind: 'stopped', stop: { state: 'published' } })
  const result = { receipt_id: 'receipt-1', record_id: 'fact-1', edit_counter: 2 }
  const success: WikiSaveWork = { ...progress, state: 'published', continuation_available: false,
    save_outcome: { kind: 'published', status: 200, result } }
  expect(interpretSaveWork(success, { expectedReceipt: 'receipt-1' })).toEqual({ kind: 'committed', receipt: result })
})

test('index rebuild can continue a batch when work status names the original receipt', async ({ page }) => {
  const wiki = await openWorldWiki(page)
  const originalReceipt = crypto.randomUUID()
  const batchReceipt = crypto.randomUUID()
  const workId = crypto.randomUUID()
  const keys: string[] = []
  let workerCompleted = false
  await page.route('**' + wiki + '/changes', async route => {
    keys.push(route.request().headers()['idempotency-key'])
    const receipt = { receipt_id: batchReceipt, record_id: workId, edit_counter: 0 }
    if (workerCompleted) {
      await route.fulfill({ json: receipt })
      return
    }
    await route.fulfill({ status: 202, json: {
      ...receipt, pending: { id: workId, state: 'pending', processed: 0, lease_generation: 1 },
    } })
  })
  await page.route('**' + wiki + '/rule-work/' + workId, route => route.fulfill({ json: {
    kind: 'work_status', version: 1, id: workId, receipt: originalReceipt, source_edit: 0, outstanding: [],
    state: workerCompleted ? 'published' : 'expired',
    continuation_available: !workerCompleted,
    ...(workerCompleted ? { save_outcome: { kind: 'published', status: 200,
      result: { receipt_id: originalReceipt, record_id: workId, edit_counter: 0 } } } : {}),
  } }))
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  const statusRead = page.waitForResponse(response => response.url().endsWith('/rule-work/' + workId))
  await page.getByRole('region', { name: 'Rule checking setup', exact: true })
    .getByRole('button', { name: 'Rebuild checking index', exact: true }).click()
  await statusRead
  await expect(page.getByRole('status').filter({ hasText: 'The worker lease expired.' })).toBeVisible()
  await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
  await expect.poll(() => keys.length).toBe(2)
  workerCompleted = true
  const verify = page.getByRole('button', { name: 'Check save receipt', exact: true })
  await expect(verify).toBeVisible()
  await expect(page.getByText('Rule checking setup updated.', { exact: true })).toHaveCount(0)
  expect(keys).toHaveLength(2)
  await verify.click()
  await expect(page.getByRole('status').filter({ hasText: 'Rule checking setup updated.' })).toBeVisible()
  expect(keys).toEqual([keys[0], keys[0], keys[0]])
  expect((await (await page.request.get(wiki)).json()).edit_counter).toBe(0)
})
