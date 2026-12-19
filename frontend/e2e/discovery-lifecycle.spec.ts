import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import type { WikiView } from '../src/wiki-api'

test('native lifecycle scopes retain acquisition and use meanings through reviewed reopening', async ({ page }, info) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(15_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Lifecycle discovery ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const key = crypto.randomUUID()
    for (let attempt = 0; attempt < 16; attempt++) {
      const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': key } })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      if (response.status() === 200) { edit = result.edit_counter; return result.record_id as string }
      expect(response.status()).toBe(202)
    }
    throw new Error('Lifecycle discovery save remained pending')
  }
  const ids: Record<string, string> = {}
  for (const [name, kind] of [['Recipient', 'person'], ['Attendant', 'person'], ['Acquiring Ward Step', 'ability'],
    ['Using Ward Step', 'ability'], ['Ward Step acquisition', 'behavior'], ['Focus', 'resource'], ['Control', 'trait'], ['Authored fee', 'resource_mv']]) {
    ids[name] = await write({ op: 'create_entry', name, kind })
  }
  const c = (value: object) => ({ kind: 'const', value })
  const call = (operator: string, args: object[] = [], bindings: object = {}) => ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
  const quantity = (decimal: string, unit: string) => c({ kind: 'quantity', decimal, unit })
  await write({ op: 'record_fact', entry_id: ids.Recipient, field: 'actual_rating', value: '3', qualifier_id: ids.Control, from_tick: 0 })
  await write({ op: 'record_fact', entry_id: ids.Recipient, field: 'resource_amount', value: '12', qualifier_id: ids.Focus, from_tick: 0 })
  const feeFact = await write({ op: 'record_fact', entry_id: ids['Authored fee'], field: 'movement_amount', value: '4', qualifier_id: ids.Focus, from_tick: 0 })
  for (const purpose of ['acquisition', 'use']) {
    await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
      family: crypto.randomUUID(), entry: ids[purpose === 'use' ? 'Using Ward Step' : 'Acquiring Ward Step'], purpose,
      result_domain: purpose === 'use' ? 'proposed_effects' : 'eligibility',
      ...(purpose === 'use' ? { format_version: 2 } : {}),
      roles: purpose === 'use' ? { holder: 'character', fee: 'quantity:' + ids.Focus, witnesses: 'many:person', reading: 'quantity:mark' } : { holder: 'character' },
      registry: '00000000-0000-4000-8000-000000000019', source: [],
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: purpose === 'use' ? call('O16', [], { resource: c({ kind: 'ref', ref: { id: ids.Focus, kind: 'resource' } }), amount: { kind: 'role', name: 'fee' } })
        : call('O03.GE', [call('O02', [], { subject: { kind: 'role', name: 'holder' }, field: c({ kind: 'text', value: 'actual_rating' }),
          qualifier: c({ kind: 'ref', ref: { id: ids.Control, kind: 'trait' } }) }), quantity('5', 'rating_level')]),
    } })
  }
  await write({ op: 'record_learned_ability', character_id: ids.Recipient, ability_id: ids['Using Ward Step'], learned_at: 0, policy: 'flag' })
  await page.reload()
  for (const name of ['Acquiring Ward Step', 'Using Ward Step']) {
    await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: name + ' Ability', exact: true }).click()
    await page.getByRole('button', { name: 'New event discovery scope', exact: true }).click()
    const form = page.getByRole('form', { name: 'New event discovery scope', exact: true })
    await expect(form.getByLabel('Input name', { exact: true })).toHaveValue('holder')
    await expect(form.getByRole('combobox', { name: 'Bind from event', exact: true })).toHaveValue(name.startsWith('Using') ? 'ability_actor' : 'performer')
    if (name.startsWith('Using')) {
      await form.getByRole('button', { name: 'Add context role', exact: true }).click()
      const context = form.getByRole('group', { name: 'Role 2', exact: true })
      await context.getByLabel('Input name', { exact: true }).fill('movement')
      await context.getByRole('combobox', { name: 'Input type', exact: true }).selectOption('resource_mv')
      await context.getByRole('combobox', { name: 'Bind from event', exact: true }).selectOption('target')
      const fee = form.getByRole('group', { name: /^Rule input fee/ })
      const reading = form.getByRole('group', { name: /^Rule input reading/ })
      await expect(reading.getByRole('combobox', { name: 'Unit', exact: true })).toHaveValue('mark')
      await reading.getByLabel('Amount', { exact: true }).fill('3')
      await fee.getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O02')
      await fee.getByRole('group', { name: 'Read from', exact: true }).getByRole('combobox', { name: 'Expression', exact: true }).selectOption('role.movement')
      await fee.getByRole('combobox', { name: 'Field', exact: true }).selectOption('movement_amount')
      await fee.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(ids.Focus)
      const witnesses = form.getByRole('group', { name: /^Rule input witnesses/ })
      await witnesses.getByRole('button', { name: 'Add member', exact: true }).click()
      const member = witnesses.getByRole('group', { name: 'Member 1', exact: true })
      await member.getByRole('combobox', { name: 'Expression', exact: true }).selectOption('ref')
      await member.getByRole('combobox', { name: 'Referenced entry', exact: true }).selectOption(ids.Recipient)
    }
    await form.getByRole('button', { name: 'Require event facet' }).click()
    if (name.startsWith('Using')) await form.getByRole('combobox', { name: 'Event facet role', exact: true }).selectOption('used_ability')
    await form.getByRole('listbox', { name: 'Required linked entries', exact: true }).selectOption(ids[name.startsWith('Using') ? name : 'Ward Step acquisition'])
    await form.getByRole('button', { name: 'Save event scope', exact: true }).click()
    await expect(form).toHaveCount(0)
    await page.reload()
    await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
    const reopened = page.getByRole('form', { name: 'Edit event discovery scope', exact: true })
    await expect(reopened.getByRole('group', { name: 'Role 1', exact: true }).getByLabel('Input name', { exact: true })).toHaveValue('holder')
    await reopened.screenshot({ path: info.outputPath(name.startsWith('Using') ? 'use-scope-reopened.png' : 'acquisition-scope-reopened.png') })
    await reopened.getByRole('button', { name: 'Cancel', exact: true }).click()
  }
  for (const use of [false, true]) {
    await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
    await page.getByRole('button', { name: 'New event', exact: true }).click()
    const form = page.getByRole('form', { name: 'New event', exact: true })
    await form.getByLabel('Event name').fill(use ? 'Recorded use' : 'Acquisition attempt')
    await form.getByLabel('Event time', { exact: true }).fill('0')
    await form.getByRole('group', { name: 'Performed by', exact: true }).getByRole('checkbox', { name: use ? 'Attendant' : 'Recipient', exact: true }).check()
    await form.getByRole('group', { name: 'Participants', exact: true }).getByRole('checkbox', { name: use ? 'Recipient' : 'Attendant', exact: true }).check()
    if (use) {
      await form.getByText('Ability used', { exact: true }).click()
      await form.getByRole('combobox', { name: 'Ability definition', exact: true }).selectOption(ids['Using Ward Step'])
      await form.getByRole('combobox', { name: 'Used by', exact: true }).selectOption(ids.Recipient)
      await form.getByRole('group', { name: 'Targets', exact: true }).getByRole('checkbox', { name: 'Authored fee', exact: true }).check()
    } else {
      await form.getByText('Cause, purpose, and context', { exact: true }).click()
      await form.getByRole('group', { name: 'Recorded behaviors', exact: true }).getByRole('checkbox', { name: 'Ward Step acquisition', exact: true }).check()
    }
    await form.getByRole('button', { name: 'Save event', exact: true }).click()
    await expect(form).toHaveCount(0)
    const event = page.getByRole('article', { name: use ? 'Recorded use' : 'Acquisition attempt', exact: true })
    const candidate = event.getByRole('region', { name: 'Missing rule for ' + (use ? 'Using Ward Step' : 'Acquiring Ward Step'), exact: true })
    await expect(candidate).toContainText('Proposed holder: Recipient')
    await candidate.getByRole('button', { name: 'Review discovery', exact: true }).click()
    const review = page.getByRole('form', { name: 'Review discovered rule', exact: true })
    await expect(review).toContainText(use ? 'use finding' : 'acquisition finding')
    if (use) { await expect(review).toContainText('fee: 4 Focus'); await expect(review).toContainText('witnesses: [Recipient]'); await expect(review).toContainText('reading: 3 mark') }
    await review.screenshot({ path: info.outputPath(use ? 'use-review.png' : 'acquisition-review.png') })
    await review.getByLabel('Review reason', { exact: true }).fill('Recorded lifecycle role is the recipient.')
    await review.getByRole('button', { name: 'Save rule review', exact: true }).click()
    await expect(review).toHaveCount(0)
    await page.reload()
    await expect(event.getByRole('region', { name: 'Association confirmed for ' + (use ? 'Using Ward Step' : 'Acquiring Ward Step'), exact: true })).toContainText('Proposed holder: Recipient')
  }
  const saved = await (await page.request.get(wiki + '/timeline')).json() as WikiView
  const cases = saved.timeline!.filter(row => ['Acquisition attempt', 'Recorded use'].includes(row.name))
  expect(cases).toHaveLength(2)
  expect(cases.every(row => row.rule_discovery!.associations[0].bindings.holder.id === ids.Recipient)).toBeTruthy()
  expect(cases.find(row => row.name === 'Recorded use')!.rule_discovery!.associations[0].inputs!.fee.decimal).toBe('4')
  edit = (await (await page.request.get(wiki)).json()).edit_counter
  await write({ op: 'correct_fact', assertion_id: feeFact, value: '6' })
  await page.reload()
  await page.getByRole('article', { name: 'Recorded use', exact: true }).getByRole('link', { name: 'Recipient', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const changed = page.getByRole('article', { name: 'Recorded use', exact: true })
  const correction = changed.getByRole('region', { name: 'Binding correction for Using Ward Step', exact: true })
  await expect(correction).toContainText('fee: 6 Focus')
  await correction.getByRole('button', { name: 'Review discovery', exact: true }).click()
  const correctionForm = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await expect(correctionForm).toContainText('fee: 6 Focus')
  await correctionForm.getByRole('button', { name: 'Save rule review', exact: true }).click()
  await expect(correctionForm).toHaveCount(0)
  await page.reload()
  await expect(changed.getByRole('region', { name: 'Event rule discovery', exact: true })).toContainText('fee: 6 Focus')
  const articleResponse = await page.request.get(wiki + '/entries/' + ids['Using Ward Step'] + '?at=0')
  expect(articleResponse.ok()).toBeTruthy()
  const current = (await articleResponse.json()).article.activation_rules[0]
  edit = (await (await page.request.get(wiki)).json()).edit_counter
  await write({ op: 'save_definition_revision', version: 1, supersedes: current.id, policy: 'flag', definition: {
    ...current.definition, roles: { ...current.definition.roles, second_reading: 'quantity:mark' },
  } })
  await page.reload()
  await expect(changed.getByRole('region', { name: 'Needs evidence for Using Ward Step', exact: true })).toContainText('current rule')
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Using Ward Step Ability', exact: true }).click()
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
  const updatedScope = page.getByRole('form', { name: 'Edit event discovery scope', exact: true })
  const second = updatedScope.getByRole('group', { name: /^Rule input second_reading/ })
  await expect(second.getByRole('combobox', { name: 'Unit', exact: true })).toHaveValue('mark')
  await second.getByLabel('Amount', { exact: true }).fill('9')
  await expect(updatedScope).toContainText('New inputs: second_reading')
  await updatedScope.getByRole('checkbox', { name: /I reviewed the input changes/ }).check()
  await updatedScope.getByRole('button', { name: 'Save event scope', exact: true }).click()
  await expect(updatedScope).toHaveCount(0)
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  await changed.getByRole('region', { name: 'Binding correction for Using Ward Step', exact: true }).getByRole('button', { name: 'Review discovery', exact: true }).click()
  const updatedReview = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await expect(updatedReview).toContainText('second_reading: 9 mark')
  await updatedReview.getByRole('button', { name: 'Save rule review', exact: true }).click()
  await expect(updatedReview).toHaveCount(0)
  await page.reload()
  await expect(changed.getByRole('region', { name: 'Event rule discovery', exact: true })).toContainText('second_reading: 9 mark')
  const balanceResponse = await page.request.get(wiki + '/entries/' + ids.Recipient + '?at=0')
  expect(balanceResponse.ok()).toBeTruthy()
  expect((await balanceResponse.json()).article.values.find((value: { field: string; qualifier_id: string }) => value.field === 'resource_amount' && value.qualifier_id === ids.Focus).value).toBe('12')
  await page.getByRole('article', { name: 'Recorded use', exact: true }).screenshot({ path: info.outputPath('lifecycle-association-reopened.png') })
  await info.attach('native-discovery-identities', { body: JSON.stringify({ wiki, ids, events: cases }, null, 2), contentType: 'application/json' })
})

