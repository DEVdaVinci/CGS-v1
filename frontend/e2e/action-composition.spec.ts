import { expect as baseExpect, test, type Page } from '@playwright/test'

const expect = baseExpect.configure({ timeout: 30_000 })

async function actionWorld(page: Page) {
  test.setTimeout(180_000)
  page.setDefaultTimeout(20_000)
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  if (process.env.CGS_E2E_EXPECTED_ASSET) expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET)
  if (process.env.CGS_E2E_EXPECTED_CSS) expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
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
  let replayLast: () => Promise<void>
  async function write(command: object) {
    const request = { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } }
    const response = await page.request.post(api + '/changes', request)
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json(); edit = result.edit_counter
    replayLast = async () => {
      const repeated = await page.request.post(api + '/changes', request)
      expect(repeated.status()).toBe(response.status())
      expect(await repeated.json()).toEqual(result)
    }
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
  return { worldUrl, worldId, api, ability, holder, item, resource, write, replayLast: () => replayLast(), sync: (next: number) => { edit = next } }
}

async function openParcel(page: Page) {
  await page.reload()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Items', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Parcel\b/ }).click()
}

test('delivers a pinned signal only to the chosen viewer after a delayed receipt', async ({ page }, info) => {
  const { worldId, api, item, holder, write, sync } = await actionWorld(page)
  const sensor = await write({ op: 'create_entry', kind: 'item', name: 'Watch glass', author_only: true })
  const carrier = await write({ op: 'create_entry', kind: 'relation', name: 'Private channel', author_only: true })
  const receiver = await write({ op: 'create_entry', kind: 'item', name: 'Receiver' })
  const link = await write({ op: 'record_fact', entry_id: sensor, field: 'signal_recipient', qualifier_id: carrier,
    value: receiver, from_tick: 9, until_tick: 11, author_only: true })
  const fact = await write({ op: 'record_fact', entry_id: item, field: 'status', value: 'Seal intact', from_tick: 10 })
  const read = async () => (await page.request.get(api + '/entries/' + item, { params: { at: 12 } })).json()
  await openParcel(page)
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Sensor history' })
  await panel.locator('summary').filter({ hasText: 'Capture a sensor reading' }).click()
  await panel.getByRole('combobox', { name: 'Recording sensor', exact: true }).selectOption(sensor)
  await panel.getByLabel('Capture time', { exact: true }).fill('10')
  await panel.getByLabel('Captured record').selectOption(fact)
  await panel.getByRole('button', { name: 'Save capture' }).click()
  await expect(panel).toContainText('Not delivered')
  const captured = await read()
  sync(captured.edit_counter)
  await write({ op: 'correct_fact', assertion_id: fact, value: 'Seal broken' })
  await page.reload()
  await expect(panel).toContainText('Seal intact')
  await panel.getByText('Record delivery', { exact: true }).click()
  await panel.getByLabel('Directed link').selectOption(link)
  await panel.getByLabel('Transport rule').selectOption('through_receipt')
  await panel.getByRole('combobox', { name: 'Authorized viewer', exact: true }).selectOption(holder)
  await panel.getByLabel('Viewer learning time', { exact: true }).fill('12')
  const submit = panel.getByRole('button', { name: 'Deliver reading' })
  await submit.click()
  await expect(page.getByText(/same link must remain active through receipt/).first()).toBeVisible()
  expect((await read()).article.observations).toHaveLength(0)
  await panel.getByLabel('Transport rule').selectOption('at_dispatch')
  await submit.click()
  await expect(panel).toContainText('Mira learned at 12')
  await page.reload()
  await expect(panel).toContainText('Link required at dispatch')
  await panel.screenshot({ path: info.outputPath('signal-reopened.png') })
  const saved = await read()
  const capture = saved.article.signals.captures[0]
  expect(capture.deliveries[0].observation_id).toBe(saved.article.observations[0].id)
  expect(saved.article.observations[0].value).toBe('Seal intact')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(holder)
  const show = async (tick: number) => {
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill(String(tick))
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Character knowledge', exact: true })).toBeVisible()
  }
  await show(11)
  await expect(page.getByText('Seal intact', { exact: false })).toHaveCount(0)
  await show(12)
  const knowledge = page.getByRole('region', { name: 'Character knowledge', exact: true })
  await expect(knowledge).toContainText('Seal intact')
  await page.reload()
  await expect(knowledge).toContainText('Seal intact')
  await expect(page.locator('body')).not.toContainText(/Seal broken|Private channel|Watch glass|Receiver/)
  await knowledge.screenshot({ path: info.outputPath('signal-viewer.png') })
  console.log('SIGNAL_REOPENED', JSON.stringify({ worldId, holder, item, sensor, link, fact, capture: capture.id, delivery: capture.deliveries[0] }))
})

