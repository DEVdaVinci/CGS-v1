import { expect, test } from '@playwright/test'
import type { WikiEvent, WikiView } from '../src/wiki-api'
import { activate, activationDiagnostic, inspectActivation, journeyInput, submitEditor } from './form-activation'

test('discovers a missing event rule and repairs its actor binding through reviewed saves', async ({ page }, info) => {
  test.setTimeout(activationDiagnostic ? 300_000 : 210_000)
  page.setDefaultTimeout(10_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Discovery ' + crypto.randomUUID().slice(0, 8)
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
    let receipt: string | undefined
    for (let attempt = 0; attempt < 16; attempt++) {
      const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': key } })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      if (receipt) expect(result.receipt_id).toBe(receipt)
      receipt = result.receipt_id
      if (response.status() === 200) {
        edit = result.edit_counter
        return result.record_id as string
      }
      expect(response.status()).toBe(202)
    }
    throw new Error('Discovery fixture save remained pending after 16 continuations')
  }
  const ids: Record<string, string> = {}
  for (const [name, kind] of [['Traveler', 'person'], ['Attendant', 'person'], ['Border', 'place'], ['Scope ledger', 'source'],
    ['Controlled crossing', 'behavior'], ['Recorded restricted-site proximity', 'behavior'], ['Border permit', 'requirement'], ['Site access', 'requirement'], ['Harbor rule', 'requirement']]) {
    ids[name] = await write({ op: 'create_entry', name, kind })
  }
  await write({ op: 'record_fact', entry_id: ids.Traveler, field: 'status', value: 'Cleared', from_tick: 0, citation_id: ids['Scope ledger'] })
  const families: Record<string, string> = {}
  const c = (value: object) => ({ kind: 'const', value })
  for (const name of ['Border permit', 'Site access', 'Harbor rule']) {
    families[name] = crypto.randomUUID()
    await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
      family: families[name], entry: ids[name], purpose: 'compliance', result_domain: 'compliance', roles: { subject: 'character' },
      registry: '00000000-0000-4000-8000-000000000019', source: [{ id: ids['Scope ledger'], kind: 'source' }],
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: { kind: 'call', operator: 'O03.EQ', clause: crypto.randomUUID(), bindings: {}, args: [
        { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: { subject: { kind: 'role', name: 'subject' }, field: c({ kind: 'text', value: 'status' }) } },
        c({ kind: 'text', value: 'Cleared' }),
      ] },
    } })
  }
  await page.reload()
  for (const name of ['Border permit', 'Site access', 'Harbor rule']) {
    await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: name + ' Requirement', exact: true }).click()
    await page.getByRole('button', { name: 'New event discovery scope', exact: true }).click()
    const form = page.getByRole('form', { name: 'New event discovery scope', exact: true })
    await form.getByRole('button', { name: 'Require event facet' }).click()
    await form.getByRole('listbox', { name: 'Required linked entries', exact: true }).selectOption([
      ids['Controlled crossing'], ...(name === 'Site access' ? [ids['Recorded restricted-site proximity']] : []),
    ])
    if (name === 'Harbor rule') await form.getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('false')
    await form.getByRole('combobox', { name: 'Scope source', exact: true }).selectOption({ label: 'Scope ledger' })
    if (name === 'Site access') {
      await form.getByRole('button', { name: 'Add context role', exact: true }).click()
      const context = form.getByRole('group', { name: 'Role 2', exact: true })
      await context.getByLabel('Input name', { exact: true }).fill('subject')
      const before = await (await page.request.get(wiki)).json()
      await form.getByRole('button', { name: 'Save event scope', exact: true }).click()
      await expect(form.getByRole('alert')).toContainText('distinct name')
      expect((await (await page.request.get(wiki)).json()).edit_counter).toBe(before.edit_counter)
      await context.getByLabel('Input name', { exact: true }).fill('site')
      await form.screenshot({ path: info.outputPath('event-scope-editor.png') })
    }
    await form.getByRole('button', { name: 'Save event scope', exact: true }).click()
    await expect(form).toHaveCount(0)
    if (name === 'Site access') {
      const trigger = page.getByRole('button', { name: 'Edit event discovery scope', exact: true })
      const reopened = page.getByRole('form', { name: 'Edit event discovery scope', exact: true })
      await inspectActivation(page, info, wiki, {
        label: 'edit-event-discovery-scope', trigger, form: reopened,
        usable: reopened.getByRole('group', { name: 'Role 2', exact: true }).getByLabel('Input name', { exact: true }),
        verify: async () => {
          await expect(reopened.getByRole('group', { name: 'Role 2', exact: true }).getByLabel('Input name', { exact: true })).toHaveValue('site')
          await expect(reopened.getByRole('combobox', { name: 'Scope source', exact: true })).toHaveValue(ids['Scope ledger'])
        },
      })
      await activate(trigger, journeyInput ?? 'pointer')
      await expect(reopened.getByRole('group', { name: 'Role 2', exact: true }).getByLabel('Input name', { exact: true })).toHaveValue('site')
      await expect(reopened.getByRole('combobox', { name: 'Scope source', exact: true })).toHaveValue(ids['Scope ledger'])
      const save = reopened.getByRole('button', { name: 'Save event scope', exact: true })
      if (journeyInput) await submitEditor(page, wiki, reopened, save, journeyInput)
      else {
        await save.click()
        await expect(reopened).toHaveCount(0)
      }
    }
  }
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const form = page.getByRole('form', { name: 'New event', exact: true })
  await form.getByLabel('Event name').fill('Untagged controlled crossing')
  await form.getByLabel('Event time', { exact: true }).fill('0')
  await form.getByRole('group', { name: 'Performed by', exact: true }).getByRole('checkbox', { name: 'Traveler', exact: true }).check()
  await form.getByRole('group', { name: 'Participants', exact: true }).getByRole('checkbox', { name: 'Attendant', exact: true }).check()
  await form.getByRole('group', { name: 'Places', exact: true }).getByRole('checkbox', { name: 'Border', exact: true }).check()
  await form.getByText('Cause, purpose, and context', { exact: true }).click()
  const behaviors = form.getByRole('group', { name: 'Recorded behaviors', exact: true })
  await behaviors.getByRole('checkbox', { name: 'Controlled crossing', exact: true }).check()
  await behaviors.getByRole('checkbox', { name: 'Recorded restricted-site proximity', exact: true }).check()
  await form.getByText('Manual rule associations', { exact: true }).click()
  await form.getByRole('button', { name: 'Link rule manually' }).click()
  await form.getByRole('combobox', { name: 'Linked rule', exact: true }).selectOption({ label: 'Border permit · compliance' })
  await form.getByRole('combobox', { name: 'Bound subject', exact: true }).selectOption({ label: 'Attendant' })
  await form.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(form).toHaveCount(0)
  const event = page.getByRole('article', { name: 'Untagged controlled crossing', exact: true })
  const correction = event.getByRole('region', { name: 'Binding correction for Border permit', exact: true })
  await expect(correction).toContainText('Saved subject: Attendant')
  await expect(correction).toContainText('Proposed subject: Traveler')
  await expect(event.getByRole('region', { name: 'Missing rule for Site access', exact: true })).toBeVisible()
  await event.getByRole('region', { name: 'Event rule discovery', exact: true }).screenshot({ path: info.outputPath('independent-discovery.png') })
  async function review(region: string, reason: string, reject = false) {
    const trigger = event.getByRole('region', { name: region, exact: true }).getByRole('button', { name: 'Review discovery', exact: true })
    const review = page.getByRole('form', { name: 'Review discovered rule', exact: true })
    if (region === 'Binding correction for Border permit' && reason === 'Traveler performed this crossing.') await inspectActivation(page, info, wiki, {
      label: 'review-discovered-rule', trigger, form: review, usable: review.getByLabel('Review reason', { exact: true }),
      verify: async () => {
        await expect(review).toContainText('Scope evidence')
        await expect(review.getByLabel('Review reason', { exact: true })).toHaveValue('')
      },
    })
    await activate(trigger, journeyInput ?? 'pointer')
    await expect(review).toContainText('Scope evidence')
    if (reject) await review.getByRole('combobox', { name: 'Review decision', exact: true }).selectOption('reject')
    await review.getByLabel('Review reason', { exact: true }).fill(reason)
    const save = review.getByRole('button', { name: 'Save rule review', exact: true })
    if (journeyInput) await submitEditor(page, wiki, review, save, journeyInput)
    else {
      await save.click()
      await expect(review).toHaveCount(0)
    }
  }
  await review('Binding correction for Border permit', 'Traveler performed this crossing.')
  await review('Missing rule for Site access', 'The recorded site-proximity facet establishes the scope.')
  await review('Outside scope for Harbor rule', 'The harbor scope does not apply here.', true)
  await page.reload()
  await expect(event.getByRole('region', { name: 'Association confirmed for Border permit' })).toBeVisible()
  await expect(event.getByRole('region', { name: 'Association confirmed for Site access' })).toBeVisible()
  await event.getByText('Rule review history', { exact: true }).click()
  await expect(event).toContainText('Traveler performed this crossing.')
  await expect(event).toContainText('The harbor scope does not apply here.')
  await event.screenshot({ path: info.outputPath('reopened-rule-review.png') })
  const saved = (await (await page.request.get(wiki + '/timeline')).json()) as WikiView
  const recorded = saved.timeline!.find(row => row.name === 'Untagged controlled crossing') as WikiEvent
  expect(recorded.rule_discovery!.associations).toHaveLength(2)
  expect(recorded.rule_discovery!.associations.every(row => row.bindings.subject.id === ids.Traveler)).toBeTruthy()
  expect(recorded.rule_discovery!.reviews.filter(row => row.decision === 'accept')).toHaveLength(2)
  expect(recorded.rule_discovery!.reviews.find(row => row.decision === 'reject')?.receipt_id).toBeTruthy()
  // Alternate article path uses the same event and review ledger.
  await event.getByRole('link', { name: 'Traveler', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const alternate = page.getByRole('article', { name: 'Untagged controlled crossing', exact: true })
  await expect(alternate.getByRole('region', { name: 'Association confirmed for Border permit' })).toBeVisible()
  await expect(alternate.getByRole('region', { name: 'Association confirmed for Site access' })).toBeVisible()
  await review('Outside scope for Harbor rule', 'Reviewed again from the traveler history article.', true)
  await page.reload()
  await alternate.getByText('Rule review history', { exact: true }).click()
  await expect(alternate).toContainText('Reviewed again from the traveler history article.')
  await alternate.screenshot({ path: info.outputPath('article-rule-review.png') })

  // Compare the same rule under a second, explicitly independent application.
  edit = (await (await page.request.get(wiki)).json()).edit_counter
  await write({ op: 'record_fact', entry_id: ids.Attendant, field: 'status', value: 'Denied', from_tick: 0,
    citation_id: ids['Scope ledger'] })
  const pluralId = await write({ op: 'record_event', name: 'Two independent crossings', tick: 0,
    performer_ids: [ids.Attendant, ids.Traveler], behavior_ids: [ids['Controlled crossing']],
    manual_rules: [{ family_id: families['Border permit'], subject_id: ids.Traveler }] })
  const readDiscovery = async () => {
    const response = await page.request.get(wiki + '/timeline')
    expect(response.ok()).toBeTruthy()
    const view = await response.json() as WikiView
    return view.timeline!.find(row => row.id === pluralId)!.rule_discovery!
  }
  const original = (await readDiscovery()).associations[0]
  await page.reload()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const plural = page.getByRole('article', { name: 'Two independent crossings', exact: true })
  const proposal = plural.getByRole('region', { name: 'Binding correction for Border permit', exact: true })
  await proposal.getByRole('button', { name: 'Review discovery', exact: true }).click()
  const reviewForm = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await expect(reviewForm).toContainText('Before subject: Traveler')
  await expect(reviewForm).toContainText('Proposed subject: Attendant')
  await reviewForm.getByLabel('Review decision').selectOption('independent')
  await reviewForm.getByLabel('Review reason').fill('Each performer crossed independently.')
  await reviewForm.getByRole('button', { name: 'Save rule review' }).click()
  await expect(reviewForm).toHaveCount(0)

  const confirmed = plural.getByRole('region', { name: 'Association confirmed for Border permit', exact: true })
  await page.reload()
  await expect(confirmed).toHaveCount(2)
  const persisted = await readDiscovery()
  expect(persisted.associations).toHaveLength(2)
  expect(persisted.associations).toContainEqual(original)
  expect(persisted.candidates.filter(row => row.rule.definition.family === families['Border permit']).map(row => ({
    person: row.bindings.subject.id, value: row.evidence.result?.outcome?.value,
  }))).toEqual(expect.arrayContaining([
    { person: ids.Traveler, value: { kind: 'boolean', value: true } },
    { person: ids.Attendant, value: { kind: 'boolean', value: false } },
  ]))
  expect(persisted.reviews.find(row => row.rationale === 'Each performer crossed independently.')?.receipt_id).toBeTruthy()
  await plural.getByRole('link', { name: 'Traveler', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await expect(confirmed).toHaveCount(2)
  for (const [performer, verdict] of [['Traveler', 'Passed'], ['Attendant', 'Failed']]) {
    const application = confirmed.filter({ hasText: 'Proposed subject: ' + performer })
    await application.getByText('Finding for this application', { exact: true }).click()
    await expect(application.getByRole('region', { name: 'Rule result', exact: true })).toContainText(verdict)
  }
  await plural.getByText('Rule review history', { exact: true }).click()
  await expect(plural).toContainText('Each performer crossed independently.')
  await plural.screenshot({ path: info.outputPath('article-independent-rule-applications.png') })

  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Border permit Requirement', exact: true }).click()
  await page.getByRole('button', { name: 'New event discovery scope', exact: true }).click()
  const outsideScope = page.getByRole('form', { name: 'New event discovery scope', exact: true })
  await outsideScope.getByRole('button', { name: 'Require event facet' }).click()
  await outsideScope.getByRole('listbox', { name: 'Required linked entries', exact: true }).selectOption([ids['Controlled crossing']])
  await outsideScope.getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('false')
  await outsideScope.getByRole('combobox', { name: 'Scope source', exact: true }).selectOption({ label: 'Scope ledger' })
  await outsideScope.getByRole('button', { name: 'Save event scope', exact: true }).click()
  await expect(outsideScope).toHaveCount(0)
  edit = (await (await page.request.get(wiki)).json()).edit_counter
  await write({ op: 'edit_event', event_id: pluralId, name: 'Two independent crossings', description: 'Retain both crossings.' })
  await page.reload()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  await expect(confirmed).toHaveCount(2)
  await expect(plural.getByRole('region', { name: 'Review stale association for Border permit', exact: true })).toHaveCount(0)
  const reconciled = await readDiscovery()
  expect(reconciled.associations).toEqual(expect.arrayContaining(persisted.associations))
  expect(reconciled.associations).toHaveLength(2)
  expect(reconciled.candidates.filter(row => row.rule.definition.family === families['Border permit']).map(row => row.action)).toEqual(['keep', 'keep'])
  expect(reconciled.reviews).toEqual(persisted.reviews)
  await plural.getByRole('link', { name: 'Traveler', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await expect(confirmed).toHaveCount(2)
  await plural.screenshot({ path: info.outputPath('reopened-scope-reconciliation.png') })

  edit = (await (await page.request.get(wiki)).json()).edit_counter
  const amendedId = await write({ op: 'record_event', name: 'Disputed traveler', tick: 0,
    performer_ids: [ids.Attendant, ids.Traveler], behavior_ids: [ids['Controlled crossing']] })
  await page.reload()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const disputed = page.getByRole('article', { name: 'Disputed traveler', exact: true })
  const initial = disputed.getByRole('region', { name: 'Missing rule for Border permit', exact: true })
    .filter({ hasText: 'Proposed subject: Attendant' })
  await initial.getByRole('button', { name: 'Review discovery', exact: true }).click()
  const amend = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await amend.getByRole('combobox', { name: 'Review decision', exact: true }).selectOption('amend')
  await amend.getByRole('combobox', { name: 'Amended assignment', exact: true }).selectOption({ label: 'subject: Traveler' })
  await amend.getByLabel('Review reason', { exact: true }).fill('The ledger identifies the traveler.')
  await amend.getByRole('button', { name: 'Save rule review', exact: true }).click()
  await expect(amend).toHaveCount(0)
  await page.reload()
  await expect(disputed.getByRole('region', { name: 'Association confirmed for Border permit', exact: true })).toHaveCount(1)
  await disputed.getByRole('link', { name: 'Traveler', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await disputed.getByText('Rule review history', { exact: true }).click()
  await expect(disputed).toContainText('The ledger identifies the traveler.')
  await disputed.getByRole('button', { name: 'View original proposal', exact: true }).click()
  await expect(disputed).toContainText('Originally proposed subject: Attendant')
  await expect(disputed).toContainText('After subject: Traveler')
  await disputed.screenshot({ path: info.outputPath('reopened-amended-association.png') })
  const historical = (await (await page.request.get(wiki + '/timeline')).json()) as WikiView
  const amended = historical.timeline!.find(row => row.id === amendedId)!.rule_discovery!
  expect(amended.associations).toHaveLength(1)
  expect(amended.associations[0].bindings.subject.id).toBe(ids.Traveler)
  expect(amended.reviews.find(row => row.decision === 'amend')?.receipt_id).toBeTruthy()
})

test('resumes bounded discovery and pages every inspected binding in the browser', async ({ page }, info) => {
  test.setTimeout(300_000)
  page.setDefaultTimeout(15_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Discovery batch ' + crypto.randomUUID().slice(0, 8)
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
    let receipt: string | undefined
    for (let attempt = 0; attempt < 16; attempt++) {
      const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': key } })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      if (receipt) expect(result.receipt_id).toBe(receipt)
      receipt = result.receipt_id
      if (response.status() === 200) {
        edit = result.edit_counter
        return result.record_id as string
      }
      expect(response.status()).toBe(202)
    }
    throw new Error('Discovery fixture save remained pending after 16 continuations')
  }
  const people: string[] = [], places: string[] = []
  for (let i = 0; i < 17; i++) {
    people.push(await write({ op: 'create_entry', kind: 'person', name: 'Person ' + i }))
    places.push(await write({ op: 'create_entry', kind: 'place', name: 'Place ' + i }))
  }
  const owner = await write({ op: 'create_entry', kind: 'requirement', name: 'Broad check' })
  const c = (value: object) => ({ kind: 'const', value })
  const family = crypto.randomUUID()
  const definition = { entry: owner, registry: '00000000-0000-4000-8000-000000000019', source: [],
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] } }
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    // Both axes must be rule inputs. A context-only site correctly
    // reconciles to 17 subjects, which cannot exercise three pages.
    ...definition, family, registry: '00000000-0000-4000-8000-000000000020',
    purpose: 'compliance', result_domain: 'compliance', roles: { subject: 'character', site: 'place' },
    expression: c({ kind: 'boolean', value: true }),
  } })
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    ...definition, family: crypto.randomUUID(), purpose: 'discovery', result_domain: 'applicability', roles: { subject: 'character', site: 'place' },
    expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(), args: [c({ kind: 'boolean', value: true })], bindings: {
      rule_family: c({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
      node_kinds: c({ kind: 'collection', members: [{ kind: 'text', value: 'occurrence' }] }),
      role_subject: c({ kind: 'text', value: 'performer' }), role_site: c({ kind: 'text', value: 'place' }),
    } },
  } })
  const eventId = await write({ op: 'record_event', name: 'Many typed bindings', tick: 0, performer_ids: people, place_ids: places })
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const event = page.getByRole('article', { name: 'Many typed bindings', exact: true })
  const panel = event.getByRole('region', { name: 'Event rule discovery', exact: true })
  await expect(panel).toContainText('Discovery unfinished · 256 contexts inspected')
  await expect(panel.getByRole('region', { name: 'Missing rule for Broad check', exact: true })).toHaveCount(100)
  await panel.getByRole('button', { name: 'More discoveries', exact: true }).click()
  await expect(panel.getByRole('button', { name: 'Previous discoveries', exact: true })).toBeVisible()
  await panel.getByRole('button', { name: 'More discoveries', exact: true }).click()
  await expect(panel.getByRole('region', { name: 'Missing rule for Broad check', exact: true })).toHaveCount(56)
  await write({ op: 'create_entry', kind: 'source', name: 'An intervening edit' })
  await page.reload()
  await panel.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  const continuation = page.getByRole('form', { name: 'Review discovered rule', exact: true })
  await continuation.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('source changed')
  await continuation.getByRole('combobox', { name: 'Discovery source', exact: true }).selectOption('new')
  const restarted = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST'
    && response.request().postDataJSON().command.op === 'restart_rule_discovery', { timeout: 60_000 })
  await continuation.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  const restartResponse = await restarted
  expect(restartResponse.ok(), await restartResponse.text()).toBeTruthy()
  // A 202 restart must publish via the normal worker and browser polling.
  await expect(continuation).toHaveCount(0, { timeout: 120_000 })
  await expect(panel).toContainText('Discovery unfinished · 256 contexts inspected')
  await panel.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  await continuation.getByRole('button', { name: 'Continue discovery', exact: true }).click()
  await expect(continuation).toHaveCount(0, { timeout: 60_000 })
  await expect(panel).toContainText('Discovery batch complete · 289 contexts inspected')
  await panel.getByRole('button', { name: 'More discoveries', exact: true }).click()
  await expect(panel).toContainText('Candidate page 2')
  await panel.getByRole('button', { name: 'More discoveries', exact: true }).click()
  await expect(panel.getByRole('region', { name: 'Missing rule for Broad check', exact: true })).toHaveCount(89)
  const pairs: string[] = []
  for (const offset of [0, 100, 200]) {
    const response = await page.request.get(wiki + '/events/' + eventId + '/rules?offset=' + offset)
    expect(response.status()).toBe(200)
    const result = await response.json() as NonNullable<WikiEvent['rule_discovery']>
    for (const row of result.candidates) pairs.push(row.bindings.subject.id + '/' + row.bindings.site.id)
  }
  expect(pairs.sort()).toEqual(people.flatMap(person => places.map(place => person + '/' + place)).sort())
  await panel.screenshot({ path: info.outputPath('continued-discovery.png') })
})