test('native eight-record discovery benchmark separates retrieval from scope and preserves reviewed bindings', async ({ page }, info) => {
  test.setTimeout(240_000)
  page.setDefaultTimeout(20_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const source = readFileSync(new URL('./fixtures/wiki_discovery_gold.py', import.meta.url), 'utf8')
  function fixture(mode: string, data: object = {}) {
    const env = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_FIXTURE_MODE: mode, CGS_E2E_FIXTURE_DATA: JSON.stringify(data),
      CGS_E2E_USERNAME: process.env.CGS_E2E_USERNAME ?? 'e2e-owner' }
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: `import os\nos.environ.update(${JSON.stringify(env)})\n` + source, encoding: 'utf8', timeout: 150_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_DISCOVERY_GOLD='))!.slice('CGS_DISCOVERY_GOLD='.length))
  }
  const data = fixture('seed')
  expect(data.native).toEqual({ candidates: 9, retrieved: 7, correct_bindings: 7, gold: 7 })
  expect(data.baseline).toEqual({ candidates: 5, retrieved: 3, correct_bindings: 2 })
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  if (process.env.CGS_E2E_EXPECTED_ASSET) expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET)
  if (process.env.CGS_E2E_EXPECTED_CSS) expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(data.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: data.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'P Requirement', exact: true }).click()
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
  const scope = page.getByRole('form', { name: 'Edit event discovery scope', exact: true })
  const condition = scope.getByRole('group', { name: 'Applies when', exact: true })
  await expect(condition.getByRole('group', { name: 'Operand 1', exact: true }).getByRole('combobox', { name: 'Field', exact: true })).toHaveValue('movement_amount')
  await expect(condition.getByRole('group', { name: 'Operand 2', exact: true }).getByLabel('Amount', { exact: true })).toHaveValue('100')
  await scope.screenshot({ path: info.outputPath('native-deposit-scope.png') })
  await scope.getByRole('button', { name: 'Cancel', exact: true }).click()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const gold: Record<string, string[]> = { D1: ['P'], D2: ['P'], D3: [], D4: ['B', 'N'], D5: ['B'], D6: [], D7: ['G'], D8: ['U'] }
  const started = performance.now()
  const decisions = []
  for (const [name, rules] of Object.entries(gold)) {
    const event = page.getByRole('article', { name, exact: true })
    for (const rule of rules) {
      const owner = ['G', 'U'].includes(rule) ? 'Ward Step' : rule
      const action = name === 'D4' && rule === 'B' ? 'Binding correction' : 'Missing rule'
      const candidate = event.getByRole('region', { name: action + ' for ' + owner, exact: true })
      const actor = { D1: 'A', D2: 'B', D4: 'D', D5: 'E', D7: 'G', D8: 'H' }[name]!
      await expect(candidate).toContainText('Proposed ' + (['G', 'U'].includes(rule) ? 'holder' : 'subject') + ': ' + actor)
      const opened = performance.now()
      await candidate.getByRole('button', { name: 'Review discovery', exact: true }).click()
      const review = page.getByRole('form', { name: 'Review discovered rule', exact: true })
      if (rule === 'G') await expect(review).toContainText('acquisition finding')
      if (rule === 'U') await expect(review).toContainText('use finding')
      await review.getByLabel('Review reason', { exact: true }).fill(name + ': verified native role and authored scope.')
      await review.getByRole('button', { name: 'Save rule review', exact: true }).click()
      await expect(review).toHaveCount(0)
      decisions.push({ name, rule, action, elapsedMs: Math.round(performance.now() - opened) })
    }
  }
  const negative = page.getByRole('article', { name: 'D3', exact: true })
  const rejecting = performance.now()
  await negative.getByRole('region', { name: 'Outside scope for P', exact: true }).getByRole('button', { name: 'Review discovery', exact: true }).click()
  const reject = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await expect(reject.getByRole('combobox', { name: 'Review decision', exact: true })).toHaveValue('reject')
  await reject.getByLabel('Review reason', { exact: true }).fill('Below the native resource movement threshold.')
  await reject.getByRole('button', { name: 'Save rule review', exact: true }).click()
  await expect(reject).toHaveCount(0)
  decisions.push({ name: 'D3', rule: 'P', action: 'Reject', elapsedMs: Math.round(performance.now() - rejecting) })
  const reviewMs = Math.round(performance.now() - started)
  await page.reload()
  await expect(page.getByRole('article', { name: 'D6', exact: true })).toContainText('Finance office')
  await expect(page.getByRole('article', { name: 'D6', exact: true })).toContainText('Office visit')
  await expect(page.getByRole('article', { name: 'D6', exact: true }).getByRole('region', { name: /^(Missing rule|Binding correction)/ })).toHaveCount(0)
  await page.getByRole('article', { name: 'D4', exact: true }).screenshot({ path: info.outputPath('native-gold-crossing-reopened.png') })
  await page.getByRole('article', { name: 'D8', exact: true }).screenshot({ path: info.outputPath('native-gold-use-reopened.png') })
  const after = fixture('audit', data)
  expect(after.assertions).toEqual(data.assertions)
  expect(after.grants).toEqual(data.grants)
  expect(after.associations.filter((row: { active: boolean }) => row.active)).toHaveLength(7)
  const savedBorder = after.associations.find((row: { event_id: string; family_id: string }) => row.event_id === data.events['4'] && row.family_id === data.rules.B.family)
  expect(savedBorder.id).toBe(data.associations[0].id)
  expect(savedBorder.bindings.subject.id).toBe(data.people.D)
  type Decision = { id: string; decision: string; receipt_id: string }
  const rows = (audit: { events_audit: { reviews: Decision[] }[] }) => audit.events_audit.flatMap(event => event.reviews)
  const existing = rows(data)
  expect(existing.map(row => row.decision)).toEqual(['manual'])
  expect(rows(after)).toEqual(expect.arrayContaining(existing))
  const reviews = rows(after).filter(row => !existing.some(prior => prior.id === row.id))
  expect(reviews.map((row: { decision: string }) => row.decision).sort()).toEqual([...Array(7).fill('accept'), 'reject'])
  expect(new Set(reviews.map((row: { receipt_id: string }) => row.receipt_id)).size).toBe(8)
  expect(reviews.every((row: { receipt_id: string }) => row.receipt_id)).toBe(true)
  console.log('W2_REVIEW_TIMING', JSON.stringify({ world: data.world, reviewMs, decisions, receipts: reviews.length }))
  await info.attach('native-gold-browser-service-storage', { body: JSON.stringify(after, null, 2), contentType: 'application/json' })
})