test('reopens an item mechanism with independent control, charge and cooldown evidence', async ({ page }, info) => {
  const { worldId, api, holder, item, resource, write } = await actionWorld(page)
  const other = await write({ op: 'create_entry', kind: 'person', name: 'Second operator' })
  const cooldown = await write({ op: 'create_entry', kind: 'status_def', name: 'Cooling down' })
  const charge = await write({ op: 'create_entry', kind: 'resource', name: 'Charge' })
  for (const [field, qualifier_id, value] of [['resource_controller', resource, holder], ['resource_controller', resource, other],
    ['resource_amount', resource, '4'], ['resource_amount', charge, '1']]) {
    await write({ op: 'record_fact', entry_id: item, field, qualifier_id, value, from_tick: 0 })
  }
  const role = (name: string) => ({ kind: 'role', name })
  const ref = (kind: string, id: string) => ({ kind: 'const', value: { kind: 'ref', ref: { kind, id } } })
  const text = (value: string) => ({ kind: 'const', value: { kind: 'text', value } })
  const amount = (decimal: string, unit: string) => ({ kind: 'const', value: { kind: 'quantity', decimal, unit } })
  const call = (operator: string, bindings: object, ...args: object[]) => ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
  const subject = role('holder'), qualifier = ref('resource', resource)
  const lookup = (id: string) => call('O07', { subject, field: text('resource_controller'), qualifier, target: ref('person', id),
    coverage: { kind: 'const', value: { kind: 'boolean', value: true } } })
  const delay = () => call('O07', { subject, field: text('assigned_status'), target: ref('status_def', cooldown),
    coverage: { kind: 'const', value: { kind: 'boolean', value: true } } })
  const definition = { format_version: 2, family: crypto.randomUUID(), entry: item, purpose: 'mechanism',
    roles: { holder: 'item', trigger: 'text' }, result_domain: 'proposed_effects', source: [], stages: [],
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    registry: '00000000-0000-4000-8000-000000000019',
    expression: call('O15', {}, delay(), call('O23', {}), call('O23', {},
      call('O16', { payer: subject, resource: ref('resource', charge), amount: amount('1', charge) }),
      call('O22', { subject, status: ref('status_def', cooldown), duration: amount('3', 'tick') }),
      call('O20', { source: subject, relation: text('resource_controller'), qualifier, target: ref('person', holder) }))),
    outputs: { trigger: role('trigger'), cooling: delay(), stored: call('O02', { subject, field: text('resource_amount'), qualifier }),
      former: lookup(holder), remaining: lookup(other) } }
  await write({ op: 'save_definition_revision', version: 1, policy: 'strict', supersedes: null, definition })
  await openParcel(page)
  const rules = page.getByRole('region', { name: 'Reusable mechanisms' })
  await rules.getByRole('button', { name: 'Edit reusable mechanism' }).click()
  const editor = page.getByRole('form', { name: 'Reusable mechanism' })
  await expect(editor.getByRole('combobox', { name: 'Operation', exact: true }).last()).toHaveValue('O20')
  await editor.getByRole('button', { name: 'Save mechanism' }).click()
  await expect(editor).toHaveCount(0)
  await page.reload()
  const read = async () => (await page.request.get(api + '/entries/' + item, { params: { at: 20 } })).json()
  const before = await read()
  expect(before.article.mechanism_rules[0].definition).toEqual(definition)
  await rules.getByRole('button', { name: 'Preview mechanism' }).click()
  const form = page.getByRole('form', { name: 'Preview mechanism' })
  await form.getByRole('combobox', { name: 'Holder', exact: true }).selectOption(item)
  await form.getByLabel('Use at time').fill('20')
  const effects = form.getByRole('region', { name: 'Proposed activation effects' })
  for (const trigger of ['Arrival A', 'Arrival B']) {
    await form.getByRole('textbox', { name: 'Trigger', exact: true }).fill(trigger)
    await form.getByRole('button', { name: 'Run preview' }).click()
    await expect(effects).toContainText(trigger)
    for (const expected of ['Charge: 1 → 0', 'Cooling down from time 20 until time 23', 'cooling: true',
      'stored: 4 Focus', 'former: false', 'remaining: true']) await expect(effects).toContainText(expected)
  }
  await effects.screenshot({ path: info.outputPath('device-proposal.png') })
  const after = await read()
  expect(after.edit_counter).toBe(before.edit_counter)
  expect(after.article.assertions).toEqual(before.article.assertions)
  expect(after.article.recent_proposals).toHaveLength(2)
  console.log('DEVICE_REOPENED', JSON.stringify({ worldId, holder, item, other, charge, resource, previews: after.article.recent_proposals }))
})

