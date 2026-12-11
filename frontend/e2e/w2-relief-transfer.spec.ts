import { expect, test, type Page } from '@playwright/test'
import type { WikiView } from '../src/wiki-api'

const ratingRegistry = '00000000-0000-4000-8000-000000000019'
const authorityRegistry = '00000000-0000-4000-8000-000000000021'

const literal = (kind: string, values: object) => ({ kind: 'const', value: { kind, ...values } })
const reference = (kind: string, id: string) => literal('ref', { ref: { kind, id } })
const text = (value: string) => literal('text', { value })
const bool = (value: boolean) => literal('boolean', { value })
const quantity = (decimal: string, unit: string) => literal('quantity', { decimal, unit })
const subject = { kind: 'role', name: 'subject' }
const call = (operator: string, args: object[] = [], bindings: object = {}) => (
  { kind: 'call', operator, clause: crypto.randomUUID(), args, bindings }
)

async function signIn(page: Page, username: string) {
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
}

test('rehearses a relief transfer with delegated authority, dated capacity, inventory and geography', async ({ page, browser }, info) => {
  test.setTimeout(300_000)
  page.setDefaultTimeout(12_000)
  const alternate = process.env.CGS_E2E_ALTERNATE_USERNAME
  test.skip(!alternate, 'This case requires a second synthetic account with no grants.')
  await page.goto('/')
  await signIn(page, process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  const title = 'Estuary relief rehearsal ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name', { exact: true }).fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()

  const root = new URL(page.url()).pathname
  const api = '/api/v1' + root.replace(/\/$/, '')
  const { csrf_token: token } = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function save(command: object) {
    const headers = { 'X-CSRFToken': token, 'Idempotency-Key': crypto.randomUUID() }
    const data = { expected_edit: edit, command }
    let response = await page.request.post(api + '/changes', { headers, data })
    for (let attempt = 0; response.status() === 202 && attempt < 20; attempt++) {
      response = await page.request.post(api + '/changes', { headers, data })
    }
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }

  const entry = (name: string, kind: string) => save({ op: 'create_entry', name, kind })
  const records: Record<string, string> = {}
  for (const [name, kind] of [
    ['Weir Crossing', 'place'], ['West Depot', 'place'], ['Riverside Shelter', 'place'],
    ['Supply van', 'item'], ['Calibrated proving load', 'item'], ['Water crates', 'item'],
    ['Rowan', 'person'], ['Tarin', 'person'], ['District council', 'group'], ['Relief board', 'group'],
    ['Dispatch office', 'group'], ['Survey and dispatch ledger', 'source'],
  ]) records[name] = await entry(name, kind)
  const bridgeId = records['Weir Crossing'], base = records['West Depot'], destination = records['Riverside Shelter']
  const transport = records['Supply van'], calibrated = records['Calibrated proving load'], crates = records['Water crates']
  const courier = records.Rowan, other = records.Tarin, council = records['District council']
  const delegatedBoard = records['Relief board'], dispatch = records['Dispatch office'], evidence = records['Survey and dispatch ledger']

  async function record(entryId: string, field: string, value: string | number, from = 0, until: number | null = null, qualifier?: string) {
    return save({ op: 'record_fact', entry_id: entryId, field, value, from_tick: from,
      until_tick: until, citation_id: evidence, ...(qualifier ? { qualifier_id: qualifier } : {}) })
  }

  const originalLocation = await record(courier, 'located_in', base)
  await record(courier, 'inventory', 12, 0, null, crates)
  await record(other, 'located_in', base)
  await record(transport, 'mass_kg', '480')
  await record(calibrated, 'mass_kg', '500', 0, 8)
  const laterCapacity = await record(calibrated, 'mass_kg', '450', 8)
  await save({ op: 'record_observation', observer_id: other, source_kind: 'assertion',
    source_id: originalLocation, learned_at: 6 })

  async function define(owner: string, purpose: string, expression: object, options: {
    registry?: string; start?: number; end?: number; domain?: string; type?: string
  } = {}) {
    const family = crypto.randomUUID()
    const terms: object[] = [{ kind: 'lower', tick: options.start ?? 0, inclusive: true }]
    if (options.end !== undefined) terms.push({ kind: 'upper', tick: options.end, inclusive: false })
    const revision = await save({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict',
      definition: { family, entry: owner, purpose, result_domain: options.domain ?? purpose, roles: { subject: options.type ?? 'person' },
        registry: options.registry ?? authorityRegistry, source: [{ kind: 'source', id: evidence }],
        expression, effective: { kind: 'constraints', terms } } })
    return { family, revision }
  }
  const permitRequirement = call('O14.requirement', [bool(false)], { when_waived: bool(true) })
  const permit = await define(bridgeId, 'compliance', call('O14.governed', [permitRequirement], {
    issuer: reference('group', council), jurisdiction: reference('place', bridgeId), operation: text('relief crossing'),
  }))
  const scope = { target: reference('definition_revision', permit.revision), clause: reference('clause', permitRequirement.clause),
    jurisdiction: reference('place', bridgeId), operation: text('relief crossing') }
  const rootLaw = await define(await entry('Relief charter', 'source'), 'instrument', call('O14.root', [bool(true)], {
    ...scope, issuer: reference('group', council), recipient: reference('group', delegatedBoard), permission: text('waive'),
    issued_at: quantity('0', 'tick'), can_delegate: bool(true),
  }), { domain: 'issuing_authority', end: 20 })
  const delegation = await define(await entry('Dispatch delegation', 'source'), 'instrument', call('O14.delegation', [bool(true)], {
    ...scope, issuer: reference('group', delegatedBoard), recipient: reference('group', dispatch), permission: text('waive'),
    authority: reference('definition_family', rootLaw.family), issued_at: quantity('4', 'tick'),
    can_delegate: bool(false), chain_policy: text('continuing'),
  }), { domain: 'issuing_authority', start: 4, end: 20 })
  const waiver = await define(await entry('Rowan relief permit', 'source'), 'instrument', call('O14.waiver', [
    call('O03.EQ', [subject, reference('person', courier)]),
  ], { ...scope, issuer: reference('group', dispatch), authority: reference('definition_family', delegation.family),
    issued_at: quantity('5', 'tick'), chain_policy: text('continuing') }), { domain: 'waiver', start: 5, end: 9 })

  const loadRule = await define(bridgeId, 'feasibility', call('O03.LE', [
    call('O02', [], { subject, field: text('mass_kg') }),
    call('O02', [], { subject: reference('item', calibrated), field: text('mass_kg') }),
  ]), { registry: ratingRegistry, type: 'item' })
  const check = (revision: string, entryId: string, tick: number) => save({
    op: 'record_rule_evaluation', revision_id: revision, subject_id: entryId, tick, policy: 'flag',
  })
  const accepted = await check(permit.revision, courier, 7)
  const denied = await check(permit.revision, other, 7)
  const earlierLoad = await check(loadRule.revision, transport, 7)
  const currentLoad = await check(loadRule.revision, transport, 8)
  const expired = await check(permit.revision, courier, 9)
  const packet = api + '/operational-findings/' + accepted + '/authority-evidence'
  const originalLoadReply = await page.request.get(api + '/evaluations/' + currentLoad)
  expect(originalLoadReply.status()).toBe(200)
  const originalLoad = await originalLoadReply.json()
  expect(originalLoad.evaluation.status).toBe('failed')
  const captured = await page.request.get(packet, { params: { historical: 'true' } })
  expect(captured.status(), await captured.text()).toBe(200)
  const original = await captured.json()

  async function article(id: string, at: number, actor?: string) {
    const response = await page.request.get(api + '/entries/' + id, {
      params: { at, ...(actor ? { view_as: actor } : {}) },
    })
    expect(response.status(), await response.text()).toBe(200)
    return ((await response.json()) as WikiView).article!
  }
  function outcome(view: Awaited<ReturnType<typeof article>>, identity: string) {
    return view.rule_evaluations?.find(row => row.id === identity)?.status
  }
  expect(outcome(await article(courier, 7), accepted)).toBe('passed')
  expect(outcome(await article(other, 7), denied)).toBe('failed')
  expect(outcome(await article(courier, 9), expired)).toBe('failed')
  expect(outcome(await article(transport, 7), earlierLoad)).toBe('passed')
  expect(outcome(await article(transport, 8), currentLoad)).toBe('failed')
  expect(JSON.stringify(original)).toContain(waiver.revision)
  expect(JSON.stringify(original)).toContain(delegation.revision)

  const planned = await article(courier, 7)
  expect(planned.assertions).toContainEqual(expect.objectContaining({ field: 'located_in', value: base }))
  expect(planned.assertions).toContainEqual(expect.objectContaining({ field: 'inventory', value: 12 }))
  const occurrence = await save({ op: 'record_event', name: 'Relief unloading', tick: 7, citation_id: evidence,
    performer_ids: [courier], place_ids: [bridgeId, destination], item_ids: [transport, crates], changes: [
      { entry_id: courier, field: 'located_in', value: destination },
      { entry_id: courier, field: 'inventory', value: 0, qualifier_id: crates },
    ] })
  const unapproved = await save({ op: 'record_event', name: 'Unapproved crossing', tick: 9, citation_id: evidence,
    performer_ids: [other], place_ids: [bridgeId], item_ids: [transport] })
  await save({ op: 'correct_event_date', event_id: occurrence, tick: 8 })
  await save({ op: 'correct_fact', assertion_id: laterCapacity, value: '490', citation_id: evidence })
  const before = await article(courier, 7)
  const after = await article(courier, 8)
  expect(before.assertions).toContainEqual(expect.objectContaining({ field: 'located_in', value: base }))
  expect(after.assertions).toContainEqual(expect.objectContaining({ field: 'located_in', value: destination, event_id: occurrence }))
  expect(after.assertions).toContainEqual(expect.objectContaining({ field: 'inventory', value: 0, event_id: occurrence }))
  const refreshedLoad = (await article(transport, 8)).rule_evaluations?.find(row =>
    row.check_id === originalLoad.evaluation.check_id)
  expect(refreshedLoad?.status).toBe('passed')
  expect(await (await page.request.get(api + '/evaluations/' + currentLoad)).json()).toEqual(originalLoad)
  expect(await (await page.request.get(packet, { params: { historical: 'true' } })).json()).toEqual(original)
  const witnessView = await article(courier, 9, other)
  const actorView = await article(courier, 9, courier)
  expect(witnessView.observations).toContainEqual(expect.objectContaining({ value: base }))
  expect(actorView.observations).toHaveLength(0)
  expect(witnessView.rule_evaluations).toBeUndefined()

  await page.reload()
  const search = page.getByRole('searchbox', { name: 'Search this world', exact: true })
  await search.fill('Weir Crossing')
  await search.press('Enter')
  await page.getByRole('region', { name: 'Search results' }).getByRole('link', { name: /Weir Crossing/ }).click()
  await expect(page.getByRole('heading', { name: 'Weir Crossing', exact: true, level: 1 })).toBeVisible()
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Maps', exact: true }).click()
  await page.getByRole('button', { name: 'New map', exact: true }).click()
  const mapForm = page.getByRole('form', { name: 'New map' })
  await mapForm.getByLabel('Map name').fill('Estuary dispatch map')
  const encoded = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 32
    canvas.height = 16
    const pen = canvas.getContext('2d')!
    pen.fillStyle = '#a2c3d2'
    pen.fillRect(0, 0, 32, 16)
    return canvas.toDataURL().split(',')[1]
  })
  const mapBytes = Buffer.from(encoded, 'base64')
  await mapForm.getByLabel('Map image').setInputFiles({ name: 'estuary.png', mimeType: 'image/png', buffer: mapBytes })
  await mapForm.getByRole('button', { name: 'Create map', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Estuary dispatch map', exact: true })).toBeVisible()
  const mapId = new URL(page.url()).searchParams.get('entry')!
  expect(await (await page.request.get(api + '/maps/' + mapId + '/image')).body()).toEqual(mapBytes)
  edit = (await (await page.request.get(api)).json()).edit_counter
  await record(bridgeId, 'map', mapId)
  await save({ op: 'save_map_pin', map_id: mapId, label: 'Relief crossing pin', place_id: bridgeId, x: 0.35, y: 0.5 })
  await page.reload()
  const pinList = page.getByRole('complementary', { name: 'Map pins', exact: true })
  await pinList.getByRole('button', { name: 'Relief crossing pin', exact: true }).click()
  await page.getByRole('link', { name: 'Open Weir Crossing', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Weir Crossing', exact: true, level: 1 })).toBeVisible()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByLabel('View state at time').fill('8')
  await page.getByRole('button', { name: 'Show time' }).click()
  const mapLink = page.getByRole('region', { name: 'Facts at the selected time' })
    .getByRole('link', { name: 'Estuary dispatch map', exact: true })
  await expect(mapLink).toBeVisible()
  await mapLink.click()
  await expect(page.getByRole('heading', { name: 'Estuary dispatch map', exact: true, level: 1 })).toBeVisible()
  const inverse = page.getByRole('region', { name: 'Mapped entries', exact: true })
  await expect(inverse.getByRole('link', { name: 'Weir Crossing', exact: true })).toBeVisible()
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline', exact: true }).click()
  await expect(page.getByText('Relief unloading', { exact: true })).toBeVisible()
  await expect(page.getByText('Unapproved crossing', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('relief-timeline.png') })

  const outsider = await browser.newPage()
  try {
    await outsider.goto(root)
    await signIn(outsider, alternate!)
    await expect(outsider.getByRole('heading', { name: 'Wiki unavailable', exact: true })).toBeVisible()
    const response = await outsider.request.get(packet, { params: { historical: 'true' } })
    expect(response.status()).toBe(404)
    expect((await response.text()).includes(unapproved)).toBeFalsy()
  } finally {
    await outsider.close()
  }
})
