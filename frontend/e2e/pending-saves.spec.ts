import { expect, test } from '@playwright/test'
import type { WikiView, WikiHistoryPage, WikiOperationalCheck } from '../src/wiki-api'

test('keeps a large strict edit outside canon through reload and receipt recovery', async ({ page }, info) => {
  test.setTimeout(480_000)
  const setupStart = performance.now()
  page.setDefaultTimeout(15_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Pending validation ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  async function article(id: string) { return (await (await page.request.get(wiki + '/entries/' + id, { params: { at: 0 } })).json()) as WikiView }
  const owner = await write({ op: 'create_entry', kind: 'requirement', name: 'Vehicle load rule' })
  const subject = await write({ op: 'create_entry', kind: 'item', name: 'Delivery vehicle' })
  const fact = await write({ op: 'record_fact', entry_id: subject, field: 'mass_kg', value: '10', from_tick: 0 })
  const c = (value: object) => ({ kind: 'const', value })
  const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict', definition: {
    family: crypto.randomUUID(), entry: owner, purpose: 'feasibility', result_domain: 'feasibility', roles: { subject: 'item' },
    registry: '00000000-0000-4000-8000-000000000019', source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: { kind: 'call', operator: 'O03.LE', clause: crypto.randomUUID(), bindings: {}, args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: { subject: { kind: 'role', name: 'subject' }, field: c({ kind: 'text', value: 'mass_kg' }) } },
      c({ kind: 'quantity', decimal: '100', unit: 'kg' }),
    ] },
  } })
  const originals: string[] = []
  for (let i = 0; i < 257; i++) originals.push(await write({ op: 'record_rule_evaluation', revision_id: revision, subject_id: subject, tick: 0, policy: 'strict' }))
  await write({ op: 'set_rule_policy', policy: 'strict' })
  const setupMilliseconds = Math.round(performance.now() - setupStart)
  expect(setupMilliseconds).toBeLessThan(240_000)
  await info.attach('fixture-authoring-time', { body: String(setupMilliseconds), contentType: 'text/plain' })
  await test.step('Recover the authored correction and reopen the exact history', async () => {
    const beforeEdit = edit
    await page.reload()
    await page.getByRole('link', { name: 'Items', exact: true }).first().click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Delivery vehicle Item', exact: true }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.locator('#wiki-record-' + fact).getByRole('button', { name: 'Correct value', exact: true }).click()
    const form = page.getByRole('form', { name: 'Correct value', exact: true })
    await form.getByLabel('Value', { exact: true }).fill('20')
    let lost = false
    const attempts: { key: string; receipt: string; status: number; record: string; processed?: number; publication?: number }[] = []
    await page.route('**/api/v1/worlds/*/wiki/changes', async route => {
      if (route.request().postDataJSON().command.op !== 'correct_fact') return route.continue()
      const response = await route.fetch({ timeout: 60_000 })
      const body = await response.json()
      attempts.push({ key: route.request().headers()['idempotency-key'], receipt: body.receipt_id, status: response.status(), record: body.record_id,
        processed: body.pending?.processed, publication: body.pending?.validation_complete ? body.pending.publication?.prepared ?? 0 : undefined })
      if (!lost) { lost = true; await route.abort('failed') } else await route.fulfill({ response })
    })
    await form.getByRole('button', { name: 'Save correction', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('couldn’t confirm')
    expect(attempts[0].status).toBe(202)
    const pending = await article(subject)
    expect(pending.edit_counter).toBe(beforeEdit)
    expect(pending.article!.assertions!.find(row => row.id === fact)!.value).toBe('10')
    await page.reload()
    await page.getByRole('button', { name: 'Retry save', exact: true }).click()
    await expect(page.getByRole('status')).toContainText('Validation pending ·', { timeout: 60_000 })
    const checked = attempts[1].processed!
    expect(checked).toBeGreaterThan(0)
    expect(checked).toBeLessThanOrEqual(256)
    expect(attempts[1].key).toBe(attempts[0].key)
    expect(attempts[1].receipt).toBe(attempts[0].receipt)
    expect(attempts[1].record).toBe(attempts[0].record)
    expect((await article(subject)).article!.assertions!.find(row => row.id === fact)!.value).toBe('10')
    await page.screenshot({ path: info.outputPath('pending-strict-edit.png') })
    await page.reload()
    await expect(page.getByText(`Validation pending · ${checked} contexts checked. The proposed change is outside canon.`, { exact: true })).toBeVisible()
    let publicationSeen = false
    for (let batch = 0; batch < 24 && attempts.at(-1)!.status === 202; batch++) {
      const resumed = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST', { timeout: 60_000 })
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      await resumed
      await expect(page.getByRole('button', { name: 'Continue validation', exact: true }).or(page.getByRole('status').filter({ hasText: 'Wiki change saved.' }))).toBeVisible()
      const progress = attempts.at(-1)!
      if (progress.status === 202 && progress.publication !== undefined) {
        const prior = await article(owner)
        expect(prior.edit_counter).toBe(beforeEdit)
        expect(prior.article!.rule_evaluations!.map(row => row.id).sort()).toEqual([...originals].sort())
        expect((await article(subject)).article!.assertions!.find(row => row.id === fact)!.value).toBe('10')
        await expect(page.getByRole('status')).toContainText(`Validation complete · preparing saved results · ${progress.publication} items ready`)
        if (!publicationSeen) {
          await page.getByRole('status').scrollIntoViewIfNeeded()
          await page.screenshot({ path: info.outputPath('publication-pending.png') })
          await page.reload()
          await expect(page.getByText(`Validation complete · preparing saved results · ${progress.publication} items ready. The proposed change is outside canon.`, { exact: true })).toBeVisible()
        }
        publicationSeen = true
      }
    }
    expect(publicationSeen).toBeTruthy()
    await expect(page.getByRole('status').filter({ hasText: 'Wiki change saved.' })).toBeVisible({ timeout: 60_000 })
    expect(attempts.at(-1)!.status).toBe(200)
    expect(attempts.at(-1)!.receipt).toBe(attempts[0].receipt)
    expect(attempts.at(-1)!.record).toBe(fact)
    expect(attempts.every(row => row.key === attempts[0].key && row.receipt === attempts[0].receipt)).toBeTruthy()
    await info.attach('pending-save-receipts', { body: JSON.stringify(attempts, null, 2), contentType: 'application/json' })
    await page.reload()
    await expect(page.locator('#wiki-record-' + fact)).toContainText('Mass (kg)')
    await expect(page.locator('#wiki-record-' + fact).getByText('20', { exact: true })).toBeVisible()
    const saved = await article(owner)
    expect(saved.edit_counter).toBe(beforeEdit + 1)
    const history = new Map(saved.article!.rule_evaluations!.map(row => [row.id, row]))
    let historyPage = saved.article!.rule_evaluations_page
    for (let pages = 0; historyPage?.more; pages++) {
      expect(pages).toBeLessThan(50)
      expect(historyPage.next_after).not.toBeNull()
      const response = await page.request.get(wiki + '/entries/' + owner + '/operational-history', {
        params: { base_edit: saved.edit_counter!, after: historyPage.next_after! },
      })
      expect(response.status()).toBe(200)
      const packet = await response.json() as WikiHistoryPage<WikiOperationalCheck>
      expect(packet.base_edit).toBe(saved.edit_counter)
      packet.history.forEach(row => history.set(row.id, row))
      historyPage = packet
    }
    const allChecks = [...history.values()]
    expect(allChecks).toHaveLength(514)
    expect(allChecks.filter(row => originals.includes(row.id))).toHaveLength(257)
    expect(allChecks.filter(row => originals.includes(row.id)).every(row => {
      const snapshot = row.snapshots[0]; return (!snapshot.kind || snapshot.kind === 'assertion') && snapshot.value === '10'
    })).toBeTruthy()
    expect(allChecks.filter(row => !originals.includes(row.id)).every(row => {
      const snapshot = row.snapshots[0]; return (!snapshot.kind || snapshot.kind === 'assertion') && snapshot.value === '20'
    })).toBeTruthy()
    await page.locator('#wiki-record-' + fact).scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('reopened-strict-edit.png') })
  }, { timeout: 240_000 })
})