test('pages only the permitted actor reasons when the knowledge date changes', async ({ page }, info) => {
  const { holder, ability, write, worldId } = await actionWorld(page)
  const gate = await write({ op: 'create_entry', kind: 'place', name: 'Sky gate' })
  for (const entry_id of [ability, gate]) await write({ op: 'set_discovery', entry_id, observer_id: holder, learned_at: 0 })
  const fact = await write({ op: 'record_fact', entry_id: holder, field: 'located_in', value: gate, from_tick: 0 })
  const call = (operator: string, args: object[], bindings = {}) => ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
  const literal = (value: object) => ({ kind: 'const', value })
  const kg = literal({ kind: 'quantity', decimal: '1', unit: 'kg' })
  const groups = Array.from({ length: 10 }, (_, i) => call('O04', Array.from({ length: 10 }, (_, j) =>
    i === 9 && j === 9 ? call('O07', [], { subject: { kind: 'role', name: 'subject' },
      field: literal({ kind: 'text', value: 'located_in' }), target: literal({ kind: 'ref', ref: { id: gate, kind: 'place' } }),
      coverage: literal({ kind: 'boolean', value: true }) }) : call('O03.EQ', [kg, kg]))))
  const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    family: crypto.randomUUID(), entry: ability, purpose: 'feasibility', result_domain: 'feasibility', roles: { subject: 'person' },
    registry: '00000000-0000-4000-8000-000000000019', source: [], expression: call('O04', groups),
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
  } })
  await write({ op: 'record_artifact_observation', observer_id: holder, source_kind: 'definition_revision', source_id: revision, learned_at: 5 })
  const observation = await write({ op: 'record_observation', observer_id: holder, source_kind: 'assertion', source_id: fact, learned_at: 7, about_tick: 0 })
  await page.reload()
  await page.getByRole('link', { name: /^Characters/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History' }).click()
  await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(holder)
  await page.getByLabel('View state at time', { exact: true }).fill('7')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  await page.getByRole('button', { name: 'Check from this knowledge' }).click()
  const form = page.getByRole('form', { name: 'Check actor knowledge' })
  await form.getByLabel('Rule time', { exact: true }).fill('0')
  await form.getByRole('combobox', { name: 'Bind subject' }).selectOption(holder)
  for (const time of [5, 7, 5]) {
    await form.getByLabel('Knowledge as of time', { exact: true }).fill(String(time))
    await expect(form.getByRole('button', { name: 'Next reasons' })).toHaveCount(0)
    await form.getByRole('button', { name: 'Run knowledge check' }).click()
    const heading = form.getByRole('heading', { name: time === 7 ? 'Condition met from permitted knowledge' : 'Unknown from permitted knowledge' })
    await expect(heading).toBeVisible()
    const list = form.getByRole('list', { name: 'Permitted reasons' })
    await expect(list.locator(':scope > li')).toHaveCount(100)
    const response = page.waitForResponse(r => r.url().includes('/actor-previews?'))
    await form.getByRole('button', { name: 'Next reasons' }).click()
    const body = await (await response).json()
    expect(JSON.stringify(body)).not.toContain('source_edit')
    expect(JSON.stringify(body)).not.toContain(fact)
    expect(JSON.stringify(body).includes(observation)).toBe(time === 7)
    await expect(list.locator(':scope > li')).toHaveCount(11)
    await expect(heading).toBeVisible()
    expect(await list.getByRole('link', { name: 'View observation' }).count() > 0).toBe(time === 7)
    await list.screenshot({ path: info.outputPath('actor-reasons-' + time + '.png') })
    await form.getByRole('button', { name: 'Previous reasons' }).click()
    await expect(list.locator(':scope > li')).toHaveCount(100)
  }
  console.log('ACTOR_PAGES', worldId, observation)
})