test('changed scope inputs require review', async ({ page }) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(15_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Changed inputs ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const key = crypto.randomUUID()
    for (let attempt = 0; attempt < 16; attempt++) {
      const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': key } })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      if (response.status() === 200) { edit = result.edit_counter; return result.record_id as string }
      expect(response.status()).toBe(202)
    }
    throw new Error('Changed inputs save remained pending')
  }
  const ids: Record<string, string> = {}
  for (const [name, kind] of [
    ['Using Ward Step', 'ability'], ['Focus', 'resource']]) {
    ids[name] = await write({ op: 'create_entry', name, kind })
  }
  const c = (value: object) => ({ kind: 'const', value })
  const call = (operator: string, args: object[] = [], bindings: object = {}) => ({ kind: 'call', operator, clause: crypto.randomUUID(), args, bindings })
  const quantity = (decimal: string, unit: string) => c({ kind: 'quantity', decimal, unit })
  const entry = ids['Using Ward Step']
  const definition = { entry, family: crypto.randomUUID(), purpose: 'use', result_domain: 'proposed_effects',
    format_version: 2, roles: { holder: 'character', fee: 'quantity:' + ids.Focus, reading: 'quantity:mark' },
    registry: '00000000-0000-4000-8000-000000000019', source: [],
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: call('O16', [], { resource: c({ kind: 'ref', ref: { id: ids.Focus, kind: 'resource' } }), amount: { kind: 'role', name: 'fee' } }) }
  const save = { op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag' }
  const first = await write({ ...save, definition })
  const scope = { entry, family: crypto.randomUUID(), purpose: 'discovery', result_domain: 'applicability',
    roles: { holder: 'character' }, registry: definition.registry, source: [], effective: definition.effective,
    expression: call('O24', [c({ kind: 'boolean', value: true })], {
      rule_family: c({ kind: 'ref', ref: { id: definition.family, kind: 'rule_family' } }),
      node_kinds: c({ kind: 'collection', members: [{ kind: 'text', value: 'occurrence' }] }),
      role_holder: c({ kind: 'text', value: 'ability_actor' }), input_fee: quantity('4', ids.Focus), input_reading: quantity('3', 'mark'),
    }) }
  await write({ ...save, definition: scope })
  await write({ ...save, supersedes: first, definition: { ...definition, roles: {
    holder: 'character', fee: 'quantity:' + ids.Focus, distance: 'quantity:mark',
  } } })
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Using Ward Step Ability', exact: true }).click()
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
  const form = page.getByRole('form', { name: 'Edit event discovery scope' })
  const saveScope = form.getByRole('button', { name: 'Save event scope' })
  const confirmation = form.getByRole('checkbox', { name: /I reviewed the input changes/ })
  await expect(form).toContainText('Removed from the new scope revision: reading')
  await expect(form).toContainText('New inputs: distance')
  await saveScope.press('Enter')
  await expect(confirmation).toBeFocused()
  await form.getByRole('button', { name: 'Cancel', exact: true }).click()
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
  await expect(confirmation).not.toBeChecked()
  await form.getByRole('group', { name: /^Rule input distance/ }).getByLabel('Amount', { exact: true }).fill('7')
  await confirmation.check()
  const reply = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
  await saveScope.press('Enter')
  const response = await reply
  expect(response.status(), await response.text()).toBe(200)
  expect((await response.json()).edit_counter).toBe(edit + 1)
  const bindings = response.request().postDataJSON().command.definition.expression.bindings
  expect(bindings).not.toHaveProperty('input_reading')
  expect(bindings.input_distance).toEqual(quantity('7', 'mark'))
  expect(bindings.input_fee).toEqual(quantity('4', ids.Focus))
  await page.reload()
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).click()
  await expect(confirmation).toHaveCount(0)
  await expect(form.getByRole('group', { name: /^Rule input distance/ }).getByLabel('Amount', { exact: true })).toHaveValue('7')
})
