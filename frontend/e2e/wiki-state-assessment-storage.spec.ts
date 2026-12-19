import { expect, test } from '@playwright/test'

test('state assessment keeps unsent selections when session storage rejects a write', async ({ page, baseURL }, info) => {
  test.setTimeout(120_000)
  const target = new URL(baseURL!)
  if (!['localhost', '127.0.0.1'].includes(target.hostname) || target.port === '8000') {
    throw new Error('Use an isolated W2 browser target.')
  }

  const pageErrors: string[] = []
  page.on('pageerror', failure => pageErrors.push(failure.message))
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Assessment storage ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()

  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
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
  const subject = await write({ op: 'create_entry', kind: 'place', name: 'Gatehouse' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Gatehouse log' })
  await write({ op: 'record_fact', entry_id: subject, field: 'status', value: 'Open', from_tick: 0 })
  await write({ op: 'record_history_coverage', basis: 'world_authored_canon', source_id: source,
    entry_id: subject, field: 'status', selection: 'slot', scope: 'all_producers',
    initial_state_complete: true, from: { kind: 'tick', tick: 0 }, through: { kind: 'tick', tick: 20 },
  })

  await page.reload()
  await page.getByRole('link', { name: /^Places\b/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Gatehouse\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Canonical history', exact: true })
  async function openAssessment() {
    await panel.getByRole('button', { name: 'Assess canonical state', exact: true }).click()
  }
  await openAssessment()
  const field = panel.getByRole('combobox', { name: 'History field', exact: true })
  const boundary = panel.getByRole('combobox', { name: 'Assessment boundary', exact: true })
  const time = panel.getByRole('spinbutton', { name: 'Assessment time', exact: true })
  const assess = panel.getByRole('button', { name: 'Assess state', exact: true })
  const result = panel.getByRole('region', { name: 'State assessment result' })
  await field.selectOption('status')
  await boundary.selectOption('tick')
  await time.fill('4')

  const requests: { body: unknown; key: string }[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname === wiki + '/state-assessments' && request.method() === 'POST') {
      requests.push({ body: request.postDataJSON(), key: request.headers()['idempotency-key'] })
    }
  })
  const expectResult = async (tick: number) => {
    await expect(result.getByRole('heading', { name: 'Gatehouse · Status · time ' + tick })).toBeVisible({ timeout: 45_000 })
    await expect(result.getByText('Open', { exact: true })).toBeVisible({ timeout: 45_000 })
    await expect(result).toContainText('Captured review ' + edit)
  }
  function expectedBody(tick: number) {
    return { kind: 'state_assessment', version: 1, source_edit: edit, questions: [{
      entry_id: subject, field: 'status', qualifier_id: null, member_value: null, query: { kind: 'tick', tick },
    }] }
  }
  await assess.click()
  await expectResult(4)
  expect(requests.map(request => request.body)).toEqual([expectedBody(4)])

  await time.fill('5')
  await page.evaluate(() => {
    const original = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (this === sessionStorage && key.startsWith('cgs.wiki-state.')) {
        throw new DOMException('Synthetic quota failure', 'QuotaExceededError')
      }
      return original.call(this, key, value)
    }
    window.addEventListener('cgs-e2e-restore-state-storage', () => { Storage.prototype.setItem = original }, { once: true })
  })
  await page.clock.install()
  await assess.click()
  const warning = panel.getByRole('alert')
  await expect(warning).toContainText('This assessment is unsent')
  await expect(warning).toContainText('choose Assess state again')
  await expect(field).toHaveValue('status')
  await expect(boundary).toHaveValue('tick')
  await expect(time).toHaveValue('5')
  await expect(result).toHaveCount(0)
  expect(requests).toHaveLength(1)
  expect(pageErrors).toEqual([])
  await panel.screenshot({ path: info.outputPath('unsent-assessment.png') })

  await page.evaluate(() => { window.dispatchEvent(new Event('cgs-e2e-restore-state-storage')) })
  await page.clock.runFor(2500)
  expect(requests).toHaveLength(1)
  await expect(warning).toBeVisible()
  await assess.click()
  await expect(warning).toHaveCount(0)
  await expectResult(5)
  expect(requests.map(request => request.body)).toEqual([expectedBody(4), expectedBody(5)])
  expect(requests[1].key).toBeTruthy()
  expect(requests[1].key).not.toBe(requests[0].key)

  await page.reload()
  await openAssessment()
  await panel.getByRole('button', { name: 'Reopen last state assessment', exact: true }).click()
  await expectResult(5)
  expect(requests).toHaveLength(3)
  expect(requests[2]).toEqual(requests[1])
  expect(pageErrors).toEqual([])
  await panel.screenshot({ path: info.outputPath('reopened-assessment.png') })
})