test('preserves an exact legacy activation and a single rating comparison on edit', async ({ page }, info) => {
  const { api, ability, holder, resource, write, worldId, replayLast } = await actionWorld(page)
  const source = []
  for (const name of ['Manual', 'Addendum']) source.push({ id: await write({ op: 'create_entry', kind: 'source', name }), kind: 'source' })
  const definition = {
    family: crypto.randomUUID(), entry: ability, purpose: 'use', roles: { holder: 'character' },
    result_domain: 'proposed_effects', source, registry: '00000000-0000-4000-8000-000000000019',
    effective: { kind: 'constraints', terms: [{ kind: 'exact', tick: 0 }] },
    expression: { kind: 'call', operator: 'O23', clause: crypto.randomUUID(), bindings: {}, args: [
      { kind: 'call', operator: 'O16', clause: crypto.randomUUID(), args: [], bindings: {
        resource: { kind: 'const', value: { kind: 'ref', ref: { kind: 'resource', id: resource } } },
        amount: { kind: 'const', value: { kind: 'quantity', decimal: '2', unit: resource } },
      } },
    ] },
  }
  const original = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict', definition })
  const read = async (id: string) => (await (await page.request.get(api + '/entries/' + id, {
    params: id === holder ? { at: 0 } : { overview: 'true' },
  })).json())
  const before = await read(ability)
  const learned = (await read(holder)).article.learned_abilities[0].evaluations[0]
  expect(before.article.activation_rules[0].id).toBe(original)
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Parcel handling Ability' }).click()
  for (const kind of ['activation', 'acquisition']) {
    const activation = kind === 'activation'
    await page.getByRole('button', { name: activation ? 'Edit activation composition' : 'Edit acquisition rule' }).click()
    const form = page.getByRole('form', { name: activation ? 'Compose activation rule' : 'Edit acquisition rule' })
    if (activation) {
      await expect(form.getByLabel('Exact time')).toHaveValue('0')
      await expect(form.getByRole('combobox', { name: 'Rule source 2' })).toHaveValue(source[1].id)
      await form.screenshot({ path: info.outputPath('legacy-exact.png') })
    }
    const saving = page.waitForResponse(r => r.url().endsWith('/wiki/changes') && r.request().method() === 'POST')
    await form.getByRole('button', { name: 'Save ' + kind + ' rule' }).click()
    const response = await saving
    expect(response.ok(), await response.text()).toBeTruthy()
    expect(response.request().postDataJSON().command.definition).toEqual(before.article[kind + '_rules'][0].definition)
    await expect(form).toHaveCount(0)
    await page.reload()
  }
  await replayLast()
  const after = await read(ability)
  expect(after.edit_counter).toBe(before.edit_counter + 2)
  expect(after.article.activation_rules[0].definition).toEqual(definition)
  expect(after.article.acquisition_rules[0].definition).toEqual(before.article.acquisition_rules[0].definition)
  expect((await read(holder)).article.learned_abilities[0].evaluations).toContainEqual(learned)
  console.log('LEGACY_REOPENED', worldId, original, after.article.activation_rules[0].id)
})

