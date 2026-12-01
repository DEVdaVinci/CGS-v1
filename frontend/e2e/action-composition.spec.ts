import { expect as baseExpect, test } from '@playwright/test'

const expect = baseExpect.configure({ timeout: 30_000 })

test('authors, rejects, reopens and previews ordered typed action effects without spending', async ({ page }, info) => {
  test.setTimeout(180_000)
  page.setDefaultTimeout(20_000)
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const name = 'W2 ordered effects ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(name)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const worldUrl = page.url()
  const worldId = new URL(worldUrl).pathname.split('/')[2]
  const api = `/api/v1/worlds/${worldId}/wiki`
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  const ability = await write({ op: 'create_entry', kind: 'ability', name: 'Parcel handling' })
  const holder = await write({ op: 'create_entry', kind: 'person', name: 'Mira' })
  const item = await write({ op: 'create_entry', kind: 'item', name: 'Parcel' })
  const resource = await write({ op: 'create_entry', kind: 'resource', name: 'Focus' })
  const trait = await write({ op: 'create_entry', kind: 'trait', name: 'Handling' })
  for (const [field, value, qualifier_id] of [['resource_amount', '12', resource], ['inventory', 3, item], ['actual_rating', '1', trait]]) {
    await write({ op: 'record_fact', entry_id: holder, field, value, qualifier_id, from_tick: 0 })
  }
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict', definition: {
    family: crypto.randomUUID(), entry: ability, purpose: 'acquisition', roles: { holder: 'character' }, source: [],
    registry: '00000000-0000-4000-8000-000000000019', effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: { kind: 'call', operator: 'O03.GE', clause: crypto.randomUUID(), args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
        subject: { kind: 'role', name: 'holder' }, field: { kind: 'const', value: { kind: 'text', value: 'actual_rating' } },
        qualifier: { kind: 'const', value: { kind: 'ref', ref: { id: trait, kind: 'trait' } } },
      } }, { kind: 'const', value: { kind: 'quantity', decimal: '0', unit: 'rating_level' } },
    ], bindings: {} },
  } })
  await write({ op: 'record_learned_ability', character_id: holder, ability_id: ability, learned_at: 0 })
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Parcel handling Ability', exact: true }).click()
  const activation = page.getByRole('region', { name: 'Activation rules' })
  await activation.getByRole('button', { name: 'New activation rule' }).click()
  await page.getByRole('button', { name: 'Compose custom effects' }).click()
  const form = page.getByRole('form', { name: 'Compose activation rule' })
  const root = form.locator('fieldset.wiki-effect-row').first()
  for (let index = 0; index < 2; index++) {
    await root.getByRole('button', { name: 'Add effect', exact: true }).click()
    const row = root.locator(':scope > ol > li').nth(index)
    await row.getByRole('group', { name: 'Cost resource', exact: true }).getByRole('combobox', { name: 'Referenced entry', exact: true }).selectOption({ label: 'Focus' })
    const cost = row.getByRole('group', { name: 'Cost formula', exact: true })
    await cost.getByLabel('Amount', { exact: true }).fill('4')
    await cost.getByRole('combobox', { name: 'Unit', exact: true }).selectOption({ label: 'Focus' })
  }
  await root.getByRole('button', { name: 'Add effect', exact: true }).click()
  const third = root.locator(':scope > ol > li').nth(2)
  await third.getByRole('combobox', { name: 'Operation', exact: true }).selectOption('O18')
  await third.getByRole('group', { name: 'Slot qualifier', exact: true }).getByRole('combobox', { name: 'Referenced entry', exact: true }).selectOption({ label: 'Parcel' })
  const delta = third.getByRole('group', { name: 'Signed delta', exact: true })
  await delta.getByLabel('Amount', { exact: true }).fill('2')
  await delta.getByRole('combobox', { name: 'Unit', exact: true }).selectOption('kg')
  const rejected = page.waitForResponse(response => response.url().endsWith('/changes') && response.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  expect((await rejected).status()).toBe(422)
  expect((await (await page.request.get(api + '/entries/' + ability)).json()).article.activation_rules).toHaveLength(0)
  await delta.getByRole('combobox', { name: 'Unit', exact: true }).selectOption('scalar')
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  await expect(form).toHaveCount(0)
  await page.reload()
  const saved = (await (await page.request.get(api + '/entries/' + ability)).json()).article.activation_rules[0]
  expect(saved.definition.expression.args.map((step: { operator: string }) => step.operator)).toEqual(['O16', 'O16', 'O18'])
  await activation.getByRole('button', { name: 'Edit activation composition' }).click()
  await expect(form.locator('fieldset.wiki-effect-row').first().locator(':scope > ol > li')).toHaveCount(3)
  await form.screenshot({ path: info.outputPath('ordered-composition-editor.png') })
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  await expect(form).toHaveCount(0)
  const revision = (await (await page.request.get(api + '/entries/' + ability)).json()).article.activation_rules[0]
  expect(revision.definition).toEqual(saved.definition)
  expect(revision.revision).toBe(2)
  const before = await (await page.request.get(api + '/entries/' + holder, { params: { at: 20 } })).json()
  await activation.getByRole('button', { name: 'Preview activation' }).click()
  const preview = page.getByRole('form', { name: 'Preview activation' })
  await preview.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: 'Mira' })
  await preview.getByLabel('Use at time').fill('20')
  await preview.getByRole('button', { name: 'Run preview' }).click()
  const effects = preview.getByRole('region', { name: 'Proposed activation effects' })
  async function awaitResult() {
    await expect(async () => {
      const continuation = preview.getByRole('button', { name: 'Continue preview', exact: true })
      if (await continuation.isVisible() && await continuation.isEnabled()) await continuation.click()
      await expect(effects).toBeVisible({ timeout: 1000 })
    }).toPass({ timeout: 90_000, intervals: [1000, 2000] })
  }
  await awaitResult()
  await expect(effects.getByRole('listitem')).toHaveText(['Focus: 12 → 8', 'Focus: 8 → 4', 'Inventory quantity: 3 → 5'])
  await preview.screenshot({ path: info.outputPath('ordered-composition-preview.png') })
  await preview.getByRole('button', { name: 'Close' }).click()
  const after = await (await page.request.get(api + '/entries/' + holder, { params: { at: 20 } })).json()
  expect(after.edit_counter).toBe(before.edit_counter)
  expect(after.article.assertions).toEqual(before.article.assertions)
  // Alternate entry through the holder's learned ability opens the same rule.
  await page.goto(`${worldUrl}?entry=${holder}`)
  await page.getByRole('button', { name: 'History', exact: true }).click()
  await page.getByLabel('View state at time').fill('20')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  await page.getByRole('button', { name: 'Parcel handling', exact: true }).click()
  await expect(activation).toContainText('Revision 2')
  await activation.getByRole('button', { name: 'Edit activation composition' }).click()
  const second = form.locator('fieldset.wiki-effect-row').first().locator(':scope > ol > li').nth(1)
  await second.getByRole('group', { name: 'Cost formula', exact: true }).getByLabel('Amount', { exact: true }).fill('9')
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  await expect(form).toHaveCount(0)
  await activation.getByRole('button', { name: 'Preview activation' }).click()
  await preview.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: 'Mira' })
  await preview.getByLabel('Use at time').fill('20')
  await preview.getByRole('button', { name: 'Run preview' }).click()
  await awaitResult()
  await expect(effects).toContainText('The holder has too little of the required resource.')
  await expect(effects.getByRole('listitem')).toHaveCount(0)
  await expect(effects).toContainText('Provisional preceding step')
  await expect(effects).toContainText('Actual: 8 · Required: 9')
  await preview.screenshot({ path: info.outputPath('ordered-composition-incomplete.png') })
  await info.attach('stored-composition', { body: JSON.stringify({ worldId, holder, ability, first: saved.id, second: revision.id }), contentType: 'application/json' })
})