test('authors, rejects, reopens and previews ordered typed action effects without spending', async ({ page }, info) => {
  const { worldUrl, worldId, api, ability, holder, write } = await actionWorld(page)
  const citations = []
  for (const name of ['Manual', 'Supplement']) citations.push(await write({ op: 'create_entry', kind: 'source', name }))
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Parcel handling Ability', exact: true }).click()
  const activation = page.getByRole('region', { name: 'Activation rules' })
  await activation.getByRole('button', { name: 'New activation rule' }).click()
  await page.getByRole('button', { name: 'Compose custom effects' }).click()
  const form = page.getByRole('form', { name: 'Compose activation rule' })
  await form.getByRole('button', { name: 'Add end', exact: true }).click()
  await form.getByLabel('Effective until').fill('21')
  await form.getByRole('combobox', { name: 'Add source', exact: true }).selectOption(citations[0])
  await form.getByRole('button', { name: 'Add another source' }).click()
  await form.getByRole('combobox', { name: 'Add source 2' }).selectOption(citations[1])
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
  const draft = page.getByRole('form', { name: 'Preview activation' })
  const initial = await (await page.request.get(api + '/entries/' + holder, { params: { at: 20 } })).json()
  for (const cost of [6, 4]) {
    await root.locator(':scope > ol > li').first().getByRole('group', { name: 'Cost formula', exact: true })
      .getByLabel('Amount', { exact: true }).fill(String(cost))
    await form.getByRole('button', { name: 'Preview draft' }).click()
    const actor = draft.getByRole('combobox', { name: 'Holder', exact: true })
    if (cost === 6) {
      await actor.selectOption(holder)
      await draft.getByLabel('Use at time').fill('20')
    }
    await expect(actor).toHaveValue(holder)
    await expect(draft.getByLabel('Use at time')).toHaveValue('20')
    await draft.getByRole('button', { name: 'Run preview' }).click()
    await expect(draft.getByRole('region', { name: 'Proposed activation effects' }).getByRole('listitem')).toHaveText([
      'Focus: 12 → ' + (12 - cost), 'Focus: ' + (12 - cost) + ' → ' + (8 - cost), 'Inventory quantity: 3 → 5',
    ], { timeout: 30000 })
    const current = await (await page.request.get(api + '/entries/' + holder, { params: { at: 20 } })).json()
    expect(current.edit_counter).toBe(initial.edit_counter)
    expect(current.article.assertions).toEqual(initial.article.assertions)
    await draft.screenshot({ path: info.outputPath('draft-composed-' + cost + '.png') })
    await draft.getByRole('button', { name: 'Back to draft' }).click()
    await expect(form.getByLabel('Effective until')).toHaveValue('21')
  }
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  await expect(form).toHaveCount(0)
  await page.reload()
  const saved = (await (await page.request.get(api + '/entries/' + ability)).json()).article.activation_rules[0]
  expect(saved.definition.expression.args.map((step: { operator: string }) => step.operator)).toEqual(['O16', 'O16', 'O18'])
  expect(saved.definition.source.map((s: { id: string }) => s.id)).toEqual(citations)
  expect(saved.definition.effective.terms[1]).toEqual({ kind: 'upper', tick: 21, inclusive: false })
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

test('records a waypoint and reopens a measured traversal after same-time route edits', async ({ page }, info) => {
  const { worldId, api, ability, holder, write, sync } = await actionWorld(page)
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Survey log' })
  async function room(name: string, x: number) {
    const place = await write({ op: 'create_entry', kind: 'place', name })
    await write({ op: 'save_layout', place_id: place, name: 'Measured room', from_tick: 0,
      left_cm: 0, top_cm: 0, width_cm: 200, height_cm: 100 })
    const point = await write({ op: 'save_waypoint', place_id: place, name: 'Door', from_tick: 0, x_cm: x, y_cm: 30 })
    return { place, point }
  }
  const start = await room('Court', 25), end = await room('Hall', 75)
  await write({ op: 'record_fact', entry_id: holder, field: 'located_in', value: start.place, from_tick: 0 })
  const route = { op: 'save_connection', name: 'Passage', from_place: start.place, from_point: start.point,
    to_place: end.place, to_point: end.point, from_tick: 0, until_tick: 21, length_cm: 500, bidirectional: true }
  const connection = await write(route)
  const read = async (id: string) => (await page.request.get(api + '/entries/' + id, { params: { at: 20 } })).json()
  await page.reload()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  const entries = page.getByRole('navigation', { name: 'Wiki entries' })
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await entries.getByRole('link', { name: /^Mira\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('20')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Waypoint position' })
  await panel.getByLabel('Observed waypoint').selectOption(start.point)
  await panel.getByLabel('Position source').selectOption(source)
  await panel.getByRole('button', { name: 'Record waypoint position' }).click()
  await expect(panel).toContainText('Latest · Door')
  await page.reload()
  await expect(panel).toContainText('(25, 30) cm')
  await panel.screenshot({ path: info.outputPath('position-reopened.png') })
  const position = (await read(holder)).article.position_history.records[0]
  expect(position.source).toBe(source)
  expect(position.point.id).toBe(start.point)
  await sections.getByRole('link', { name: /^Definitions/ }).click()
  await entries.getByRole('link', { name: /^Parcel handling/ }).click()
  const rules = page.getByRole('region', { name: 'Activation rules' })
  await rules.getByRole('button', { name: 'New activation rule' }).click()
  await page.getByRole('button', { name: 'Compose custom effects' }).click()
  const form = page.getByRole('form', { name: 'Compose activation rule' })
  await form.getByRole('button', { name: 'Add effect', exact: true }).click()
  const leg = form.locator('fieldset.wiki-effect-row').first().locator(':scope > ol > li').first()
  await leg.getByRole('combobox', { name: 'Operation', exact: true }).selectOption('O21')
  await leg.getByLabel('Movement route').selectOption(connection + '/false')
  await form.getByRole('button', { name: 'Save activation rule' }).click()
  await expect(form).toHaveCount(0)
  await page.reload()
  const saved = (await read(ability)).article.activation_rules[0]
  expect(saved.definition.expression.args[0].bindings.connection.value.value).toBe(connection)
  const preview = page.getByRole('form', { name: 'Preview activation' })
  const effects = preview.getByRole('region', { name: 'Proposed activation effects' })
  const open = () => rules.getByRole('button', { name: 'Preview activation' }).click()
  async function run() {
    await preview.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: 'Mira' })
    await preview.getByLabel('Use at time').fill('20')
    await preview.getByRole('button', { name: 'Run preview' }).click()
    await expect(async () => {
      const more = preview.getByRole('button', { name: 'Continue preview', exact: true })
      if (await more.isVisible() && await more.isEnabled()) await more.click()
      await expect(effects).toBeVisible({ timeout: 1000 })
    }).toPass({ timeout: 60_000 })
  }
  await open()
  await run()
  await expect(effects).toContainText('Arrival · Door at (75, 30) cm')
  const prior = await read(ability)
  sync(prior.edit_counter)
  await write({ op: 'save_waypoint', place_id: end.place, point_id: end.point, from_tick: 0, name: 'Moved door', x_cm: 125, y_cm: 30 })
  await write({ ...route, connection_id: connection, bidirectional: false })
  await page.reload()
  await open()
  await preview.getByText('Recent saved previews of this revision').click()
  await preview.getByRole('button', { name: 'Reopen time 20 · edit ' + prior.edit_counter }).click()
  await expect(effects).toContainText('Historical preview')
  await expect(effects).toContainText('Two-way')
  await expect(effects).toContainText('Arrival · Door at (75, 30) cm')
  await effects.screenshot({ path: info.outputPath('traversal-historical.png') })
  await run()
  await expect(effects).toContainText('One-way')
  await expect(effects).toContainText('Arrival · Moved door at (125, 30) cm')
  await effects.screenshot({ path: info.outputPath('traversal-current.png') })
  const after = await read(holder)
  expect(after.edit_counter).toBe(prior.edit_counter + 2)
  expect(after.article.position_history.records).toEqual([position])
  console.log('TRAVERSAL_REOPENED', JSON.stringify({ worldId, holder, ability, connection, position: position.id,
    old: prior.article.recent_proposals[0], current: (await read(ability)).article.recent_proposals[0] }))
})
