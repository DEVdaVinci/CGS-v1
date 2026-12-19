import { chromium, expect, test, type Page } from '@playwright/test'
import type { WikiView } from '../src/wiki-api'

async function openWiki(page: Page, worldLabel = 'Cedar world') {
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set CGS_E2E_PASSWORD for the disposable browser test accounts.')
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const name = worldLabel + ' ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(name)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}

test('reviews and applies a sourced operational repair without a grant', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page, 'Independent lift repair')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const crate = await write({ op: 'create_entry', kind: 'item', name: 'Crated motor' })
  const observer = await write({ op: 'create_entry', kind: 'person', name: 'Lift operator' })
  const original = await write({ op: 'create_entry', kind: 'source', name: 'Original weigh ticket' })
  const correction = await write({ op: 'create_entry', kind: 'source', name: 'Certified reweigh', author_only: true })
  const upper = await write({ op: 'create_entry', kind: 'source', name: 'Lift load certificate' })
  const lower = await write({ op: 'create_entry', kind: 'source', name: 'Counterweight certificate' })
  const mass = await write({ op: 'record_fact', entry_id: crate, field: 'mass_kg', value: '501', from_tick: 0, citation_id: original })
  await write({ op: 'set_discovery', entry_id: crate, observer_id: observer, learned_at: 0 })
  await write({ op: 'record_observation', observer_id: observer, source_kind: 'assertion', source_id: mass, learned_at: 1 })
  const observerArticle = () => readWiki(page, '/entries/' + crate, { at: 1, view_as: observer })
  const originalKnowledge = (await observerArticle()).article
  const c = (value: object) => ({ kind: 'const', value })
  async function check(name: string, operator: string, threshold: string, source: string) {
    const entry = await write({ op: 'create_entry', kind: 'requirement', name })
    const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
      entry, family: crypto.randomUUID(), purpose: 'feasibility', result_domain: 'feasibility', roles: { subject: 'item' },
      registry: '00000000-0000-4000-8000-000000000019', source: [{ id: source, kind: 'source' }],
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: { kind: 'call', operator, clause: crypto.randomUUID(), bindings: {}, args: [
        { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
          subject: { kind: 'role', name: 'subject' }, field: c({ kind: 'text', value: 'mass_kg' }),
        } }, c({ kind: 'quantity', decimal: threshold, unit: 'kg' }),
      ] },
    } })
    return write({ op: 'record_rule_evaluation', revision_id: revision, subject_id: crate, tick: 0, policy: 'flag' })
  }
  const base = await check('Lift load ceiling', 'O03.LE', '500', upper)
  await check('Counterweight floor', 'O03.GE', '480', lower)
  await page.reload()
  await page.getByRole('link', { name: 'Items', exact: true }).first().click()
  await openEntry(page, 'Crated motor', 'Item')
  const articleUrl = page.url()
  const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
  const startRepair = findings.getByRole('button', { name: 'Review operational repair', exact: true })
  await startRepair.focus()
  await startRepair.press('Enter')
  const review = page.getByRole('region', { name: 'Review operational repair', exact: true })
  await expect(review.getByRole('link', { name: 'Original weigh ticket' })).toBeVisible()
  const value = review.getByLabel('Proposed Mass (kg) for Crated motor')
  const trial = review.getByRole('button', { name: 'Preview candidate', exact: true })
  await review.getByLabel('Calculate a conditional range for').selectOption(mass)
  for (const [amount, rule] of [['501', 'Lift load ceiling'], ['470', 'Counterweight floor']]) {
    await value.fill(amount)
    await trial.focus()
    await trial.press('Enter')
    const result = review.getByRole('region', { name: 'Candidate result', exact: true })
    await expect(result).toContainText('Conditional range [480, 500] kg')
    await expect(result.getByRole('listitem').filter({ has: page.getByRole('link', { name: rule, exact: true }) }).first()).toContainText('failed')
    await expect(review.getByRole('button', { name: 'Apply reviewed repair' })).toHaveCount(0)
  }
  await value.fill('500')
  await trial.click()
  await expect(review.getByRole('region', { name: 'Candidate result', exact: true })).toContainText('Actual 500 kg · Required 500 kg')
  await review.screenshot({ path: info.outputPath('reviewed-conditional-range.png') })
  await review.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(review).toHaveCount(0)
  const unchanged = await readWiki(page, '/entries/' + crate, { overview: 1 })
  expect(unchanged.edit_counter).toBe(edit)
  expect(unchanged.article?.rule_evaluations?.find(row => row.id === base)?.status).toBe('failed')
  await startRepair.click()
  await value.fill('499')
  await trial.click()
  await review.getByRole('button', { name: 'Keep for comparison', exact: true }).click()
  await value.fill('500')
  await trial.click()
  await expect(review).toContainText('Both candidates satisfy the displayed checks')
  await expect(review).toContainText('The comparison changes 1 measurement.')
  await review.getByLabel('Evidence for the correction').selectOption(correction)
  const apply = review.getByRole('button', { name: 'Apply reviewed repair', exact: true })
  await expect(apply).toBeDisabled()
  await review.getByText('Earlier observations affected by this correction', { exact: true }).click()
  await expect(review).toContainText('Learned at time 1')
  await review.getByRole('checkbox', { name: 'Keep earlier observations and record their differences as findings' }).check()
  await review.screenshot({ path: info.outputPath('acknowledged-observation-findings.png') })
  const save = page.waitForResponse(response => response.url() === api + '/changes' && response.request().method() === 'POST')
  await apply.click()
  const saved = await save
  const receipt = await saved.json()
  expect(receipt.edit_counter).toBe(edit + 1)
  await expect(review).toHaveCount(0)
  const retry = await page.request.post(api + '/changes', { data: saved.request().postDataJSON(), headers: {
    'X-CSRFToken': session.csrf_token,
    'Idempotency-Key': saved.request().headers()['idempotency-key'],
  } })
  expect(retry.status()).toBe(200)
  expect(await retry.json()).toEqual(receipt)
  await page.goto(articleUrl)
  const reopened = await readWiki(page, '/entries/' + crate, { overview: 1 })
  expect((await observerArticle()).article).toEqual(originalKnowledge)
  const earlier = reopened.article?.rule_evaluations?.find(row => row.id === base)
  const successor = reopened.article?.rule_evaluations?.find(row => row.check_id === earlier?.check_id && row.status === 'passed')
  expect(earlier?.snapshots).toEqual(expect.arrayContaining([expect.objectContaining({ id: mass, value: '501' })]))
  expect(successor?.snapshots).toEqual(expect.arrayContaining([expect.objectContaining({ id: mass, value: '500' })]))
  const current = page.locator('#wiki-rule-check-' + successor?.id)
  await current.getByText('Saved repair evidence', { exact: true }).click()
  await expect(current.getByRole('link', { name: 'Certified reweigh', exact: true })).toBeVisible()
  await expect(current).toContainText('501 → 500 kg')
  await current.screenshot({ path: info.outputPath('reopened-operational-repair.png') })
  const beforeLink = current.getByRole('link', { name: 'Prior finding at time 0', exact: true }).first()
  await expect(beforeLink).toHaveAttribute('href', new RegExp('#wiki-rule-check-' + base + '$'))
  await beforeLink.click()
  const prior = page.locator('#wiki-rule-check-' + base)
  await expect(prior).toContainText('Earlier check · failed')
  await prior.getByText('Saved repair evidence', { exact: true }).click()
  await expect(prior.getByRole('link', { name: 'Certified reweigh', exact: true })).toBeVisible()
  await expect(prior.getByRole('link', { name: 'Resulting finding · passed', exact: true }).first()).toHaveAttribute('href', new RegExp('#wiki-rule-check-' + successor?.id + '$'))
  edit = receipt.edit_counter
  const impossible = await check('Raised counterweight floor', 'O03.GE', '510', lower)
  await page.goto(articleUrl)
  await page.locator('#wiki-rule-check-' + impossible).getByRole('button', { name: 'Review operational repair', exact: true }).click()
  await value.fill('510')
  await review.getByLabel('Calculate a conditional range for').selectOption(mass)
  await trial.click()
  const joint = review.getByRole('region', { name: 'Candidate result', exact: true })
  await expect(joint.getByText("The checked constraints have no common value in the measurement's range.")).toBeVisible()
  await expect(joint.getByRole('link', { name: 'Lift load certificate', exact: true })).toBeVisible()
  await expect(joint.getByRole('link', { name: 'Counterweight certificate', exact: true }).first()).toBeVisible()
  await expect(review.getByRole('button', { name: 'Apply reviewed repair' })).toHaveCount(0)
  await expect(trial).toBeEnabled()
  await review.screenshot({ path: info.outputPath('incompatible-ranges.png') })
})

test('authors and reopens a quantity formula and a named rank', async ({ page }, info) => {
  test.setTimeout(175_000)
  page.setDefaultTimeout(10_000)
  await openWiki(page, 'Survey results')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const surveyor = await write({ op: 'create_entry', name: 'Surveyor', kind: 'person' })
  const charter = await write({ op: 'create_entry', name: 'Survey certification', kind: 'requirement' })
  const issuer = await write({ op: 'create_entry', name: 'Survey board', kind: 'group' })
  const domain = await write({ op: 'create_entry', name: 'Survey boundary', kind: 'place' })
  const proficiency = await write({ op: 'create_entry', name: 'Survey proficiency', kind: 'trait' })
  const evidence = await write({ op: 'create_entry', name: 'Survey ledger', kind: 'source' })
  const ranks = []
  for (const name of ['Qualified surveyor', 'Apprentice surveyor']) {
    const id = await write({ op: 'create_entry', name, kind: 'role' })
    await write({ op: 'record_fact', entry_id: id, field: 'role_category', value: 'Rank', from_tick: 0 })
    ranks.push(id)
  }
  await write({ op: 'record_fact', entry_id: surveyor, field: 'actual_rating', value: '5',
    qualifier_id: proficiency, from_tick: 0, citation_id: evidence })
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await openEntry(page, 'Survey certification', 'Requirement')
  const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
  for (const purpose of ['classification', 'formula', 'feasibility'] as const) {
    await rules.getByRole('button', { name: 'New operational rule', exact: true }).click()
    const form = page.getByRole('form', { name: 'New operational rule', exact: true })
    await form.getByRole('combobox', { name: 'Result meaning', exact: true }).selectOption(purpose)
    await form.getByRole('combobox', { name: 'Subject type', exact: true }).selectOption('character')
    const root = form.getByRole('group', { name: 'Condition', exact: true })
    const expression = (group: typeof root) => group.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true })
    await expression(root).selectOption(purpose === 'classification' ? 'O15' : purpose === 'formula' ? 'O02' : 'O03.GE')
    if (purpose === 'classification') {
      const predicate = root.getByRole('group', { name: 'If', exact: true })
      await expression(predicate).selectOption('O03.GE')
      await predicate.getByLabel('Amount', { exact: true }).fill('5')
      await predicate.getByLabel('Unit', { exact: true }).fill('rating_level')
      for (const [index, label] of ['Then', 'Otherwise'].entries()) {
        const output = root.getByRole('group', { name: label, exact: true })
        await expression(output).selectOption('ref')
        await output.getByRole('combobox', { name: 'Referenced entry', exact: true }).selectOption(ranks[index])
      }
    }
    if (purpose === 'feasibility') {
      await root.getByLabel('Amount', { exact: true }).fill('5')
      await root.getByLabel('Unit', { exact: true }).fill('rating_level')
    }
    await root.getByRole('combobox', { name: 'Field', exact: true }).selectOption('actual_rating')
    await root.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(proficiency)
    await form.getByRole('combobox', { name: 'Rule source', exact: true }).selectOption(evidence)
    await form.getByRole('button', { name: 'Save operational rule', exact: true }).click()
    await expect(form).toHaveCount(0)
    const rule = rules.locator(':scope > div').filter({ hasText: `Survey certification · ${purpose}` })
    await rule.getByRole('button', { name: 'Evaluate rule', exact: true }).click()
    const preview = page.getByRole('form', { name: 'Evaluate operational rule', exact: true })
    await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(surveyor)
    await preview.getByRole('button', { name: 'Preview rule', exact: true }).click()
    await expect(preview.getByRole('region', { name: 'Rule result', exact: true })).toContainText(
      purpose === 'classification' ? 'Qualified surveyor' : purpose === 'formula' ? '5 rating_level' : 'Passed', { timeout: 25000 })
    await preview.getByRole('button', { name: 'Save finding', exact: true }).click()
    await expect(preview).toHaveCount(0)
  }
  await page.getByRole('button', { name: 'New authority question', exact: true }).click()
  const authority = page.getByRole('form', { name: 'New authority question', exact: true })
  await authority.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(charter)
  await authority.getByRole('combobox', { name: 'Question phase', exact: true }).selectOption('decision')
  await authority.getByRole('combobox', { name: 'Source', exact: true }).selectOption(evidence)
  await authority.getByRole('combobox', { name: 'Issuer', exact: true }).selectOption(issuer)
  await authority.getByRole('combobox', { name: 'Jurisdiction or domain', exact: true }).selectOption(domain)
  await authority.getByLabel('Operation or phase', { exact: true }).fill('crossing')
  const raw = authority.getByRole('group', { name: 'Raw criterion', exact: true })
  await raw.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O03.GE')
  await raw.getByRole('combobox', { name: 'Field', exact: true }).selectOption('actual_rating')
  await raw.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(proficiency)
  await raw.getByLabel('Amount', { exact: true }).fill('10')
  await raw.getByLabel('Unit', { exact: true }).fill('rating_level')
  await authority.getByRole('button', { name: 'Save authority definition', exact: true }).click()
  await expect(authority).toHaveCount(0)
  await page.getByRole('button', { name: 'Evaluate authority question', exact: true }).click()
  const decision = page.getByRole('form', { name: 'Evaluate authority question', exact: true })
  await decision.getByRole('combobox', { name: 'Bound subject', exact: true }).selectOption(surveyor)
  await decision.getByLabel('Evaluate at time', { exact: true }).fill('0')
  await decision.getByRole('button', { name: 'Preview authority question', exact: true }).click()
  await expect(decision.getByRole('region', { name: 'Effective authority disposition', exact: true })).toContainText('Forbidden', { timeout: 30000 })
  await decision.getByRole('button', { name: 'Save authority finding', exact: true }).click()
  await expect(decision).toHaveCount(0)
  await page.getByRole('link', { name: 'Characters', exact: true }).first().click()
  await openEntry(page, 'Surveyor', 'Character')
  await page.reload()
  const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
  await expect(findings).toContainText('Qualified surveyor')
  await expect(findings).toContainText('5 rating_level')
  const saved = await readWiki(page, '/entries/' + surveyor, { overview: 1 })
  expect(saved.article?.rule_evaluations?.map(check => check.result.outcome?.type).sort()).toEqual(['classification', 'decision', 'feasibility', 'quantity'])
  const quantityFinding = saved.article?.rule_evaluations?.find(check => check.result.outcome?.type === 'quantity')
  expect(quantityFinding?.snapshots).toEqual(expect.arrayContaining([expect.objectContaining({ kind: 'assertion', value: '5', citation_id: evidence })]))
  await findings.screenshot({ path: info.outputPath('reopened-typed-results.png') })

  edit = (await (await page.request.get(api)).json()).edit_counter
  const occurrence = await write({ op: 'record_event', name: 'Completed survey', tick: 10, performer_ids: [surveyor], place_ids: [domain] })
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Survey certification Requirement', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Survey certification', exact: true, level: 1 })).toBeVisible()
  await rules.getByRole('button', { name: 'New operational rule', exact: true }).click()
  const progression = page.getByRole('form', { name: 'New operational rule', exact: true })
  await progression.getByRole('combobox', { name: 'Result meaning', exact: true }).selectOption('progression')
  await progression.getByRole('combobox', { name: 'Subject type', exact: true }).selectOption('character')
  await progression.getByRole('combobox', { name: 'Rule source', exact: true }).selectOption(evidence)
  const condition = progression.getByRole('group', { name: 'Qualifies when', exact: true })
  await condition.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O03.GE')
  await condition.getByRole('combobox', { name: 'Field', exact: true }).selectOption('actual_rating')
  await condition.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(proficiency)
  await condition.getByLabel('Amount', { exact: true }).fill('5')
  await condition.getByLabel('Unit', { exact: true }).fill('rating_level')
  const amount = progression.getByRole('group', { name: 'Proficiency result', exact: true })
  await amount.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O09')
  const base = amount.getByRole('group', { name: 'Operand 1', exact: true })
  await base.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O02')
  await base.getByRole('combobox', { name: 'Field', exact: true }).selectOption('actual_rating')
  await base.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(proficiency)
  const increase = amount.getByRole('group', { name: 'Operand 2', exact: true })
  await increase.getByLabel('Amount', { exact: true }).fill('1')
  await increase.getByLabel('Unit', { exact: true }).fill('rating_level')
  await progression.getByRole('button', { name: 'Save operational rule', exact: true }).click()
  await expect(progression).toHaveCount(0)
  await rules.locator(':scope > div').filter({ hasText: 'Survey certification · progression' }).getByRole('button', { name: 'Evaluate rule', exact: true }).click()
  const evaluation = page.getByRole('form', { name: 'Evaluate operational rule', exact: true })
  await evaluation.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(surveyor)
  await evaluation.getByRole('combobox', { name: 'Qualifying occurrence', exact: true }).selectOption(occurrence)
  const time = evaluation.getByLabel('Inspect at time (optional)', { exact: true })
  const result = evaluation.getByRole('region', { name: 'Rule result', exact: true })
  for (const [tick, expected] of [['9', 'Progression does not apply at this time'], ['10', '6 rating_level'], ['11', '6 rating_level']]) {
    await time.fill(tick)
    await evaluation.getByRole('button', { name: 'Preview rule', exact: true }).click()
    await expect(result).toContainText(expected, { timeout: 25000 })
  }
  await evaluation.getByRole('button', { name: 'Save finding', exact: true }).click()
  await expect(evaluation).toHaveCount(0)
  await page.getByRole('link', { name: 'Characters', exact: true }).first().click()
  await openEntry(page, 'Surveyor', 'Character')
  await page.reload()
  await expect(findings).toContainText('6 rating_level')
  const savedProgression = (await readWiki(page, '/entries/' + surveyor, { overview: 1 })).article?.rule_evaluations
    ?.find(check => check.result.outcome?.type === 'progression')
  expect(savedProgression?.occurrence_id).toBe(occurrence)
  expect(savedProgression?.snapshots[0]).toMatchObject({ kind: 'canonical_temporal_expression_snapshot', version: 3 })
  await findings.screenshot({ path: info.outputPath('reopened-occurrence-progression.png') })
  await findings.getByRole('button', { name: 'View assessment occurrence', exact: true }).click()
  await expect(page.getByRole('article', { name: 'Completed survey', exact: true })).toBeVisible()
})

test('authors a direct-entry scope and enforces the first matching fact', async ({ page }, info) => {
  test.setTimeout(130_000)
  page.setDefaultTimeout(10_000)
  await openWiki(page, 'Direct entry discovery')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const charter = await write({ op: 'create_entry', kind: 'requirement', name: 'Lift charter' })
  const lift = await write({ op: 'create_entry', kind: 'item', name: 'Cargo lift' })
  const crate = await write({ op: 'create_entry', kind: 'item', name: 'Cargo crate' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Lift inspection' })
  const family = crypto.randomUUID()
  const constant = (value: object) => ({ kind: 'const', value })
  const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    entry: charter, family, purpose: 'compliance', result_domain: 'compliance', roles: { subject: 'item' },
    registry: '00000000-0000-4000-8000-000000000019', source: [{ id: source, kind: 'source' }],
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: { kind: 'call', operator: 'O03.LE', clause: crypto.randomUUID(), args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
        subject: { kind: 'role', name: 'subject' }, field: constant({ kind: 'text', value: 'mass_kg' }),
      } }, constant({ kind: 'quantity', decimal: '0.5', unit: 'tonne' }),
    ], bindings: {} },
  } })
  await write({ op: 'record_fact', entry_id: crate, field: 'mass_kg', value: '501', from_tick: 0, citation_id: source })
  await write({ op: 'set_rule_policy', policy: 'strict' })
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await openEntry(page, 'Lift charter', 'Requirement')
  await page.getByRole('button', { name: 'New direct-entry scope', exact: true }).click()
  const scope = page.getByRole('form', { name: 'New direct-entry scope', exact: true })
  await scope.getByRole('group', { name: 'Applies when', exact: true }).getByRole('combobox', { name: 'Expression', exact: true }).first().selectOption('O07')
  const coverage = scope.getByRole('group', { name: 'Lookup coverage', exact: true })
  await coverage.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('boolean')
  await coverage.getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('true')
  await scope.getByRole('combobox', { name: 'Field', exact: true }).selectOption('item_container')
  await scope.getByRole('combobox', { name: 'Required related entry', exact: true }).selectOption(lift)
  await scope.getByRole('combobox', { name: 'Scope source', exact: true }).selectOption(source)
  await expect(scope.getByRole('combobox', { name: 'Save policy', exact: true })).toHaveValue('strict')
  await scope.getByRole('button', { name: 'Save direct-entry scope', exact: true }).click()
  await expect(scope).toHaveCount(0)
  await page.getByRole('button', { name: 'Edit direct-entry scope', exact: true }).click()
  const reopened = page.getByRole('form', { name: 'Edit direct-entry scope', exact: true })
  await expect(reopened.getByRole('combobox', { name: 'Required related entry', exact: true })).toHaveValue(lift)
  await expect(reopened.getByRole('combobox', { name: 'Scope source', exact: true })).toHaveValue(source)
  await reopened.screenshot({ path: info.outputPath('direct-scope-reopened.png') })
  await reopened.getByRole('button', { name: 'Cancel', exact: true }).click()

  const openCrate = async () => {
    await page.getByRole('link', { name: 'Items', exact: true }).first().click()
    await openEntry(page, 'Cargo crate', 'Item')
  }
  const assign = async () => {
    await page.getByRole('button', { name: 'Record fact', exact: true }).click()
    const form = page.getByRole('form', { name: 'Record fact', exact: true })
    await form.getByRole('combobox', { name: 'Field', exact: true }).selectOption('item_container')
    await form.getByRole('combobox', { name: 'Value', exact: true }).selectOption(lift)
    await form.getByLabel('Effective from', { exact: true }).fill('0')
    return form
  }
  await openCrate()
  const strict = await assign()
  const rejected = page.waitForResponse(response => response.url().endsWith('/changes') && response.request().method() === 'POST')
  await strict.getByRole('button', { name: 'Save fact', exact: true }).click()
  expect((await rejected).status()).toBe(422)
  await expect(strict.getByRole('combobox', { name: 'Value', exact: true })).toHaveValue(lift)
  await strict.getByRole('button', { name: 'Cancel', exact: true }).click()
  edit = (await (await page.request.get(api)).json()).edit_counter
  await write({ op: 'set_rule_policy', policy: 'flag' })
  await page.reload()
  await openCrate()
  const flag = await assign()
  await flag.getByRole('button', { name: 'Save fact', exact: true }).click()
  await expect(flag).toHaveCount(0)
  await page.reload()
  const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
  await expect(findings).toContainText('Checked by a direct-entry scope.')
  const result = findings.getByRole('region', { name: 'Rule result', exact: true })
  await expect(result).toContainText('Failed')
  await expect(result).toContainText('501 kg')
  await expect(page.locator('summary').filter({ hasText: /^failed/ })).toHaveCount(1)
  await result.screenshot({ path: info.outputPath('direct-first-match-reopened.png') })
  const view = await readWiki(page, '/entries/' + crate, { overview: 1 })
  expect(view.article?.rule_evaluations?.map(check => [check.revision_id, check.status])).toEqual([[revision, 'failed']])
  await findings.getByRole('link', { name: 'Lift inspection', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Lift inspection', exact: true })).toBeVisible()
})

test('keeps a decisive reason on the second page after reopening a finding', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page, 'W2 reason pages')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const entry = await write({ op: 'create_entry', kind: 'place', name: 'Lantern charter' })
  const subject = await write({ op: 'create_entry', kind: 'item', name: 'Jade lantern' })
  const call = (operator: string, ...args: object[]) => ({ kind: 'call', operator, args, bindings: {}, clause: crypto.randomUUID() })
  const kg = (decimal: string) => ({ kind: 'const', value: { kind: 'quantity', decimal, unit: 'kg' } })
  const groups = Array.from({ length: 10 }, (_, i) => call('O04', ...Array.from({ length: 10 },
    (_, j) => call('O03.EQ', kg('1'), kg(i === 9 && j === 9 ? '2' : '1')))))
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict', definition: {
    entry, family: crypto.randomUUID(), purpose: 'feasibility', result_domain: 'feasibility', roles: { subject: 'item' },
    registry: '00000000-0000-4000-8000-000000000019', source: [], expression: call('O04', ...groups),
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
  } })
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('button', { name: 'Evaluate rule', exact: true }).click()
  const preview = page.getByRole('form', { name: 'Evaluate operational rule' })
  await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(subject)
  await preview.getByRole('button', { name: 'Preview rule' }).click()
  const result = page.getByRole('region', { name: 'Rule result', exact: true })
  async function inspect() {
    await expect(result).toContainText('Failed', { timeout: 30000 })
    const reasons = result.getByRole('list', { name: 'Evaluation reasons' }).getByRole('listitem')
    await expect(reasons).toHaveCount(100)
    await result.getByRole('button', { name: 'Next reasons' }).click()
    await expect(reasons).toHaveCount(11)
    await expect(result).toContainText('Actual 1 kg · Required 2 kg')
    await expect(reasons.last()).toHaveText('Condition unmet · Inputs true, true')
    await expect(result).toContainText('Failed')
    await expect(result.getByRole('button', { name: 'Next reasons' })).toBeDisabled()
  }
  await inspect()
  await preview.getByLabel('Save policy').selectOption('flag')
  await preview.getByRole('button', { name: 'Save finding' }).click()
  await expect(preview).toHaveCount(0)
  await page.getByRole('link', { name: 'Items', exact: true }).first().click()
  await openEntry(page, 'Jade lantern', 'Item')
  await page.reload()
  await inspect()
  await result.screenshot({ path: info.outputPath('decisive-reason.png') })
  await result.getByRole('button', { name: 'Previous reasons' }).click()
  await expect(result).toContainText('Reasons 1–100 of 111')
  const saved = await readWiki(page, '/entries/' + subject, { overview: 1 })
  const check = saved.article!.rule_evaluations![0]
  expect(check.status).toBe('failed')
  expect(new Set(check.result.reasons.map(r => r.id)).size).toBe(111)
  expect(saved.edit_counter).toBe(edit + 1)
  console.log('PAGED_FINDING', check.id)
})

test('preserves the sky lift charter dates and citations on unchanged edit', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page, 'Sky lift charter')
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const entry = await write({ op: 'create_entry', kind: 'place', name: 'Sky lift' })
  const crate = await write({ op: 'create_entry', kind: 'item', name: 'Crate' })
  await write({ op: 'record_fact', entry_id: crate, field: 'mass_kg', value: '501', from_tick: 0 })
  const source: { kind: string; id: string }[] = []
  for (const name of ['Charter', 'Inspection']) source.push({ kind: 'source', id: await write({ op: 'create_entry', kind: 'source', name }) })
  const definition = { entry, family: crypto.randomUUID(), purpose: 'feasibility', result_domain: 'feasibility',
    registry: '00000000-0000-4000-8000-000000000019', roles: { subject: 'item' }, source,
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }, { kind: 'upper', tick: 10, inclusive: false }] },
    expression: { kind: 'call', operator: 'O03.LE', clause: crypto.randomUUID(), bindings: {}, args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
        subject: { kind: 'role', name: 'subject' }, field: { kind: 'const', value: { kind: 'text', value: 'mass_kg' } } } },
      { kind: 'const', value: { kind: 'quantity', decimal: '0.5', unit: 'tonne' } },
    ] } }
  await write({ op: 'save_definition_revision', version: 1, policy: 'flag', supersedes: null, definition })
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
  await rules.getByRole('button', { name: 'Edit operational rule' }).click()
  const form = page.getByRole('form', { name: 'Edit operational rule' })
  await form.getByLabel('Save policy').selectOption('flag')
  const saving = page.waitForResponse(r => r.url().endsWith('/wiki/changes') && r.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save operational rule' }).click()
  const saved = await saving
  expect(saved.ok(), await saved.text()).toBeTruthy()
  await expect(form).toHaveCount(0)
  await page.reload()
  const reopened = await readWiki(page, '/entries/' + entry, { overview: 'true' })
  expect(reopened.article!.operational_rules![0].definition).toEqual(definition)
  expect(saved.request().postDataJSON().command.definition).toEqual(definition)
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Places', exact: true }).click()
  await openEntry(page, 'Sky lift', 'Place')
  for (const [tick, outcome] of [['10', 'Outside effective interval'], ['9', 'Failed']]) {
    await rules.getByRole('button', { name: 'Evaluate rule' }).click()
    const preview = page.getByRole('form', { name: 'Evaluate operational rule' })
    await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(crate)
    await preview.getByLabel('Evaluate at time').fill(tick)
    await preview.getByRole('button', { name: 'Preview rule' }).click()
    await expect(preview.getByRole('region', { name: 'Rule result' })).toContainText(outcome, { timeout: 30_000 })
    if (tick === '9') {
      await preview.getByLabel('Save policy').selectOption('flag')
      await preview.getByRole('button', { name: 'Save finding' }).click()
    } else await preview.getByRole('button', { name: 'Cancel' }).click()
    await expect(preview).toHaveCount(0)
  }
  const read = async () => readWiki(page, '/entries/' + entry, { overview: 1 })
  const before = await read()
  expect(before.article!.rule_evaluations![0].status).toBe('failed')
  const begin = async () => {
    await rules.getByRole('button', { name: 'Edit operational rule' }).click()
    await expect(form.getByLabel('Effective from')).toHaveValue('0')
    await expect(form.getByRole('combobox', { name: 'Rule source', exact: true })).toHaveValue(source[0].id)
  }
  const submit = async (policy: string) => {
    await form.getByLabel('Save policy').selectOption(policy)
    const response = page.waitForResponse(r => r.url().endsWith('/wiki/changes') && r.request().method() === 'POST')
    await form.getByRole('button', { name: 'Save operational rule' }).click()
    return response
  }
  await begin()
  await expect(form.getByLabel('Effective until')).toHaveValue('10')
  await expect(form.getByLabel('Include end time')).not.toBeChecked()
  await expect(form.getByLabel('Rule source 2')).toHaveValue(source[1].id)
  const amount = form.getByRole('group', { name: 'Operand 2', exact: true }).getByLabel('Amount', { exact: true })
  await amount.fill('0.49')
  const refused = await submit('strict')
  expect([409, 422]).toContain(refused.status())
  await expect(amount).toHaveValue('0.49')
  expect(await read()).toMatchObject({ edit_counter: before.edit_counter, article: {
    operational_rules: before.article!.operational_rules, rule_evaluations: before.article!.rule_evaluations } })
  const expected = structuredClone(definition)
  expected.expression.args[1].value!.decimal = '0.49'
  async function confirmChange() {
    const response = await submit('flag')
    expect(response.ok(), await response.text()).toBeTruthy()
    expect(response.request().postDataJSON().command.definition).toEqual(expected)
    await expect(form).toHaveCount(0)
    await page.reload()
    expect((await read()).article!.operational_rules![0].definition).toEqual(expected)
  }
  await confirmChange()
  await begin()
  await form.getByLabel('Effective until').fill('12')
  expected.effective.terms[1].tick = 12
  await confirmChange()
  await begin()
  await form.getByRole('button', { name: 'Remove source 2' }).click()
  expected.source.pop()
  await confirmChange()
  const findings = page.getByRole('region', { name: 'Operational findings' })
  const records = findings.locator('details[id^="wiki-rule-check-"]')
  await expect(records).toHaveCount(4)
  for (const [index, revision] of [5, 4, 3, 2].entries()) {
    const record = records.nth(index)
    if (index) await record.locator('summary').first().click()
    await record.getByRole('button', { name: 'Review saved rule' }).click()
    const pinned = record.getByRole('region', { name: 'Saved rule' })
    await expect(pinned).toContainText('Revision ' + revision + ' · Effective from time 0, before time ' + (revision >= 4 ? 12 : 10))
    await expect(pinned.getByRole('list', { name: 'Rule sources' }).getByRole('listitem')).toHaveText(
      revision === 5 ? ['Charter'] : ['Charter', 'Inspection'])
    const threshold = pinned.getByLabel('Amount', { exact: true })
    await expect(threshold).toBeDisabled()
    await expect(threshold).toHaveValue(revision === 2 ? '0.5' : '0.49')
    if (revision === 2) await pinned.screenshot({ path: info.outputPath('original-check.png') })
  }
})

test('serializes competing corrections and replays the winning receipt after reopen', async ({ page }, info) => {
  await openWiki(page, 'W2 competing corrections')
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  const post = (expected_edit: number, command: object, key = crypto.randomUUID()) =>
    page.request.post(wiki + '/changes', { data: { expected_edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': key } })
  const item = await (await post(0, { op: 'create_entry', kind: 'item', name: 'Delivery vehicle' })).json()
  const fact = await (await post(item.edit_counter, { op: 'record_fact', entry_id: item.record_id,
    field: 'mass_kg', value: '10', from_tick: 0 })).json()
  expect(fact.edit_counter).toBe(2)
  const edits = ['20', '30'].map(value => ({ key: crypto.randomUUID(),
    command: { op: 'correct_fact', assertion_id: fact.record_id, value } }))
  const results = await Promise.all(edits.map(change => post(2, change.command, change.key)))
  expect(results.map(response => response.status()).sort()).toEqual([200, 409])
  const winner = results.findIndex(response => response.status() === 200)
  expect((await results[1 - winner].json()).code).toBe('STALE_WIKI')
  const saved = await results[winner].json()
  expect(saved.edit_counter).toBe(3)
  expect(saved.receipt_id).toBeTruthy()
  await page.reload()
  const change = edits[winner]
  const retry = await post(2, change.command, change.key)
  expect(retry.status()).toBe(200)
  expect(await retry.json()).toMatchObject({ receipt_id: saved.receipt_id, edit_counter: 3, record_id: saved.record_id })
  const article = await readWiki(page, '/entries/' + item.record_id, { at: 0 })
  expect(article.edit_counter).toBe(3)
  expect(article.article!.assertions!.find(row => row.id === fact.record_id)?.value).toBe(change.command.value)
  await page.getByRole('link', { name: 'Items', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Delivery vehicle Item', exact: true }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const record = page.locator('#wiki-record-' + fact.record_id)
  await expect(record.getByText(change.command.value, { exact: true })).toBeVisible()
  await record.screenshot({ path: info.outputPath('winning-correction.png') })
})

for (const repair of ['rating', 'reassign', 'cancel'] as const) {
  test(`applies and reopens a reviewed Ward Step repair (${repair})`, async ({ page }, info) => {
    test.setTimeout(90_000)
    page.setDefaultTimeout(8_000)
    await openWiki(page, 'W2 reviewed repair')
    const world = new URL(page.url()).pathname
    const wiki = '/api/v1' + world.slice(0, -1)
    const session = await (await page.request.get('/api/v1/session')).json()
    let edit = 0
    async function write(command: Record<string, unknown>) {
      const response = await page.request.post(wiki + '/changes', {
        data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
      })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json(); edit = result.edit_counter
      return result.record_id as string
    }
    const ability = await write({ op: 'create_entry', kind: 'ability', name: 'Ward Step' })
    const holder = await write({ op: 'create_entry', kind: 'person', name: 'Mira' })
    const replacement = await write({ op: 'create_entry', kind: 'person', name: 'Tarin' })
    const source = await write({ op: 'create_entry', kind: 'source', name: 'Training ledger' })
    const traits: string[] = []
    for (const name of ['Focus control', 'Ward control']) {
      const trait = await write({ op: 'create_entry', kind: 'trait', name }); traits.push(trait)
      await write({ op: 'record_fact', entry_id: holder, field: 'actual_rating', qualifier_id: trait, value: '5', from_tick: 0 })
      await write({ op: 'record_fact', entry_id: replacement, field: 'actual_rating', qualifier_id: trait, value: '10', from_tick: 0 })
    }
    await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict', definition: {
      family: crypto.randomUUID(), entry: ability, purpose: 'acquisition', roles: { holder: 'character' },
      registry: '00000000-0000-4000-8000-000000000019', source: [],
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: { kind: 'call', operator: 'O05', clause: crypto.randomUUID(), bindings: {}, args: traits.map(trait => ({
        kind: 'call', operator: 'O03.GE', clause: crypto.randomUUID(), bindings: {}, args: [
          { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
            subject: { kind: 'role', name: 'holder' }, field: { kind: 'const', value: { kind: 'text', value: 'actual_rating' } },
            qualifier: { kind: 'const', value: { kind: 'ref', ref: { id: trait, kind: 'trait' } } },
          } }, { kind: 'const', value: { kind: 'quantity', decimal: '10', unit: 'rating_level' } },
        ],
      })) },
    } })
    const grant = await write({ op: 'record_learned_ability', character_id: holder, ability_id: ability, learned_at: 0, policy: 'flag' })
    await write({ op: 'record_learned_ability', character_id: replacement, ability_id: ability, learned_at: 0 })
    await write({ op: 'record_ability_assignment', grant_id: grant, name: 'Ward practice', tick: 2, required: true })
    await write({ op: 'record_event', name: 'Earlier Ward Step use', tick: 0, ability_use: { ability_id: ability, actor_id: holder } })
    const original = (await readWiki(page, '/entries/' + holder, { at: 0 })).article!.learned_abilities![0].evaluations![0]
    await page.reload()
    await page.getByRole('link', { name: 'Characters', exact: true }).click()
    await openEntry(page, 'Mira', 'Character')
    await showTime(page, 0)
    const learned = page.getByRole('region', { name: 'Learned abilities' })
    await page.getByRole('region', { name: 'Consistency findings' }).getByRole('link', { name: /Ward Step · Acquisition requirements unmet/ }).click()
    await learned.getByRole('button', { name: 'Review repairs' }).click()
    const review = page.getByRole('region', { name: 'Review repairs' })
    async function ready(option: ReturnType<typeof review.getByText>) {
      await expect.poll(async () => {
        if (await option.isVisible()) return true
        const continuation = review.getByRole('button', { name: 'Continue preview', exact: true })
        if (await continuation.isVisible() && await continuation.isEnabled()) await continuation.click()
        return option.isVisible()
      }, { timeout: 30_000, intervals: [1000] }).toBeTruthy()
    }
    const minimum = review.getByText('Focus control ≥ 10 · 1 proposed change · Fewest rating changes for these checks', { exact: true })
    await ready(minimum)
    if (repair === 'rating') {
      const protectedRating = review.getByRole('checkbox', { name: 'Keep Focus control unchanged', exact: true })
      await protectedRating.check()
      await expect(review.getByRole('textbox', { name: 'Proposed Focus control', exact: true })).toBeDisabled()
      const update = review.getByRole('button', { name: 'Update repair preview', exact: true })
      await update.click()
      await ready(review.getByText('Protected rating prevents this route · Focus control ≥ 10 · 0 proposed changes', { exact: true }))
      await expect(review.getByText('Ward control ≥ 10 · 1 proposed change · Fewest rating changes for these checks', { exact: true })).toBeVisible()
      expect((await readWiki(page, '/entries/' + holder, { at: 0 })).edit_counter).toBe(edit)
      await protectedRating.uncheck()
      await update.click()
      await ready(minimum)
      const option = minimum
      await option.click()
      await option.locator('..').getByRole('radio', { name: 'Choose this option', exact: true }).check()
    } else {
      await review.getByLabel('Keep ability access').uncheck()
      await review.getByLabel('Check planned assignments from time').fill('1')
      await review.getByRole('button', { name: 'Update repair preview' }).click()
      const ending = review.getByText('End access from time 1 · 1 proposed change', { exact: true })
      await ready(ending)
      await ending.click()
      await ending.locator('..').getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
      const followup = review.getByText(repair === 'reassign' ? 'Reassign to Tarin · 2 proposed changes' : 'Cancel assignment · 2 proposed changes', { exact: true })
      await followup.click()
      await followup.locator('..').getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
    }
    const apply = review.getByRole('form', { name: 'Apply reviewed repair' })
    if (repair === 'rating') await apply.getByRole('combobox', { name: 'Repair source', exact: true }).selectOption({ label: 'Training ledger' })
    if (repair === 'cancel') {
      await expect(apply.getByRole('button', { name: 'Apply reviewed repair' })).toBeDisabled()
      await apply.getByRole('combobox', { name: 'Repair save policy', exact: true }).selectOption('flag')
    }
    await review.screenshot({ path: info.outputPath('reviewed-repair-plan.png') })
    const attempts: { key: string; id: string; receipt: string }[] = []
    const changesPath = '**/api/v1/worlds/*/wiki/changes'
    if (repair === 'rating') await page.route(changesPath, async route => {
      const response = await route.fetch()
      expect(response.ok()).toBeTruthy()
      const result = await response.json()
      attempts.push({ key: route.request().headers()['idempotency-key'], id: result.record_id, receipt: result.receipt_id })
      if (attempts.length === 1) await route.abort('failed')
      else await route.fulfill({ response })
    })
    await apply.getByRole('button', { name: 'Apply reviewed repair' }).click()
    if (repair === 'rating') {
      await expect(page.getByRole('alert')).toContainText('couldn’t confirm the save')
      await page.reload()
      await page.getByRole('button', { name: 'Retry save', exact: true }).click()
      await expect(page.getByText('Wiki change saved.', { exact: true })).toBeVisible()
      await expect(review).toHaveCount(0)
      await page.unroute(changesPath)
      expect(attempts).toHaveLength(2)
      expect(attempts[0]).toEqual(attempts[1])
    }
    await expect(review).toHaveCount(0)
    await page.reload()
    await expect(learned).toContainText('Reviewed repair saved')
    await expect(learned).toContainText(repair === 'rating'
      ? 'Earlier check · Acquisition requirements unmet' : 'Acquisition requirements unmet')
    const saved = (await readWiki(page, '/entries/' + holder, { at: 0 })).article!.learned_abilities![0]
    expect(saved.repairs?.length).toBe(1)
    expect(saved.repairs?.[0].receipt_id).toBeTruthy()
    if (repair === 'rating') {
      expect(saved.evaluations?.map(item => item.status)).toEqual(['passed', 'failed'])
      expect(saved.evaluations?.[1]).toEqual(original)
      expect(saved.repairs?.[0].source_id).toBe(source)
      const worldPolicy = page.getByRole('combobox', { name: 'World rule policy', exact: true })
      await worldPolicy.selectOption('strict')
      await expect(worldPolicy).toHaveValue('strict')
      await page.reload()
      await expect(worldPolicy).toHaveValue('strict')
      await worldPolicy.selectOption('flag')
      await expect(worldPolicy).toHaveValue('flag')
      await showTime(page, 1)
      const later = (await readWiki(page, '/entries/' + holder, { at: 1 })).article!.values!
      expect(later.find(value => value.field === 'actual_rating' && value.qualifier_id === traits[0])).toMatchObject({ value: '5' })
    } else {
      expect(saved.ended_at).toBe(1)
      expect(saved.evaluations).toEqual([original])
      await showTime(page, 2)
      const findings = page.getByRole('region', { name: 'Consistency findings' })
      await expect(findings.getByRole('link', { name: /Ward Step · Acquisition requirements unmet/ })).toHaveCount(0)
      if (repair === 'cancel') {
        await expect(findings).toContainText('Ward practice · Required commitment unresolved')
        expect(saved.assignments?.[0].cancelled).toBe(true)
        await learned.getByRole('button', { name: 'Review repairs' }).click()
        await ready(minimum)
        await review.getByLabel('Keep ability access').uncheck()
        await review.getByRole('button', { name: 'Update repair preview' }).click()
        const followups = review.getByText('Review assignments after access ended at time 1 · 0 proposed changes', { exact: true })
        await ready(followups)
        await followups.click()
        await followups.locator('..').getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
        const restore = review.getByText('Reassign to Tarin · 1 proposed change', { exact: true })
        await restore.click()
        await restore.locator('..').getByRole('radio', { name: 'Choose this option', exact: true }).first().check()
        await apply.getByRole('button', { name: 'Apply reviewed repair' }).click()
        await expect(review).toHaveCount(0)
        await page.reload()
        await expect(findings).not.toContainText('Required commitment unresolved')
        expect((await readWiki(page, '/entries/' + holder, { at: 2 })).article!.learned_abilities![0].repairs?.length).toBe(2)
      } else {
        await openEntry(page, 'Tarin', 'Character')
        await showTime(page, 2)
        await expect(learned).toContainText('Ward practice · Planned for time 2 · Required')
        const changed = (await readWiki(page, '/entries/' + replacement, { at: 2 })).article!.learned_abilities![0]
        expect(changed.assignments?.length).toBe(1)
      }
    }
    await learned.screenshot({ path: info.outputPath('reopened-repair.png') })
  })
}

for (const [width, cancel] of [[390, false], [1240, true], [1240, false]] as const) test(`keeps a draft at ${width}px across a delayed reply, stale save and source refresh then ${cancel ? 'cancels' : 'saves'}`, async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(10_000)
  await openWiki(page, 'Draft recovery')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.status()).toBe(200)
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const owner = await write({ op: 'create_entry', kind: 'place', name: 'Dock' })
  const subject = await write({ op: 'create_entry', kind: 'item', name: 'Load' })
  const fact = await write({ op: 'record_fact', entry_id: subject, field: 'mass_kg', value: '500', from_tick: 0 })
  await page.setViewportSize({ width, height: 844 })
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await page.getByRole('button', { name: 'New operational rule' }).click()
  const editor = page.getByRole('form', { name: 'New operational rule' })
  await editor.getByLabel('Rule belongs to').selectOption(owner)
  await editor.getByRole('group', { name: 'Operand 1', exact: true }).getByRole('combobox', { name: 'Field', exact: true }).selectOption('mass_kg')
  const rhs = editor.getByRole('group', { name: 'Operand 2', exact: true })
  const amount = rhs.getByLabel('Amount', { exact: true })
  await rhs.getByLabel('Unit', { exact: true }).fill('kg')
  const open = editor.getByRole('button', { name: 'Preview draft' })
  await amount.fill('')
  await open.press('Enter')
  await expect(amount).toBeFocused()
  await amount.fill('499')
  await open.click()
  const panel = page.getByRole('form', { name: 'Evaluate operational rule' })
  const run = panel.getByRole('button', { name: 'Preview rule' })
  const back = panel.getByRole('button', { name: 'Back to draft' })
  const result = panel.getByRole('region', { name: 'Rule result' })
  await panel.getByLabel('Subject').selectOption(subject)
  await panel.getByLabel('Evaluate at time').fill('7')
  await back.click()
  const unit = rhs.getByLabel('Unit', { exact: true })
  await unit.fill('cm')
  await open.click()
  await run.click()
  await expect(panel.getByRole('alert')).toContainText(/compatible|unit/i, { timeout: 20000 })
  await back.press('Enter')
  await expect(unit).toBeFocused()
  await expect(amount).toHaveValue('499')
  await unit.fill('kg')
  await open.click()
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  let ready!: () => void
  const received = new Promise<void>(resolve => { ready = resolve })
  await page.route('**/evaluations/preview', async route => {
    const response = await route.fetch()
    ready()
    await delayed
    await route.fulfill({ response })
  }, { times: 1 })
  await run.click()
  await received
  await expect(panel.getByRole('status')).toContainText('Checking the preview')
  await back.click()
  await amount.fill('500')
  await open.click()
  release()
  await expect(panel.getByLabel('Subject')).toHaveValue(subject)
  await expect(panel.getByLabel('Evaluate at time')).toHaveValue('7')
  await expect(result).toHaveCount(0)
  await run.click()
  await expect(result).toContainText('Passed', { timeout: 30000 })
  await back.click()
  await write({ op: 'correct_fact', assertion_id: fact, value: '501' })
  const save = editor.getByRole('button', { name: 'Save operational rule' })
  await save.click()
  await page.getByRole('button', { name: 'Refresh and keep draft' }).click()
  await expect(open).toBeEnabled()
  await expect(amount).toHaveValue('500')
  await expect(editor.getByLabel('Rule belongs to')).toHaveValue(owner)
  await open.click()
  await expect(panel.getByLabel('Subject')).toHaveValue(subject)
  await expect(panel.getByLabel('Evaluate at time')).toHaveValue('7')
  await run.click()
  await expect(result).toContainText('Failed', { timeout: 30000 })
  await expect(result).toContainText('501 kg')
  await page.screenshot({ path: info.outputPath('fresh-draft.png') })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  await write({ op: 'correct_fact', assertion_id: fact, value: '498' })
  await run.click()
  await expect(panel.getByRole('alert')).toContainText('Refresh and keep draft', { timeout: 20000 })
  await page.getByRole('button', { name: 'Refresh and keep draft' }).click()
  await expect(panel.getByRole('alert')).toHaveCount(0)
  await expect(result).toHaveCount(0)
  await expect(panel.getByLabel('Subject')).toHaveValue(subject)
  await expect(panel.getByLabel('Evaluate at time')).toHaveValue('7')
  await run.click()
  await expect(result).toContainText('498 kg', { timeout: 20000 })
  await expect(result).toContainText('Passed')
  await back.click()
  if (cancel) await editor.getByRole('button', { name: 'Cancel', exact: true }).click()
  else await save.click()
  await expect(editor).toHaveCount(0)
  await page.reload()
  const reopened = await readWiki(page, '/entries/' + owner, { overview: 1 })
  expect(reopened.edit_counter).toBe(edit + (cancel ? 0 : 1))
  expect(reopened.article!.operational_rules ?? []).toHaveLength(cancel ? 0 : 1)
  expect(reopened.article!.rule_evaluations ?? []).toHaveLength(0)
  if (!cancel) {
    const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
    await rules.getByRole('button', { name: 'Evaluate rule' }).click()
    await panel.getByLabel('Subject').selectOption(subject)
    await panel.getByLabel('Evaluate at time').fill('7')
    await run.click()
    await expect(result).toContainText('Passed', { timeout: 20000 })
    await expect(result).toContainText('Actual 498 kg · Required 500 kg')
  }
  console.log('DRAFT_RETRY', api, owner, reopened.edit_counter)
})

test('authors typed load and authority rules from Definitions and reopens findings', async ({ page }, info) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page, 'W2 operational rules')
  const world = new URL(page.url()).pathname
  const wiki = '/api/v1' + world.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', {
      data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  const bridge = await write({ op: 'create_entry', kind: 'place', name: 'Relief bridge' })
  const agency = await write({ op: 'create_entry', kind: 'group', name: 'Crossing authority' })
  const role = await write({ op: 'create_entry', kind: 'role', name: 'Bridge operator' })
  const register = await write({ op: 'create_entry', kind: 'source', name: 'Credential register' })
  await write({ op: 'record_fact', entry_id: register, field: 'status', value: 'Complete', from_tick: 5 })
  const actor = await write({ op: 'create_entry', kind: 'person', name: 'Mira' })
  const other = await write({ op: 'create_entry', kind: 'person', name: 'Tarin' })
  await write({ op: 'record_fact', entry_id: actor, field: 'role', value: role, qualifier_id: agency, from_tick: 5, citation_id: register })
  const vehicles: string[] = []
  for (const [name, mass] of [['Light van', '500'], ['Heavy van', '600'], ['Unweighed van', '']] as const) {
    const item = await write({ op: 'create_entry', kind: 'item', name }); vehicles.push(item)
    if (mass) await write({ op: 'record_fact', entry_id: item, field: 'mass_kg', value: mass, from_tick: 0 })
  }
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
  await rules.getByRole('button', { name: 'New operational rule' }).click()
  const editor = page.getByRole('form', { name: 'New operational rule', exact: true })
  await editor.getByLabel('Rule belongs to').selectOption({ label: 'Relief bridge' })
  const condition = editor.getByRole('group', { name: 'Condition', exact: true })
  await condition.getByRole('group', { name: 'Operand 1', exact: true }).getByRole('combobox', { name: 'Field', exact: true }).selectOption('mass_kg')
  await condition.getByRole('group', { name: 'Operand 2', exact: true }).getByLabel('Amount', { exact: true }).fill('0.5')
  await condition.getByRole('group', { name: 'Operand 2', exact: true }).getByLabel('Unit', { exact: true }).fill('tonne')
  await editor.screenshot({ path: info.outputPath('load-rule-editor.png') })
  const draft = page.getByRole('form', { name: 'Evaluate operational rule' })
  const operand = condition.getByRole('group', { name: 'Operand 2', exact: true })
  for (const threshold of ['0.49', '0.5']) {
    await operand.getByLabel('Amount', { exact: true }).fill(threshold)
    await editor.getByRole('button', { name: 'Preview draft' }).press('Enter')
    await expect(page.getByRole('heading', { name: 'Unsaved draft · Author preview' })).toBeFocused()
    if (threshold === '0.49') {
      await draft.getByLabel('Subject').selectOption(vehicles[0])
      await draft.getByLabel('Evaluate at time').fill('5')
    }
    await expect(draft.getByLabel('Subject')).toHaveValue(vehicles[0])
    await expect(draft.getByLabel('Evaluate at time')).toHaveValue('5')
    await expect(draft.getByRole('button', { name: 'Save finding' })).toHaveCount(0)
    await draft.getByRole('button', { name: 'Preview rule' }).click()
    await expect(draft.getByRole('region', { name: 'Rule result' })).toContainText(threshold === '0.49' ? 'Failed' : 'Passed', { timeout: 30000 })
    expect((await readWiki(page, '/entries/' + bridge, { at: 5 })).edit_counter).toBe(edit)
    await draft.screenshot({ path: info.outputPath('draft-threshold-' + threshold + '.png') })
    await draft.getByRole('button', { name: 'Back to draft' }).press('Enter')
    await expect(editor.getByRole('button', { name: 'Preview draft' })).toBeFocused()
    await expect(operand.getByLabel('Unit', { exact: true })).toHaveValue('tonne')
  }
  await editor.getByRole('button', { name: 'Save operational rule' }).click()
  await expect(editor).toHaveCount(0)
  await page.reload()
  async function evaluate(owner: string, subject: string, tick: number, outcome: string) {
    const row = rules.getByText(owner, { exact: true }).locator('..').locator('..')
    await row.getByRole('button', { name: 'Evaluate rule', exact: true }).click()
    const preview = page.getByRole('form', { name: 'Evaluate operational rule' })
    await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption({ label: subject })
    await preview.getByLabel('Evaluate at time').fill(String(tick))
    await preview.getByRole('button', { name: 'Preview rule', exact: true }).click()
    await expect.poll(async () => {
      const result = preview.getByRole('region', { name: 'Rule result' })
      if (await result.isVisible()) return true
      const continuation = preview.getByRole('button', { name: 'Continue preview', exact: true })
      if (await continuation.isVisible() && await continuation.isEnabled()) await continuation.click()
      return result.isVisible()
    }, { timeout: 60_000 }).toBeTruthy()
    await expect(preview.getByRole('region', { name: 'Rule result' })).toContainText(outcome)
    await preview.getByLabel('Save policy').selectOption('flag')
    await preview.getByRole('button', { name: 'Save finding' }).click()
    await expect(preview).toHaveCount(0)
  }
  for (const [name, outcome] of [['Light van', 'Passed'], ['Heavy van', 'Failed'], ['Unweighed van', 'Needs evidence']]) {
    await evaluate('Relief bridge', name, 0, outcome)
  }
  await rules.getByRole('button', { name: 'New operational rule' }).click()
  await editor.getByLabel('Rule belongs to').selectOption({ label: 'Crossing authority' })
  await editor.getByLabel('Result meaning').selectOption('compliance')
  await editor.getByLabel('Subject type').selectOption('character')
  await editor.getByLabel('Rule source').selectOption({ label: 'Credential register' })
  await condition.getByRole('combobox', { name: 'Expression', exact: true }).first().selectOption('O07')
  await condition.getByRole('combobox', { name: 'Field', exact: true }).first().selectOption('role')
  await condition.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption({ label: 'Crossing authority' })
  await condition.getByLabel('Required related entry').selectOption({ label: 'Bridge operator' })
  const coverage = condition.getByRole('group', { name: 'Lookup coverage', exact: true })
  await coverage.getByRole('group', { name: 'Read from', exact: true }).getByLabel('Referenced entry').selectOption({ label: 'Credential register' })
  await editor.screenshot({ path: info.outputPath('authority-rule-editor.png') })
  await editor.getByRole('button', { name: 'Save operational rule' }).click()
  await expect(editor).toHaveCount(0)
  for (const [name, tick, outcome] of [['Mira', 5, 'Passed'], ['Tarin', 5, 'Failed'], ['Tarin', 0, 'Needs evidence']] as const) {
    await evaluate('Crossing authority', name, tick, outcome)
  }
  await page.getByRole('link', { name: 'Groups & cultures', exact: true }).click()
  await openEntry(page, 'Crossing authority', 'Group')
  await page.reload()
  const findings = page.getByRole('region', { name: 'Operational findings' })
  await expect(findings).toContainText('passed · time 5')
  await expect(findings).toContainText('failed · time 5')
  await expect(findings).toContainText('unresolved · time 0')
  await findings.screenshot({ path: info.outputPath('authority-findings.png') })
  const saved = (await readWiki(page, '/entries/' + agency, { overview: 1 })).article!
  expect(saved.rule_evaluations?.map(check => check.status).sort()).toEqual(['failed', 'passed', 'unresolved'])
  const authoritySnapshot = saved.rule_evaluations?.find(check => check.status === 'passed')?.snapshots[0]
  expect(authoritySnapshot?.kind).toBe('assertion')
  expect(authoritySnapshot && (!authoritySnapshot.kind || authoritySnapshot.kind === 'assertion') ? authoritySnapshot.citation_id : undefined).toBe(register)
  const loads = (await readWiki(page, '/entries/' + bridge, { overview: 1 })).article!
  expect(loads.rule_evaluations?.map(check => check.status).sort()).toEqual(['failed', 'passed', 'unresolved'])
  expect(loads.rule_evaluations?.map(check => check.subject_id).sort()).toEqual(vehicles.sort())
  expect((await readWiki(page, '/entries/' + other, { at: 5 })).article!.rule_evaluations?.length).toBe(2)
})

test('rechecks grants after dated amendments and historical corrections', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page, 'W2 history')
  const world = new URL(page.url()).pathname
  const wiki = '/api/v1' + world.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', {
      data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }
  const ability = await write({ op: 'create_entry', kind: 'ability', name: 'Ward Step' })
  const holder = await write({ op: 'create_entry', kind: 'person', name: 'Mira' })
  const traits: Record<string, string> = {}
  for (const name of ['Focus control', 'Ward control']) {
    const trait = await write({ op: 'create_entry', kind: 'trait', name })
    traits[name] = trait
    await write({ op: 'record_fact', entry_id: holder, field: 'actual_rating', qualifier_id: trait, value: '5', from_tick: 0,
      ...(name === 'Ward control' ? { until_tick: 30 } : {}) })
  }
  const citations = []
  for (const name of ['Training code', 'Training supplement']) citations.push(await write({ op: 'create_entry', kind: 'source', name }))
  await page.reload()
  await page.getByRole('link', { name: /^Definitions/ }).first().click()
  await openEntry(page, 'Ward Step', 'Ability')
  const rules = page.getByRole('region', { name: 'Acquisition rules' })
  await rules.getByRole('button', { name: 'New acquisition rule' }).click()
  const create = page.getByRole('form', { name: 'New acquisition rule' })
  await create.getByRole('combobox', { name: 'Rule source', exact: true }).selectOption(citations[0])
  await create.getByRole('button', { name: 'Add another source' }).click()
  await create.getByRole('combobox', { name: 'Rule source 2' }).selectOption(citations[1])
  await create.getByRole('button', { name: 'Add rating' }).click()
  for (const [index, name] of ['Focus control', 'Ward control'].entries()) {
    const row = create.getByRole('group', { name: `Rating ${index + 1}` })
    await row.getByLabel('Trait').selectOption({ label: name })
    await row.getByLabel('Minimum rating').fill('5')
  }
  await create.getByRole('button', { name: 'Save acquisition rule' }).click()
  await expect(create).toHaveCount(0)
  edit = (await readWiki(page, '/entries/' + ability, { overview: 1 })).edit_counter!
  await write({ op: 'record_learned_ability', character_id: holder, ability_id: ability, learned_at: 2 })
  const original = (await readWiki(page, '/entries/' + holder, { at: 2 })).article!.learned_abilities![0].evaluations![0]
  expect(original.status).toBe('passed')
  await page.reload()
  const retention = page.getByRole('region', { name: 'Retention rules', exact: true })
  await retention.getByRole('button', { name: 'New retention rule' }).click()
  const retentionEditor = page.getByRole('form', { name: 'New retention rule' })
  await retentionEditor.getByLabel('Effective from').fill('20')
  await retentionEditor.getByRole('group', { name: 'Rating 1' }).getByLabel('Trait').selectOption({ label: 'Ward control' })
  await retentionEditor.getByRole('group', { name: 'Rating 1' }).getByLabel('Minimum rating').fill('10')
  await retentionEditor.getByRole('button', { name: 'Save retention rule' }).click()
  await expect(page.getByText(/Resolve continuing eligibility or save with a flag/)).toBeVisible()
  await retentionEditor.getByLabel('Save policy').selectOption('flag')
  await retentionEditor.screenshot({ path: info.outputPath('retention-editor.png') })
  await retentionEditor.getByRole('button', { name: 'Save retention rule' }).click()
  await expect(retentionEditor).toHaveCount(0)
  const definitionUrl = page.url()
  await page.getByRole('link', { name: 'Characters', exact: true }).click()
  await openEntry(page, 'Mira', 'Character')
  await showTime(page, 20)
  await page.reload()
  const continuing = page.getByRole('region', { name: 'Learned abilities' })
  await expect(continuing).toContainText('Acquisition requirements met')
  await expect(continuing).toContainText('Retention requirements unmet')
  await page.getByRole('region', { name: 'Consistency findings' }).getByRole('link', { name: /Ward Step · Retention requirements unmet/ }).click()
  await continuing.screenshot({ path: info.outputPath('retention-unmet.png') })
  await showTime(page, 30)
  await expect(continuing).toContainText('Retention needs evidence')
  edit = (await readWiki(page, '/entries/' + holder, { at: 30 })).edit_counter!
  await write({ op: 'record_fact', entry_id: holder, field: 'actual_rating', qualifier_id: traits['Ward control'], value: '10', from_tick: 30 })
  await page.reload()
  await expect(continuing).toContainText('Retention requirements met')
  await expect(continuing).toContainText('Earlier check · Retention needs evidence')
  await continuing.screenshot({ path: info.outputPath('retention-rechecked.png') })
  expect((await readWiki(page, '/entries/' + holder, { at: 30 })).article!.learned_abilities![0].evaluations).toEqual([original])
  await page.goto(definitionUrl)
  await rules.getByRole('button', { name: 'Edit acquisition rule' }).click()
  const editor = page.getByRole('form', { name: 'Edit acquisition rule' })
  await editor.getByLabel('Revision meaning').selectOption('amendment')
  await editor.getByLabel('Effective from').fill('10')
  await editor.getByRole('group', { name: 'Rating 2' }).getByLabel('Minimum rating').fill('10')
  await editor.getByRole('button', { name: 'Save acquisition rule' }).click()
  await expect(editor).toHaveCount(0)
  expect((await readWiki(page, '/entries/' + holder, { at: 2 })).article!.learned_abilities![0].evaluations).toEqual([original])
  await rules.getByRole('button', { name: 'Edit acquisition rule' }).click()
  await editor.getByLabel('Effective from').fill('0')
  await editor.getByRole('button', { name: 'Add end', exact: true }).click()
  await editor.getByLabel('Effective until').fill('40')
  await expect(editor.getByRole('combobox', { name: 'Rule source 2' })).toHaveValue(citations[1])
  await editor.getByRole('button', { name: 'Save acquisition rule' }).click()
  await expect(page.getByText(/Resolve the rating requirements or save with a flag/)).toBeVisible()
  await editor.getByLabel('Save policy').selectOption('flag')
  await editor.screenshot({ path: info.outputPath('historical-correction.png') })
  await editor.getByRole('button', { name: 'Save acquisition rule' }).click()
  await expect(editor).toHaveCount(0)
  await page.getByRole('link', { name: 'Characters', exact: true }).click()
  await openEntry(page, 'Mira', 'Character')
  await showTime(page, 2)
  await page.reload()
  const learned = page.getByRole('region', { name: 'Learned abilities' })
  await expect(learned).toContainText('Ward control · Failed · Actual 5 · Required ≥ 10')
  await learned.screenshot({ path: info.outputPath('rechecked-history.png') })
  const evaluations = (await readWiki(page, '/entries/' + holder, { at: 2 })).article!.learned_abilities![0].evaluations!
  expect(evaluations.map(item => item.status)).toEqual(['failed', 'passed'])
  expect(evaluations[1]).toEqual(original)
})

for (const mode of ['all', 'any', 'quest', 'missing'] as const) {
  test(`saves and reopens the Ward Step grant finding (${mode})`, async ({ page }, info) => {
    test.setTimeout(120_000)
    await openWiki(page, 'Ward Step grant')
    const world = new URL(page.url()).pathname
    const wiki = '/api/v1' + world.slice(0, -1)
    const session = await (await page.request.get('/api/v1/session')).json()
    let edit = 0
    async function write(command: Record<string, unknown>) {
      const response = await page.request.post(wiki + '/changes', {
        data: { expected_edit: edit, command },
        headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
      })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json()
      edit = result.edit_counter
      return result.record_id as string
    }
    const ability = await write({ op: 'create_entry', kind: 'ability', name: 'Ward Step' })
    const holder = await write({ op: 'create_entry', kind: 'person', name: 'Mira' })
    const replacement = mode === 'any' ? await write({ op: 'create_entry', kind: 'person', name: 'Tarin' }) : undefined
    let ratingOwner = holder
    if (mode === 'quest') {
      const issuer = await write({ op: 'create_entry', kind: 'group', name: 'Ward Guild' })
      const other = await write({ op: 'create_entry', kind: 'group', name: 'Other Guild' })
      const source = await write({ op: 'create_entry', kind: 'source', name: 'Quest Ledger' })
      ratingOwner = await write({ op: 'create_entry', kind: 'class', name: 'Ward Trainee' })
      await write({ op: 'record_fact', entry_id: holder, field: 'character_class', value: ratingOwner, from_tick: 0 })
      const award = { op: 'record_quest_award', holder_id: holder, ability_id: ability, source_id: source }
      await write({ ...award, issuer_id: issuer, from_tick: 1 })
      await write({ ...award, issuer_id: other, from_tick: 0 })
      const focus = await write({ op: 'create_entry', kind: 'resource', name: 'Focus' })
      const court = await write({ op: 'create_entry', kind: 'place', name: 'Court' })
      await write({ op: 'create_entry', kind: 'place', name: 'Hall' })
      await write({ op: 'create_entry', kind: 'status_def', name: 'Ward' })
      await write({ op: 'record_fact', entry_id: holder, field: 'resource_amount', qualifier_id: focus, value: '12', from_tick: 0, until_tick: 30 })
      await write({ op: 'record_fact', entry_id: holder, field: 'resource_amount', qualifier_id: focus, value: '3', from_tick: 30 })
      await write({ op: 'record_fact', entry_id: holder, field: 'located_in', value: court, from_tick: 0 })
    }
    const requirements = [['Focus control', mode === 'any' ? '10' : '5'], ['Ward control', '10']]
    let absentTrait = ''
    for (const [name] of requirements) {
      const trait = await write({ op: 'create_entry', kind: 'trait', name })
      if (mode === 'missing' && name === 'Ward control') { absentTrait = trait; continue }
      const improves = mode === 'any' && name === 'Focus control'
      await write({
        op: 'record_fact', entry_id: name === 'Ward control' ? ratingOwner : holder,
        field: 'actual_rating', qualifier_id: trait, value: '5', from_tick: 0,
        ...(improves ? { until_tick: 1 } : {}),
      })
      if (improves) {
        await write({ op: 'record_fact', entry_id: holder, field: 'actual_rating', qualifier_id: trait, value: '10', from_tick: 1 })
        await write({ op: 'record_fact', entry_id: replacement, field: 'actual_rating', qualifier_id: trait, value: '10', from_tick: 0 })
      }
    }

    await page.reload()
    await page.getByRole('link', { name: /^Definitions/ }).first().click()
    await openEntry(page, 'Ward Step', 'Ability')
    const rules = page.getByRole('region', { name: 'Acquisition rules' })
    await rules.getByRole('button', { name: 'New acquisition rule' }).click()
    const editor = page.getByRole('form', { name: 'New acquisition rule' })
    const groupLabel = mode === 'any' ? 'At least one rating' : 'All ratings'
    if (mode === 'missing') await expect(editor).toContainText('A missing rating can leave a saved finding unresolved')
    await editor.getByLabel('Ratings required').selectOption({ label: groupLabel })
    if (mode === 'quest') await editor.getByLabel('Alternate quest award issuer').selectOption({ label: 'Ward Guild' })
    await editor.getByRole('button', { name: 'Add rating' }).click()
    for (const [index, [name, minimum]] of requirements.entries()) {
      const row = editor.getByRole('group', { name: `Rating ${index + 1}` })
      await row.getByLabel('Trait').selectOption({ label: name })
      await row.getByLabel('Minimum rating').fill(minimum)
    }
    await editor.screenshot({ path: info.outputPath('ward-step-editor.png') })
    await editor.getByRole('button', { name: 'Save acquisition rule' }).click()
    await expect(editor).toHaveCount(0)
    await page.reload()
    await expect(rules).toContainText(groupLabel)
    await expect(rules).toContainText('Ward control ≥ 10')
    const originalRevision = (await readWiki(page, '/entries/' + ability, { overview: 1 })).article?.acquisition_rules?.[0]
    expect(originalRevision?.revision).toBe(1)
    await rules.getByRole('button', { name: 'Edit acquisition rule' }).click()
    const editRule = page.getByRole('form', { name: 'Edit acquisition rule' })
    await expect(editRule.getByRole('group', { name: 'Rating 2' }).getByLabel('Minimum rating')).toHaveValue('10')
    await editRule.getByRole('button', { name: 'Save acquisition rule' }).click()
    await expect(rules).toContainText('Revision 2')
    const saved = (await readWiki(page, '/entries/' + ability, { overview: 1 })).article?.acquisition_rules?.[0]
    const revision = saved?.id
    expect(revision).toBeTruthy()
    expect(revision).not.toBe(originalRevision?.id)
    if (replacement) {
      edit = (await readWiki(page, '/entries/' + ability, { overview: 1 })).edit_counter!
      await write({ op: 'record_learned_ability', character_id: replacement, ability_id: ability, learned_at: 0 })
      await page.reload()
    }
    await page.getByRole('link', { name: 'Characters', exact: true }).click()
    await openEntry(page, 'Mira', 'Character')
    await page.getByRole('link', { name: 'Consistency findings', exact: true }).click()
    await showTime(page, 0)
    await page.getByRole('button', { name: 'Record learned ability' }).click()
    const form = page.getByRole('form', { name: 'Record learned ability' })
    await form.getByRole('combobox', { name: 'Ability definition', exact: true }).selectOption({ label: 'Ward Step' })
    await form.getByLabel('Source (optional)').fill('Training ledger')
    if (mode === 'missing') await expect(form.getByLabel('Save with a flag', { exact: false })).not.toBeChecked()
    await form.getByRole('button', { name: 'Save learned ability' }).click()
    if (mode === 'missing') {
      await expect(form).toHaveCount(0)
      await page.reload()
      const history = page.getByRole('region', { name: 'Learned abilities' })
      await expect(history).toContainText('Acquisition needs evidence')
      await expect(history).toContainText('Grant source Training ledger')
      const before = await readWiki(page, '/entries/' + holder, { at: 0 })
      const original = before.article!.learned_abilities![0].evaluations![0]
      expect(original.status).toBe('unresolved')
      await history.screenshot({ path: info.outputPath('missing-grant.png') })
      edit = before.edit_counter!
      await write({ op: 'set_rule_policy', policy: 'strict' })
      await write({ op: 'record_fact', entry_id: holder, field: 'actual_rating', qualifier_id: absentTrait, value: '10', from_tick: 0 })
      await page.reload()
      await expect(history).toContainText('Acquisition requirements met')
      await expect(history).toContainText('Earlier check · Acquisition needs evidence')
      const saved = (await readWiki(page, '/entries/' + holder, { at: 0 })).article!.learned_abilities![0]
      expect(saved.evaluations!.map(row => row.status)).toEqual(['passed', 'unresolved'])
      expect(saved.evaluations![1]).toEqual(original)
      console.log('STRICT_GRANT', world, holder, edit)
      await history.screenshot({ path: info.outputPath('resolved-grant.png') })
      return
    }
    await expect(page.getByText(/Resolve the rating requirements or save with a flag/)).toBeVisible()
    await form.getByLabel('Save with a flag', { exact: false }).check()
    await form.getByRole('button', { name: 'Save learned ability' }).click()
    await expect(form).toHaveCount(0)
    await page.reload()
    const findings = page.getByRole('region', { name: 'Consistency findings' })
    await findings.getByRole('link', { name: /Ward Step · Acquisition requirements unmet/ }).click()
    const learned = page.getByRole('region', { name: 'Learned abilities' })
    await expect(learned).toContainText('Ward control · Failed · Actual 5 · Required ≥ 10')
    await expect(learned).toContainText('Grant source Training ledger')
    const article = (await readWiki(page, '/entries/' + holder, { at: 0 })).article
    const rule = article?.learned_abilities?.[0].evaluations?.[0].rules[0]
    expect(rule?.revision_id).toBe(revision)
    expect(rule?.checks[1].evidence?.[0]).toEqual(expect.objectContaining({ value: '5', entry_id: ratingOwner }))
    if (mode === 'any') {
      await expect(learned).toContainText('At least one rating must meet its minimum. No alternative met.')
      await expect(learned).toContainText('Focus control · Failed · Actual 5 · Required ≥ 10')
    }
    await learned.screenshot({ path: info.outputPath('ward-step-grant.png') })
    const characterUrl = page.url()
    if (mode === 'quest') {
      const evidence = learned.getByRole('link', { name: 'Rating fact for Ward Trainee', exact: true })
      await evidence.click()
      await expect(page.getByRole('heading', { name: 'Ward Trainee', exact: true })).toBeVisible()
      await expect(page.locator('#wiki-record-' + rule?.checks[1].evidence?.[0].id)).toBeVisible()
      await page.goto(characterUrl)
    }
    await learned.getByRole('button', { name: 'Ward Step', exact: true }).click()
    await expect(rules).toContainText(groupLabel)
    await page.goto(characterUrl)

    if (mode === 'any') {
      await learned.getByRole('button', { name: 'Record planned assignment' }).click()
      const assignment = page.getByRole('form', { name: 'Record planned assignment' })
      await assignment.getByLabel('Assignment name').fill('Ward practice')
      await assignment.getByLabel('Assignment time').fill('2')
      await assignment.getByLabel('This assignment must be fulfilled').check()
      await assignment.getByRole('button', { name: 'Save planned assignment' }).click()
      await expect(assignment).toHaveCount(0)
      await page.reload()
      await expect(learned).toContainText('Ward practice · Planned for time 2 · Required')
      const before = await readWiki(page, '/entries/' + holder, { at: 0 })
      await learned.getByRole('button', { name: 'Review repairs' }).click()
      const review = page.getByRole('region', { name: 'Review repairs' })
      for (const rating of ['Focus control', 'Ward control']) {
        const option = review.getByText(rating + ' ≥ 10 · 1 proposed change · Fewest rating changes for these checks', { exact: true })
        await option.click()
        await expect(option.locator('..')).toContainText('All recorded acquisition rules pass with these proposed values.')
      }
      await expect(review.getByText(/^End access from time/)).toHaveCount(0)
      await review.getByLabel('Keep ability access').uncheck()
      await review.getByRole('button', { name: 'Update repair preview' }).click()
      await review.getByText('End access from time 0 · 1 proposed change', { exact: true }).click()
      await expect(review.getByText('Ward practice at time 2 loses its holder', { exact: true })).toBeVisible()
      await review.getByText('Reassign to Tarin · 2 proposed changes', { exact: true }).click()
      await review.getByText('Cancel assignment · 2 proposed changes', { exact: true }).click()
      await expect(review.getByText('The required assignment Ward practice would be left unfulfilled', { exact: true })).toBeVisible()
      await review.getByText('Keep the assignment and reassign to Tarin · 2 proposed changes', { exact: true }).click()
      await expect(review.getByText('This replaces the proposed cancellation. Check replacement availability.')).toBeVisible()
      await review.screenshot({ path: info.outputPath('ward-step-repairs.png') })
      const after = await readWiki(page, '/entries/' + holder, { at: 0 })
      expect(after.edit_counter).toBe(before.edit_counter)
      expect(after.article?.learned_abilities).toEqual(before.article?.learned_abilities)
      await review.getByRole('button', { name: 'Close repair review' }).click()
      await learned.getByRole('button', { name: 'Correct ability record' }).click()
      const correction = page.getByRole('form', { name: 'Correct ability record' })
      await correction.getByLabel('Learned at').fill('1')
      await correction.getByRole('button', { name: 'Save ability correction' }).click()
      await expect(correction).toHaveCount(0)
      await showTime(page, 1)
      await page.reload()
      await expect(learned).toContainText('One or more alternatives met.')
      await expect(learned).toContainText('Earlier check · Acquisition requirements unmet')
      await expect(findings.getByRole('link', { name: /Ward Step · Acquisition requirements unmet/ })).toHaveCount(0)
      const current = (await readWiki(page, '/entries/' + holder, { at: 1 })).article?.learned_abilities?.[0].evaluations
      expect(current?.map(item => item.status)).toEqual(['passed', 'failed'])
    }
    if (mode === 'quest') {
      await learned.getByRole('button', { name: 'Record quest award' }).click()
      const award = page.getByRole('form', { name: 'Record quest award' })
      await award.getByRole('combobox', { name: 'Awarded ability', exact: true }).selectOption({ label: 'Ward Step' })
      await award.getByRole('combobox', { name: 'Award issuer', exact: true }).selectOption({ label: 'Ward Guild' })
      await award.getByRole('combobox', { name: 'Award evidence', exact: true }).selectOption({ label: 'Quest Ledger' })
      await award.getByRole('button', { name: 'Save quest award' }).click()
      await expect(award).toHaveCount(0)
      await learned.getByRole('button', { name: 'Correct ability record' }).click()
      await page.getByRole('button', { name: 'Save ability correction' }).click()
      await expect(page.getByRole('form', { name: 'Correct ability record' })).toHaveCount(0)
      await page.reload()
      await expect(learned).toContainText('Eligible through quest award.')
      await expect(learned).toContainText('Ward control · Failed · Actual 5 · Required ≥ 10')
      await expect(learned).toContainText('Earlier check · Acquisition requirements unmet')
      await expect(findings.getByRole('link', { name: /Ward Step · Acquisition requirements unmet/ })).toHaveCount(0)
      const current = (await readWiki(page, '/entries/' + holder, { at: 0 })).article?.learned_abilities?.[0].evaluations
      expect(current?.map(item => item.status)).toEqual(['passed', 'failed'])
      expect(current?.[0].rules[0].quest_award?.from_tick).toBe(0)
      await learned.screenshot({ path: info.outputPath('ward-step-quest.png') })

      await learned.getByRole('button', { name: 'Ward Step', exact: true }).click()
      const activation = page.getByRole('region', { name: 'Activation rules' })
      await activation.getByRole('button', { name: 'New activation rule' }).click()
      const plan = page.getByRole('form', { name: 'New activation rule' })
      await plan.getByRole('combobox', { name: 'Resource', exact: true }).selectOption({ label: 'Focus' })
      await plan.getByLabel('Cost amount').fill('4')
      await plan.getByRole('combobox', { name: 'Status', exact: true }).selectOption({ label: 'Ward' })
      await plan.getByLabel('Duration in ticks').fill('3')
      const baseline = await readWiki(page, '/entries/' + holder, { at: 20 })
      const candidate = page.getByRole('form', { name: 'Preview activation' })
      for (const [index, cost] of [4, 6, 4].entries()) {
        await plan.getByLabel('Cost amount').fill(String(cost))
        await plan.getByRole('button', { name: 'Preview draft' }).click()
        const actor = candidate.getByRole('combobox', { name: 'Holder', exact: true })
        const destination = candidate.getByRole('combobox', { name: 'Destination', exact: true })
        if (index === 0) {
          await actor.selectOption({ label: 'Mira' })
          await destination.selectOption({ label: 'Hall' })
          await candidate.getByLabel('Use at time').fill('20')
        }
        await expect(actor).toHaveValue(holder)
        await expect(candidate.getByLabel('Use at time')).toHaveValue('20')
        await expect(candidate.getByRole('region', { name: 'Proposed activation effects' })).toHaveCount(0)
        await candidate.getByRole('button', { name: 'Run preview' }).click()
        await expect(candidate.getByRole('listitem')).toHaveText([
          'Focus: 12 → ' + (12 - cost), 'Move from Court to Hall', 'Apply Ward from time 20 until time 23 (exclusive)',
        ], { timeout: 30_000 })
        const current = await readWiki(page, '/entries/' + holder, { at: 20 })
        expect(current.edit_counter).toBe(baseline.edit_counter)
        expect(current.article?.assertions).toEqual(baseline.article?.assertions)
        expect(current.article?.learned_abilities).toEqual(baseline.article?.learned_abilities)
        expect((await readWiki(page, '/entries/' + ability, { overview: 1 })).article?.activation_rules ?? []).toHaveLength(0)
        await candidate.screenshot({ path: info.outputPath('unsaved-cost-' + cost + '.png') })
        await candidate.getByRole('button', { name: 'Back to draft' }).click()
        await expect(plan.getByLabel('Cost amount')).toHaveValue(String(cost))
      }
      console.log('DRAFT_ACTIVATION', world, holder, ability, baseline.edit_counter)
      await plan.getByRole('button', { name: 'Save activation rule' }).click()
      await expect(activation).toContainText('Revision 1')
      const historyLoaded = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/wiki/history-evidence') && response.ok())
      await page.reload()
      await historyLoaded
      await expect(activation).toContainText('Revision 1')

      const before = await readWiki(page, '/entries/' + holder, { at: 20 })
      await activation.getByRole('button', { name: 'Preview activation' }).click()
      const preview = page.getByRole('form', { name: 'Preview activation' })
      await expect(preview).toBeVisible()
      await preview.getByRole('combobox', { name: 'Holder', exact: true }).selectOption({ label: 'Mira' })
      await preview.getByRole('combobox', { name: 'Destination', exact: true }).selectOption({ label: 'Hall' })
      await preview.getByLabel('Use at time').fill('20')
      await preview.getByRole('button', { name: 'Run preview' }).click()
      const result = preview.getByRole('region', { name: 'Proposed activation effects' })
      await expect(result.getByRole('listitem')).toHaveText([
        'Focus: 12 → 8', 'Move from Court to Hall', 'Apply Ward from time 20 until time 23 (exclusive)',
      ], { timeout: 30_000 })
      await preview.screenshot({ path: info.outputPath('ward-step-activation.png') })
      await preview.getByLabel('Use at time').fill('30')
      await preview.getByRole('button', { name: 'Run preview' }).click()
      await expect(result).toContainText('The holder has too little of the required resource.', { timeout: 30_000 })
      await expect(result.getByRole('listitem')).toHaveCount(0)
      await preview.getByRole('button', { name: 'Close' }).click()
      await page.goto(characterUrl)
      await showTime(page, 20)
      await expect(learned).toContainText('Eligible through quest award.')
      const after = await readWiki(page, '/entries/' + holder, { at: 20 })
      expect(after.edit_counter).toBe(before.edit_counter)
      expect(after.article?.assertions).toEqual(before.article?.assertions)
    }
  })
}

test('reopens and extends the upgraded legacy Wiki and Draft', async ({ page, browser }) => {
  const legacyUrl = process.env.CGS_E2E_LEGACY_URL
  test.skip(!legacyUrl, 'Set CGS_E2E_LEGACY_URL to the disposable upgraded database app.')
  test.setTimeout(90_000)
  const login = async (tab: Page, username: string, url: string) => {
    await tab.goto(url)
    await tab.getByLabel('Username').fill(username)
    await tab.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
    await tab.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await login(page, 'e2e-owner', legacyUrl!)
  await page.getByRole('link', { name: 'Legacy harbor archive', exact: true }).click()
  const worldUrl = page.url()
  await page.getByRole('link', { name: 'Edit draft' }).click()
  await expect(page.getByText('Draft · Revision 1')).toBeVisible()
  await expect(page.getByRole('button', { name: /Archived berth plan/ })).toBeVisible()
  await page.goto(worldUrl)
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Groups & cultures' }).click()
  await openEntry(page, 'Archive crew', 'Group')
  await showTime(page, 2)
  const crewUrl = page.url()
  await expect(page.getByText("Review this group's legacy location.", { exact: false })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('Ambiguous ledger entry')
  const historicalFacts = page.getByRole('region', { name: 'Fact history', exact: true })
  for (const catalog of ['Items', 'Vehicles']) {
    await sections.getByRole('link', { name: catalog, exact: true }).click()
    await openEntry(page, 'Archive ferry', 'Vehicle')
    expect(new URL(page.url()).searchParams.get('entry')).toBe('00000000-0000-4000-8000-000000000202')
    await showTime(page, 3)
    await expect(historicalFacts).toContainText('Ferry registry')
    await expect(historicalFacts).toContainText('From time 3')
  }
  await expect(page.getByRole('navigation', { name: 'Wiki entries' }).getByText('Archive handcart')).toHaveCount(0)
  await sections.getByRole('link', { name: 'Items', exact: true }).click()
  await openEntry(page, 'Archive handcart', 'Item')
  const cartId = new URL(page.url()).searchParams.get('entry')!
  expect(cartId).toBe('00000000-0000-4000-8000-000000000203')
  await expect(page.getByText("Review this item's dated vehicle classifications in History.")).toBeVisible()
  await showTime(page, 4)
  await page.reload()
  await expect(historicalFacts).toContainText('Equipment list')
  await expect(historicalFacts).toContainText('Later inventory')
  const cart = (await readWiki(page, '/entries/' + cartId, { at: 4 })).article!
  expect(cart.assertions?.filter(row => row.field === 'item_type')).toMatchObject([
    { declared_interval: expect.objectContaining({ from_tick: 1, until_tick: 4 }), value: 'Vehicle', },
    { declared_interval: expect.objectContaining({ from_tick: 4, until_tick: null }), value: 'Tool', },
  ])
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  const arrival = page.getByRole('article', { name: 'Archive arrival', exact: true })
  await expect(page.getByRole('region', { name: 'Time 8', exact: true }).getByRole('article', { name: 'Archive arrival' })).toBeVisible()
  const eventId = '00000000-0000-4000-8000-000000000201'
  const bookmark = new URL('wiki/?section=timeline&event=' + eventId, worldUrl).href
  await page.getByRole('button', { name: 'New group' }).click()
  const group = page.getByRole('form', { name: 'New event group' })
  await group.getByLabel('Group name').fill('Archive operations')
  await group.getByRole('button', { name: 'Save event group' }).click()
  await arrival.getByRole('button', { name: 'Move or reorder' }).click()
  const organize = page.getByRole('form', { name: 'Move or reorder event' })
  await organize.getByRole('combobox', { name: 'Parent event (optional)' }).selectOption({ label: 'Archive operations' })
  await organize.getByRole('button', { name: 'Save position' }).click()
  await expect(organize).toHaveCount(0)
  await page.goto(bookmark)
  await expect(arrival).toHaveAttribute('data-selected', 'true')
  await expect(arrival).toContainText('Old ledger')
  await expect(arrival.getByRole('region', { name: 'State changes' })).toContainText('Archive landing')
  await arrival.getByRole('link', { name: 'Archive worker', exact: true }).click()
  await showTime(page, 7)
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts.getByRole('link', { name: 'Archive quay', exact: true })).toBeVisible()
  await showTime(page, 8)
  await expect(facts.getByRole('link', { name: 'Archive landing', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Recorded observations' })).toContainText('learned at time 3')
  await createEntry(page, 'Restored work register', 'Source')
  await fact(page, 'Locator', 'Shelf 4', { from: 9 })
  await page.reload()
  await expect(facts).toContainText('Shelf 4')

  const reader = await browser.newPage()
  const outside = await browser.newPage()
  try {
    await login(reader, 'e2e-reader', crewUrl)
    await expect(reader.getByRole('heading', { name: 'Archive crew', exact: true })).toBeVisible()
    await expect(reader.getByRole('button', { name: 'Record fact', exact: true })).toHaveCount(0)
    await login(outside, 'e2e-other', crewUrl)
    await expect(outside.getByRole('heading', { name: 'Wiki unavailable', exact: true })).toBeVisible()
  } finally {
    await reader.close()
    await outside.close()
  }
})

async function createEntry(page: Page, name: string, type: string) {
  await page.getByRole('button', { name: 'New entry' }).click()
  const form = page.getByRole('form', { name: 'New entry' })
  await form.getByLabel('Entry name').fill(name)
  await form.getByLabel('Entry type').selectOption({ label: type })
  await form.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}

async function openEntry(page: Page, name: string, type: string) {
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: name + ' ' + type, exact: true }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
}

async function discover(page: Page, observer: string, learnedAt: number) {
  await page.getByRole('button', { name: 'Record discovery' }).click()
  const form = page.getByRole('form', { name: 'Record discovery' })
  await form.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: observer })
  await form.getByLabel('Learned at').fill(String(learnedAt))
  await form.getByRole('button', { name: 'Save discovery' }).click()
  await expect(form).toHaveCount(0)
}

async function fact(page: Page, field: string, value: string, options: {
  reference?: boolean; choice?: boolean; secret?: boolean; qualifier?: { label: string; entry: string }; citation?: string; from?: number; until?: number
} = {}) {
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const form = page.getByRole('form', { name: 'Record fact' })
  await form.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: field })
  if (options.reference || options.choice) {
    await form.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: value }, { timeout: 8000 })
  }
  else await form.getByLabel('Value', { exact: true }).fill(value)
  if (options.qualifier) await form.getByRole('combobox', { name: options.qualifier.label, exact: true })
    .selectOption({ label: options.qualifier.entry })
  if (options.citation) await form.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: options.citation })
  if (options.secret) await form.getByLabel('Author only').check()
  const effectiveFrom = form.getByLabel('Effective from')
  if (options.from !== undefined || !(await effectiveFrom.inputValue())) await effectiveFrom.fill(String(options.from ?? 0))
  if (options.until !== undefined) await form.getByLabel('Effective until (optional)', { exact: true }).fill(String(options.until))
  await form.getByRole('button', { name: 'Save fact' }).click()
  await expect(page.getByRole('region', { name: 'Fact history' })).toBeVisible()
  await expect(form).toHaveCount(0)
}

function wikiApi(page: Page) {
  const url = new URL(page.url())
  const [, , worldId] = url.pathname.split('/')
  return url.origin + '/api/v1/worlds/' + worldId + '/wiki'
}

async function readWiki(page: Page, path: string, params: Record<string, string | number> = {}): Promise<WikiView> {
  const response = await page.request.get(wikiApi(page) + path, { params })
  expect(response.ok()).toBeTruthy()
  return await response.json()
}

test('keeps each ordered declaration term and citation through the normal editor', async ({ page }, info) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(15_000)
  await openWiki(page, 'Declaration round trips')
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  const entry = await write({ op: 'create_entry', kind: 'property', name: 'Friction' })
  const source = []
  for (const name of ['First material table', 'Second material table']) {
    source.push({ id: await write({ op: 'create_entry', kind: 'source', name }), kind: 'source' })
  }
  const family = crypto.randomUUID()
  const constant = (value: object) => ({ kind: 'const', value })
  const term = (tick: number) => ({ kind: 'lower', tick, inclusive: true })
  const base = { family, entry, purpose: 'property', result_domain: 'property', roles: {},
    registry: '00000000-0000-4000-8000-000000000019', source,
    expression: { kind: 'call', operator: 'O01', clause: crypto.randomUUID(), args: [], bindings: {
      unit: constant({ kind: 'text', value: 'scalar' }), unit_label: constant({ kind: 'text', value: 'coefficient' }),
      inheritance: constant({ kind: 'text', value: 'none' }),
      kinds: constant({ kind: 'collection', members: [{ kind: 'text', value: 'item' }] }),
    } } }
  let predecessor: string | null = null
  for (const [i, ticks] of [[0, [0, 8]], [1, [8, 0]], [2, [8]]] as const) {
    const effective = { kind: 'constraints', terms: ticks.map(term) }
    const seeded = await write({ op: 'save_definition_revision', version: 1, supersedes: predecessor,
      policy: 'flag', definition: { ...base, effective } })
    if (i === 1) await page.setViewportSize({ width: 390, height: 820 })
    if (i === 0) {
      await page.reload()
      await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Definitions', exact: true }).click()
      await openEntry(page, 'Friction', 'Property definition')
    } else await page.reload()
    await page.getByRole('button', { name: 'Edit property declaration', exact: true }).click()
    const form = page.getByRole('form', { name: 'Edit property declaration' })
    const fields = form.getByRole('spinbutton', { name: 'Effective from', exact: true })
    await expect(form.getByLabel('Unit label', { exact: true })).toHaveValue('coefficient')
    await expect(form.getByRole('combobox', { name: 'Definition source', exact: true })).toHaveValue(source[0].id)
    await expect(form.getByRole('combobox', { name: 'Definition source 2', exact: true })).toHaveValue(source[1].id)
    if (i === 1) {
      await expect(fields).toHaveCount(2)
      await fields.nth(1).fill('3')
      await expect(form.getByText('Effective dates change from', { exact: false })).toContainText('from 8, from 3')
      await form.getByRole('button', { name: 'Cancel', exact: true }).click()
      await page.getByRole('button', { name: 'Edit property declaration', exact: true }).click()
      await expect(fields.nth(1)).toHaveValue('0')
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
      await form.screenshot({ path: info.outputPath('ordered-bounds-narrow.png') })
    }
    const saved = page.waitForResponse(response => response.url() === api + '/changes' && response.request().method() === 'POST')
    await form.getByRole('button', { name: 'Save declaration', exact: true }).click()
    const response = await saved
    const sent = response.request().postDataJSON().command
    expect(sent.definition.effective).toEqual(effective)
    expect(sent.definition.source).toEqual(source)
    expect(response.status(), await response.text()).toBe(200)
    const receipt = await response.json()
    edit = receipt.edit_counter
    predecessor = receipt.record_id
    await expect(form).toHaveCount(0)
    for (const revision of [seeded, receipt.record_id]) {
      const stored = await page.request.get(api + '/definitions/revisions/' + revision)
      expect(stored.ok(), await stored.text()).toBeTruthy()
      const payload = await stored.json()
      expect(payload.definition.effective).toEqual(effective)
      expect(payload.definition.source).toEqual(source)
      expect(payload.definition.expression).toEqual(base.expression)
    }
  }
})

test('edits one saved event rule application without replacing a second role tuple', async ({ page }, info) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(15_000)
  await openWiki(page, 'Independent navigation rules')
  const write = await discoveryWriter(page)
  const actor = await write({ op: 'create_entry', kind: 'person', name: 'Iona' })
  const harbor = await write({ op: 'create_entry', kind: 'place', name: 'Harbor' })
  const inlet = await write({ op: 'create_entry', kind: 'place', name: 'Inlet' })
  const cove = await write({ op: 'create_entry', kind: 'place', name: 'Cove' })
  const entry = await write({ op: 'create_entry', kind: 'requirement', name: 'Navigation review' })
  const effective = { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] }
  const revision = await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    family: crypto.randomUUID(), entry, purpose: 'compliance', result_domain: 'compliance',
    roles: { subject: 'character', site: 'place' }, effective, source: [],
    registry: '00000000-0000-4000-8000-000000000020', expression: { kind: 'const', value: { kind: 'boolean', value: true } },
  } })
  const id = await write({ op: 'record_event', name: 'Chart check', tick: 0, performer_ids: [actor], place_ids: [harbor, inlet],
    rule_association_edits: [harbor, inlet].map(site => ({ mode: 'add', revision_id: revision, bindings: { subject: actor, site } })) })
  const read = async () => (await readWiki(page, '/timeline')).timeline!.find(row => row.id === id)!.rule_discovery!
  const before = (await read()).associations
  expect(before).toHaveLength(2)
  const harborRow = before.find(row => row.bindings.site.id === harbor)!
  const inletRow = before.find(row => row.bindings.site.id === inlet)!
  await page.reload()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const event = page.getByRole('article', { name: 'Chart check', exact: true })
  const form = page.getByRole('form', { name: 'Edit event details' })
  const edit = event.getByRole('button', { name: 'Edit details', exact: true })
  await edit.click()
  const row = form.getByRole('group', { name: 'Navigation review · revision 1' }).filter({ hasText: 'site · Harbor' })
  await expect(row).toContainText('subject · Iona')
  await row.getByRole('button', { name: 'Edit bindings' }).click()
  const site = form.getByRole('combobox', { name: 'site · saved as Harbor', exact: true })
  await site.selectOption(cove)
  await form.getByRole('button', { name: 'Cancel', exact: true }).click()
  expect((await read()).associations).toEqual(before)

  await edit.click()
  await form.getByLabel('What happened').fill('Updated sailing notes')
  await form.getByRole('button', { name: 'Save event details' }).click()
  await expect(form).toHaveCount(0)
  expect((await read()).associations).toEqual(before)

  await page.setViewportSize({ width: 390, height: 820 })
  await edit.click()
  await row.getByRole('button', { name: 'Edit bindings' }).click()
  await site.selectOption(cove)
  await form.getByRole('group', { name: 'Navigation review · revision 1' }).filter({
    has: page.getByRole('combobox', { name: 'site · saved as Harbor', exact: true }),
  })
    .screenshot({ path: info.outputPath('application-edit-change.png') })
  await form.getByRole('button', { name: 'Save event details' }).click()
  await expect(form).toHaveCount(0)
  const after = await read()
  expect(after.associations.find(item => item.id === inletRow.id)).toEqual(inletRow)
  expect(after.associations.find(item => item.id === harborRow.id)?.bindings.site.id).toBe(cove)
  expect(after.reviews.some(review => review.before.id === harborRow.id && review.after.bindings?.site.id === cove)).toBeTruthy()
})

test('blocks both map creation paths in strict mode and saves an explicit flagged retry', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(15_000)
  await openWiki(page, 'Cartography admission')
  const write = await discoveryWriter(page)
  const api = wikiApi(page)
  const owner = await write({ op: 'create_entry', kind: 'requirement', name: 'Source chart required' })
  const family = crypto.randomUUID()
  const c = (value: object) => ({ kind: 'const', value })
  const base = { entry: owner, roles: { subject: 'map' }, registry: '00000000-0000-4000-8000-000000000019',
    source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] } }
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    ...base, family, purpose: 'compliance', result_domain: 'compliance', expression: c({ kind: 'boolean', value: false }),
  } })
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    ...base, family: crypto.randomUUID(), purpose: 'discovery', result_domain: 'applicability',
    expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(), args: [c({ kind: 'boolean', value: true })],
      bindings: { rule_family: c({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
        role_subject: c({ kind: 'text', value: 'subject' }), node_kinds: c({ kind: 'collection', members: [{ kind: 'text', value: 'entry' }] }) } },
  } })
  await write({ op: 'set_rule_policy', policy: 'strict' })
  await page.reload()
  const watchSave = () => page.waitForResponse(response => response.url() === api + '/changes' && response.request().method() === 'POST')
  async function blockedThenFlag(button: ReturnType<Page['getByRole']>, name: string) {
    const blocked = watchSave()
    await button.click()
    const denied = await blocked
    expect(denied.status()).toBe(422)
    await expect(page.getByRole('alert').filter({ hasText: 'Source chart required' })).toBeVisible()
    expect((await readWiki(page, '')).entries.every(item => item.name !== name)).toBeTruthy()
    const flagged = watchSave()
    await page.getByRole('button', { name: 'Save this map with a flag' }).click()
    const response = await flagged
    expect(response.status()).toBe(200)
    expect(response.request().postDataJSON().command).toEqual({ ...denied.request().postDataJSON().command, policy: 'flag' })
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    expect((await readWiki(page, '')).rule_policy).toBe('strict')
    return (await response.json()).record_id as string
  }
  await page.getByRole('button', { name: 'New entry', exact: true }).click()
  const blank = page.getByRole('form', { name: 'New entry' })
  await blank.getByLabel('Entry name').fill('Blank fallback chart')
  await blank.getByRole('combobox', { name: 'Entry type', exact: true }).selectOption({ label: 'Map reference' })
  await blockedThenFlag(blank.getByRole('button', { name: 'Save entry' }), 'Blank fallback chart')

  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Maps', exact: true }).click()
  await page.getByRole('button', { name: 'New map', exact: true }).click()
  const upload = page.getByRole('form', { name: 'New map' })
  await upload.getByLabel('Map name').fill('Survey fallback chart')
  const base64 = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 32; canvas.height = 16
    const context = canvas.getContext('2d')!
    context.fillStyle = '#a2c3d2'
    context.fillRect(0, 0, 32, 16)
    return canvas.toDataURL().split(',')[1]
  })
  const bytes = Buffer.from(base64, 'base64')
  await upload.getByLabel('Map image').setInputFiles({ name: 'survey.png', mimeType: 'image/png', buffer: bytes })
  const map = await blockedThenFlag(upload.getByRole('button', { name: 'Create map' }), 'Survey fallback chart')
  await page.reload()
  const view = page.getByRole('region', { name: 'Interactive map', exact: true })
  await expect(view.getByRole('img', { name: 'Survey fallback chart map image' })).toBeVisible()
  const media = await page.request.get(api + '/maps/' + map + '/image')
  expect(await media.body()).toEqual(bytes)
  expect(await view.evaluate(region => {
    const findings = document.querySelector('[aria-label="Operational findings"]')
    return Boolean(findings && (region.compareDocumentPosition(findings) & Node.DOCUMENT_POSITION_FOLLOWING))
  })).toBeTruthy()
  await view.screenshot({ path: info.outputPath('survey-fallback-chart.png') })
})

test('authors a publicly sourced Solo Leveling Wiki sample through episode two', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page, 'Solo Leveling episodes 1–2')
  page.setDefaultTimeout(8_000)
  await createEntry(page, 'Anime episode 1', 'Source')
  await fact(page, 'Locator', 'https://www.crunchyroll.com/watch/GQJUMN470/im-used-to-it')
  await createEntry(page, 'Anime episode 2', 'Source')
  await fact(page, 'Locator', 'https://www.crunchyroll.com/watch/GE00320670ARSA/if-i-had-one-more-chance')
  await createEntry(page, 'E-rank hunter', 'Role or title')
  await createEntry(page, 'Sung Jinwoo', 'Character')
  await fact(page, 'Registered rating', 'E-rank hunter', { reference: true, citation: 'Anime episode 1', from: 0 })
  const hunterUrl = page.url()
  await createEntry(page, 'Hidden temple', 'Place')
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('The party discovers the hidden temple')
  await event.getByRole('combobox', { name: 'Date precision' }).selectOption('unknown')
  await event.getByLabel('What happened').fill('A passage from the first dungeon leads the raid party into another chamber.')
  await event.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Sung Jinwoo' }).check()
  await event.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'Hidden temple' }).check()
  await event.getByRole('combobox', { name: 'Source article' }).selectOption({ label: 'Anime episode 2' })
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(event).toHaveCount(0)
  await page.goto(hunterUrl)
  await showTime(page, 0)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Facts at the selected time' }).getByRole('link', { name: 'E-rank hunter' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Fact history' }).getByRole('link', { name: 'Anime episode 1' })).toBeVisible()
  const encounter = page.getByRole('region', { name: 'Dated events' }).getByRole('article', { name: 'The party discovers the hidden temple' })
  await expect(encounter).toContainText('Date unknown')
  await expect(encounter.getByRole('link', { name: 'Anime episode 2' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('bounded-wiki-character.png'), fullPage: true })
  await encounter.getByRole('link', { name: 'Hidden temple' }).click()
  await expect(page.getByRole('heading', { name: 'Hidden temple', exact: true })).toBeVisible()
})

test('authors the Lucidchart measurements, visual links, species distributions, and event context', async ({ page }) => {
  test.setTimeout(150_000)
  await openWiki(page)
  await createEntry(page, 'Mira portrait', 'Image')
  await fact(page, 'Asset location', 'portraits/mira.png')
  await createEntry(page, 'Mira', 'Character')
  await fact(page, 'Width (cm)', '37.5')
  await fact(page, 'Length (cm)', '163.25')
  await fact(page, 'Image', 'Mira portrait', { reference: true })
  const profile = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(profile.getByRole('region', { name: 'Physical traits and condition' })).toContainText('37.5')
  await expect(profile.getByRole('region', { name: 'Visual references' }).getByRole('link', { name: 'Mira portrait' })).toBeVisible()

  await createEntry(page, 'Running speed', 'Trait')
  await fact(page, 'Unit', 'm/s')
  await createEntry(page, 'Cliff fox', 'Species')
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const distribution = page.getByRole('form', { name: 'Record fact' })
  await distribution.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Physical measurement distribution' })
  await distribution.getByRole('combobox', { name: 'Trait', exact: true }).selectOption({ label: 'Running speed' })
  await distribution.getByLabel('Outcome 1').fill('2')
  await distribution.getByLabel('Weight 1').fill('3')
  await distribution.getByRole('button', { name: 'Add outcome' }).click()
  await distribution.getByRole('textbox', { name: 'Outcome 2', exact: true }).fill('1')
  await distribution.getByLabel('Weight 2').fill('1')
  await distribution.getByLabel('Effective from').fill('0')
  await distribution.getByRole('button', { name: 'Save fact' }).click()
  await expect(profile.getByRole('region', { name: 'Species population' })).toContainText('1 × 1, 2 × 3 m/s')

  await createEntry(page, 'Keep the gate open', 'Goal')
  await createEntry(page, 'Cedar Era', 'Era')
  const eraUrl = page.url()
  const eraId = new URL(eraUrl).searchParams.get('entry')!
  await fact(page, 'Period start', '1')
  await fact(page, 'Period end', '9')
  await createEntry(page, 'Cedar stewardship', 'Culture')
  await fact(page, 'Era', 'Cedar Era', { reference: true, from: 2 })
  await page.goto(eraUrl)
  await showTime(page, 2)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Cultures', exact: true })
    .getByRole('link', { name: 'Cedar stewardship', exact: true })).toBeVisible()
  const era = (await readWiki(page, '/entries/' + eraId, { at: 2 })).article!
  expect(era.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 0 }), field: 'era_start', value: 1, }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 0 }), field: 'era_end', value: 9, }),
  ]))
  await createEntry(page, 'Cedar Gate', 'Place')
  await fact(page, 'Status', 'Blocked')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline' }).click()
  const timeline = page.getByRole('region', { name: 'World timeline' })
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  let event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Obstruction reported')
  await event.getByLabel('Event time').fill('1')
  await event.getByRole('button', { name: 'Save event' }).click()
  await expect(timeline.getByRole('article', { name: 'Obstruction reported' })).toBeVisible()

  await page.getByRole('button', { name: 'New event', exact: true }).click()
  event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Gate cleared')
  await event.getByLabel('Event time').fill('2')
  await event.getByLabel('What happened').fill('Mira cleared the passage.')
  await event.getByLabel('Summary', { exact: true }).fill('Passage reopened')
  await event.getByLabel('How', { exact: true }).fill('Mira used a lever.')
  await event.getByText('Cause, purpose, and context', { exact: true }).click()
  await event.getByRole('group', { name: 'Cause events' }).getByRole('checkbox', { name: 'Obstruction reported' }).check()
  await event.getByRole('combobox', { name: 'Cause state subject', exact: true }).selectOption({ label: 'Cedar Gate' })
  await event.getByLabel('State fact').selectOption({ label: 'Status · Blocked · from time 0' })
  await event.getByRole('button', { name: 'Add cause state' }).click()
  await event.getByRole('group', { name: 'Purpose goals' }).getByRole('checkbox', { name: 'Keep the gate open' }).check()
  await event.getByRole('group', { name: 'Backstory of' }).getByRole('checkbox', { name: 'Mira', exact: true }).check()
  await event.getByRole('group', { name: 'Eras' }).getByRole('checkbox', { name: 'Cedar Era' }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const cleared = timeline.getByRole('article', { name: 'Gate cleared' })
  await expect(cleared).toContainText('Passage reopened')
  await page.reload()
  await expect(cleared).toContainText('Mira used a lever.')
  await expect(cleared.getByRole('region', { name: 'Causes' })).toContainText('Blocked')
  await cleared.getByRole('button', { name: 'Edit details' }).click()
  const details = page.getByRole('form', { name: 'Edit event details' })
  await expect(details.getByRole('group', { name: 'Cause events' }).getByRole('checkbox', { name: 'Obstruction reported' })).toBeChecked()
  await details.getByRole('button', { name: 'Save event details' }).click()
  await expect(cleared).toContainText('Keep the gate open')
  await timeline.getByLabel('Filter by era').selectOption({ label: 'Cedar Era' })
  await expect(timeline.getByRole('article', { name: 'Obstruction reported' })).toHaveCount(0)
  await cleared.getByRole('region', { name: 'Causes' }).getByRole('button', { name: 'Obstruction reported' }).click()
  await expect(timeline.getByRole('article', { name: 'Obstruction reported' })).toHaveAttribute('data-selected', 'true')
  await cleared.getByRole('link', { name: 'Mira', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Dated events' })).toContainText('Backstory')
})

test('authors structured characters, defaults, goals, and beliefs through the Wiki', async ({ page }) => {
  test.setTimeout(150_000)
  await openWiki(page)
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Timeline' }).click()
  await page.getByRole('button', { name: 'Calendar settings' }).click()
  await page.getByLabel('Days per year').fill('360')
  await page.getByRole('button', { name: 'Save calendar' }).click()
  await sections.getByRole('link', { name: 'All articles' }).click()

  await createEntry(page, 'Ridge folk', 'Species')
  await fact(page, 'Height (cm)', '170')
  await createEntry(page, 'Mira', 'Character')
  await fact(page, 'Birth time', '2')
  await fact(page, 'Species', 'Ridge folk', { reference: true })
  await fact(page, 'Alias', 'Lantern keeper')
  await fact(page, 'Preference', 'Keep the exit clear')
  await createEntry(page, 'Ivo', 'Character')
  await createEntry(page, 'Watch', 'Group')
  await createEntry(page, 'Keeper', 'Role or title')
  await createEntry(page, 'Focus', 'Resource')
  await fact(page, 'Unit', 'points')
  await createEntry(page, 'Lantern', 'Item')
  await fact(page, 'Owner', 'Mira', { reference: true })
  await fact(page, 'Possessor', 'Ivo', { reference: true })
  await createEntry(page, 'Shift logbook', 'Source')
  await discover(page, 'Mira', 11)
  await createEntry(page, 'Harbor Gate', 'Place')
  await fact(page, 'Status', 'Open')
  await page.getByRole('button', { name: 'Record claim' }).click()
  const claim = page.getByRole('form', { name: 'Record claim' })
  await claim.getByLabel('Value', { exact: true }).fill('Locked')
  await claim.getByRole('combobox', { name: 'Speaker', exact: true }).selectOption({ label: 'Ivo' })
  await claim.getByLabel('Statement time').fill('10')
  await claim.getByRole('button', { name: 'Save claim' }).click()
  await page.getByRole('region', { name: 'Attributed claims' }).getByRole('button', { name: 'Record observation' }).click()
  const observation = page.getByRole('form', { name: 'Record observation' })
  await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Mira' })
  await observation.getByRole('combobox', { name: 'Learning source (optional)', exact: true }).selectOption({ label: 'Shift logbook' })
  await observation.getByRole('button', { name: 'Save observation' }).click()
  const observed = page.getByRole('region', { name: 'Recorded observations', exact: true })
  await expect(observed.getByRole('link', { name: 'Shift logbook', exact: true })).toBeVisible()

  await openEntry(page, 'Mira', 'Character')
  await fact(page, 'Title', 'Keeper', { reference: true, qualifier: { label: 'In group (optional)', entry: 'Watch' } })
  await fact(page, 'Resource amount', '3.250', { qualifier: { label: 'Resource', entry: 'Focus' } })
  await expect(page.getByRole('region', { name: 'Owned items' })).toContainText('Lantern')
  await expect(page.getByRole('region', { name: 'Physical traits and condition' })).toContainText('170')
  await fact(page, 'Height (cm)', '160')
  await page.getByRole('button', { name: 'New goal' }).click()
  await page.getByLabel('Entry name').fill('Keep the gate clear')
  await page.getByLabel('Initial facts start at time').fill('0')
  await page.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Keep the gate clear' })).toBeVisible()
  await openEntry(page, 'Mira', 'Character')
  await showTime(page, 10)
  await page.getByRole('button', { name: 'Record belief', exact: true }).click()
  const belief = page.getByRole('form', { name: 'Record belief', exact: true })
  await belief.getByRole('combobox', { name: 'Subject', exact: true }).selectOption({ label: 'Harbor Gate' })
  await belief.getByLabel('Value', { exact: true }).fill('Locked')
  await belief.getByRole('combobox', { name: 'Evidence (optional)' }).selectOption({ label: 'Harbor Gate · Status · Learned at 10' })
  await belief.getByRole('button', { name: 'Save belief' }).click()
  await expect(page.getByRole('region', { name: 'Beliefs' })).toContainText('Locked')

  await showTime(page, 7201)
  await expect(page.getByRole('region', { name: 'Identity and classification' })).toContainText('19 years')
  await showTime(page, 7202)
  await expect(page).toHaveURL(/at=7202/)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Identity and classification' })).toContainText('20 years')
  await expect(page.getByRole('region', { name: 'Identity and classification' })).toContainText('Unknown at this time')
  await expect(page.getByRole('region', { name: 'Physical traits and condition' })).toContainText('160')
  await expect(page.getByRole('region', { name: 'Resources and inventory' })).toContainText('3.25 points')
  await expect(page.getByRole('region', { name: 'Goals', exact: true })).toContainText('Keep the gate clear')
  await expect(page.getByRole('region', { name: 'Relationships and affiliations' })).toContainText('Keeper')
  await showAs(page, 'Mira', 7202)
  await expect(page.getByRole('region', { name: 'Beliefs' })).toContainText('Locked')
  const learned = page.getByRole('region', { name: 'Character knowledge', exact: true })
  await expect(learned.getByRole('link', { name: 'Shift logbook', exact: true })).toBeVisible()
  await showTime(page, 10)
  await expect(learned.getByText('Locked', { exact: true })).toBeVisible()
  await expect(learned.getByRole('link', { name: 'Shift logbook', exact: true })).toHaveCount(0)
  await showTime(page, 9)
  await expect(page.getByRole('region', { name: 'Beliefs' })).toContainText('No beliefs recorded')
  await page.getByRole('button', { name: 'Exit character view' }).click()
  await openEntry(page, 'Ivo', 'Character')
  await showTime(page, 10)
  await showAs(page, 'Ivo', 10)
  await expect(page.getByRole('region', { name: 'Beliefs' })).toContainText('No beliefs recorded')
  await page.getByRole('button', { name: 'Exit character view' }).click()
  await sections.getByRole('link', { name: 'Places', exact: true }).click()
  await openEntry(page, 'Harbor Gate', 'Place')
  await showTime(page, 10)
  const findings = page.getByRole('region', { name: 'Consistency findings' })
  await expect(findings).toContainText('No findings')
  await expect(page.getByRole('region', { name: 'Attributed claims' })).toContainText('Locked')
  const gateId = new URL(page.url()).searchParams.get('entry')!
  await page.getByRole('button', { name: 'Record dated change', exact: true }).click()
  const transition = page.getByRole('form', { name: 'Record dated change', exact: true })
  await transition.getByLabel('Event name').fill('Gate secured')
  await transition.getByLabel('Event time').fill('11')
  await transition.getByLabel('Value', { exact: true }).fill('Secured')
  await transition.getByRole('button', { name: 'Save dated change', exact: true }).click()
  await expect(transition).toHaveCount(0)
  await fact(page, 'Status', 'Blocked', { from: 12 })
  const history = page.getByRole('region', { name: 'Fact history', exact: true })
  await history.getByRole('listitem').filter({ hasText: 'Secured' }).getByRole('button', { name: 'View event', exact: true }).click()
  const occurrence = page.getByRole('region', { name: 'World timeline' }).getByRole('article', { name: 'Gate secured' })
  await expect(occurrence).toHaveAttribute('data-selected', 'true')
  const occurrenceUrl = page.url()
  const occurrenceId = new URL(occurrenceUrl).searchParams.get('event')
  expect(occurrenceId).toBeTruthy()
  await occurrence.getByRole('region', { name: 'State changes' }).getByRole('link', { name: 'Harbor Gate', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(gateId)
  await showTime(page, 12)
  await expect(findings).toContainText('Conflicting canon values')
  const linkedValues: string[] = []
  const hashes: string[] = []
  for (const label of ['Status · Secured · Time 11', 'Status · Blocked · Time 12']) {
    await findings.getByRole('link', { name: label, exact: true }).click()
    const hash = new URL(page.url()).hash
    expect(hash).toMatch(/^#wiki-record-/)
    hashes.push(hash)
    linkedValues.push(await page.locator(hash).innerText())
  }
  expect(new Set(hashes).size).toBe(2)
  expect(linkedValues.join(' ')).toMatch(/Secured/)
  expect(linkedValues.join(' ')).toMatch(/Blocked/)
  await page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'Blocked' })
    .getByRole('button', { name: 'Correct value', exact: true }).click()
  const conflict = page.getByRole('form', { name: 'Correct value' })
  await conflict.getByLabel('Value', { exact: true }).fill('Secured')
  await conflict.getByRole('button', { name: 'Save correction' }).click()
  await expect(findings).toContainText('No findings')
  await page.reload()
  for (const hash of hashes) await expect(page.locator(hash)).toContainText('Secured')
  const stored = (await readWiki(page, '/entries/' + gateId, { at: 12 })).article?.assertions
  expect(stored).toContainEqual(expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 11 }), field: 'status', event_id: occurrenceId, value: 'Secured' }))
  await expect(page.getByRole('region', { name: 'Attributed claims' })).toContainText('Locked')
  await showAs(page, 'Mira', 11)
  await expect(page.getByRole('region', { name: 'Beliefs', exact: true })).toContainText('Locked')
  await page.goto(occurrenceUrl)
  await expect(occurrence).toHaveAttribute('data-selected', 'true')
  await expect(occurrence.getByRole('region', { name: 'State changes' })).toContainText('Secured')
})

async function showTime(page: Page, time: number) {
  const history = page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History' })
  const timeInput = page.getByLabel('View state at time')
  await expect(history.or(timeInput).first()).toBeVisible()
  if (await history.isVisible() && await history.getAttribute('aria-pressed') === 'false') await history.click()
  await timeInput.fill(String(time))
  await page.getByRole('button', { name: 'Show time' }).click()
}

async function showAs(page: Page, actor: string, time: number) {
  await expect(page.getByLabel('View as')).toBeAttached()
  const timelineView = page.locator('.wiki-timeline-view')
  if (await timelineView.count()) {
    if (!(await page.getByLabel('View as').isVisible())) {
      await timelineView.getByText('State and viewpoint', { exact: true }).click()
    }
    await timelineView.getByLabel('View as').selectOption({ label: actor })
    await timelineView.getByLabel('State and viewpoint time').fill(String(time))
    await timelineView.getByRole('button', { name: 'Apply state view' }).click()
    return
  }
  await page.getByLabel('View as').selectOption({ label: actor })
  await showTime(page, time)
}

test('authors measured layouts, connected places, and distinct spatial relationships', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page)
  await createEntry(page, 'Harbor Hall', 'Place')
  await createEntry(page, 'Upper Floor', 'Place')
  await fact(page, 'Place type', 'Floor', { reference: true })
  await fact(page, 'Parent place', 'Harbor Hall', { reference: true })
  const layout = page.getByRole('region', { name: 'Place layout' })

  async function plan(place: string, name: string, point: string, x: string) {
    await createEntry(page, place, 'Place')
    await fact(page, 'Place type', 'Room', { reference: true })
    await fact(page, 'Parent place', 'Upper Floor', { reference: true })
    await layout.getByRole('button', { name: 'Add layout' }).click()
    const form = page.getByRole('form', { name: 'Add layout' })
    await form.getByLabel('Layout name').fill(name)
    await form.getByLabel('Width (cm)').fill('600')
    await form.getByLabel('Height (cm)').fill('400')
    await form.getByRole('button', { name: 'Save layout' }).click()
    await expect(layout.getByRole('img', { name: 'Measured plan for ' + name })).toBeVisible()
    await layout.getByRole('button', { name: 'Add waypoint' }).click()
    const waypoint = page.getByRole('form', { name: 'Add waypoint' })
    await waypoint.getByLabel('Waypoint name').fill(point)
    await waypoint.getByLabel('X (cm)').fill(x)
    await waypoint.getByLabel('Y (cm)').fill('200')
    await waypoint.getByRole('button', { name: 'Save waypoint' }).click()
    await expect(layout.getByRole('listitem').filter({ hasText: point })).toBeVisible()
  }

  await plan('Landing', 'Landing plan', 'Landing door', '600')
  await plan('Corridor', 'Corridor plan', 'Corridor entrance', '0')
  await layout.getByRole('button', { name: 'Add connection' }).click()
  const connection = page.getByRole('form', { name: 'Add connection' })
  await connection.getByLabel('Connection name').fill('Upper walkway')
  await connection.getByRole('combobox', { name: 'From waypoint', exact: true }).selectOption({ label: 'Corridor entrance' })
  await connection.getByRole('combobox', { name: 'To place', exact: true }).selectOption({ label: 'Landing' })
  await connection.getByRole('combobox', { name: 'To waypoint', exact: true }).selectOption({ label: 'Landing door' })
  await connection.getByLabel('Length (cm, optional)').fill('250')
  await connection.getByRole('button', { name: 'Save connection' }).click()
  await expect(layout).toContainText('Upper walkway')
  await createEntry(page, 'Mira', 'Character')
  await fact(page, 'Location', 'Landing', { reference: true })
  await fact(page, 'Residence', 'Harbor Hall', { reference: true })
  await fact(page, 'Destination', 'Corridor', { reference: true })
  await openEntry(page, 'Landing', 'Place')
  await showTime(page, 0)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Occupants' })).toContainText('Mira')
  await expect(layout).toContainText('2.5 m')
  await layout.getByRole('button', { name: 'Corridor · Corridor entrance', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Occupants' })).not.toContainText('Mira')
  await expect(layout).toContainText('Upper walkway')
  await layout.getByRole('button', { name: 'Edit waypoint', exact: true }).click()
  const move = page.getByRole('form', { name: 'Edit waypoint' })
  await move.getByLabel('Effective from').fill('10')
  await move.getByLabel('X (cm)').fill('150')
  await move.getByRole('button', { name: 'Save waypoint' }).click()
  await expect(move).toHaveCount(0)
  await showTime(page, 10)
  await expect(layout.getByRole('listitem').filter({ hasText: 'Corridor entrance' }).first()).toContainText('1.5 m')
  await expect(layout).toContainText('Upper walkway')
  await showTime(page, 0)
  await page.reload()
  await expect(layout.getByRole('listitem').filter({ hasText: 'Corridor entrance' }).first()).toContainText('0 m')
  await expect(layout).toContainText('Upper walkway')
  if (process.env.CGS_E2E_CAPTURE === '1') await layout.screenshot({ path: info.outputPath('measured-layout.png') })
})

test('reopens separate dimensions, mass and sourced weight across the core profiles', async ({ page }) => {
  test.setTimeout(135_000)
  await openWiki(page, 'Physical reference profiles')
  await createEntry(page, 'Survey scale', 'Trait')
  const scaleId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Unit', 'newtons')
  await createEntry(page, 'Survey inspection sheet', 'Source')
  const sourceId = new URL(page.url()).searchParams.get('entry')!
  const ratings = [
    { name: 'Durability scale', unit: 'load points', value: '4.5' },
    { name: 'Precision scale', unit: 'grade points', value: '8.25' },
  ]
  const ratingIds = new Map<string, string>()
  for (const rating of ratings) {
    await createEntry(page, rating.name, 'Trait')
    ratingIds.set(rating.name, new URL(page.url()).searchParams.get('entry')!)
    await fact(page, 'Unit', rating.unit)
  }
  const dimensions = [
    { label: 'Height (cm)', field: 'height_cm', value: 110 },
    { label: 'Width (cm)', field: 'width_cm', value: '40.125' },
    { label: 'Length (cm)', field: 'length_cm', value: '72.5' },
    { label: 'Mass (kg)', field: 'mass_kg', value: '33.75' },
  ]
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const measure = (label: string) => facts.getByText(label, { exact: true }).locator('..').locator('dd')
  const weight = facts.locator('dt').filter({ hasText: /^Weight ·/ }).locator('..').locator('dd')
  for (const type of ['Character', 'Organism', 'Species', 'Class', 'Item', 'Vehicle', 'Place', 'Body part']) {
    const name = 'Measured ' + type.toLowerCase()
    const isBodyPart = type === 'Body part'
    if (type === 'Place' || isBodyPart) {
      await createEntry(page, name, type)
      if (!isBodyPart) {
        for (const field of dimensions) await fact(page, field.label, String(field.value), { from: 4 })
      }
    } else {
      await page.getByRole('button', { name: 'New entry', exact: true }).click()
      const form = page.getByRole('form', { name: 'New entry', exact: true })
      await form.getByLabel('Entry type').selectOption({ label: type })
      await form.getByLabel('Entry name').fill(name)
      for (const field of dimensions) await form.getByLabel(field.label, { exact: true }).fill(String(field.value))
      await form.getByLabel('Initial facts start at time').fill('4')
      await form.getByRole('button', { name: 'Save entry' }).click()
      await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    }
    const entryId = new URL(page.url()).searchParams.get('entry')!
    await fact(page, 'Weight', '320.25', {
      from: 5, qualifier: { label: 'Trait', entry: 'Survey scale' }, citation: 'Survey inspection sheet',
    })
    await showTime(page, 3)
    await expect(measure('Height (cm)')).toHaveCount(0)
    await expect(weight).toHaveCount(0)
    await showTime(page, 5)
    await page.reload()
    expect(new URL(page.url()).searchParams.get('entry')).toBe(entryId)
    for (const field of dimensions) {
      if (!isBodyPart) await expect(measure(field.label)).toHaveText(String(field.value))
    }
    await expect(weight).toHaveText('320.25 newtons')
    const saved = (await readWiki(page, '/entries/' + entryId, { at: 5 })).article!
    for (const field of dimensions) {
      if (!isBodyPart) expect(saved.assertions).toContainEqual(expect.objectContaining({
        declared_interval: expect.objectContaining({ from_tick: 4, until_tick: null }), field: field.field, value: field.value,
      }))
    }
    expect(saved.assertions).toContainEqual(expect.objectContaining({
      declared_interval: expect.objectContaining({ from_tick: 5, until_tick: null }), field: 'weight_measure', value: '320.25', unit: 'newtons',
      qualifier_id: scaleId, citation_id: sourceId,
    }))
    if (type === 'Vehicle') expect(saved.entry).toMatchObject({ kind: 'item', catalog_type: 'vehicle' })
    if (type === 'Item') {
      for (const rating of ratings) await fact(page, 'Actual rating', rating.value, {
        from: 6, qualifier: { label: 'Trait', entry: rating.name }, citation: 'Survey inspection sheet',
      })
      await showTime(page, 5)
      await expect(facts.locator('dt').filter({ hasText: /^Actual rating ·/ })).toHaveCount(0)
      await showTime(page, 6)
      await page.reload()
      const rated = (await readWiki(page, '/entries/' + entryId, { at: 6 })).article!
      for (const rating of ratings) {
        const row = facts.locator('dt').filter({ has: page.getByRole('link', { name: rating.name, exact: true }) }).locator('..')
        await expect(row.locator('dd')).toHaveText(rating.value + ' ' + rating.unit)
        expect(rated.assertions).toContainEqual(expect.objectContaining({
          declared_interval: expect.objectContaining({ from_tick: 6 }), field: 'actual_rating', value: rating.value, unit: rating.unit,
          qualifier_id: ratingIds.get(rating.name), citation_id: sourceId,
        }))
      }
      await expect(weight).toHaveText('320.25 newtons')
    }
  }
})

test('reopens a dated Place hierarchy and overlapping territories from the Wiki', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page)
  page.setDefaultTimeout(8_000)
  const navigation = page.getByRole('navigation', { name: 'Wiki sections' })
  const urls = new Map<string, string>()
  const places = [
    ['Survey coast', 'Region', ''], ['Survey settlement', 'Settlement', 'Survey coast'],
    ['Survey station', 'Building', 'Survey settlement'], ['Archive wing', 'Wing', 'Survey station'],
    ['Second floor', 'Floor', 'Archive wing'], ['Map room', 'Room', 'Second floor'],
    ['Southern settlement', 'Settlement', ''],
  ]
  for (const [name, type, parent] of places) {
    await navigation.getByRole('link', { name: 'Places', exact: true }).click()
    await page.getByRole('button', { name: 'New place', exact: true }).click()
    const form = page.getByRole('form', { name: 'New place' })
    await form.getByLabel('Entry name').fill(name)
    await form.getByRole('combobox', { name: 'Place type', exact: true }).selectOption({ label: type })
    if (parent) await form.getByRole('combobox', { name: 'Parent place', exact: true }).selectOption({ label: parent })
    if (name === 'Map room') {
      await form.getByLabel('Overview').fill('The public reference room')
      await form.getByLabel('Place purpose').fill('Store the regional surveys')
      await form.getByLabel('Appearance').fill('North-facing glass and oak cabinets')
    }
    await form.getByLabel('Initial facts start at time').fill('0')
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    urls.set(name, page.url())
  }
  await createEntry(page, 'Survey district', 'Territory')
  await createEntry(page, 'Coastal reserve', 'Territory')
  await fact(page, 'Landscape', 'Dunes and tidal flats')
  await createEntry(page, 'Regional survey map', 'Map reference')
  const mapUrl = page.url()
  await page.goto(urls.get('Survey coast')!)
  await fact(page, 'Territory', 'Survey district', { reference: true, from: 0 })
  await fact(page, 'Map', 'Regional survey map', { reference: true, from: 0 })
  await page.goto(urls.get('Survey settlement')!)
  await fact(page, 'Territory', 'Coastal reserve', { reference: true, from: 2, until: 8 })
  await page.goto(mapUrl)
  await showTime(page, 4)
  await expect(page.getByRole('region', { name: 'Mapped entries' }).getByRole('link', { name: 'Survey coast' })).toBeVisible()

  const roomUrl = urls.get('Map room')!
  const hierarchy = page.getByRole('region', { name: 'Place hierarchy' })
  const path = hierarchy.getByRole('list', { name: 'Enclosing places' })
  await page.goto(roomUrl)
  await showTime(page, 4)
  await expect(path.getByRole('link')).toHaveText(places.slice(0, 5).map(([name]) => name))
  const enclosing = hierarchy.getByRole('region', { name: 'Enclosing territories' })
  await expect(enclosing.getByRole('listitem')).toHaveText([
    'Survey district · Recorded on Survey coast', 'Coastal reserve · Recorded on Survey settlement',
  ])
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts).toContainText('Store the regional surveys')
  await expect(facts).toContainText('North-facing glass and oak cabinets')
  if (process.env.CGS_E2E_CAPTURE === '1') await hierarchy.screenshot({ path: info.outputPath('dated-place-hierarchy.png') })
  await path.getByRole('link', { name: 'Survey station', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Survey station', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('at')).toBe('4')
  await page.getByRole('button', { name: 'Record dated change', exact: true }).click()
  const move = page.getByRole('form', { name: 'Record dated change' })
  await move.getByLabel('Event name').fill('Move the survey station')
  await move.getByLabel('Event time').fill('9')
  const change = move.getByRole('group', { name: 'Change 1' })
  await change.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Location' })
  await change.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: 'Southern settlement' })
  await move.getByRole('button', { name: 'Save dated change' }).click()
  await expect(move).toHaveCount(0)
  await page.goto(roomUrl)
  await showTime(page, 9)
  await page.reload()
  await expect(path.getByRole('link')).toHaveText(['Southern settlement', 'Survey station', 'Archive wing', 'Second floor'])
  expect(new URL(page.url()).searchParams.get('entry')).toBe(new URL(roomUrl).searchParams.get('entry'))
  await showTime(page, 8)
  await expect(enclosing.getByRole('link', { name: 'Survey district', exact: true })).toBeVisible()
  await expect(enclosing.getByRole('link', { name: 'Coastal reserve', exact: true })).toHaveCount(0)
  await path.getByRole('link', { name: 'Archive wing', exact: true }).click()
  await fact(page, 'Parent place', 'Survey settlement', { reference: true, from: 10 })
  await page.goto(roomUrl)
  await showTime(page, 10)
  await expect(hierarchy).toContainText('Review the recorded parent links to complete this path.')
  await expect(path.getByRole('link')).toHaveText(['Archive wing', 'Second floor'])

  await createEntry(page, 'Survey cabinet model', '3D model')
  await createEntry(page, 'Survey oak finish', 'Texture')
  const textureId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Asset location', 'surveys/oak-finish.png')
  await createEntry(page, 'Survey hinge motion', 'Animation')
  const animationId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Asset location', 'surveys/hinge-motion.glb')
  for (const [section, type, name] of [
    ['Items', 'item', 'Survey cabinet'], ['Vehicles', 'vehicle', 'Survey wagon'],
  ]) {
    await navigation.getByRole('link', { name: section, exact: true }).click()
    await page.getByRole('button', { name: `New ${type}`, exact: true }).click()
    const form = page.getByRole('form', { name: `New ${type}` })
    await form.getByLabel('Entry name').fill(name)
    await form.getByLabel('Overview').fill(`${name} carries regional surveys.`)
    await form.getByLabel('Appearance').fill('Painted oak with brass clasps')
    await form.getByLabel('Initial facts start at time').fill('4')
    await form.getByRole('button', { name: 'Save entry' }).click()
    await fact(page, '3D model', 'Survey cabinet model', { reference: true, from: 4 })
    await fact(page, 'Texture', 'Survey oak finish', { reference: true, from: 5 })
    await fact(page, 'Animation', 'Survey hinge motion', { reference: true, from: 6 })
    const assetOwner = page.url()
    const assetOwnerId = new URL(assetOwner).searchParams.get('entry')!
    const visuals = facts.getByRole('region', { name: 'Visual references' })
    await showTime(page, 4)
    await expect(visuals.getByRole('link', { name: 'Survey oak finish' })).toHaveCount(0)
    await expect(visuals.getByRole('link', { name: 'Survey hinge motion' })).toHaveCount(0)
    await showTime(page, 5)
    await expect(visuals.getByRole('link', { name: 'Survey oak finish' })).toBeVisible()
    await expect(visuals.getByRole('link', { name: 'Survey hinge motion' })).toHaveCount(0)
    await showTime(page, 6)
    await page.reload()
    await expect(facts.getByRole('region', { name: 'Physical traits and condition' })).toContainText('Painted oak with brass clasps')
    await expect(facts.getByRole('region', { name: 'Visual references' }).getByRole('link', { name: 'Survey cabinet model' })).toBeVisible()
    expect((await readWiki(page, '/entries/' + assetOwnerId, { at: 6 })).article?.assertions).toEqual(expect.arrayContaining([
      expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5 }), field: 'texture', value: textureId, }),
      expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 6 }), field: 'animation', value: animationId, }),
    ]))
    for (const [assetName, assetId, locator] of [
      ['Survey oak finish', textureId, 'surveys/oak-finish.png'],
      ['Survey hinge motion', animationId, 'surveys/hinge-motion.glb'],
    ]) {
      await visuals.getByRole('link', { name: assetName, exact: true }).click()
      expect(new URL(page.url()).searchParams.get('entry')).toBe(assetId)
      await expect(facts).toContainText(locator)
      await page.goto(assetOwner)
      await showTime(page, 6)
    }
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'Overview', exact: true }).click()
    await expect(page.getByText(`${name} carries regional surveys.`, { exact: true })).toBeVisible()
  }
})

test('preserves a narrow measured plan and verifies a one-way dated connection', async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page)
  page.setDefaultTimeout(8_000)
  const layout = page.getByRole('region', { name: 'Place layout' })
  const createPlan = async (name: string, plan: string, point: string, from: string) => {
    await createEntry(page, name, 'Place')
    await showTime(page, Number(from))
    await layout.getByRole('button', { name: 'Add layout' }).click()
    const form = page.getByRole('form', { name: 'Add layout' })
    await form.getByLabel('Layout name').fill(plan)
    await form.getByLabel('Width (cm)').fill('80')
    await form.getByLabel('Height (cm)').fill('800')
    await form.getByRole('button', { name: 'Save layout' }).click()
    await layout.getByRole('button', { name: 'Add waypoint' }).click()
    const pointForm = page.getByRole('form', { name: 'Add waypoint' })
    await pointForm.getByLabel('Waypoint name').fill(point)
    await pointForm.getByLabel('X (cm)').fill('40')
    await pointForm.getByLabel('Y (cm)').fill('100')
    await pointForm.getByRole('button', { name: 'Save waypoint' }).click()
    await expect(layout).toContainText(point)
  }
  await createPlan('Archive lane', 'Archive lane plan', 'Reading room door', '0')
  const laneUrl = page.url()
  await createPlan('Loading bay', 'Loading bay plan', 'Bay door', '3')
  await page.goto(laneUrl)
  await showTime(page, 3)
  await layout.getByRole('button', { name: 'Add connection' }).click()
  const connection = page.getByRole('form', { name: 'Add connection' })
  await connection.getByLabel('Connection name').fill('Delivery lane')
  await connection.getByRole('combobox', { name: 'From waypoint', exact: true }).selectOption({ label: 'Reading room door' })
  await connection.getByRole('combobox', { name: 'To place', exact: true }).selectOption({ label: 'Loading bay' })
  await connection.getByRole('combobox', { name: 'To waypoint', exact: true }).selectOption({ label: 'Bay door' })
  await connection.getByLabel('Effective from').fill('2')
  await connection.getByLabel('Effective until (optional)').fill('6')
  await connection.getByLabel('Two-way connection').uncheck()
  await connection.getByRole('button', { name: 'Save connection' }).click()
  await expect(page.getByRole('alert')).toContainText('Choose endpoints present throughout')
  await connection.getByLabel('Effective from').fill('3')
  await connection.getByRole('button', { name: 'Save connection' }).click()
  const route = layout.getByRole('listitem').filter({ hasText: 'Delivery lane' })
  await expect(route).toContainText('One way · Length unspecified')
  await page.reload()
  await expect(route).toContainText('From time 3 until time 6')
  const diagram = layout.getByRole('img', { name: 'Measured plan for Archive lane plan' })
  const ratio = () => diagram.evaluate((element) => {
    const { width, height } = element.getBoundingClientRect()
    return width / height
  })
  expect(await ratio()).toBeCloseTo(0.1, 2)
  if (process.env.CGS_E2E_CAPTURE === '1') await layout.screenshot({ path: info.outputPath('narrow-measured-layout.png') })
  await route.getByRole('button', { name: 'Loading bay · Bay door' }).click()
  await expect(route).toContainText('Archive lane · Reading room door')
  await route.getByRole('button', { name: 'Archive lane · Reading room door' }).click()
  await showTime(page, 6)
  await expect(route).toHaveCount(0)
  await layout.getByRole('button', { name: 'Edit layout' }).click()
  const later = page.getByRole('form', { name: 'Edit layout' })
  await later.getByLabel('Width (cm)').fill('160')
  await later.getByLabel('Effective from').fill('8')
  await later.getByRole('button', { name: 'Save layout' }).click()
  await showTime(page, 8)
  await expect(layout).toContainText('1.6 m × 8 m')
  expect(await ratio()).toBeCloseTo(0.2, 2)
  await layout.getByRole('button', { name: 'Edit waypoint' }).click()
  const invalid = page.getByRole('form', { name: 'Edit waypoint' })
  await invalid.getByLabel('X (cm)').fill('999')
  await invalid.getByRole('button', { name: 'Save waypoint' }).click()
  await expect(page.getByRole('alert')).toContainText('must lie within this layout')
  await invalid.getByRole('button', { name: 'Cancel' }).click()
  await expect(layout).toContainText('Reading room door 0.4 m, 1 m')
  await showTime(page, 3)
  await expect(layout).toContainText('0.8 m × 8 m')
  await expect(route).toContainText('One way')
})

test('preserves the authored unit when a world changes scales', async ({ page }) => {
  await openWiki(page)
  await createEntry(page, 'Records rate', 'Trait')
  await fact(page, 'Unit', 'records/min', { from: 0, until: 10 })
  const traitUrl = page.url()
  await createEntry(page, 'Archivist', 'Character')
  await fact(page, 'Processing speed', '5.25', { from: 0, qualifier: { label: 'Trait', entry: 'Records rate' } })
  const characterUrl = page.url()
  await page.goto(traitUrl)
  await fact(page, 'Unit', 'records/hour', { from: 10 })
  await page.goto(characterUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 10)
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('5.25 records/min')
  await page.reload()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('5.25 records/min')
})

test('reopens individual health records and applies a dated recovery atomically', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page)
  page.setDefaultTimeout(8_000)
  await createEntry(page, 'Left ankle', 'Body part')
  await createEntry(page, 'Field severity', 'Trait')
  await fact(page, 'Unit', 'marks')
  await createEntry(page, 'Inspection register', 'Source')
  await createEntry(page, 'Mottled tern', 'Organism')
  const ternUrl = page.url()
  await createEntry(page, 'Dock mechanic', 'Character')
  const mechanicUrl = page.url()
  const mechanicId = new URL(mechanicUrl).searchParams.get('entry')!
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const physical = facts.getByRole('region', { name: 'Physical traits and condition' })
  const physicalValue = (label: string) => physical.locator('dl > div')
    .filter({ has: page.locator('dt').filter({ hasText: label }) }).locator('dd')
  const health = page.getByRole('region', { name: 'Health records', exact: true })
  await fact(page, 'Overall health (%)', '81.5')
  await fact(page, 'Physical condition', 'Older strain', { qualifier: { label: 'Body part', entry: 'Left ankle' }, until: 3 })
  await fact(page, 'Part damage (%)', '20', { qualifier: { label: 'Body part', entry: 'Left ankle' }, from: 4 })
  await fact(page, 'Part functionality (%)', '70', { qualifier: { label: 'Body part', entry: 'Left ankle' }, from: 4 })

  for (const name of ['Work strain', 'Tender swelling']) {
    await page.goto(mechanicUrl)
    const navigation = page.getByRole('navigation', { name: 'Article navigation' })
    await navigation.getByRole('link', { name: 'Health records', exact: true }).click()
    await expect(page.getByLabel('View state at time', { exact: true })).toBeFocused()
    await showTime(page, 3)
    await expect(health).toBeFocused()
    await health.getByRole('button', { name: 'New health record' }).click()
    const form = page.getByRole('form', { name: 'New health record' })
    await expect(form.getByRole('combobox', { name: 'Affected individual', exact: true })).toHaveValue(mechanicId)
    await form.getByLabel('Entry name').fill(name)
    await form.getByLabel('Overview').fill('A separate case from the field assessment.')
    await form.getByRole('combobox', { name: 'Affected body part', exact: true }).selectOption({ label: 'Left ankle' })
    await form.getByLabel('Course status').selectOption('Ongoing')
    await form.getByLabel('Condition start time').fill('3')
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    if (name === 'Work strain') await fact(page, 'Severity', '4.25', {
      qualifier: { label: 'Trait', entry: 'Field severity' }, citation: 'Inspection register', from: 4,
    })
  }
  await page.getByRole('button', { name: 'New entry' }).click()
  const global = page.getByRole('form', { name: 'New entry' })
  await global.getByLabel('Entry name').fill('Flight fatigue')
  await global.getByLabel('Entry type').selectOption({ label: 'Health record' })
  await global.getByRole('combobox', { name: 'Affected individual', exact: true }).selectOption({ label: 'Dock mechanic' })
  await global.getByLabel('Condition start time').fill('4')
  await global.getByLabel('Author only').check()
  await global.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Flight fatigue', exact: true })).toBeVisible()
  const fatigueUrl = page.url()
  await showTime(page, 6)
  const subject = page.getByRole('region', { name: 'Fact history', exact: true }).getByRole('listitem')
    .filter({ hasText: 'Affected individual' })
  await subject.getByRole('button', { name: 'Correct value', exact: true }).click()
  const correction = page.getByRole('form', { name: 'Correct value', exact: true })
  await correction.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: 'Mottled tern' })
  await correction.getByRole('button', { name: 'Save correction', exact: true }).click()
  await expect(physical.getByRole('link', { name: 'Mottled tern', exact: true })).toBeVisible()
  await expect(physical).not.toContainText('Affected body part')
  expect(new URL(page.url()).searchParams.get('entry')).toBe(new URL(fatigueUrl).searchParams.get('entry'))

  await page.getByRole('button', { name: 'Record dated change', exact: true }).click()
  const datedChange = page.getByRole('form', { name: 'Record dated change', exact: true })
  const selectableFields = datedChange.getByRole('combobox', { name: 'Field', exact: true })
  await expect(selectableFields).toHaveValue('health_course')
  await expect(selectableFields.getByRole('option', { name: 'Affected individual', exact: true })).toHaveCount(0)
  await datedChange.getByLabel('Event name').fill('Premature checkup')
  await datedChange.getByLabel('Event time').fill('3')
  await datedChange.getByRole('combobox', { name: 'Value', exact: true }).selectOption('Resolved')
  await datedChange.getByRole('button', { name: 'Save dated change', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Flight fatigue starts at time 4.')
  await datedChange.getByRole('button', { name: 'Cancel', exact: true }).click()

  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Strength restored')
  await event.getByLabel('Event time').fill('8')
  await event.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Inspection register' })
  const changes = [
    ['Work strain', 'Course status', 'Resolved'],
    ['Dock mechanic', 'Part damage (%)', '105'],
    ['Dock mechanic', 'Part functionality (%)', '90'],
  ]
  for (const [index, [entry, field, value]] of changes.entries()) {
    await event.getByRole('button', { name: index ? 'Add another change' : 'Add a state change' }).click()
    const change = event.getByRole('group', { name: 'Change ' + (index + 1), exact: true })
    await change.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: entry })
    await change.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: field })
    if (field === 'Course status') await change.getByRole('combobox', { name: 'Value', exact: true }).selectOption(value)
    else {
      await change.getByLabel('Value', { exact: true }).fill(value)
      await change.getByRole('combobox', { name: 'Body part', exact: true }).selectOption({ label: 'Left ankle' })
    }
  }
  await event.getByRole('button', { name: 'Save event' }).click()
  await expect(page.getByRole('alert')).toContainText('Part damage (%) must be at most 100.')
  await event.getByRole('group', { name: 'Change 2', exact: true }).getByLabel('Value', { exact: true }).fill('5')
  await event.getByRole('button', { name: 'Save event' }).click()
  const recovery = page.getByRole('region', { name: 'World timeline' }).getByRole('article', { name: 'Strength restored' })
  await expect(recovery).toHaveCount(1)
  await expect(recovery.getByRole('link', { name: 'Inspection register', exact: true })).toBeVisible()

  await page.goto(mechanicUrl)
  await showTime(page, 2)
  await expect(physical).toContainText('Older strain')
  await expect(health).toContainText('No health records at this time.')
  await expect(health.getByRole('link')).toHaveCount(0)
  await showTime(page, 7)
  await expect(physicalValue('Part damage (%)')).toHaveText('20')
  await expect(physicalValue('Part functionality (%)')).toHaveText('70')
  await showTime(page, 8)
  await page.reload()
  await expect(physicalValue('Overall health (%)')).toHaveText('81.5')
  await expect(physicalValue('Part damage (%)')).toHaveText('5')
  await expect(physicalValue('Part functionality (%)')).toHaveText('90')
  await expect(health.getByRole('link')).toHaveText(['Tender swelling', 'Work strain'])
  if (process.env.CGS_E2E_CAPTURE === '1') await health.screenshot({ path: info.outputPath('actor-health-records.png') })
  await health.getByRole('link', { name: 'Work strain', exact: true }).click()
  const strainId = new URL(page.url()).searchParams.get('entry')
  await expect(physicalValue('Course status')).toHaveText('Resolved')
  await expect(physicalValue('Severity')).toHaveText('4.25 marks')
  await expect(page.getByRole('region', { name: 'Fact history' }).getByRole('link', { name: 'Inspection register', exact: true })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await physical.screenshot({ path: info.outputPath('health-case-at-recovery.png') })
  await showTime(page, 7)
  await expect(physicalValue('Course status')).toHaveText('Ongoing')
  expect(new URL(page.url()).searchParams.get('entry')).toBe(strainId)
  await physical.getByRole('link', { name: 'Dock mechanic', exact: true }).click()
  await showTime(page, 8)
  await health.getByRole('link', { name: 'Tender swelling', exact: true }).click()
  await expect(physicalValue('Course status')).toHaveText('Ongoing')

  await page.goto(ternUrl)
  await showTime(page, 6)
  await expect(health.getByRole('link', { name: 'Flight fatigue', exact: true })).toBeVisible()
  await showAs(page, 'Mottled tern', 6)
  await expect(page.getByRole('heading', { name: 'Mottled tern', exact: true })).toBeVisible()
  await expect(health).toHaveCount(0)
  const restricted = new URL(fatigueUrl)
  restricted.searchParams.set('view_as', new URL(page.url()).searchParams.get('view_as')!)
  restricted.searchParams.set('at', '6')
  await page.goto(restricted.href)
  await expect(page.getByRole('heading', { name: 'Flight fatigue', exact: true })).toHaveCount(0)
  await expect(page.getByRole('status')).toContainText('That article is unavailable in this character’s viewpoint.')
})

test('inspects inherited defaults and applies a dated override to one actor', async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page)
  await createEntry(page, 'Inspection score', 'Trait')
  await fact(page, 'Unit', 'points')
  await createEntry(page, 'Certified apprentice', 'Role or title')
  await createEntry(page, 'Day surveyor', 'Class')
  await fact(page, 'Power rating default', '2.25', { qualifier: { label: 'Trait', entry: 'Inspection score' } })
  await createEntry(page, 'Night surveyor', 'Class')
  await fact(page, 'Power rating default', '5.75', { qualifier: { label: 'Trait', entry: 'Inspection score' } })
  const navigation = page.getByRole('navigation', { name: 'Wiki sections' })
  await navigation.getByRole('link', { name: 'Definitions', exact: true }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Class' })
  await definition.getByLabel('Entry name').fill('Port surveyor')
  await definition.getByText('Linked entries', { exact: true }).click()
  await definition.getByRole('group', { name: 'Parent definitions' }).getByRole('checkbox', { name: 'Day surveyor' }).check()
  await definition.getByLabel('Initial facts start at time').fill('0')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Port surveyor' })).toBeVisible()
  await fact(page, 'Parent definition', 'Night surveyor', { reference: true, from: 4 })

  await createEntry(page, 'Rae', 'Character')
  await fact(page, 'Class', 'Port surveyor', { reference: true })
  await fact(page, 'Registered rating', 'Certified apprentice', { reference: true })
  const actorUrl = page.url()
  await createEntry(page, 'Kite', 'Organism')
  await fact(page, 'Class', 'Port surveyor', { reference: true })
  const otherUrl = page.url()
  await page.goto(actorUrl)
  await showTime(page, 3)
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const physical = facts.getByRole('region', { name: 'Physical traits and condition' })
  await expect(physical).toContainText('Power rating default')
  await expect(physical).toContainText('2.25 points')
  await showTime(page, 4)
  const contributing = physical.getByRole('list', { name: 'Contributing defaults' })
  await expect(contributing.getByRole('listitem').filter({ hasText: 'Day surveyor' })).toContainText('2.25 points')
  await expect(contributing.getByRole('listitem').filter({ hasText: 'Night surveyor' })).toContainText('5.75 points')
  if (process.env.CGS_E2E_CAPTURE === '1') await physical.screenshot({ path: info.outputPath('inherited-rating-conflict.png') })
  await contributing.getByRole('link', { name: 'Night surveyor' }).click()
  await expect(page.getByRole('heading', { name: 'Night surveyor', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('at')).toBe('4')
  await page.goBack()
  await physical.getByRole('button', { name: 'Record override' }).click()
  const override = page.getByRole('form', { name: 'Record fact' })
  await expect(override.getByRole('combobox', { name: 'Field', exact: true })).toHaveValue('actual_rating')
  await expect(override.getByRole('combobox', { name: 'Trait', exact: true }).locator('option:checked')).toHaveText('Inspection score')
  await expect(override.getByLabel('Effective from')).toHaveValue('4')
  await override.getByLabel('Value', { exact: true }).fill('3.5')
  await override.getByRole('button', { name: 'Save fact' }).click()
  await expect(physical).toContainText('Actual rating')
  await page.reload()
  await expect(physical).toContainText('3.5 points')
  await expect(facts.getByRole('link', { name: 'Certified apprentice' })).toBeVisible()
  await page.goto(otherUrl)
  await showTime(page, 4)
  await expect(physical).toContainText('Conflicting inherited values')
  await expect(contributing.getByRole('listitem')).toHaveCount(2)
})

test('keeps a species default, average, weighted population and typical items separate', async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page)
  await createEntry(page, 'Swimming pace', 'Trait')
  await fact(page, 'Unit', 'm/s')
  await createEntry(page, 'Paddling force', 'Trait')
  await fact(page, 'Unit', 'points')
  await createEntry(page, 'Attention', 'Trait')
  await createEntry(page, 'Current reading', 'Ability')
  await createEntry(page, 'Webbed foot', 'Body part')
  await createEntry(page, 'Paddling', 'Body function')
  await createEntry(page, 'Wetland census', 'Source')
  await createEntry(page, 'Work satchel', 'Item')
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Organisms & species' }).click()
  await page.getByRole('button', { name: 'New species' }).click()
  const species = page.getByRole('form', { name: 'New species' })
  await species.getByLabel('Entry name').fill('Estuary walkers')
  await species.getByLabel('Height (cm)', { exact: true }).fill('165')
  await species.getByLabel('Width (cm)', { exact: true }).fill('26.5')
  await species.getByLabel('Length (cm)', { exact: true }).fill('172.5')
  await species.getByLabel('Mass (kg)', { exact: true }).fill('55.25')
  await species.getByText('Linked entries', { exact: true }).click()
  await species.getByRole('group', { name: 'Typical item' }).getByRole('checkbox', { name: 'Work satchel' }).check()
  await species.getByLabel('Initial facts start at time').fill('0')
  await species.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Estuary walkers', exact: true })).toBeVisible()
  const speciesUrl = page.url()
  const speciesId = new URL(speciesUrl).searchParams.get('entry')!
  const scale = { label: 'Trait', entry: 'Swimming pace' }
  const powerScale = { label: 'Trait', entry: 'Paddling force' }
  await fact(page, 'Physical measurement', '2.75', { qualifier: scale })
  await fact(page, 'Average physical measurement', '2.5', { qualifier: scale })
  await fact(page, 'Average power rating', '12.5', { qualifier: powerScale, citation: 'Wetland census', from: 2 })
  await fact(page, 'Typical personality', 'Notices subtle changes', {
    qualifier: { label: 'Trait', entry: 'Attention' }, citation: 'Wetland census', from: 2,
  })
  await fact(page, 'Typical ability', 'Current reading', { reference: true, from: 2 })
  await fact(page, 'Body part', 'Webbed foot', { reference: true })
  await fact(page, 'Body function', 'Paddling', { reference: true })
  await fact(page, 'Typical item population share (0–1)', '0.75', { qualifier: { label: 'Item', entry: 'Work satchel' } })

  for (const [field, trait, lower, upper, from] of [
    ['Physical measurement distribution', 'Swimming pace', '2', '4', '0'],
    ['Power rating distribution', 'Paddling force', '10', '20', '2'],
  ]) {
    await page.getByRole('button', { name: 'Record fact', exact: true }).click()
    const distribution = page.getByRole('form', { name: 'Record fact' })
    await distribution.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: field })
    await distribution.getByRole('combobox', { name: 'Trait', exact: true }).selectOption({ label: trait })
    await distribution.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Wetland census' })
    await distribution.getByLabel('Outcome 1').fill(lower)
    await distribution.getByLabel('Weight 1').fill('3')
    await distribution.getByRole('button', { name: 'Add outcome' }).click()
    await distribution.getByRole('textbox', { name: 'Outcome 2', exact: true }).fill(upper)
    await distribution.getByLabel('Weight 2').fill('1')
    await distribution.getByLabel('Effective from').fill(from)
    await distribution.getByRole('button', { name: 'Save fact' }).click()
    await expect(distribution).toHaveCount(0)
  }
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const population = facts.getByRole('region', { name: 'Species population' })
  await expect(population).toContainText('2 × 3, 4 × 1 m/s')
  await showTime(page, 2)
  await page.reload()
  await expect(population).toContainText('2.5 m/s')
  await expect(population).toContainText('0.75')
  await expect(population).toContainText('12.5 points')
  await expect(population).toContainText('10 × 3, 20 × 1 points')
  await expect(population).toContainText('Notices subtle changes')
  await expect(population.getByRole('link', { name: 'Current reading', exact: true })).toBeVisible()
  await expect(facts.getByRole('region', { name: 'Physical traits and condition' })).toContainText('2.75 m/s')
  const stored = (await readWiki(page, '/entries/' + speciesId, { at: 2 })).article!.assertions!
  expect(stored).toEqual(expect.arrayContaining([
    expect.objectContaining({ field: 'width_cm', value: '26.5' }),
    expect.objectContaining({ field: 'length_cm', value: '172.5' }),
    expect.objectContaining({ field: 'mass_kg', value: '55.25' }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2 }), field: 'power_average', value: '12.5', unit: 'points', citation_id: expect.any(String) }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2 }), field: 'power_distribution', unit: 'points', citation_id: expect.any(String) }),
  ]))
  const powerDistribution = stored.find(row => row.field === 'power_distribution')!
  expect(JSON.parse(String(powerDistribution.value))).toEqual([{ value: '10', weight: '3' }, { value: '20', weight: '1' }])
  if (process.env.CGS_E2E_CAPTURE === '1') await population.screenshot({ path: info.outputPath('species-population.png') })
  await population.getByRole('link', { name: 'Work satchel', exact: true }).first().click()
  await expect(page.getByRole('heading', { name: 'Work satchel', exact: true })).toBeVisible()
  await showTime(page, 0)
  await expect(page.getByRole('region', { name: 'Typical for these definitions' }).getByRole('link', { name: 'Estuary walkers' })).toBeVisible()

  for (const animal of ['North walker', 'South walker']) {
    await createEntry(page, animal, 'Organism')
    await fact(page, 'Species', 'Estuary walkers', { reference: true })
    const physical = facts.getByRole('region', { name: 'Physical traits and condition' })
    await expect(physical).toContainText('2.75 m/s')
    for (const dimension of ['165', '26.5', '172.5', '55.25']) await expect(physical).toContainText(dimension)
    await expect(physical.getByRole('link', { name: 'Webbed foot', exact: true })).toBeVisible()
    if (animal === 'North walker') {
      await fact(page, 'Physical measurement', '3.25', { qualifier: scale, citation: 'Wetland census', from: 3 })
      await showTime(page, 2)
      await expect(physical).toContainText('2.75 m/s')
      await showTime(page, 3)
      await page.reload()
      await expect(physical).toContainText('3.25 m/s')
    } else {
      await showTime(page, 3)
      await expect(physical).toContainText('2.75 m/s')
      await expect(physical).not.toContainText('3.25 m/s')
    }
  }
  await page.goto(speciesUrl)
  await showTime(page, 2)
  await expect(population).toContainText('2.5 m/s')
  await facts.getByRole('link', { name: 'Paddling', exact: true }).click()
  await showTime(page, 2)
  await expect(page.getByRole('region', { name: 'Performs this function', exact: true })
    .getByRole('link', { name: 'Estuary walkers', exact: true })).toBeVisible()
})

test('reads ordered goals and follows a job into its declared authority', async ({ page }) => {
  test.setTimeout(70_000)
  await openWiki(page)
  await createEntry(page, 'Survey the basin', 'Goal')
  const goalUrl = page.url()
  for (const [name, order] of [['Archive the survey', '2'], ['Verify the boundary', '1']]) {
    await createEntry(page, name, 'Goal milestone')
    await fact(page, 'Goal', 'Survey the basin', { reference: true })
    await fact(page, 'Order within goal', order)
  }
  await page.goto(goalUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 0)
  await expect(page.getByRole('region', { name: 'Milestones', exact: true }).getByRole('link')).toHaveText([
    'Verify the boundary', 'Archive the survey',
  ])
  await page.getByRole('region', { name: 'Milestones', exact: true }).getByRole('link', { name: 'Archive the survey' }).click()
  const position = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'Order within goal' })
  await position.getByRole('button', { name: 'Correct value' }).click()
  const correction = page.getByRole('form', { name: /correct/i })
  await correction.getByLabel('Value', { exact: true }).fill('1')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(correction).toHaveCount(0)
  await page.goto(goalUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 0)
  await expect(page.getByRole('region', { name: 'Milestones', exact: true })
    .getByText('Position 1 · Shared with another entry', { exact: false })).toHaveCount(2)
  await createEntry(page, 'Survey coordinator', 'Role or title')
  await fact(page, 'Duty or expectation', 'Review survey records')
  await fact(page, 'Declared authority', 'Approve survey routes')
  await createEntry(page, 'Technician', 'Character')
  await fact(page, 'Job', 'Survey coordinator', { reference: true })
  await page.getByRole('region', { name: 'Facts at the selected time' }).getByRole('link', { name: 'Survey coordinator', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('Approve survey routes')
})

test('distinguishes professions, offices, titles, membership and status at authored dates', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Survey board', 'Group')
  await createEntry(page, 'Field assessment', 'Requirement')
  await createEntry(page, 'Inspect records', 'Skill')
  await createEntry(page, 'Survey credits', 'Resource')
  await fact(page, 'Unit', 'credits')
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  const infobox = page.getByRole('complementary', { name: 'Article facts' })
  const careerRecords = [
    ['Survey specialist', 'Profession', '0'], ['Survey coordinator', 'Office', '2'],
  ]
  for (const [name, type, time] of careerRecords) {
    await sections.getByRole('link', { name: 'Definitions', exact: true }).click()
    await page.getByRole('button', { name: 'New role or title' }).click()
    const form = page.getByRole('form', { name: 'New role or title' })
    await form.getByLabel('Entry name').fill(name)
    await form.getByLabel('Definition type').selectOption({ label: type })
    await form.getByRole('combobox', { name: 'Issuing authority', exact: true }).selectOption({ label: 'Survey board' })
    await form.getByLabel('Duty or expectation').fill('Review survey reports')
    if (type === 'Office') {
      await form.getByText('Linked entries', { exact: true }).click()
      await form.getByRole('group', { name: 'Parent role or title' }).getByRole('checkbox', { name: 'Survey specialist' }).check()
      await form.getByRole('group', { name: 'Where authority applies' }).getByRole('checkbox', { name: 'Survey board' }).check()
    }
    await form.getByLabel('Initial facts start at time').fill(time)
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  await fact(page, 'Declared reward', '3', { qualifier: { label: 'Resource', entry: 'Survey credits' }, from: 2 })
  await fact(page, 'Declared authority', 'Approve site inspections', { from: 2 })
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts).toContainText('3 credits')
  await expect(facts).toContainText('Approve site inspections')
  await facts.getByRole('link', { name: 'Survey specialist', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Subordinate definitions' }).getByRole('link', { name: 'Survey coordinator' })).toBeVisible()

  await createEntry(page, 'Council member', 'Role or title')
  await fact(page, 'Definition type', 'Title', { choice: true })
  await sections.getByRole('link', { name: 'Definitions', exact: true }).click()
  await page.getByRole('button', { name: 'New status definition' }).click()
  const condition = page.getByRole('form', { name: 'New status definition' })
  await condition.getByLabel('Entry name').fill('Survey qualified')
  await condition.getByRole('combobox', { name: 'Issuing authority', exact: true }).selectOption({ label: 'Survey board' })
  await condition.getByLabel('Typical duration (world time units)').fill('6')
  await condition.getByLabel('Limitation').fill('Supervised work only')
  await condition.getByText('Linked entries', { exact: true }).click()
  await condition.getByRole('group', { name: 'Requirement to maintain' }).getByRole('checkbox', { name: 'Field assessment' }).check()
  await condition.getByRole('group', { name: 'Declared capability' }).getByRole('checkbox', { name: 'Inspect records' }).check()
  await condition.getByLabel('Initial facts start at time').fill('0')
  await condition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Survey qualified' })).toBeVisible()
  await createEntry(page, 'Review pending', 'Status definition')
  await createEntry(page, 'Lee', 'Character')
  const board = { label: 'In group (optional)', entry: 'Survey board' }
  await fact(page, 'Membership', 'Survey board', { reference: true, from: 0 })
  await fact(page, 'Job', 'Survey specialist', { reference: true, qualifier: board, from: 1, until: 10 })
  await fact(page, 'Assigned role', 'Survey coordinator', { reference: true, qualifier: board, from: 2, until: 12 })
  await fact(page, 'Title', 'Council member', { reference: true, qualifier: board, from: 3, until: 8 })
  await fact(page, 'Status', 'On shift', { from: 0 })
  await fact(page, 'Status definition', 'Survey qualified', { reference: true, from: 3, until: 6 })
  await fact(page, 'Status definition', 'Review pending', { reference: true, from: 6 })
  await showTime(page, 4)
  for (const name of ['Survey specialist', 'Survey coordinator', 'Council member', 'Survey qualified']) {
    await expect(facts.getByRole('link', { name, exact: true })).toBeVisible()
  }
  const actorUrl = page.url()
  await facts.getByRole('link', { name: 'Survey qualified', exact: true }).click()
  await expect(facts).toContainText('Supervised work only')
  await expect(facts.getByRole('link', { name: 'Inspect records' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Field assessment' })).toBeVisible()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'Overview' }).click()
  await expect(infobox).toContainText('Typical duration (world time units)')
  await expect(infobox).toContainText('6')
  if (process.env.CGS_E2E_CAPTURE === '1') await infobox.screenshot({ path: info.outputPath('status-profile.png') })

  await page.goto(actorUrl)
  await showTime(page, 9)
  await page.reload()
  await expect(facts.getByRole('link', { name: 'Review pending', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Council member', exact: true })).toHaveCount(0)
  await expect(facts.getByRole('link', { name: 'Survey specialist', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Survey coordinator', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Survey board', exact: true }).first()).toBeVisible()
  await expect(facts).toContainText('On shift')
})

test('reopens a Source with independent authorship, custody and recording date', async ({ page }, info) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Natalia', 'Character')
  await createEntry(page, 'Council clerk', 'Character')
  await createEntry(page, 'Archive room', 'Place')
  const archiveUrl = page.url()
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Sources', exact: true }).click()
  await page.getByRole('button', { name: 'New source' }).click()
  const form = page.getByRole('form', { name: 'New source' })
  await form.getByLabel('Entry name').fill('Council interview')
  await form.getByRole('combobox', { name: 'Medium', exact: true }).selectOption({ label: 'Recording' })
  await form.getByLabel('Created or recorded at time').fill('2')
  await form.getByRole('combobox', { name: 'Creator or reporter', exact: true }).selectOption({ label: 'Council clerk' })
  await form.getByRole('combobox', { name: 'Custodian', exact: true }).selectOption({ label: 'Archive room' })
  await form.getByRole('combobox', { name: 'Recorded person', exact: true }).selectOption({ label: 'Natalia' })
  await form.getByLabel('Locator').fill('Archive shelf 8, track 4')
  await form.getByLabel('Excerpt').fill('The meeting was moved to the next week.')
  await form.getByLabel('Initial facts start at time').fill('4')
  await form.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Council interview' })).toBeVisible()
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await showTime(page, 3)
  await expect(facts.getByRole('link', { name: 'Council clerk', exact: true })).toHaveCount(0)
  await showTime(page, 4)
  await expect(facts).toContainText('The meeting was moved to the next week.')

  await page.goto(archiveUrl)
  await showTime(page, 4)
  await page.getByRole('region', { name: 'Sources held', exact: true }).getByRole('link', { name: 'Council interview' }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'Overview' }).click()
  await page.reload()
  const profile = page.getByRole('complementary', { name: 'Article facts' })
  await expect(profile).toContainText('Recording')
  await expect(profile).toContainText('Archive shelf 8, track 4')
  for (const name of ['Council clerk', 'Archive room', 'Natalia']) {
    await expect(profile.getByRole('link', { name, exact: true })).toBeVisible()
  }
  if (process.env.CGS_E2E_CAPTURE === '1') await profile.screenshot({ path: info.outputPath('source-profile.png') })
  await profile.getByRole('link', { name: 'Archive room', exact: true }).click()
  await fact(page, 'Status', 'Collection recorded', { from: 4, citation: 'Council interview' })
  await page.getByRole('region', { name: 'Fact history' }).getByRole('link', { name: 'Council interview' }).click()
  await expect(profile).toContainText('Archive shelf 8, track 4')
  for (const [medium, name, locator] of [
    ['Document', 'Council minutes', 'Archive shelf 2, folio 3'],
    ['Artifact', 'Council seal', 'Cabinet 1, tray north'],
    ['Person', 'Natalia testimony', 'North entrance interview'],
  ]) {
    await menu.getByRole('link', { name: 'Sources', exact: true }).click()
    await page.getByRole('button', { name: 'New source' }).click()
    await form.getByLabel('Entry name').fill(name)
    await form.getByRole('combobox', { name: 'Medium', exact: true }).selectOption({ label: medium })
    await form.getByRole('combobox', { name: 'Recorded person', exact: true }).selectOption({ label: 'Natalia' })
    await form.getByLabel('Locator').fill(locator)
    await form.getByLabel('Initial facts start at time').fill('4')
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'Overview' }).click()
    await page.reload()
    await expect(profile.getByText(medium, { exact: true })).toBeVisible()
    await expect(profile).toContainText(locator)
    await expect(profile.getByRole('link', { name: 'Natalia', exact: true })).toBeVisible()
    const id = new URL(page.url()).searchParams.get('entry')!
    const source = (await readWiki(page, '/entries/' + id, { at: 4 })).article!
    expect(source.assertions).toEqual(expect.arrayContaining([
      expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 4 }), field: 'source_medium', value: medium, }),
      expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 4 }), field: 'source_locator', value: locator, }),
    ]))
  }
})

test('reopens a shared subgoal with its own position in each plan', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Prepare atlas', 'Goal')
  const atlas = page.url()
  await createEntry(page, 'Archive survey', 'Goal')
  const archive = page.url()
  await createEntry(page, 'Collect deposits', 'Goal')
  await fact(page, 'Parent goal', 'Archive survey', { reference: true })
  await fact(page, 'Order within the plan', '2')
  await createEntry(page, 'Verify elevations', 'Goal')
  const subgoalId = new URL(page.url()).searchParams.get('entry')
  await fact(page, 'Parent goal', 'Prepare atlas', { reference: true })
  await fact(page, 'Order within the plan', '7')
  await fact(page, 'Additional parent goal', 'Archive survey', { reference: true, from: 3 })
  await fact(page, 'Position within another goal', '3', { from: 3, until: 6, qualifier: { label: 'Goal', entry: 'Archive survey' } })
  await fact(page, 'Position within another goal', '1', { from: 6, qualifier: { label: 'Goal', entry: 'Archive survey' } })
  const subgoals = page.getByRole('region', { name: 'Subgoals', exact: true })

  await page.goto(archive)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 2)
  await expect(subgoals.getByRole('link')).toHaveText(['Collect deposits'])
  await showTime(page, 3)
  await expect(subgoals.getByRole('link')).toHaveText(['Collect deposits', 'Verify elevations'])
  await showTime(page, 6)
  await expect(subgoals.getByRole('link')).toHaveText(['Verify elevations', 'Collect deposits'])
  await expect(subgoals.getByRole('listitem').filter({ hasText: 'Verify elevations' }))
    .toContainText('Position 1 · Linked from time 3')
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await subgoals.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('shared-subgoals.png') })
  }
  await subgoals.getByRole('link', { name: 'Verify elevations', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Verify elevations', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(subgoalId)

  await page.goto(atlas)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 6)
  await expect(subgoals).toContainText('Position 7')
  await subgoals.getByRole('link', { name: 'Verify elevations', exact: true }).click()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Verify elevations', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(subgoalId)
})

test('follows a goal motivation to a stored actor value and preference', async ({ page }) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Harbor custodian', 'Character')
  const actorUrl = page.url()
  await createEntry(page, 'Dusk pier', 'Place')
  await createEntry(page, 'Nesting survey', 'Source')
  const sourceId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Quiet', 'Value')
  await createEntry(page, 'Leave the nesting site undisturbed', 'Preference')
  await fact(page, 'Preference holder', 'Harbor custodian', { reference: true, from: 2 })
  await fact(page, 'Avoided entry', 'Dusk pier', { reference: true, from: 2 })
  await createEntry(page, 'Guard the nesting site', 'Motivation')
  const motivationId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Motivating value', 'Quiet', { reference: true, from: 2, citation: 'Nesting survey' })
  await fact(page, 'Motivating preference', 'Leave the nesting site undisturbed', { reference: true, from: 2, citation: 'Nesting survey' })
  await fact(page, 'Subject of the motivation', 'Dusk pier', { reference: true, from: 2, citation: 'Nesting survey' })
  await createEntry(page, 'Maintain the sanctuary', 'Goal')
  const goalUrl = page.url()
  const goalId = new URL(goalUrl).searchParams.get('entry')!
  await fact(page, 'Goal owner', 'Harbor custodian', { reference: true, from: 2 })
  await fact(page, 'Motivation', 'Guard the nesting site', { reference: true, from: 2, until: 6, citation: 'Nesting survey' })
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await facts.getByRole('link', { name: 'Guard the nesting site', exact: true }).click()
  await page.reload()
  await expect(facts.getByRole('link', { name: 'Quiet', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Dusk pier', exact: true })).toBeVisible()
  const history = page.getByRole('region', { name: 'Fact history' })
  await expect(history.getByRole('listitem').filter({ hasText: 'Subject of the motivation' })
    .getByRole('link', { name: 'Nesting survey', exact: true })).toBeVisible()
  const records = (await readWiki(page, '/entries/' + motivationId, { at: 2 })).article!.assertions!
  for (const field of ['motivation_value', 'motivation_preference', 'motivation_subject']) {
    expect(records).toContainEqual(expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2 }), field, citation_id: sourceId, }))
  }
  await facts.getByRole('link', { name: 'Leave the nesting site undisturbed', exact: true }).click()
  await expect(facts.getByRole('link', { name: 'Dusk pier', exact: true })).toBeVisible()
  await facts.getByRole('link', { name: 'Harbor custodian', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(new URL(actorUrl).searchParams.get('entry'))
  await fact(page, 'Held value', 'Quiet', { reference: true, from: 2 })
  const preferences = page.getByRole('region', { name: 'Preferences', exact: true })
  await expect(preferences.getByRole('link', { name: 'Leave the nesting site undisturbed' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Quiet', exact: true })).toBeVisible()
  await page.goto(goalUrl)
  await showTime(page, 6)
  await expect(facts.getByRole('link', { name: 'Guard the nesting site', exact: true })).toHaveCount(0)
  expect((await readWiki(page, '/entries/' + goalId, { at: 6 })).article!.assertions).toContainEqual(
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2, until_tick: 6 }), field: 'goal_motivation', value: motivationId, citation_id: sourceId }),
  )
})

test('reopens independent mental state, resource balances and a sourced goal priority', async ({ page }) => {
  test.setTimeout(90_000)
  await openWiki(page, 'Marsh survey office')
  await createEntry(page, 'Survey diary', 'Source')
  const diaryId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Composure', 'Trait')
  await createEntry(page, 'Observation', 'Mental process')
  await createEntry(page, 'Field recording', 'Skill')
  for (const [name, unit] of [['Energy reserve', 'joules'], ['Stamina reserve', 'points'], ['Survey credit', 'credits']]) {
    await createEntry(page, name, 'Resource')
    await fact(page, 'Unit', unit)
  }
  await createEntry(page, 'Field surveyor', 'Character')
  const actorId = new URL(page.url()).searchParams.get('entry')!
  const citation = 'Survey diary'
  await fact(page, 'Personality trait', 'Patient under pressure', {
    qualifier: { label: 'Trait', entry: 'Composure' }, from: 1, citation,
  })
  await fact(page, 'Emotional state', 'Apprehensive', { from: 1, until: 5, citation })
  await fact(page, 'Emotional state', 'Relieved', { from: 5, citation })
  await fact(page, 'Mood', 'Quietly optimistic', { from: 1, citation })
  await fact(page, 'Mental state', 'Alert and focused', { from: 1, citation })
  await fact(page, 'Mental process', 'Observation', { reference: true, from: 1, citation })
  await fact(page, 'Skill', 'Field recording', { reference: true, from: 1, citation })
  for (const [resource, value, from, until] of [
    ['Energy reserve', '150.5', 1, undefined],
    ['Stamina reserve', '8', 1, 5],
    ['Stamina reserve', '5', 5, undefined],
    ['Survey credit', '20.75', 1, undefined],
  ] as const) {
    await fact(page, 'Resource amount', value, { qualifier: { label: 'Resource', entry: resource }, from, until, citation })
  }
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const mind = facts.getByRole('region', { name: 'Mind and goals', exact: true })
  const resources = facts.getByRole('region', { name: 'Resources and inventory', exact: true })
  await showTime(page, 4)
  await expect(mind).toContainText('Apprehensive')
  await expect(resources).toContainText('8 points')
  await showTime(page, 5)
  await page.reload()
  for (const value of ['Patient under pressure', 'Relieved', 'Quietly optimistic', 'Alert and focused']) {
    await expect(mind).toContainText(value)
  }
  await expect(mind).not.toContainText('Apprehensive')
  for (const value of ['Observation', 'Field recording']) await expect(mind.getByRole('link', { name: value, exact: true })).toBeVisible()
  for (const amount of ['150.5 joules', '5 points', '20.75 credits']) await expect(resources).toContainText(amount)

  const saved = (await readWiki(page, '/entries/' + actorId, { at: 5 })).article!.assertions!
  expect(saved.filter(record => record.field === 'mood')).toMatchObject([
    { declared_interval: expect.objectContaining({ from_tick: 1, until_tick: 5 }), value: 'Apprehensive', citation_id: diaryId },
    { declared_interval: expect.objectContaining({ from_tick: 5, until_tick: null }), value: 'Relieved', citation_id: diaryId },
  ])
  expect(saved.filter(record => record.field === 'resource_amount')).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1 }), value: '150.5', unit: 'joules', citation_id: diaryId }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1, until_tick: 5 }), value: '8', unit: 'points', citation_id: diaryId }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5 }), value: '5', unit: 'points', citation_id: diaryId }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1 }), value: '20.75', unit: 'credits', citation_id: diaryId }),
  ]))
  await createEntry(page, 'Finish the marsh survey', 'Goal')
  const goalId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Goal owner', 'Field surveyor', { reference: true, from: 2 })
  await fact(page, 'Priority', '4', { from: 2, until: 5, citation })
  await fact(page, 'Priority', '8', { from: 5, citation })
  await facts.getByRole('link', { name: 'Field surveyor', exact: true }).click()
  await showTime(page, 5)
  await page.getByRole('region', { name: 'Goals', exact: true }).getByRole('link', { name: 'Finish the marsh survey', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(goalId)
  await expect(facts.getByRole('region', { name: 'Mind and goals', exact: true })).toContainText('8')
  const priority = (await readWiki(page, '/entries/' + goalId, { at: 5 })).article!.assertions!.filter(record => record.field === 'priority')
  expect(priority).toMatchObject([
    { declared_interval: expect.objectContaining({ from_tick: 2, until_tick: 5 }), value: 4, citation_id: diaryId },
    { declared_interval: expect.objectContaining({ from_tick: 5, until_tick: null }), value: 8, citation_id: diaryId },
  ])
})

test('reopens ordered method steps and their timeline evidence from both directions', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'Verify the account', 'Requirement')
  await createEntry(page, 'Compare sources', 'Method')
  const methodUrl = page.url()
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  for (const [name, position, date] of [['Archive notes', '2', '2'], ['Verify the date', '1', '5']]) {
    await nav.getByRole('link', { name: 'Definitions', exact: true }).click()
    await page.getByRole('button', { name: 'New definition', exact: true }).click()
    const form = page.getByRole('form', { name: 'New definition' })
    await form.getByLabel('Entry type').selectOption({ label: 'Method step' })
    await form.getByLabel('Entry name').fill(name)
    await form.getByRole('combobox', { name: 'Method', exact: true }).selectOption({ label: 'Compare sources' })
    await form.getByLabel('Position within the method').fill(position)
    await form.getByLabel('Initial facts start at time').fill(date)
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  await page.goto(methodUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 4)
  const steps = page.getByRole('region', { name: 'Steps', exact: true })
  await expect(steps.getByRole('link')).toHaveText(['Archive notes'])
  await showTime(page, 5)
  await expect(steps.getByRole('link')).toHaveText(['Verify the date', 'Archive notes'])
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await steps.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('method-steps.png') })
  }

  await createEntry(page, 'Interview a witness', 'Method')
  await createEntry(page, 'Confirm the address', 'Requirement')
  await nav.getByRole('link', { name: 'Definitions', exact: true }).click()
  await openEntry(page, 'Verify the account', 'Requirement')
  await fact(page, 'Alternative method', 'Compare sources', { reference: true, from: 2 })
  await fact(page, 'Alternative method', 'Interview a witness', { reference: true, from: 3 })
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await showTime(page, 2)
  await expect(facts.getByRole('link', { name: 'Interview a witness' })).toHaveCount(0)
  await showTime(page, 3)
  await expect(facts.getByRole('link', { name: 'Compare sources' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Interview a witness' })).toBeVisible()
  await createEntry(page, 'File the account', 'Goal')
  await fact(page, 'Requirement', 'Verify the account', { reference: true })
  await fact(page, 'Requirement', 'Confirm the address', { reference: true })
  await fact(page, 'Requirements needed', 'All listed', { choice: true, until: 6 })
  await fact(page, 'Requirements needed', 'Any listed', { choice: true, from: 6 })
  await showTime(page, 5)
  await expect(facts).toContainText('All listed')
  await showTime(page, 6)
  await page.reload()
  await expect(facts).toContainText('Any listed')
  await expect(facts.getByRole('link', { name: 'Confirm the address' })).toBeVisible()

  await nav.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Logbook corroborated')
  await event.getByLabel('Event time').fill('8')
  await event.getByText('Cause, purpose, and context', { exact: true }).click()
  const evidence = event.getByRole('group', { name: 'Fulfillment evidence' })
  await evidence.getByRole('checkbox', { name: 'Verify the account', exact: true }).check()
  await evidence.getByRole('checkbox', { name: 'Verify the date', exact: true }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const occurrence = page.getByRole('article', { name: 'Logbook corroborated', exact: true })
  await expect(occurrence.getByRole('region', { name: 'State changes' })).toHaveCount(0)
  await occurrence.getByRole('link', { name: 'Verify the date', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Verify the date', exact: true })).toBeVisible()
  await expect(occurrence).toBeVisible()
  await page.reload()
  await occurrence.getByRole('button', { name: 'View in world timeline' }).click()
  await expect(occurrence.getByRole('link', { name: 'Verify the account', exact: true })).toBeVisible()
})

test('authors a scoped causal account from typed beliefs and reloads its terms', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Investigator', 'Character')
  const actorUrl = page.url()
  await createEntry(page, 'Harbor signal', 'Item')
  await fact(page, 'Status', 'Operational')
  await discover(page, 'Investigator', 1)
  await createEntry(page, 'Dispatch register', 'Source')
  await discover(page, 'Investigator', 5)

  await page.goto(actorUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 4)
  const beliefs = page.getByRole('region', { name: 'Beliefs', exact: true })
  for (const value of ['Unpowered', 'Signal dimmed', 'Signal missed']) {
    await beliefs.getByRole('button', { name: 'Record belief', exact: true }).click()
    const belief = page.getByRole('form', { name: 'Record belief', exact: true })
    await belief.getByRole('combobox', { name: 'Subject', exact: true }).selectOption({ label: 'Harbor signal' })
    await belief.getByLabel('Value', { exact: true }).fill(value)
    await belief.getByLabel('Effective from').fill('2')
    await belief.getByRole('button', { name: 'Save belief' }).click()
    await expect(beliefs).toContainText(value)
  }
  const accounts = page.getByRole('region', { name: 'Causal accounts', exact: true })
  await accounts.getByRole('button', { name: 'Record causal account' }).click()
  const form = page.getByRole('form', { name: 'Record causal account' })
  await form.getByLabel('Account title').fill('Loss of illumination')
  await form.getByLabel('Applicability').fill('When the backup power is unavailable.')
  await form.getByLabel('Held until time (optional)').fill('8')
  await form.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Dispatch register' })
  for (const [role, value] of [['cause', 'Unpowered'], ['intermediary', 'Signal dimmed'], ['outcome', 'Signal missed']]) {
    await form.getByRole('combobox', { name: 'Phase', exact: true }).selectOption(role)
    await form.getByRole('combobox', { name: 'Belief', exact: true }).selectOption({
      label: 'Harbor signal · Status · ' + value + ' · from time 2',
    })
    await form.getByRole('button', { name: 'Add belief' }).click()
  }
  await form.getByRole('button', { name: 'Save causal account' }).click()
  const account = accounts.getByRole('article', { name: 'Loss of illumination' })
  await expect(account.getByRole('listitem')).toHaveText([/Cause.*Unpowered/, /Intermediary.*Signal dimmed/, /Outcome.*Signal missed/])
  await page.reload()
  await expect(account.getByRole('link', { name: 'Dispatch register' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await account.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('causal-account.png') })
  }
  await showAs(page, 'Investigator', 4)
  await expect(account).toHaveCount(0)
  await showAs(page, 'Investigator', 5)
  await expect(account).toContainText('Signal missed')
  await expect(account.getByRole('button', { name: 'Correct causal account' })).toHaveCount(0)
  await showAs(page, 'Investigator', 8)
  await expect(account).toHaveCount(0)
})

test('reopens the same anatomical parts and functions and separate authored weight', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Forelimb', 'Body part')
  const limbUrl = page.url()
  await createEntry(page, 'Grasping', 'Body function')
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Definitions' }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Body part' })
  await definition.getByLabel('Entry name').fill('Grasping fingers')
  await definition.getByText('Linked entries', { exact: true }).click()
  await definition.getByRole('group', { name: 'Enclosing body part' }).getByRole('checkbox', { name: 'Forelimb' }).check()
  await definition.getByRole('group', { name: 'Body function' }).getByRole('checkbox', { name: 'Grasping' }).check()
  await definition.getByLabel('Initial facts start at time').fill('2')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Grasping fingers', exact: true })).toBeVisible()
  await page.goto(limbUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 2)
  const parts = page.getByRole('region', { name: 'Constituent body parts' })
  await parts.getByRole('link', { name: 'Grasping fingers', exact: true }).click()
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await facts.getByRole('link', { name: 'Grasping', exact: true }).click()
  const functions = page.getByRole('region', { name: 'Performs this function' })
  await expect(functions.getByRole('link', { name: 'Grasping fingers', exact: true })).toBeVisible()

  await createEntry(page, 'Force gauge', 'Trait')
  await fact(page, 'Unit', 'newtons')
  await createEntry(page, 'Surveyor', 'Character')
  await fact(page, 'Body part', 'Grasping fingers', { reference: true, from: 2 })
  await fact(page, 'Mass (kg)', '70.5', { from: 2 })
  await fact(page, 'Weight', '691', { from: 2, qualifier: { label: 'Trait', entry: 'Force gauge' } })
  await page.reload()
  await expect(facts).toContainText('691 newtons')
  await expect(facts).toContainText('70.5')
  await expect(facts.getByRole('link', { name: 'Grasping fingers', exact: true })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await facts.getByRole('region', { name: 'Physical traits and condition' }).scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('physical-traits.png') })
  }
})

test('follows equipment and resource movements independently of ownership', async ({ page }) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'Survey company', 'Group')
  const ownerUrl = page.url()
  await createEntry(page, 'Surveyor', 'Character')
  const borrowerUrl = page.url()
  await createEntry(page, 'Survey harness', 'Item')
  const harnessUrl = page.url()
  await fact(page, 'Owner', 'Survey company', { reference: true })
  await fact(page, 'Possessor', 'Survey company', { reference: true, until: 5 })
  await fact(page, 'Possessor', 'Surveyor', { reference: true, from: 5 })
  for (const field of ['Equipped by', 'Worn by', 'Carried by']) {
    await fact(page, field, 'Surveyor', { reference: true, from: 5 })
  }
  await page.goto(borrowerUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 4)
  const equipped = page.getByRole('region', { name: 'Equipped items', exact: true })
  await expect(equipped).toHaveCount(0)
  await showTime(page, 5)
  await equipped.getByRole('link', { name: 'Survey harness', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(new URL(harnessUrl).searchParams.get('entry'))
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts.getByRole('link', { name: 'Survey company', exact: true })).toBeVisible()

  await createEntry(page, 'Survey credits', 'Resource')
  await fact(page, 'Unit', 'credits')
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Definitions' }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Resource movement' })
  await definition.getByLabel('Entry name').fill('Survey allowance')
  await definition.getByRole('combobox', { name: 'From holder', exact: true }).selectOption({ label: 'Survey company' })
  await definition.getByRole('combobox', { name: 'To holder', exact: true }).selectOption({ label: 'Surveyor' })
  await definition.getByLabel('Initial facts start at time').fill('5')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Survey allowance', exact: true })).toBeVisible()
  await fact(page, 'Amount moved', '15', { from: 5, qualifier: { label: 'Resource', entry: 'Survey credits' } })
  for (const [url, label] of [[ownerUrl, 'Outgoing resource movements'], [borrowerUrl, 'Incoming resource movements']]) {
    await page.goto(url)
    await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
    await showTime(page, 5)
    await page.getByRole('region', { name: label, exact: true }).getByRole('link', { name: 'Survey allowance', exact: true }).click()
    await expect(facts).toContainText('15 credits')
  }
  await createEntry(page, 'Work gloves', 'Item')
  await page.goto(borrowerUrl)
  const stock = { label: 'Item', entry: 'Work gloves' }
  await fact(page, 'Inventory quantity', '0', { qualifier: stock, from: 0, until: 5 })
  await fact(page, 'Inventory quantity', '4', { qualifier: stock, from: 5 })
  const inventory = page.getByRole('region', { name: 'Resources and inventory', exact: true })
  const quantity = inventory.locator('dl > div').filter({ hasText: 'Inventory quantity' })
  await showTime(page, 4)
  await expect(quantity.locator('dd')).toHaveText('0')
  await showTime(page, 5)
  await page.reload()
  await expect(quantity.getByRole('link', { name: 'Work gloves' })).toBeVisible()
  await expect(quantity.locator('dd')).toHaveText('4')
})

test('opens names, titles and changing nationalities from saved profiles', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'Harbor federation', 'Group')
  const federationUrl = page.url()
  await createEntry(page, 'Estuary commonwealth', 'Group')
  await createEntry(page, 'Tidewatch tradition', 'Culture')
  const cultureUrl = page.url()
  await createEntry(page, 'First works', 'Role or title')
  await createEntry(page, 'North station', 'Place')
  const stationUrl = page.url()
  await fact(page, 'Title', 'First works', { reference: true })
  await page.getByRole('button', { name: 'Overview', exact: true }).click()
  const infobox = page.getByRole('complementary', { name: 'Article facts' })
  await expect(infobox.getByRole('link', { name: 'First works', exact: true })).toBeVisible()

  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('button', { name: 'New character', exact: true }).click()
  const form = page.getByRole('form', { name: 'New character', exact: true })
  await form.getByLabel('Entry name').fill('Riley')
  await form.getByLabel('Alias', { exact: true }).fill('Archivist')
  await form.getByLabel('Epithet', { exact: true }).fill('Keeper of the tides')
  await form.getByLabel('Initial facts start at time').fill('1')
  await form.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Riley', exact: true })).toBeVisible()
  const actorId = new URL(page.url()).searchParams.get('entry')
  await fact(page, 'Epithet', 'Night navigator', { from: 3 })
  await fact(page, 'Nationality or citizenship', 'Harbor federation', { reference: true, from: 2, until: 6 })
  await fact(page, 'Nationality or citizenship', 'Estuary commonwealth', { reference: true, from: 2 })
  await fact(page, 'Cultural affiliation', 'Tidewatch tradition', { reference: true, from: 3 })
  await fact(page, 'Place affiliation', 'North station', { reference: true, from: 3, until: 7 })
  await page.getByRole('button', { name: 'Overview', exact: true }).click()
  await expect(infobox).toContainText('Archivist')
  await expect(infobox).toContainText('Keeper of the tides')
  await expect(infobox).toContainText('Night navigator')
  await expect(infobox.getByRole('link', { name: 'Estuary commonwealth', exact: true })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('biography-profile.png') })
  await showTime(page, 5)
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts.getByRole('link', { name: 'Harbor federation', exact: true })).toBeVisible()
  await showTime(page, 6)
  await expect(facts.getByRole('link', { name: 'Harbor federation', exact: true })).toHaveCount(0)
  await expect(facts.getByRole('link', { name: 'Estuary commonwealth', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Tidewatch tradition', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'North station', exact: true })).toBeVisible()
  await showTime(page, 7)
  await page.reload()
  await expect(facts.getByRole('link', { name: 'North station', exact: true })).toHaveCount(0)
  await expect(facts.getByRole('link', { name: 'Tidewatch tradition', exact: true })).toBeVisible()
  const affiliations = (await readWiki(page, '/entries/' + actorId, { at: 7 })).article!.assertions!
  expect(affiliations).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 3, until_tick: null }), field: 'culture', }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 3, until_tick: 7 }), field: 'place_affiliation', }),
  ]))
  expect(affiliations.some(record => record.field === 'located_in')).toBe(false)
  for (const url of [cultureUrl, stationUrl]) {
    await page.goto(url)
    await showTime(page, 6)
    await page.getByRole('region', { name: 'Affiliated entries', exact: true }).getByRole('link', { name: 'Riley', exact: true }).click()
    expect(new URL(page.url()).searchParams.get('entry')).toBe(actorId)
  }
  await page.goto(stationUrl)
  await showTime(page, 7)
  await expect(page.getByRole('region', { name: 'Affiliated entries', exact: true })).toHaveCount(0)

  await page.goto(federationUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 5)
  const citizens = page.getByRole('region', { name: 'Citizens and nationals', exact: true })
  await citizens.getByRole('link', { name: 'Riley', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(actorId)
  await page.goto(federationUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 6)
  await expect(citizens).toHaveCount(0)

  await nav.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Register review')
  await event.getByLabel('Event time').fill('6')
  await event.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Riley', exact: true }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const review = page.getByRole('article', { name: 'Register review', exact: true })
  await review.getByRole('link', { name: 'Riley', exact: true }).click()
  await page.getByRole('button', { name: 'Rename', exact: true }).click()
  const rename = page.getByRole('form', { name: 'Rename entry' })
  await rename.getByLabel('Entry name').fill('Riley Aster')
  await rename.getByRole('button', { name: 'Save name' }).click()
  await expect(page.getByRole('heading', { name: 'Riley Aster', exact: true })).toBeVisible()
  await nav.getByRole('link', { name: 'Timeline', exact: true }).click()
  await review.getByRole('link', { name: 'Riley Aster', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(actorId)
})

test('authors an organism biography with separate birth, origin and whereabouts', async ({ page }) => {
  test.setTimeout(75_000)
  await openWiki(page)
  for (const place of ['Reed hatchery', 'Salt marsh', 'Dune bed', 'Quiet channel']) await createEntry(page, place, 'Place')
  await createEntry(page, 'Coast wing', 'Class')
  await createEntry(page, 'Gliders', 'Species')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Organisms & species' }).click()
  await page.getByRole('button', { name: 'New organism', exact: true }).click()
  const form = page.getByRole('form', { name: 'New organism', exact: true })
  await form.getByLabel('Entry name').fill('Kelp glider')
  await form.getByLabel('Background', { exact: true }).fill('Observed during the coastal survey.')
  await form.getByLabel('Birth time', { exact: true }).fill('1')
  for (const [field, value] of [['Birthplace', 'Reed hatchery'], ['Place of origin', 'Salt marsh'],
    ['Species', 'Gliders'], ['Class', 'Coast wing']]) {
    await form.getByRole('combobox', { name: field, exact: true }).selectOption({ label: value })
  }
  await form.getByLabel('Initial facts start at time').fill('2')
  await form.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Kelp glider', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Overview', exact: true }).click()
  const infobox = page.getByRole('complementary', { name: 'Article facts' })
  for (const name of ['Reed hatchery', 'Salt marsh', 'Gliders', 'Coast wing']) {
    await expect(infobox.getByRole('link', { name, exact: true })).toBeVisible()
  }
  await fact(page, 'Residence', 'Dune bed', { reference: true, from: 2 })
  await fact(page, 'Location', 'Quiet channel', { reference: true, from: 2 })
  await showTime(page, 2)
  await page.reload()
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  for (const name of ['Reed hatchery', 'Salt marsh', 'Dune bed', 'Quiet channel']) {
    await expect(facts.getByRole('link', { name, exact: true })).toBeVisible()
  }
  await expect(facts).toContainText('Observed during the coastal survey.')
})

test('authors reusable behavior and links a Timeline occurrence to its definition', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Surveyor', 'Character')
  const actorUrl = page.url()
  await createEntry(page, 'Survey kit', 'Item')
  await createEntry(page, 'Shore station', 'Place')
  await createEntry(page, 'Inspect a specimen', 'Skill')
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Definitions' }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Behavior' })
  await definition.getByLabel('Entry name').fill('Survey a station')
  await definition.getByText('Linked entries', { exact: true }).click()
  for (const [field, name] of [['Capability used', 'Inspect a specimen'], ['Possible target', 'Shore station'],
    ['Grant source', 'Survey kit']]) {
    await definition.getByRole('group', { name: field, exact: true }).getByRole('checkbox', { name, exact: true }).check()
  }
  await definition.getByLabel('Initial facts start at time').fill('2')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Survey a station', exact: true })).toBeVisible()
  const behaviorId = new URL(page.url()).searchParams.get('entry')

  await page.goto(actorUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await fact(page, 'Available behavior', 'Survey a station', { reference: true, from: 4 })
  await showTime(page, 3)
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts.getByRole('link', { name: 'Survey a station', exact: true })).toHaveCount(0)
  await showTime(page, 4)
  await facts.getByRole('link', { name: 'Survey a station', exact: true }).click()
  await expect(facts.getByRole('link', { name: 'Inspect a specimen', exact: true })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Survey kit', exact: true })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await facts.getByRole('region', { name: 'Mind and goals' }).scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('behavior-definition.png') })
  }

  await nav.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Site survey')
  await event.getByLabel('Event time').fill('6')
  await event.getByText('Cause, purpose, and context', { exact: true }).click()
  await event.getByRole('group', { name: 'Recorded behaviors', exact: true })
    .getByRole('checkbox', { name: 'Survey a station', exact: true }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const occurrence = page.getByRole('article', { name: 'Site survey', exact: true })
  await occurrence.getByRole('link', { name: 'Survey a station', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Survey a station', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(behaviorId)
  await page.reload()
  await expect(occurrence).toBeVisible()
  await expect(occurrence.getByRole('region', { name: 'State changes' })).toHaveCount(0)
})

test('authors a bounded birth and unknown death and corrects a conflicting exact date', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Civil register', 'Source')
  await page.getByRole('button', { name: 'New entry', exact: true }).click()
  const creation = page.getByRole('form', { name: 'New entry', exact: true })
  await creation.getByLabel('Entry name').fill('Surveyor')
  const birth = creation.getByRole('group', { name: 'Birth date window' })
  await birth.getByRole('combobox', { name: 'Date precision' }).selectOption('bounded')
  await birth.getByLabel('Earliest possible time').fill('4')
  await birth.getByLabel('Latest possible time').fill('8')
  const death = creation.getByRole('group', { name: 'Death date window' })
  await death.getByRole('combobox', { name: 'Date precision' }).selectOption('unknown')
  await creation.getByLabel('Initial facts start at time').fill('0')
  await creation.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Surveyor', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Overview', exact: true }).click()
  const infobox = page.getByRole('complementary', { name: 'Article facts' })
  await expect(infobox).toContainText('Between time 4 and 8')
  await expect(infobox).toContainText('Unknown date')

  await fact(page, 'Birth time', '9', { from: 3 })
  await showTime(page, 10)
  const findings = page.getByRole('region', { name: 'Consistency findings' })
  await expect(findings).toContainText('The exact date is outside the recorded date window')
  const exactRecord = findings.getByRole('link').first()
  const href = await exactRecord.getAttribute('href')
  await exactRecord.click()
  await page.locator(href!).getByRole('button', { name: 'Correct value' }).click()
  let correction = page.getByRole('form', { name: /correct/i })
  await correction.getByLabel('Value', { exact: true }).fill('6')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(findings).toContainText('No findings')

  const history = page.getByRole('region', { name: 'Fact history' })
  const birthWindow = history.getByRole('listitem').filter({ hasText: 'Birth date window' })
  await birthWindow.getByRole('button', { name: 'Correct value' }).click()
  correction = page.getByRole('form', { name: /correct/i })
  await correction.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Civil register' })
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(correction).toHaveCount(0)
  await page.reload()
  await expect(birthWindow).toContainText('Between time 4 and 8')
  const age = page.getByRole('region', { name: 'Identity and classification' }).locator('dl > div')
    .filter({ has: page.getByText('Age', { exact: true }) })
  await expect(age.locator('dd')).toHaveText('Unknown at this time')
  const surveyorId = new URL(page.url()).searchParams.get('entry')!
  const withoutCalendar = await readWiki(page, '/entries/' + surveyorId, { at: 10 })
  expect(withoutCalendar.days_per_year).toBeNull()
  expect(withoutCalendar.article?.age_years).toBeNull()
  expect(withoutCalendar.article?.assertions).toContainEqual(expect.objectContaining({ field: 'birth_tick', value: 6 }))
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await history.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('lifecycle-dates.png') })
  }
  await birthWindow.getByRole('link', { name: 'Civil register', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Civil register', exact: true })).toBeVisible()
})

test('reopens an earlier sighting independently of the later canonical location', async ({ page }) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'North pier', 'Place')
  await createEntry(page, 'Observatory', 'Place')
  await createEntry(page, 'Witness', 'Character')
  await createEntry(page, 'Walker', 'Character')
  await fact(page, 'Location', 'North pier', { reference: true, until: 5 })
  await fact(page, 'Location', 'Observatory', { reference: true, from: 5 })
  const recorded = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'North pier' })
  await recorded.getByRole('button', { name: 'Record observation', exact: true }).click()
  const observation = page.getByRole('form', { name: 'Record observation', exact: true })
  await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Witness' })
  await observation.getByLabel('Learned at', { exact: true }).fill('8')
  await observation.getByLabel('About time (optional)', { exact: true }).fill('3')
  await observation.getByRole('button', { name: 'Save observation', exact: true }).click()
  await expect(observation).toHaveCount(0)

  const sightings = page.getByRole('region', { name: 'Latest recorded sightings', exact: true })
  await showTime(page, 7)
  await expect(sightings).toHaveCount(0)
  await showTime(page, 8)
  await expect(sightings).toContainText('About time 3 · Learned at time 8')
  await expect(sightings.getByRole('link', { name: 'North pier', exact: true })).toBeVisible()
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts.getByRole('link', { name: 'Observatory', exact: true })).toBeVisible()

  await showAs(page, 'Witness', 8)
  await page.reload()
  await expect(sightings.getByRole('link', { name: 'North pier', exact: true })).toBeVisible()
  const evidence = sightings.getByRole('link', { name: 'View observation', exact: true })
  const href = await evidence.getAttribute('href')
  await evidence.click()
  await expect(page.locator(href!)).toContainText('North pier')
  await expect(facts).toHaveCount(0)
})

test('reports contradictory lifespan facts and clears the finding after correction', async ({ baseURL }, info) => {
  test.setTimeout(75_000)
  const context = await chromium.launchPersistentContext('', {
    channel: 'chrome', headless: true, viewport: null, baseURL, reducedMotion: 'reduce',
    extraHTTPHeaders: { 'X-CGS-Wiki-Read-Version': '10' },
    args: ['--window-size=1240,840', '--disable-gpu'],
  })
  try {
    const preferences = context.pages()[0]
    await preferences.goto('chrome://settings/appearance')
    await preferences.getByRole('combobox', { name: 'Page zoom', exact: true }).selectOption({ label: '200%' })
    const page = await context.newPage()
    await preferences.close()
    const protocol = await context.newCDPSession(page)
    await openWiki(page, 'Accessible conflict review')
    expect(await page.evaluate(() => devicePixelRatio)).toBe(2)
    await createEntry(page, 'Harbor archivist', 'Character')
    await fact(page, 'Birth time', '10')
    await fact(page, 'Death time', '8')
    const findings = page.getByRole('region', { name: 'Consistency findings' })
    await expect(findings).toContainText('The recorded end precedes the start')
    const findingLinks = findings.getByRole('link')
    await expect(findingLinks).toHaveCount(2)
    const deathHref = await findingLinks.nth(1).getAttribute('href')
    expect(deathHref).toMatch(/^#wiki-record-/)
    await findingLinks.nth(1).press('Enter')
    const endpoint = page.locator(deathHref!)
    await expect(endpoint).toContainText('Death time')
    await page.reload()
    await expect(findings).toContainText('The recorded end precedes the start')
    await endpoint.getByRole('button', { name: 'Correct value' }).press('Enter')
    const correction = page.getByRole('form', { name: /correct/i })
    await correction.getByLabel('Value', { exact: true }).fill('12')
    await correction.getByRole('button', { name: 'Save correction' }).press('Enter')
    await expect(findings).toContainText('No findings')
    await page.reload()
    await expect(endpoint).toContainText('12')
    await expect(findings).toContainText('No findings')
    const accessibilityTree = await protocol.send('Accessibility.getFullAXTree')
    expect(accessibilityTree.nodes.some(node => node.role?.value === 'region' && node.name?.value === 'Consistency findings')).toBeTruthy()
    expect(accessibilityTree.nodes.some(node => node.name?.value === 'No findings from the current timeline and evidence checks.')).toBeTruthy()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
    await findings.evaluate(element => element.scrollIntoView({ block: 'center' }))
    await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
    const screenshot = await protocol.send('Page.captureScreenshot', { format: 'png', fromSurface: true })
    await info.attach('corrected-conflict-at-200-percent-zoom', {
      body: Buffer.from(screenshot.data, 'base64'), contentType: 'image/png',
    })
    await page.getByRole('link', { name: '← Back to world', exact: true }).press('Enter')
    await expect(page.getByRole('heading', { name: /^Accessible conflict review / })).toBeVisible()
    await page.getByRole('link', { name: '← All worlds', exact: true }).press('Enter')
    await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
  } finally {
    await context.close()
  }
})

test('keeps nonliving creation, destruction and species extinction independent', async ({ page }) => {
  test.setTimeout(75_000)
  await openWiki(page, 'Material history')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'Calendar settings' }).click()
  await page.getByLabel('Days per year').fill('10')
  await page.getByRole('button', { name: 'Save calendar' }).click()
  await expect(page.getByRole('button', { name: 'Save calendar' })).toHaveCount(0)
  await createEntry(page, 'Signal lantern', 'Item')
  const itemId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Creation time', '2', { from: 1 })
  await fact(page, 'Destruction time', '25', { from: 5 })
  const identity = page.getByRole('region', { name: 'Facts at the selected time' }).getByRole('region', { name: 'Identity and classification' })
  await showTime(page, 12)
  await expect(identity).toContainText('1 year')
  await showTime(page, 42)
  await page.reload()
  await expect(identity).toContainText('2 years')
  const item = (await readWiki(page, '/entries/' + itemId, { at: 42 })).article!
  expect(item.age_years).toBe(2)
  expect(item.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1 }), field: 'creation_tick', value: 2, }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5 }), field: 'destruction_tick', value: 25, }),
  ]))

  await createEntry(page, 'Distant marsh fern', 'Species')
  const speciesId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Creation time', '3', { from: 1 })
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const form = page.getByRole('form', { name: 'Record fact' })
  await form.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Extinction date window' })
  await form.getByLabel('Earliest possible time').fill('30')
  await form.getByLabel('Latest possible time').fill('39')
  await form.getByLabel('Effective from', { exact: true }).fill('7')
  await form.getByRole('button', { name: 'Save fact' }).click()
  await expect(form).toHaveCount(0)
  await showTime(page, 7)
  await page.reload()
  await expect(identity).toContainText('Extinction date window')
  await expect(identity).toContainText('30')
  await expect(identity).toContainText('39')
  const species = (await readWiki(page, '/entries/' + speciesId, { at: 7 })).article!
  expect(species.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1 }), field: 'creation_tick', value: 3, }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 7 }), field: 'extinction_window', value: '30:39', }),
  ]))
  expect(species.assertions?.some(row => row.field === 'extinction_tick')).toBe(false)
})

test('opens dated capability contexts and relationships from their linked articles', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'Ari', 'Character')
  const actorUrl = page.url()
  await createEntry(page, 'Hull inspection', 'Skill')
  await createEntry(page, 'Ferry cooperative', 'Group')
  const groupUrl = page.url()
  await createEntry(page, 'Inspection agreement', 'Relationship type')
  await createEntry(page, 'Terminal inspection', 'Relationship')
  await fact(page, 'Relationship type', 'Inspection agreement', { reference: true })
  await fact(page, 'First party', 'Ari', { reference: true })
  await fact(page, 'Second party', 'Ferry cooperative', { reference: true, from: 3 })
  await fact(page, "First party's role", 'Inspector')
  await page.goto(groupUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 2)
  const groupLinks = page.getByRole('region', { name: 'Relationships as second party', exact: true })
  await expect(groupLinks).toHaveCount(0)
  await showTime(page, 3)
  await groupLinks.getByRole('link', { name: 'Terminal inspection', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Terminal inspection', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('Inspector')

  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Definitions', exact: true }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Capability context' })
  await definition.getByLabel('Entry name').fill('Daylight inspection')
  await definition.getByRole('combobox', { name: 'Measured actor', exact: true }).selectOption({ label: 'Ari' })
  await definition.getByRole('combobox', { name: 'Measured capability', exact: true }).selectOption({ label: 'Hull inspection' })
  await definition.getByLabel('Initial facts start at time').fill('2')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Daylight inspection', exact: true })).toBeVisible()
  await fact(page, 'Success probability (0–1)', '0.9', { from: 2 })
  await createEntry(page, 'Fog inspection', 'Capability context')
  await fact(page, 'Measured actor', 'Ari', { reference: true, from: 2 })
  await fact(page, 'Measured capability', 'Hull inspection', { reference: true, from: 2 })
  await fact(page, 'Success probability (0–1)', '0.4', { from: 2 })
  await page.goto(actorUrl)
  await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
  await showTime(page, 2)
  const contexts = page.getByRole('region', { name: 'Capability contexts', exact: true })
  await expect(contexts.getByRole('link', { name: 'Fog inspection', exact: true })).toBeVisible()
  await contexts.getByRole('link', { name: 'Daylight inspection', exact: true }).click()
  const measured = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(measured).toContainText('0.9')
  await page.reload()
  await expect(measured).toContainText('Hull inspection')
  await expect(measured).toContainText('0.9')
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('capability-context.png') })
})

test('reopens six distinct sourced capability measurements at two dates', async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page)
  await createEntry(page, 'Archive analyst', 'Character')
  await createEntry(page, 'Index case notes', 'Skill')
  await createEntry(page, 'Standard inspection index', 'Trait')
  await fact(page, 'Unit', 'index units')
  await createEntry(page, 'First shift worksheet', 'Source')
  const firstId = new URL(page.url()).searchParams.get('entry')!
  await discover(page, 'Archive analyst', 4)
  await createEntry(page, 'Revised shift worksheet', 'Source')
  const revisedId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Night indexing', 'Capability context')
  const contextUrl = page.url()
  const contextId = new URL(contextUrl).searchParams.get('entry')!
  await fact(page, 'Measured actor', 'Archive analyst', { reference: true })
  await fact(page, 'Measured capability', 'Index case notes', { reference: true })
  const qualifier = { label: 'Trait', entry: 'Standard inspection index' }
  const readings = [
    ['Processing speed', '11.5'], ['Mental bandwidth', '12.5'], ['Processing efficiency', '13.5'],
    ['Processing cost', '14.5'], ['Processing overload', '15.5'], ['Emotional stress', '16.5'],
  ]
  for (const [label, value] of readings) {
    await fact(page, label, value, { qualifier, from: 2, citation: 'First shift worksheet',
      ...(['Processing cost', 'Processing speed'].includes(label) ? { until: 5 } : {}) })
  }
  await fact(page, 'Processing cost', '24.5', { qualifier, from: 5, citation: 'Revised shift worksheet' })
  await fact(page, 'Processing speed', '21.5', { qualifier, from: 5, citation: 'Revised shift worksheet' })
  await fact(page, 'Success probability (0–1)', '0.6', { from: 2 })
  await fact(page, 'Difficulty', '2.75', { qualifier, from: 5, citation: 'Revised shift worksheet' })
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const range = page.getByRole('form', { name: 'Record fact' })
  await range.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Success probability range (0–1)' })
  await range.getByLabel('Lower probability').fill('0.7')
  await range.getByLabel('Upper probability').fill('0.5')
  await range.getByLabel('Effective from').fill('5')
  await range.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Revised shift worksheet' })
  await range.getByRole('button', { name: 'Save fact' }).click()
  await expect(page.getByRole('alert')).toContainText('Enter both probability bounds in order')
  await range.getByLabel('Upper probability').fill('0.8')
  await range.getByRole('button', { name: 'Save fact' }).click()
  await expect(range).toHaveCount(0)
  const state = page.getByRole('region', { name: 'Facts at the selected time' }).getByRole('region', { name: 'Mind and goals' })
  const measure = (label: string) => state.locator('dt').filter({ hasText: label }).locator('..')
  await showTime(page, 4)
  for (const [label, value] of readings) await expect(measure(label)).toContainText(value + ' index units')
  await expect(measure('Difficulty')).toHaveCount(0)
  await expect(measure('Success probability range')).toHaveCount(0)
  await showTime(page, 5)
  await page.reload()
  for (const [label, value] of readings) {
    const revised = { 'Processing cost': '24.5', 'Processing speed': '21.5' } as Record<string, string>
    await expect(measure(label)).toContainText((revised[label] ?? value) + ' index units')
  }
  await expect(measure('Difficulty')).toContainText('2.75 index units')
  await expect(measure('Success probability range')).toContainText('0.7 to 0.8')
  const findings = page.getByRole('region', { name: 'Consistency findings', exact: true })
  await expect(findings).toContainText('The success probability is outside the recorded range')
  if (process.env.CGS_E2E_CAPTURE === '1') await state.screenshot({ path: info.outputPath('capability-measurements.png') })
  const history = page.getByRole('region', { name: 'Fact history' })
  await expect(history.getByRole('listitem').filter({ hasText: 'Success probability range' })
    .getByRole('link', { name: 'Revised shift worksheet' })).toBeVisible()
  const estimate = history.getByRole('listitem').filter({ hasText: 'Success probability (0–1)' })
  await estimate.getByRole('button', { name: 'Correct value' }).click()
  const correction = page.getByRole('form', { name: 'Correct value' })
  await correction.getByLabel('Value', { exact: true }).fill('0.75')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(findings).toContainText('No findings')
  const pastCost = history.getByRole('listitem').filter({ hasText: 'Processing cost' }).filter({ hasText: '14.5' })
  await expect(pastCost.getByRole('link', { name: 'First shift worksheet' })).toBeVisible()
  await pastCost.getByRole('button', { name: 'Record observation', exact: true }).click()
  const observation = page.getByRole('form', { name: 'Record observation', exact: true })
  await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Archive analyst' })
  await observation.getByLabel('Learned at').fill('4')
  await observation.getByLabel('About time').fill('4')
  await observation.getByRole('combobox', { name: 'Learning source (optional)', exact: true })
    .selectOption({ label: 'First shift worksheet' })
  await observation.getByRole('button', { name: 'Save observation', exact: true }).click()
  await expect(observation).toHaveCount(0)
  const savedCost = page.getByRole('region', { name: 'Recorded observations' }).getByRole('listitem')
    .filter({ hasText: 'Processing cost' })
  await expect(savedCost).toContainText('14.5 index units')
  await expect(savedCost.getByRole('link', { name: 'First shift worksheet', exact: true })).toBeVisible()
  const laterCost = history.getByRole('listitem').filter({ hasText: 'Processing cost' }).filter({ hasText: '24.5' })
  await laterCost.getByRole('link', { name: 'Revised shift worksheet' }).click()
  await expect(page.getByRole('heading', { name: 'Revised shift worksheet', exact: true })).toBeVisible()

  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event', exact: true })
  await event.getByLabel('Event name').fill('Shift assessment')
  await event.getByLabel('Event time').fill('6')
  await event.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Revised shift worksheet' })
  for (const [index, [field, value]] of [['Processing overload', '25.5'], ['Emotional stress', '26.5']].entries()) {
    await event.getByRole('button', { name: index ? 'Add another change' : 'Add a state change' }).click()
    const change = event.getByRole('group', { name: 'Change ' + (index + 1), exact: true })
    await change.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: 'Night indexing' })
    await change.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: field })
    await change.getByLabel('Value', { exact: true }).fill(value)
    await change.getByRole('combobox', { name: 'Trait', exact: true }).selectOption({ label: qualifier.entry })
  }
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(page.getByRole('article', { name: 'Shift assessment', exact: true })
    .getByRole('link', { name: 'Revised shift worksheet', exact: true })).toBeVisible()
  const assessment = (await readWiki(page, '/timeline')).timeline!.find(item => item.name === 'Shift assessment')!
  expect(assessment.citation_id).toBe(revisedId)
  await page.goto(contextUrl)
  await showTime(page, 5)
  await expect(measure('Processing overload')).toContainText('15.5 index units')
  await expect(measure('Emotional stress')).toContainText('16.5 index units')
  await showTime(page, 6)
  await page.reload()
  await expect(measure('Processing overload')).toContainText('25.5 index units')
  await expect(measure('Emotional stress')).toContainText('26.5 index units')
  await expect(measure('Mental bandwidth')).toContainText('12.5 index units')
  const context = (await readWiki(page, '/entries/' + contextId, { at: 6 })).article!
  expect(context.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5 }), field: 'processing_speed', value: '21.5', unit: 'index units', citation_id: revisedId }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 6 }), field: 'processing_overload', value: '25.5', event_id: assessment.id }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 6 }), field: 'emotional_stress', value: '26.5', event_id: assessment.id }),
  ]))
  const analyst = context.observations.find(item => item.field === 'processing_cost')!.observer_id
  await showAs(page, 'Archive analyst', 6)
  const knowledge = page.getByRole('region', { name: 'Character knowledge' })
  await expect(knowledge).toContainText('14.5 index units')
  await expect(knowledge.getByRole('link', { name: 'First shift worksheet', exact: true })).toBeVisible()
  const scoped = (await readWiki(page, '/entries/' + contextId, { at: 6, view_as: analyst })).article!
  expect(scoped.observations).toContainEqual(expect.objectContaining({
    field: 'processing_cost', value: '14.5', unit: 'index units', learned_at: 4, about_tick: 4, learning_source_id: firstId,
  }))
})

test('authors distinct Lucidchart group relationships through the same Wiki workflow', async ({ page }) => {
  test.setTimeout(90_000)
  const examples = [
    { group: ['Riverside', 'Community'], party: ['Ito household', 'Family'], type: 'Includes a household', name: 'Riverside household',
      roles: ['Community', 'Household'] },
    { group: ['Transit authority', 'Government'], party: ['Ferry cooperative', 'Organization'], type: 'Operating oversight',
      name: 'Ferry management arrangement', roles: ['Regulator', 'Operator'] },
    { group: ['Workshop collective', 'Organization'], party: ['Kade household', 'Family'], type: 'Sponsors a workshop',
      name: 'Household workshop agreement', roles: ['Sponsor', 'Host household'], source: 'Workshop register' },
  ]
  for (const example of examples) {
    await openWiki(page)
    const nav = page.getByRole('navigation', { name: 'Wiki sections' })
    for (const [name, type] of [example.group, example.party]) {
      await nav.getByRole('link', { name: 'Groups & cultures' }).click()
      await page.getByRole('button', { name: 'New group', exact: true }).click()
      const form = page.getByRole('form', { name: 'New group', exact: true })
      await form.getByLabel('Entry name').fill(name)
      await form.getByRole('combobox', { name: 'Group type', exact: true }).selectOption(type)
      await form.getByLabel('Initial facts start at time').fill('0')
      await form.getByRole('button', { name: 'Save entry' }).click()
      await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    }
    const partyUrl = page.url()
    await nav.getByRole('link', { name: 'Definitions' }).click()
    await page.getByRole('button', { name: 'New definition' }).click()
    const type = page.getByRole('form', { name: 'New definition' })
    await type.getByLabel('Entry type').selectOption({ label: 'Relationship type' })
    await type.getByLabel('Entry name').fill(example.type)
    await type.getByLabel("First party's role", { exact: true }).fill(example.roles[0])
    await type.getByLabel("Second party's role", { exact: true }).fill(example.roles[1])
    await type.getByLabel('Initial facts start at time').fill('0')
    await type.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name: example.type, exact: true })).toBeVisible()

    await page.getByRole('button', { name: 'New entry', exact: true }).click()
    const link = page.getByRole('form', { name: 'New entry' })
    await link.getByLabel('Entry type').selectOption({ label: 'Relationship' })
    await link.getByLabel('Entry name').fill(example.name)
    await link.getByRole('combobox', { name: 'Relationship type', exact: true }).selectOption({ label: example.type })
    await link.getByRole('combobox', { name: 'First party', exact: true }).selectOption({ label: example.group[0] })
    await link.getByRole('combobox', { name: 'Second party', exact: true }).selectOption({ label: example.party[0] })
    await link.getByLabel('Initial facts start at time').fill('3')
    await link.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name: example.name, exact: true })).toBeVisible()
    if (example.source) {
      const relationshipUrl = page.url()
      await createEntry(page, example.source, 'Source')
      await page.goto(relationshipUrl)
      await fact(page, 'Description', 'The agreement funds the household workshop.', { citation: example.source, from: 3 })
    }

    await page.goto(partyUrl)
    await expect(page.getByRole('navigation', { name: 'Article views' })).toBeVisible()
    await showTime(page, 2)
    const inverse = page.getByRole('region', { name: 'Relationships as second party', exact: true })
    await expect(inverse).toHaveCount(0)
    await showTime(page, 3)
    await inverse.getByRole('link', { name: example.name, exact: true }).click()
    if (example.source) {
      await expect(page.getByRole('region', { name: 'Fact history', exact: true })
        .getByRole('link', { name: example.source, exact: true })).toBeVisible()
    }
    const facts = page.getByRole('region', { name: 'Facts at the selected time' })
    await facts.getByRole('link', { name: example.group[0], exact: true }).click()
    const forward = page.getByRole('region', { name: 'Relationships as first party', exact: true })
    await forward.getByRole('link', { name: example.name, exact: true }).click()
    await facts.getByRole('link', { name: example.type, exact: true }).click()
    await expect(facts.getByText(example.roles[1], { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  }
})

test('reopens evidence for an author-defined relationship policy and resolves a mismatch', async ({ page }, info) => {
  test.setTimeout(75_000)
  await openWiki(page)
  await createEntry(page, 'Survey office', 'Group')
  await createEntry(page, 'Surveyor', 'Character')
  await createEntry(page, 'North station', 'Place')
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Definitions' }).click()
  await page.getByRole('button', { name: 'New definition' }).click()
  const definition = page.getByRole('form', { name: 'New definition' })
  await definition.getByLabel('Entry type').selectOption({ label: 'Relationship type' })
  await definition.getByLabel('Entry name').fill('Station oversight')
  await definition.getByRole('combobox', { name: 'Direction', exact: true }).selectOption('Directed')
  await definition.getByRole('combobox', { name: 'Allowed first party type', exact: true }).selectOption({ label: 'Group' })
  await definition.getByLabel('Initial facts start at time').fill('4')
  await definition.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Station oversight', exact: true })).toBeVisible()

  await createEntry(page, 'North oversight', 'Relationship')
  await fact(page, 'Relationship type', 'Station oversight', { reference: true, from: 2 })
  await fact(page, 'First party', 'Surveyor', { reference: true, from: 2 })
  await fact(page, 'Second party', 'North station', { reference: true, from: 2 })
  await showTime(page, 4)
  const findings = page.getByRole('region', { name: 'Consistency findings' })
  await expect(findings).toContainText('Character is outside the permitted types (Group). From time 4.')
  await page.reload()
  const policyEvidence = findings.getByRole('link', { name: 'Allowed first party type in Station oversight', exact: true })
  await expect(policyEvidence).toHaveCount(1)
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await findings.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath('relationship-policy.png') })
  }
  await policyEvidence.click()
  await expect(page.getByRole('heading', { name: 'Station oversight', exact: true })).toBeVisible()
  await expect(page.locator(new URL(page.url()).hash)).toContainText('Allowed first party type')
  const related = page.getByRole('region', { name: 'Relationships of this type', exact: true })
  await related.getByRole('link', { name: 'North oversight', exact: true }).click()
  const party = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'First party' })
  await party.getByRole('button', { name: 'Correct value' }).click()
  const correction = page.getByRole('form', { name: /correct/i })
  await correction.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: 'Survey office' })
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(findings).toContainText('No findings')
  await page.reload()
  await expect(party.getByRole('link', { name: 'Survey office', exact: true })).toBeVisible()
  await expect(findings).toContainText('No findings')
})

test('corrects independent relationship limits from both party articles', async ({ page }, info) => {
  test.setTimeout(95_000)
  await openWiki(page, 'Measurement assignments')
  const bookmarks: Record<string, string> = {}
  for (const [name, type] of [['District lab', 'Group'], ['Harbor lab', 'Group'], ['Riley', 'Character'], ['Mira', 'Character']]) {
    await createEntry(page, name, type)
    bookmarks[name] = page.url()
  }
  await createEntry(page, 'Calibration assignment', 'Relationship type')
  const typeId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Direction', 'Directed', { choice: true })
  await fact(page, "First party's maximum active relationships", '1', { from: 5, until: 12 })
  await fact(page, "Second party's maximum active relationships", '1', { from: 5, until: 12 })
  for (const [name, first, second, from, until] of [
    ['Original calibration', 'District lab', 'Riley', 3, 12],
    ['Second lab job', 'District lab', 'Mira', 4, 11],
    ['Second surveyor job', 'Harbor lab', 'Riley', 7, 9],
  ] as const) {
    await createEntry(page, name, 'Relationship')
    await fact(page, 'Relationship type', 'Calibration assignment', { reference: true, from, until })
    await fact(page, 'First party', first, { reference: true, from })
    await fact(page, 'Second party', second, { reference: true, from })
    bookmarks[name] = page.url()
  }
  const assignmentId = new URL(bookmarks['Original calibration']).searchParams.get('entry')
  const findings = page.getByRole('region', { name: 'Consistency findings', exact: true })
  const linkedCap = (side: string) => page.getByRole('region', { name: 'Fact history', exact: true })
    .getByRole('listitem').filter({ hasText: side + " party's maximum active relationships" })
  const policyLink = (side: string) => findings.getByRole('link', {
    name: side + " party's maximum active relationships in Calibration assignment", exact: true,
  })

  async function openFromParty(holder: 'District lab' | 'Riley', side: 'First' | 'Second') {
    await page.goto(bookmarks[holder])
    await showTime(page, 8)
    await page.getByRole('region', { name: 'Relationships as ' + side.toLowerCase() + ' party', exact: true })
      .getByRole('link', { name: 'Original calibration', exact: true }).click()
    expect(new URL(page.url()).searchParams.get('entry')).toBe(assignmentId)
  }

  for (const [holder, side] of [['District lab', 'First'], ['Riley', 'Second']] as const) {
    await openFromParty(holder, side)
    const window = side === 'First' ? 'From time 5 until time 11' : 'From time 7 until time 9'
    const issue = findings.getByRole('listitem').filter({ hasText: side + ' party.' })
    await expect(issue).toContainText('2 active relationships of this type. The limit is 1. ' + window)
    await expect(issue.getByRole('link', { name: side === 'First' ? /in Second lab job/ : /in Second surveyor job/ })).toHaveCount(1)
    await policyLink(side).click()
    expect(new URL(page.url()).searchParams.get('entry')).toBe(typeId)
    await expect(page.locator(new URL(page.url()).hash)).toContainText(side + " party's maximum active relationships")
  }

  await openFromParty('District lab', 'First')
  const initialFindings = (await readWiki(page, '/entries/' + assignmentId, { at: 8 })).article?.findings
  expect(initialFindings).toEqual(expect.arrayContaining([
    expect.objectContaining({ code: 'RELATIONSHIP_PARTY_LIMIT', field: 'first_party', from_tick: 5, until_tick: 11 }),
    expect.objectContaining({ code: 'RELATIONSHIP_PARTY_LIMIT', field: 'second_party', from_tick: 7, until_tick: 9 }),
  ]))
  if (process.env.CGS_E2E_CAPTURE === '1') await findings.screenshot({ path: info.outputPath('independent-party-limits.png') })
  const desktop = page.viewportSize()!
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(policyLink('First')).toBeVisible()
  await expect(policyLink('Second')).toBeVisible()
  await expect.poll(() => findings.evaluate(element => element.scrollWidth)).toBeLessThanOrEqual(390)
  if (process.env.CGS_E2E_CAPTURE === '1') await findings.screenshot({ path: info.outputPath('independent-party-limits-phone.png') })
  await page.setViewportSize(desktop)

  const activePolicyId: Record<string, string> = {}
  for (const [holder, side] of [['District lab', 'First'], ['Riley', 'Second']] as const) {
    await openFromParty(holder, side)
    await policyLink(side).click()
    activePolicyId[side] = new URL(page.url()).hash.replace('#wiki-record-', '')
    await linkedCap(side).getByRole('button', { name: 'Correct value' }).click()
    const form = page.getByRole('form', { name: 'Correct value', exact: true })
    await form.getByLabel('Value', { exact: true }).fill('2')
    await form.getByRole('button', { name: 'Save correction' }).click()
    await expect(form).toHaveCount(0)
    await openFromParty(holder, side)
    await expect(findings.getByRole('listitem').filter({ hasText: side + ' party.' })).toHaveCount(0)
    if (side === 'First') await expect(findings.getByRole('listitem').filter({ hasText: 'Second party.' })).toHaveCount(1)
  }
  await page.reload()
  await expect(findings).toContainText('No findings')
  const definition = (await readWiki(page, '/entries/' + typeId, { at: 8 })).article!
  expect(definition.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5, until_tick: 12 }), field: 'first_party_limit', id: activePolicyId.First, value: 2 }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 5, until_tick: 12 }), field: 'second_party_limit', id: activePolicyId.Second, value: 2 }),
  ]))
})

test('authors and reopens separate relationship terms through the participants and the type', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Harbor workshop', 'Group')
  const groupUrl = page.url()
  await createEntry(page, 'Sela', 'Character')
  const memberUrl = page.url()
  await createEntry(page, 'Inspection signoff', 'Requirement')
  await createEntry(page, 'Continuing safety review', 'Requirement')
  await createEntry(page, 'Use a shared bench', 'Behavior')
  await createEntry(page, 'Workshop credit', 'Resource')
  await fact(page, 'Unit', 'credits')
  await createEntry(page, 'Workshop membership', 'Relationship type')
  const typeUrl = page.url()
  await createEntry(page, 'Sela and the workshop', 'Relationship')
  await fact(page, 'Relationship type', 'Workshop membership', { reference: true })
  await fact(page, 'First party', 'Harbor workshop', { reference: true })
  await fact(page, 'Second party', 'Sela', { reference: true })
  const currency = { label: 'Resource', entry: 'Workshop credit' }
  await fact(page, 'Declared cost', '9', { qualifier: currency })
  const relationshipUrl = page.url()

  await page.getByRole('button', { name: 'New term set' }).click()
  const firstTerm = page.getByRole('form', { name: 'New term set' })
  await firstTerm.getByLabel('Entry name').fill('Workshop upkeep terms')
  await expect(firstTerm.getByRole('combobox', { name: 'Relationship or type', exact: true })
    .locator('option:checked')).toHaveText('Sela and the workshop')
  await firstTerm.getByLabel('Applies to').selectOption({ label: 'First party' })
  await firstTerm.getByText('Linked entries', { exact: true }).click()
  await firstTerm.getByRole('group', { name: 'Requirement to attain' })
    .getByRole('checkbox', { name: 'Inspection signoff' }).check()
  await firstTerm.getByRole('group', { name: 'Requirement to maintain' })
    .getByRole('checkbox', { name: 'Continuing safety review' }).check()
  await firstTerm.getByRole('group', { name: 'Declared capability' })
    .getByRole('checkbox', { name: 'Use a shared bench' }).check()
  await firstTerm.getByRole('group', { name: 'Where authority applies' })
    .getByRole('checkbox', { name: 'Harbor workshop', exact: true }).check()
  await firstTerm.getByLabel('Initial facts start at time').fill('2')
  await firstTerm.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Workshop upkeep terms' })).toBeVisible()
  await fact(page, 'Declared cost', '2', { qualifier: currency, from: 2, until: 5 })
  await fact(page, 'Declared cost', '3.5', { qualifier: currency, from: 5 })
  await fact(page, 'Declared authority', 'Approve an equipment inspection', { from: 2 })
  await fact(page, 'Declared benefit', 'Use the shared register', { from: 2 })
  await fact(page, 'Limitation', 'Requires a second reviewer', { from: 4 })

  await createEntry(page, 'Member access terms', 'Term set')
  await fact(page, 'Relationship or type', 'Sela and the workshop', { reference: true, from: 4 })
  await fact(page, 'Applies to', 'Second party', { choice: true, from: 4 })
  await fact(page, 'Declared cost', '4', { qualifier: currency, from: 4 })
  await fact(page, 'Declared reward', '6', { qualifier: currency, from: 4 })

  await page.goto(typeUrl)
  await page.getByRole('button', { name: 'New term set' }).click()
  const standard = page.getByRole('form', { name: 'New term set' })
  await standard.getByLabel('Entry name').fill('Standard membership terms')
  await standard.getByLabel('Applies to').selectOption({ label: 'Whole relationship' })
  await standard.getByLabel('Initial facts start at time').fill('0')
  await standard.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Standard membership terms' })).toBeVisible()

  const terms = page.getByRole('region', { name: 'Term sets' })
  await page.goto(relationshipUrl)
  await showTime(page, 1)
  await expect(terms).toHaveCount(0)
  await showTime(page, 3)
  await expect(terms).toContainText('First party')
  await expect(terms.getByRole('link', { name: 'Member access terms' })).toHaveCount(0)
  await showTime(page, 5)
  await page.reload()
  await expect(terms).toContainText('Second party')
  if (process.env.CGS_E2E_CAPTURE === '1') await terms.screenshot({ path: info.outputPath('relationship-party-terms.png') })
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(facts).toContainText('9 credits')
  await facts.getByRole('link', { name: 'Workshop membership', exact: true }).click()
  await expect(terms).toContainText('Whole relationship')
  await expect(terms.getByRole('link', { name: 'Standard membership terms' })).toBeVisible()

  await page.goto(groupUrl)
  await showTime(page, 5)
  await page.getByRole('region', { name: 'Relationships as first party' }).getByRole('link', { name: 'Sela and the workshop' }).click()
  await terms.getByRole('link', { name: 'Workshop upkeep terms' }).click()
  await expect(facts).toContainText('3.5 credits')
  await expect(facts.getByRole('link', { name: 'Inspection signoff' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Continuing safety review' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Use a shared bench' })).toBeVisible()
  await expect(facts).toContainText('Approve an equipment inspection')
  await expect(facts).toContainText('Use the shared register')
  await expect(facts).toContainText('Requires a second reviewer')
  const termId = new URL(page.url()).searchParams.get('entry')!
  expect((await readWiki(page, '/entries/' + termId, { at: 5 })).article!.assertions).toEqual(expect.arrayContaining([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2 }), field: 'declared_authority', value: 'Approve an equipment inspection', }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 2 }), field: 'declared_benefit', value: 'Use the shared register', }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 4 }), field: 'declared_limitation', value: 'Requires a second reviewer', }),
  ]))
  await showTime(page, 3)
  await expect(facts).toContainText('2 credits')
  await expect(facts).not.toContainText('Requires a second reviewer')

  await page.goto(memberUrl)
  await showTime(page, 5)
  await page.getByRole('region', { name: 'Relationships as second party' }).getByRole('link', { name: 'Sela and the workshop' }).click()
  await terms.getByRole('link', { name: 'Member access terms' }).click()
  await expect(facts).toContainText('4 credits')
  await expect(facts).toContainText('6 credits')
})

test('follows dated parentage, declared and derived siblings, and named relationships', async ({ page }) => {
  test.setTimeout(90_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Family caregiver', 'Role or title')
  await createEntry(page, 'Companion', 'Role or title')
  await createEntry(page, 'Rilla', 'Character')
  const parentUrl = page.url()
  const parentId = new URL(parentUrl).searchParams.get('entry')!
  await createEntry(page, 'Mossbird', 'Organism')
  await createEntry(page, 'Tali', 'Character')
  await fact(page, 'Parent', 'Rilla', { reference: true, from: 2 })
  await createEntry(page, 'Lio', 'Character')
  const siblingId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Ori', 'Character')
  await fact(page, 'Parent', 'Rilla', { reference: true, from: 1 })
  const familyUrl = page.url()
  const childId = new URL(familyUrl).searchParams.get('entry')!
  await fact(page, 'Sibling', 'Lio', { reference: true, from: 3 })
  await fact(page, 'Other family relationship', 'Rilla', { reference: true, from: 3,
    qualifier: { label: 'Role or title', entry: 'Family caregiver' } })
  await fact(page, 'Personal relationship', 'Mossbird', { reference: true, from: 4,
    qualifier: { label: 'Role or title', entry: 'Companion' } })
  const family = page.getByRole('region', { name: 'Family', exact: true })
  await showTime(page, 1)
  await expect(family.getByRole('link', { name: 'Tali', exact: true })).toHaveCount(0)
  await showTime(page, 2)
  await expect(family.getByRole('listitem').filter({ hasText: 'Tali' })).toContainText('Shared parent Rilla')
  await expect(family.getByRole('link', { name: 'Lio', exact: true })).toHaveCount(0)
  await showTime(page, 3)
  await family.getByRole('link', { name: 'Lio', exact: true }).click()
  await page.reload()
  await expect(family.getByRole('link', { name: 'Ori', exact: true })).toBeVisible()
  expect((await readWiki(page, '/entries/' + siblingId, { at: 3 })).article!.family).toMatchObject({
    parents: [], siblings: [{ entry_id: childId, declared: true, shared_parent_ids: [] }],
  })
  expect((await readWiki(page, '/entries/' + childId, { at: 3 })).article!.assertions).toContainEqual(
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 3 }), field: 'sibling', value: siblingId, }),
  )
  await page.goto(parentUrl)
  await showTime(page, 3)
  await expect(family.getByRole('link', { name: 'Ori', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Family links', exact: true })).toContainText('Family caregiver')
  const before = await readWiki(page, '/entries/' + parentId, { at: 3 })
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const cycle = page.getByRole('form', { name: 'Record fact', exact: true })
  await cycle.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Parent' })
  const selectedChild = cycle.getByRole('combobox', { name: 'Value', exact: true })
  await selectedChild.selectOption({ label: 'Ori' })
  await cycle.getByLabel('Effective from').fill('3')
  await cycle.getByRole('button', { name: 'Save fact', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText(/Parent would form a cycle at time 3/)
  await expect(selectedChild).toHaveValue(childId)
  const after = await readWiki(page, '/entries/' + parentId, { at: 3 })
  expect(after.edit_counter).toBe(before.edit_counter)
  expect(after.article?.assertions).toEqual(before.article?.assertions)
  await cycle.getByRole('button', { name: 'Cancel', exact: true }).click()
  await page.reload()
  await expect(family.getByRole('link', { name: 'Ori', exact: true })).toBeVisible()
  await page.goto(familyUrl)
  await showTime(page, 4)
  await page.getByRole('region', { name: 'Facts at the selected time' }).getByRole('link', { name: 'Mossbird', exact: true }).click()
  const inverse = page.getByRole('region', { name: 'Personal links', exact: true })
  await expect(inverse).toContainText('Companion')
  await inverse.getByRole('link', { name: 'Ori', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Ori', exact: true })).toBeVisible()
})

test('follows independently linkable character variants from articles and events', async ({ page }, info) => {
  await openWiki(page)
  await createEntry(page, 'Lina', 'Character')
  const originalUrl = page.url()
  const originalId = new URL(originalUrl).searchParams.get('entry')
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('button', { name: 'New character', exact: true }).click()
  const character = page.getByRole('form', { name: 'New character' })
  await character.getByLabel('Entry name').fill('Lina of the northern coast')
  await character.getByRole('combobox', { name: 'Variant of', exact: true }).selectOption({ label: 'Lina' })
  await character.getByRole('button', { name: 'Save entry' }).click()
  const infobox = page.getByRole('complementary', { name: 'Article facts' })
  await expect(infobox.getByRole('link', { name: 'Lina', exact: true })).toBeVisible()
  const variantId = new URL(page.url()).searchParams.get('entry')
  expect(variantId).toBeTruthy()
  expect(variantId).not.toBe(originalId)
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('character-variant.png') })

  await infobox.getByRole('link', { name: 'Lina', exact: true }).click()
  const variants = page.getByRole('region', { name: 'Character variants' })
  await variants.getByRole('link', { name: 'Lina of the northern coast', exact: true }).click()
  await expect(infobox.getByRole('link', { name: 'Lina', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(variantId)
  await page.getByRole('button', { name: 'New entry', exact: true }).click()
  const newEntry = page.getByRole('form', { name: 'New entry' })
  await newEntry.getByLabel('Entry type').selectOption({ label: 'Organism' })
  await newEntry.getByLabel('Entry name').fill('Coastal shapeshifter')
  await newEntry.getByRole('combobox', { name: 'Variant of', exact: true }).selectOption({ label: 'Lina' })
  await newEntry.getByRole('button', { name: 'Save entry' }).click()
  await expect(infobox.getByRole('link', { name: 'Lina', exact: true })).toBeVisible()

  await menu.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Northern record inspection')
  await event.getByLabel('Event time').fill('10')
  await event.getByRole('group', { name: 'Performed by' }).getByRole('checkbox', { name: 'Lina of the northern coast', exact: true }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const inspection = page.getByRole('article', { name: 'Northern record inspection' })
  await expect(inspection.getByRole('link', { name: 'Lina', exact: true })).toHaveCount(0)
  await inspection.getByRole('link', { name: 'Lina of the northern coast', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Lina of the northern coast', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(variantId)
  await page.getByRole('button', { name: 'Overview', exact: true }).click()

  await infobox.getByRole('button', { name: 'Edit variant relationship' }).click()
  const correction = page.getByRole('form', { name: 'Edit variant relationship' })
  await correction.getByRole('combobox', { name: 'Variant of', exact: true }).selectOption('')
  await correction.getByRole('button', { name: 'Save variant relationship' }).click()
  await expect(correction).toHaveCount(0)
  await page.reload()
  await expect(infobox).toBeVisible()
  await expect(infobox.getByText('Variant of', { exact: true })).toHaveCount(0)
  expect(new URL(page.url()).searchParams.get('entry')).toBe(variantId)
})

test('keeps article dates deliberate and filters timeline events independently', async ({ page }) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'East dock', 'Place')
  await createEntry(page, 'West dock', 'Place')
  await createEntry(page, 'Rowan', 'Character')
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Places', exact: true }).click()
  await openEntry(page, 'East dock', 'Place')
  await showTime(page, 4)
  await expect(page.getByRole('heading', { name: 'Facts at time 4' })).toBeVisible()

  for (const [button, name, date] of [['New entry', 'Gale', '12'], ['New character', 'Devon', '13']]) {
    if (button === 'New character') {
      await menu.getByRole('link', { name: 'Characters', exact: true }).click()
      await openEntry(page, 'Rowan', 'Character')
      await showTime(page, 4)
    }
    await page.getByRole('button', { name: button, exact: true }).click()
    const form = page.getByRole('form', { name: button, exact: true })
    await form.getByLabel('Entry name').fill(name)
    await form.getByLabel('Height (cm)').fill('172')
    await expect(form.getByLabel('Initial facts start at time')).toHaveValue('')
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(form.getByRole('alert')).toHaveText('Choose when the initial facts apply.')
    await form.getByLabel('Initial facts start at time').fill(date)
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name: 'Facts at time ' + date })).toBeVisible()
    await page.reload()
    const row = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'Height' })
    await expect(row).toContainText('From time ' + date)
    await expect(row).toContainText('172')
  }
  await menu.getByRole('link', { name: 'Places', exact: true }).click()
  await openEntry(page, 'West dock', 'Place')
  await expect(page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'Overview' }))
    .toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByLabel('View state at time')).toHaveCount(0)
  expect(new URL(page.url()).searchParams.has('at')).toBe(false)
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const factForm = page.getByRole('form', { name: 'Record fact' })
  await factForm.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Status' })
  await factForm.getByLabel('Value', { exact: true }).fill('Inspected')
  await expect(factForm.getByLabel('Effective from')).toHaveValue('')
  await factForm.getByRole('button', { name: 'Save fact' }).click()
  await expect(factForm).toBeVisible()
  await factForm.getByLabel('Effective from').fill('9')
  await factForm.getByRole('button', { name: 'Save fact' }).click()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('From time 9')
  const bookmark = new URL(page.url())
  bookmark.searchParams.set('at', '0')
  await page.goto(bookmark.href)
  await expect(page.getByRole('heading', { name: 'Facts at time 0' })).toBeVisible()

  await menu.getByRole('link', { name: 'Timeline', exact: true }).click()
  for (const [name, time] of [['Morning survey', '4'], ['Evening survey', '9']]) {
    await page.getByRole('button', { name: 'New event', exact: true }).click()
    const event = page.getByRole('form', { name: 'New event' })
    await event.getByLabel('Event name').fill(name)
    await event.getByLabel('Event time').fill(time)
    await event.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'West dock', exact: true }).check()
    await event.getByRole('button', { name: 'Save event' }).click()
    await expect(page.getByRole('article', { name })).toBeVisible()
  }
  await page.getByLabel('Filter events by time').fill('4')
  await expect(page.getByRole('article', { name: 'Evening survey' })).toHaveCount(0)
  await showAs(page, 'Author', 9)
  await expect(page.getByLabel('Filter events by time')).toHaveValue('4')
  await expect(page.getByRole('article', { name: 'Evening survey' })).toHaveCount(0)
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const freshEvent = page.getByRole('form', { name: 'New event' })
  await freshEvent.getByLabel('Event name').fill('Midday inspection')
  await expect(freshEvent.getByLabel('Event time')).toHaveValue('')
  await freshEvent.getByRole('button', { name: 'Save event' }).click()
  await expect(freshEvent).toBeVisible()
  await freshEvent.getByLabel('Event time').fill('6')
  await freshEvent.getByRole('button', { name: 'Save event' }).click()
  await expect(freshEvent).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('article', { name: 'Midday inspection' })).toBeVisible()
  const timelinePath = new URL(page.url()).pathname.replace(/\/$/, '/timeline?overview=true')
  const savedTimeline = await page.request.get('/api/v1' + timelinePath)
  expect(savedTimeline.ok()).toBe(true)
  expect((await savedTimeline.json()).timeline).toContainEqual(expect.objectContaining({ name: 'Midday inspection', tick: 6 }))
  await page.getByRole('article', { name: 'Morning survey' }).getByRole('link', { name: 'West dock' }).click()
  await expect(page.getByRole('heading', { name: 'Facts at time 4' })).toBeVisible()

  await discover(page, 'Rowan', 4)
  await openEntry(page, 'East dock', 'Place')
  const east = new URL(page.url()).searchParams.get('entry')
  await discover(page, 'Rowan', 5)
  await openEntry(page, 'West dock', 'Place')
  await showTime(page, 4)
  await showAs(page, 'Rowan', 4)
  await expect(page.getByText('Viewing as Rowan at time 4.')).toBeVisible()
  const directory = page.getByRole('navigation', { name: 'Wiki entries' })
  await expect(directory.getByRole('link', { name: 'East dock Place' })).toHaveCount(0)
  const previewAtFour = new URL(page.url())
  previewAtFour.searchParams.set('entry', east!)
  await page.goto(previewAtFour.href)
  await expect(page.getByText('That article is unavailable in this character’s viewpoint.')).toBeVisible()
  await openEntry(page, 'West dock', 'Place')
  await showTime(page, 5)
  await openEntry(page, 'East dock', 'Place')
  await expect(page.getByText('Viewing as Rowan at time 5.')).toBeVisible()
  const preview = new URL(page.url())
  expect(preview.searchParams.get('at')).toBe('5')
  expect(preview.searchParams.get('view_as')).toBeTruthy()
})

test('uploads an image map, edits linked pins and attaches a legacy map image', async ({ page, browser }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'Ferry terminal', 'Place')
  await createEntry(page, 'Coastal workshop', 'Place')
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  await menu.getByRole('link', { name: 'Maps', exact: true }).click()
  await page.getByRole('button', { name: 'New map', exact: true }).click()
  const newMap = page.getByRole('form', { name: 'New map' })
  await newMap.getByLabel('Map name').fill('Harbor survey')
  await newMap.getByLabel('Map image').setInputFiles({ name: 'broken.png', mimeType: 'image/png', buffer: Buffer.from('broken image') })
  await newMap.getByRole('button', { name: 'Create map' }).click()
  await expect(newMap.getByRole('alert')).toContainText('complete PNG or JPEG')

  const base64 = await page.evaluate(() => {
    const image = document.createElement('canvas')
    image.width = 640
    image.height = 400
    const context = image.getContext('2d')!
    context.fillStyle = '#81b5c3'
    context.fillRect(0, 0, 640, 400)
    context.fillStyle = '#dce6cd'
    context.beginPath()
    context.moveTo(0, 0)
    context.lineTo(640, 0)
    context.lineTo(640, 400)
    context.lineTo(355, 400)
    context.bezierCurveTo(425, 325, 280, 318, 327, 248)
    context.bezierCurveTo(364, 181, 118, 207, 138, 141)
    context.bezierCurveTo(145, 107, 68, 94, 0, 108)
    context.fill()
    context.fillStyle = '#315a64'
    context.font = '18px sans-serif'
    context.fillText('FERRY BASIN', 54, 306)
    return image.toDataURL('image/png').split(',')[1]
  })
  const file = { name: 'harbor.png', mimeType: 'image/png', buffer: Buffer.from(base64, 'base64') }
  const uploads: { key: string; id: string }[] = []
  const uploadPath = '**/api/v1/worlds/*/wiki/maps/uploads'
  await page.route(uploadPath, async (route) => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    const uploaded = await response.json()
    uploads.push({ key: route.request().headers()['idempotency-key'], id: uploaded.upload_id })
    if (uploads.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })
  await newMap.getByLabel('Map image').setInputFiles(file)
  await newMap.getByRole('button', { name: 'Create map' }).click()
  await expect(newMap.getByRole('alert')).toContainText('couldn’t confirm the upload')
  await expect(newMap.getByLabel('Map name')).toHaveValue('Harbor survey')
  await expect(newMap.getByLabel('Map image')).toHaveValue(/harbor\.png$/)
  await newMap.getByRole('button', { name: 'Create map' }).click()

  const viewer = page.getByRole('region', { name: 'Interactive map' })
  const viewport = viewer.getByRole('region', { name: 'Map viewport' })
  const image = viewer.getByRole('img', { name: 'Harbor survey map image' })
  await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBe(640)
  await page.unroute(uploadPath)
  expect(uploads).toHaveLength(2)
  expect(uploads[0].id).toBeTruthy()
  expect(uploads[0]).toEqual(uploads[1])
  await expect(page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Harbor survey Map', exact: true })).toHaveCount(1)
  const mapUrl = page.url()
  const imagePath = await image.getAttribute('src')
  expect(imagePath).toBeTruthy()

  await menu.getByRole('link', { name: 'World overview' }).click()
  await page.getByRole('button', { name: 'Edit world home' }).click()
  await page.getByLabel('Cover image').selectOption({ label: 'Harbor survey' })
  await page.getByRole('button', { name: 'Save world home' }).click()
  await expect(page.getByRole('form', { name: 'Edit world home' })).toHaveCount(0)
  const worldPath = new URL(mapUrl).pathname.replace(/wiki\/$/, '')
  await page.goto(worldPath)
  const cover = page.locator('img.home-cover')
  await expect(cover).toHaveAttribute('src', imagePath!)
  await expect.poll(() => cover.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBe(640)
  await page.goto(mapUrl)

  await viewer.getByRole('button', { name: 'Add pin' }).press('Enter')
  let pin = viewer.getByRole('form', { name: 'Add map pin' })
  await expect(pin.getByLabel('Pin label')).toBeFocused()
  await pin.getByLabel('Pin label').fill('Departure')
  await pin.getByRole('combobox', { name: 'Linked place', exact: true }).selectOption({ label: 'Ferry terminal' })
  await viewport.locator('.wiki-map-image').click({ position: { x: 40, y: 80 } })
  await expect(pin.getByLabel('Horizontal position (%)')).not.toHaveValue('50')
  await pin.getByRole('button', { name: 'Save pin' }).click()
  await expect(viewer.getByRole('button', { name: 'Departure', exact: true })).toBeVisible()

  await viewer.getByRole('button', { name: 'Add pin' }).click()
  pin = viewer.getByRole('form', { name: 'Add map pin' })
  await pin.getByLabel('Pin label').fill('Temporary mark')
  await pin.getByRole('button', { name: 'Save pin' }).click()
  await expect(viewer.getByRole('button', { name: 'Temporary mark', exact: true })).toBeVisible()
  await viewer.getByRole('button', { name: 'Temporary mark', exact: true }).click()
  await viewer.getByRole('button', { name: 'Remove pin' }).click()
  await expect(viewer.getByRole('button', { name: 'Temporary mark', exact: true })).toHaveCount(0)

  await viewer.getByRole('button', { name: 'Departure', exact: true }).press('Enter')
  await viewer.getByRole('button', { name: 'Edit pin' }).press('Enter')
  const edit = viewer.getByRole('form', { name: 'Edit map pin' })
  await expect(edit.getByLabel('Pin label')).toBeFocused()
  await edit.getByLabel('Pin label').fill('Board here')
  await edit.getByLabel('Horizontal position (%)').fill('65')
  await edit.getByLabel('Vertical position (%)').fill('42')
  await edit.getByRole('button', { name: 'Save pin' }).click()
  const mapPin = viewer.getByRole('button', { name: 'Select Board here on map' })
  await expect(mapPin).toHaveCSS('left', /px$/)
  await expect(mapPin).toHaveAttribute('style', /left: 65%; top: 42%/)
  await viewer.getByRole('button', { name: 'Zoom in' }).click()
  await expect(viewport.locator('.wiki-map-image')).toHaveAttribute('style', /width: 150%/)
  await viewport.scrollIntoViewIfNeeded()
  const box = await viewport.boundingBox()
  expect(box).toBeTruthy()
  await page.mouse.move(box!.x + 150, box!.y + 55)
  await page.mouse.down()
  await page.mouse.move(box!.x + 65, box!.y + 55, { steps: 4 })
  await page.mouse.up()
  await expect.poll(() => viewport.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0)
  await expect(mapPin).toHaveAttribute('style', /left: 65%; top: 42%/)
  await viewer.getByRole('button', { name: 'Reset view' }).click()
  await expect.poll(() => viewport.evaluate((element) => element.scrollLeft)).toBe(0)

  await viewer.getByRole('button', { name: 'Board here', exact: true }).click()
  await viewer.getByRole('button', { name: 'Edit pin' }).click()
  await viewer.getByRole('button', { name: 'Zoom in' }).click()
  await viewport.scrollIntoViewIfNeeded()
  const editingBox = await viewport.boundingBox()
  await page.mouse.move(editingBox!.x + 150, editingBox!.y + 55)
  await page.mouse.down()
  await page.mouse.move(editingBox!.x + 65, editingBox!.y + 55, { steps: 4 })
  await page.mouse.up()
  await expect.poll(() => viewport.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0)
  await expect(edit.getByLabel('Horizontal position (%)')).toHaveValue('65')
  await expect(edit.getByLabel('Vertical position (%)')).toHaveValue('42')
  await edit.getByRole('button', { name: 'Cancel' }).click()

  await viewer.getByRole('button', { name: 'Add pin' }).click()
  const unsaved = viewer.getByRole('form', { name: 'Add map pin' })
  await unsaved.getByLabel('Pin label').fill('Unsaved note')
  await expect(menu.getByRole('link', { name: 'Places', exact: true })).toHaveAttribute('aria-disabled', 'true')
  await page.goBack()
  await expect(unsaved.getByLabel('Pin label')).toHaveValue('Unsaved note')
  await expect(page.getByText('Save or cancel the pin before leaving this map.')).toBeVisible()
  await unsaved.getByRole('button', { name: 'Cancel' }).click()

  await page.reload()
  await expect(mapPin).toHaveAttribute('style', /left: 65%; top: 42%/)
  await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBe(640)
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('harbor-map.png'), fullPage: true })
  await page.getByRole('button', { name: 'Read', exact: true }).click()
  await expect(viewer.getByRole('button', { name: 'Add pin' })).toHaveCount(0)
  await viewer.getByRole('button', { name: 'Zoom in' }).click()
  await viewer.getByRole('button', { name: 'Board here', exact: true }).press('Enter')
  await viewer.getByRole('link', { name: 'Open Ferry terminal' }).click()
  await expect(page.getByRole('heading', { name: 'Ferry terminal', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.has('at')).toBe(false)
  const placeUrl = page.url()
  await page.goBack()
  await expect(viewer.getByRole('button', { name: 'Board here', exact: true })).toBeVisible()
  await expect(viewer.locator('output[aria-label="Map zoom"]')).toHaveText('150%')
  await expect(viewer.getByRole('region', { name: 'Selected pin' })).toContainText('Board here')
  expect(page.url()).toBe(mapUrl)
  await page.goForward()
  await expect(page.getByRole('heading', { name: 'Ferry terminal', exact: true })).toBeVisible()
  expect(page.url()).toBe(placeUrl)

  const phone = await browser.newContext({
    storageState: await page.context().storageState(), viewport: { width: 320, height: 840 }, hasTouch: true,
  })
  try {
    const screen = await phone.newPage()
    await screen.goto(mapUrl)
    await screen.getByRole('button', { name: 'Board here', exact: true }).tap()
    await expect(screen.getByRole('link', { name: 'Open Ferry terminal' })).toBeVisible()
    expect(await screen.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
    if (process.env.CGS_E2E_CAPTURE === '1') await screen.screenshot({ path: info.outputPath('harbor-map-mobile.png'), fullPage: true })
  } finally {
    await phone.close()
  }
  const stranger = await browser.newContext()
  try {
    expect((await stranger.request.get(imagePath!)).status()).toBe(401)
    const other = await stranger.newPage()
    await other.goto('/')
    await other.getByLabel('Username').fill('e2e-other')
    await other.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
    await other.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(other.getByRole('button', { name: 'Create world' })).toBeVisible()
    expect((await stranger.request.get(imagePath!)).status()).toBe(404)
  } finally {
    await stranger.close()
  }

  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await menu.getByRole('link', { name: 'Maps', exact: true }).click()
  await page.getByRole('button', { name: 'Add map reference', exact: true }).click()
  const legacy = page.getByRole('form', { name: 'Add map reference' })
  await legacy.getByLabel('Entry name').fill('Old harbor chart')
  await legacy.getByLabel('Asset location').fill('archive/chart.png')
  await legacy.getByLabel('Initial facts start at time').fill('0')
  await legacy.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('archive/chart.png')
  const oldMap = new URL(page.url()).searchParams.get('entry')
  await page.getByRole('button', { name: 'Attach map image' }).click()
  const attachment = page.getByRole('form', { name: 'Attach map image' })
  await attachment.getByLabel('Map image').setInputFiles(file)
  await attachment.getByRole('button', { name: 'Attach image' }).click()
  await expect(viewer.getByRole('img', { name: 'Old harbor chart map image' })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(oldMap)
  await showTime(page, 0)
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('archive/chart.png')
})

test('nests actions and preserves canonical chronology when the outline changes', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page)
  await createEntry(page, 'Milk', 'Item')
  await fact(page, 'Status', 'On shelf')
  await createEntry(page, 'Market', 'Place')
  await createEntry(page, 'Parking', 'Place')
  await createEntry(page, 'Mira', 'Character')
  const miraUrl = page.url()
  const miraId = new URL(miraUrl).searchParams.get('entry')!
  await createEntry(page, 'Ivo', 'Character')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline' }).click()
  const timeline = page.getByRole('region', { name: 'World timeline' })
  const card = (name: string) => timeline.getByRole('article', { name, exact: true })
  async function group(name: string, parent?: string) {
    if (parent) await card(parent).getByRole('button', { name: 'Add segment' }).click()
    else await page.getByRole('button', { name: 'New group' }).click()
    const form = page.getByRole('form', { name: parent ? 'Add segment' : 'New event group' })
    await form.getByLabel('Group name').fill(name)
    await form.getByRole('button', { name: 'Save event group' }).click()
    await expect(card(name)).toBeVisible()
  }
  async function action(name: string, parent: string, place: string, participant: string, tick: number, change = false) {
    await card(parent).getByRole('button', { name: 'Record action' }).click()
    const form = page.getByRole('form', { name: 'Record action' })
    await form.getByLabel('Event name').fill(name)
    await form.getByLabel('Event time').fill(String(tick))
    await form.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: place, exact: true }).check()
    await form.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: participant }).check()
    if (change) {
      await form.getByRole('button', { name: 'Add a state change' }).click()
      const row = form.getByRole('group', { name: 'Change 1' })
      await row.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: 'Milk' })
      await row.getByLabel('Value', { exact: true }).fill('In cart')
    }
    await form.getByRole('button', { name: 'Save action' }).click()
    await expect(card(name)).toBeVisible()
  }

  await group('Grocery trip')
  await group('Arrival', 'Grocery trip')
  await action('Park the car', 'Arrival', 'Parking', 'Ivo', 12)
  await group('Find dairy', 'Grocery trip')
  await group('Ask for help', 'Find dairy')
  await group('Talk to the clerk', 'Ask for help')
  await action('Place milk in cart', 'Talk to the clerk', 'Market', 'Mira', 12, true)
  await action('Count returned baskets', 'Talk to the clerk', 'Market', 'Ivo', 13)
  const id = await card('Place milk in cart').getAttribute('id')
  await card('Place milk in cart').getByRole('button', { name: 'Move or reorder' }).click()
  const edit = page.getByRole('form', { name: 'Move or reorder event' })
  await edit.getByRole('combobox', { name: 'Parent event (optional)', exact: true }).selectOption({ label: 'Find dairy' })
  await edit.getByRole('button', { name: 'Save position' }).click()
  await expect(card('Place milk in cart')).toHaveAttribute('id', id!)
  await expect(card('Place milk in cart').getByRole('region', { name: 'State changes' })).toContainText('On shelf → In cart')
  await timeline.getByRole('button', { name: 'Chronology' }).click()
  await expect(timeline.getByRole('region', { name: 'Time 12', exact: true }).getByRole('article')).toHaveCount(2)
  await timeline.getByRole('combobox', { name: 'Filter by place' }).selectOption({ label: 'Market' })
  await expect(card('Park the car')).toHaveCount(0)
  await expect(card('Place milk in cart')).toContainText('Grocery trip → Find dairy')
  await expect(card('Count returned baskets')).toBeVisible()
  await timeline.getByRole('combobox', { name: 'Filter by involvement' }).selectOption({ label: 'Mira' })
  await expect(card('Count returned baskets')).toHaveCount(0)
  await expect(page).toHaveURL(/event=/)
  await page.reload()
  await expect(card('Place milk in cart')).toHaveAttribute('id', id!)
  await card('Grocery trip').getByRole('button', { name: 'Collapse', exact: true }).press('Enter')
  await expect(card('Place milk in cart')).toHaveCount(0)
  await card('Grocery trip').getByRole('button', { name: 'Expand', exact: true }).press('Enter')
  await card('Find dairy').getByRole('button', { name: 'Expand', exact: true }).press('Enter')
  await expect(card('Place milk in cart')).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await timeline.screenshot({ path: info.outputPath('event-outline.png') })
  const timelineUrl = page.url()
  const worldRecords = (await readWiki(page, '/timeline')).timeline!
  const groupRecord = worldRecords.find(event => event.name === 'Grocery trip')!
  const milkRecord = worldRecords.find(event => event.name === 'Place milk in cart')!
  expect(groupRecord).toMatchObject({ display_start: 12, display_end: 13 })
  await page.goto(miraUrl)
  await showTime(page, 12)
  const history = page.getByRole('region', { name: 'Dated events', exact: true })
  const historyGroup = history.getByRole('article', { name: 'Grocery trip', exact: true })
  const historyAction = history.getByRole('article', { name: 'Place milk in cart', exact: true })
  await expect(historyGroup).toContainText('Time 12 to 13')
  await expect(historyAction).toHaveAttribute('id', id!)
  await expect(history.getByRole('article', { name: 'Count returned baskets' })).toHaveCount(0)
  await historyGroup.getByRole('button', { name: 'Collapse', exact: true }).press('Enter')
  await expect(historyAction).toHaveCount(0)
  await historyGroup.getByRole('button', { name: 'Expand', exact: true }).press('Enter')
  await expect(historyAction).toBeVisible()
  const miraArticle = (await readWiki(page, '/entries/' + miraId, { at: 12 })).article!
  expect(miraArticle.events).toEqual([milkRecord])
  expect(miraArticle.event_ancestors).toContainEqual(groupRecord)
  await page.goto(timelineUrl)
  await showAs(page, 'Mira', 12)
  await expect(page.getByRole('region', { name: 'Character event reports' })).toContainText('No event reports learned by this time.')
  await expect(timeline).toHaveCount(0)
})

test('classifies parallel events and corrects several saved effects together', async ({ page }, info) => {
  test.setTimeout(150_000)
  await openWiki(page)
  page.setDefaultTimeout(8_000)
  await createEntry(page, 'Station operator', 'Character')
  await fact(page, 'Status', 'Traveling')
  await createEntry(page, 'Visiting engineer', 'Character')
  await createEntry(page, 'East pump house', 'Place')
  await createEntry(page, 'West intake', 'Place')
  await createEntry(page, 'Project register', 'Source')
  await createEntry(page, 'Circulation pump', 'Item')
  await fact(page, 'Status', 'Idle')
  const pumpUrl = page.url()
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  const timeline = page.getByRole('region', { name: 'World timeline' })
  const card = (name: string) => timeline.getByRole('article', { name, exact: true })
  await page.getByRole('button', { name: 'New group' }).click()
  const project = page.getByRole('form', { name: 'New event group' })
  await project.getByLabel('Group name').fill('Waterworks renewal')
  await project.getByRole('combobox', { name: 'Significance', exact: true }).selectOption({ label: 'Major' })
  await project.getByLabel('Earliest time (optional)').fill('0')
  await project.getByLabel('Latest time (optional)').fill('16')
  await project.getByRole('button', { name: 'Save event group' }).click()
  for (const name of ['East crew', 'West crew']) {
    await card('Waterworks renewal').getByRole('button', { name: 'Add segment' }).click()
    const group = page.getByRole('form', { name: 'Add segment' })
    await group.getByLabel('Group name').fill(name)
    await group.getByRole('button', { name: 'Save event group' }).click()
    await expect(card(name)).toBeVisible()
  }
  await card('East crew').getByRole('button', { name: 'Record action' }).click()
  const action = page.getByRole('form', { name: 'Record action' })
  await action.getByLabel('Event name').fill('Start circulation')
  await action.getByRole('combobox', { name: 'Significance', exact: true }).selectOption({ label: 'Minor' })
  await action.getByLabel('Event time').fill('7')
  await action.getByText('Event duration', { exact: true }).click()
  await action.getByLabel('Start time (optional)').fill('6')
  await action.getByLabel('End time (optional)').fill('9')
  await action.getByRole('group', { name: 'Performed by' }).getByRole('checkbox', { name: 'Station operator' }).check()
  await action.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Visiting engineer' }).check()
  await action.getByRole('group', { name: 'Targets' }).getByRole('checkbox', { name: 'Project register' }).check()
  await action.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'East pump house' }).check()
  await action.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Project register' })
  const changes = [['Circulation pump', 'Active'], ['Station operator', 'On station'], ['East pump house', 'Operating']]
  for (const [index, [entity, value]] of changes.entries()) {
    await action.getByRole('button', { name: index ? 'Add another change' : 'Add a state change' }).click()
    const change = action.getByRole('group', { name: 'Change ' + (index + 1), exact: true })
    await change.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: entity })
    await change.getByLabel('Value', { exact: true }).fill(value)
  }
  await action.getByRole('button', { name: 'Save action' }).click()
  const activation = card('Start circulation')
  await expect(activation).toContainText('Minor · Time 6 to 9')
  const eventId = await activation.getAttribute('id')

  await card('West crew').getByRole('button', { name: 'Record action' }).click()
  await action.getByLabel('Event name').fill('Sample at intake')
  await action.getByRole('combobox', { name: 'Significance', exact: true }).selectOption({ label: 'Major' })
  await action.getByLabel('Event time').fill('7')
  await action.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'West intake' }).check()
  await action.getByRole('button', { name: 'Save action' }).click()
  await card('West crew').getByRole('button', { name: 'Edit details' }).click()
  const branch = page.getByRole('form', { name: 'Edit event group' })
  await branch.getByRole('group', { name: 'Related actions and occurrences' }).getByRole('checkbox', { name: 'Start circulation' }).check()
  await branch.getByRole('button', { name: 'Save event group' }).click()
  await card('West crew').getByRole('button', { name: 'Start circulation', exact: true }).click()
  await expect(activation).toHaveAttribute('id', eventId!)
  await expect(activation).toHaveAttribute('data-selected', 'true')

  await timeline.getByRole('button', { name: 'Chronology' }).click()
  await expect(timeline.getByRole('region', { name: 'Time 7', exact: true }).getByRole('article')).toHaveCount(2)
  const significance = timeline.getByRole('combobox', { name: 'Filter by significance', exact: true })
  await significance.selectOption({ label: 'Major' })
  await expect(timeline.getByRole('region', { name: 'Event groups' }).getByRole('article', { name: 'Waterworks renewal' })).toBeVisible()
  await expect(card('Sample at intake')).toBeVisible()
  await expect(activation).toHaveCount(0)
  if (process.env.CGS_E2E_CAPTURE === '1') await timeline.screenshot({ path: info.outputPath('major-timeline.png') })
  await timeline.getByRole('button', { name: 'Outline' }).click()
  await significance.selectOption({ label: 'Minor' })
  await expect(card('East crew')).toBeVisible()
  await expect(card('West crew')).toHaveCount(0)
  await expect(activation).toContainText('Minor')
  await significance.selectOption({ label: 'All events' })

  await page.goto(pumpUrl)
  await showTime(page, 7)
  const changed = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'From time 7' })
  await changed.getByRole('button', { name: 'Record observation' }).click()
  const observation = page.getByRole('form', { name: 'Record observation' })
  await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Visiting engineer' })
  await observation.getByLabel('Learned at').fill('7')
  await observation.getByRole('button', { name: 'Save observation' }).click()
  await expect(page.getByRole('region', { name: 'Recorded observations' })).toContainText('Visiting engineer learned at time 7')
  const related = page.getByRole('region', { name: 'Dated events' }).getByRole('article', { name: 'Start circulation', exact: true })
  await related.getByRole('button', { name: 'View in world timeline' }).click()
  await activation.getByRole('button', { name: 'Correct event date' }).click()
  const correction = page.getByRole('form', { name: 'Correct event date' })
  await correction.getByLabel('Corrected event time').fill('8')
  await correction.getByRole('button', { name: 'Save corrected date' }).click()
  await expect(activation).toContainText('Minor · Time 7 to 10')
  await expect(activation).toHaveAttribute('id', eventId!)
  await activation.getByRole('button', { name: 'Correct event date' }).click()
  await correction.getByLabel('Corrected event time').fill('15')
  await correction.getByRole('button', { name: 'Save corrected date' }).click()
  await expect(page.getByRole('alert')).toContainText('Choose a group that includes those dates')
  await correction.getByRole('button', { name: 'Cancel' }).click()
  await page.reload()
  await expect(activation).toContainText('Minor · Time 7 to 10')
  const effects = activation.getByRole('region', { name: 'State changes' })
  for (const [entity, value] of changes) {
    await expect(effects.getByRole('listitem').filter({ hasText: entity })).toContainText(value)
  }
  await effects.getByRole('link', { name: 'Circulation pump', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('Active')
  await expect(page.getByRole('region', { name: 'Consistency findings' })).toContainText('source of a recorded observation changed')
  await expect(page.getByRole('region', { name: 'Recorded observations' })).toContainText('About time 7')
  await showTime(page, 7)
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('Idle')
  const savedTimeline = await readWiki(page, '/timeline', { at: 8 })
  const ids = new Map(savedTimeline.entries.map(entry => [entry.name, entry.id]))
  const circulation = savedTimeline.timeline?.find(event => event.name === 'Start circulation')
  expect(circulation).toMatchObject({
    id: expect.any(String), tick: 8, start_tick: 7, end_tick: 10, citation_id: ids.get('Project register'),
    links: expect.arrayContaining([
      { entry_id: ids.get('Station operator'), role: 'performer' },
      { entry_id: ids.get('Visiting engineer'), role: 'participant' },
      { entry_id: ids.get('East pump house'), role: 'place' },
      { entry_id: ids.get('Project register'), role: 'target' },
    ]),
  })
  expect(eventId).toContain(circulation!.id)
  for (const [name, value] of changes) {
    const id = ids.get(name)!
    const record = circulation!.changes.find(change => change.entry_id === id)!
    expect(record).toMatchObject({ field: 'status', value })
    const article = (await readWiki(page, '/entries/' + id, { at: 8 })).article!
    expect(article.assertions).toContainEqual(expect.objectContaining({
      id: record.id, declared_interval: expect.objectContaining({ from_tick: 8 }), field: 'status', value, event_id: circulation!.id,
    }))
  }
  const pumpPath = '/entries/' + ids.get('Circulation pump')
  const engineerId = ids.get('Visiting engineer')!
  const scoped = await readWiki(page, pumpPath, { at: 8, view_as: engineerId })
  expect(scoped.article?.observations).toContainEqual(expect.objectContaining({
    field: 'status', value: 'Active', learned_at: 7, about_tick: 7,
  }))
  expect(scoped.article?.assertions).toBeUndefined()
  expect((await readWiki(page, '/timeline', { at: 8, view_as: engineerId })).timeline).toEqual([])
  await showAs(page, 'Visiting engineer', 8)
  await expect(page.getByRole('region', { name: 'Character knowledge' })).toContainText('Active')
  await expect(page.getByRole('region', { name: 'Dated events' })).toHaveCount(0)
})

test('authors and inspects the Cedar Gate timeline through ordinary Wiki controls', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Cedar Gate', 'Place')
  await fact(page, 'Status', 'Closed')
  await fact(page, 'Description', 'Reserved reason for opening', { secret: true })
  await createEntry(page, 'Mira', 'Character')
  await createEntry(page, 'East Tower', 'Place')
  await createEntry(page, 'Cedar Harbor', 'Place')
  await createEntry(page, 'Bell keeper', 'Character')
  await createEntry(page, 'Watch', 'Group')
  await createEntry(page, 'Harbor Guild', 'Group')
  await createEntry(page, 'Harbor shift log', 'Source')
  await createEntry(page, 'Left ankle', 'Body part')
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Places', exact: true }).click()

  await openEntry(page, 'Cedar Gate', 'Place')
  await showTime(page, 0)
  await page.getByRole('button', { name: 'Record dated change' }).click()
  let event = page.getByRole('form', { name: 'Record dated change' })
  await event.getByLabel('Event name').fill('The gate opens')
  await event.getByLabel('Event time').fill('10')
  await event.getByLabel('Value', { exact: true }).fill('Open')
  await event.getByRole('button', { name: 'Save dated change' }).click()
  const atTime = page.getByRole('region', { name: 'Facts at the selected time' })
  await expect(atTime.getByText('Closed', { exact: true })).toBeVisible()
  await showTime(page, 10)
  await expect(atTime.getByText('Open', { exact: true })).toBeVisible()

  const opening = page.getByRole('region', { name: 'Fact history' }).getByRole('listitem').filter({ hasText: 'From time 10' })
  await opening.getByRole('button', { name: 'Record observation' }).click()
  const observation = page.getByRole('form', { name: 'Record observation' })
  await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Mira' })
  await observation.getByLabel('Learned at').fill('11')
  await observation.getByRole('button', { name: 'Save observation' }).click()
  await expect(page.getByText('Mira learned at time 11', { exact: false })).toBeVisible()

  await discover(page, 'Mira', 1)
  await showAs(page, 'Mira', 10)
  const knowledge = page.getByRole('region', { name: 'Character knowledge' })
  await expect(knowledge.getByText('No recorded knowledge', { exact: false })).toBeVisible()
  await expect(page.getByText('Reserved reason for opening', { exact: true })).toHaveCount(0)
  await showTime(page, 11)
  await expect(knowledge.getByText('Open', { exact: true })).toBeVisible()
  await page.reload()
  await expect(knowledge.getByText('Open', { exact: true })).toBeVisible()
  await showAs(page, 'Author', 11)
  await expect(atTime.getByText('Open', { exact: true })).toBeVisible()

  await opening.getByRole('button', { name: 'Correct value' }).click()
  const correction = page.getByRole('form', { name: 'Correct value' })
  await correction.getByLabel('Value', { exact: true }).fill('Ajar')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(atTime.getByText('Ajar', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Dated events' }).getByRole('article')).toHaveCount(1)
  await expect(page.getByRole('region', { name: 'Consistency findings' })).toContainText('source of a recorded observation changed')
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('wiki-author.png') })

  await showTime(page, 0)
  await expect(atTime.getByText('Closed', { exact: true })).toBeVisible()
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await openEntry(page, 'Mira', 'Character')
  await fact(page, 'Location', 'East Tower', { reference: true })
  await fact(page, 'Primary affiliation', 'Watch', { reference: true })
  await fact(page, 'Height (cm)', '160')
  const miraId = new URL(page.url()).searchParams.get('entry')
  await page.getByRole('region', { name: 'Health records', exact: true }).getByRole('button', { name: 'New health record' }).click()
  const health = page.getByRole('form', { name: 'New health record' })
  await health.getByLabel('Entry name').fill('Ankle strain')
  await health.getByLabel('Condition start time').fill('5')
  await health.getByRole('combobox', { name: 'Affected body part' }).selectOption({ label: 'Left ankle' })
  await health.getByRole('combobox', { name: 'Course status' }).selectOption('Resolved')
  await health.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Ankle strain' })).toBeVisible()
  const healthId = new URL(page.url()).searchParams.get('entry')
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const bell = page.getByRole('form', { name: 'New event' })
  await bell.getByLabel('Event name').fill('Shift bell')
  await bell.getByLabel('Event time').fill('10')
  await bell.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Bell keeper', exact: true }).check()
  await bell.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(page.getByRole('article', { name: 'Shift bell', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Harbor transfer')
  await event.getByLabel('Event time').fill('4')
  await event.getByRole('combobox', { name: 'Source article' }).selectOption({ label: 'Harbor shift log' })
  for (const [index, [entry, field, value]] of [
    ['Mira', 'Location', 'Cedar Harbor'], ['Mira', 'Primary affiliation', 'Harbor Guild'], ['Ankle strain', 'Course status', 'Ongoing'],
  ].entries()) {
    await event.getByRole('button', { name: index ? 'Add another change' : 'Add a state change' }).click()
    const change = event.getByRole('group', { name: 'Change ' + (index + 1), exact: true })
    await change.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: entry })
    await change.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: field })
    await change.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: value })
  }
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Ankle strain starts at time 5')
  expect((await readWiki(page, '/timeline')).timeline?.some(item => item.name === 'Harbor transfer')).toBe(false)
  await event.getByLabel('Event time').fill('10')
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(page.getByRole('article', { name: 'Harbor transfer', exact: true })).toHaveCount(1)
  const originalTimeline = (await readWiki(page, '/timeline')).timeline!
  const originalTransfer = originalTimeline.find(item => item.name === 'Harbor transfer')!
  const originalBell = originalTimeline.find(item => item.name === 'Shift bell')!
  expect(originalTransfer.tick).toBe(10)
  expect(originalTransfer.changes).toEqual(expect.arrayContaining([
    expect.objectContaining({ entry_id: miraId, field: 'located_in', value: expect.any(String) }),
    expect.objectContaining({ entry_id: healthId, field: 'health_course', previous_value: 'Resolved', value: 'Ongoing' }),
  ]))
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await openEntry(page, 'Mira', 'Character')
  await showTime(page, 4)
  await expect(atTime.getByRole('link', { name: 'East Tower', exact: true })).toBeVisible()
  await showTime(page, 9)
  await expect(atTime.getByRole('link', { name: 'East Tower', exact: true })).toBeVisible()
  await expect(atTime.getByRole('link', { name: 'Watch', exact: true })).toBeVisible()
  await page.getByRole('region', { name: 'Health records', exact: true }).getByRole('link', { name: 'Ankle strain' }).click()
  await expect(atTime.getByText('Resolved', { exact: true })).toBeVisible()
  await showTime(page, 10)
  await expect(atTime.getByText('Ongoing', { exact: true })).toBeVisible()
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await openEntry(page, 'Mira', 'Character')
  await showTime(page, 10)
  await expect(atTime.getByRole('link', { name: 'Cedar Harbor', exact: true })).toBeVisible()
  await expect(atTime.getByRole('link', { name: 'Harbor Guild', exact: true })).toBeVisible()
  const events = page.getByRole('region', { name: 'Dated events' })
  await events.getByRole('button', { name: 'Correct event date' }).click()
  const move = page.getByRole('form', { name: 'Correct event date' })
  await move.getByLabel('Corrected event time').fill('11')
  await move.getByRole('button', { name: 'Save corrected date' }).click()
  await expect(move).toHaveCount(0)
  const correctedTimeline = (await readWiki(page, '/timeline')).timeline!
  expect(correctedTimeline.find(item => item.id === originalTransfer.id)).toMatchObject({
    tick: 11, changes: originalTransfer.changes,
  })
  expect(correctedTimeline.find(item => item.id === originalBell.id)).toMatchObject({ tick: 10, changes: [] })
  expect(new URL(page.url()).searchParams.get('entry')).toBe(miraId)
  await expect(events.getByRole('article')).toHaveCount(1)
  await showTime(page, 10)
  await expect(atTime.getByRole('link', { name: 'East Tower', exact: true })).toBeVisible()
  await expect(atTime.getByRole('link', { name: 'Watch', exact: true })).toBeVisible()
  await showTime(page, 11)
  await expect(atTime.getByRole('link', { name: 'Cedar Harbor', exact: true })).toBeVisible()
  await expect(atTime.getByRole('link', { name: 'Harbor Guild', exact: true })).toBeVisible()
  await showTime(page, 10)
  const height = page.getByRole('region', { name: 'Fact history', exact: true }).getByRole('listitem').filter({ hasText: 'Height (cm)' })
  await height.getByRole('button', { name: 'Correct value' }).click()
  const heightCorrection = page.getByRole('form', { name: 'Correct value' })
  await heightCorrection.getByLabel('Value', { exact: true }).fill('165')
  await heightCorrection.getByRole('button', { name: 'Save correction' }).click()
  await expect(atTime.getByText('165', { exact: true })).toBeVisible()
  await expect(events.getByRole('article')).toHaveCount(1)
  await page.getByRole('region', { name: 'Health records', exact: true }).getByRole('link', { name: 'Ankle strain' }).click()
  await expect(atTime.getByText('Resolved', { exact: true })).toBeVisible()
  await showTime(page, 11)
  await page.reload()
  await expect(atTime.getByText('Ongoing', { exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(healthId)
  const subject = page.getByRole('region', { name: 'Fact history', exact: true }).getByRole('listitem').filter({ hasText: 'Affected individual' })
  await subject.getByRole('button', { name: 'Correct value' }).click()
  const onset = page.getByRole('form', { name: 'Correct value' })
  await expect(onset).toContainText('Harbor transfer')
  if (process.env.CGS_E2E_CAPTURE === '1') await onset.screenshot({ path: info.outputPath('corrected-health-onset.png') })
  await onset.getByLabel('Condition start time').fill('4')
  await onset.getByRole('button', { name: 'Save correction' }).click()
  await expect(subject).toContainText('From time 4')
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  const bellTime = page.getByRole('region', { name: 'Time 10', exact: true })
  const savedBell = bellTime.getByRole('article', { name: 'Shift bell', exact: true })
  await expect(savedBell.getByRole('link', { name: 'Bell keeper', exact: true })).toBeVisible()
  await expect(savedBell.getByText('State changes', { exact: true })).toHaveCount(0)
})

test('recovers the same Wiki save after the response is lost and the page refreshes', async ({ page }) => {
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  const keys: string[] = []
  await page.route('**/api/v1/worlds/*/wiki/changes', async (route) => {
    keys.push(route.request().headers()['idempotency-key'])
    if (keys.length === 1) {
      expect((await route.fetch()).status()).toBe(200)
      await route.abort('failed')
    } else {
      await route.continue()
    }
  })
  await page.getByRole('button', { name: 'New entry' }).click()
  await page.getByLabel('Entry name').fill('Recovered record')
  await page.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('alert')).toContainText('couldn’t confirm the save')
  await page.reload()
  await page.getByRole('button', { name: 'Retry save' }).click()
  await expect(page.getByRole('heading', { name: 'Recovered record', exact: true })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Recovered record Character' })).toHaveCount(1)
  expect(keys).toHaveLength(2)
  expect(keys[0]).toBe(keys[1])
})

test('preserves the visible stale Wiki edit until the owner chooses to discard it', async ({ page }) => {
  await openWiki(page)
  await createEntry(page, 'Tidal survey memo', 'Place')
  const bookmark = page.url()
  const entryId = new URL(bookmark).searchParams.get('entry')!
  await page.getByRole('button', { name: 'Edit overview', exact: true }).click()
  const firstOverview = page.getByRole('textbox', { name: 'Overview', exact: true })
  await firstOverview.fill('Older unsaved memo')
  const second = await page.context().newPage()
  try {
    await second.goto(bookmark)
    await second.getByRole('button', { name: 'Edit overview', exact: true }).click()
    await second.getByRole('textbox', { name: 'Overview', exact: true }).fill('Revised survey memo')
    await second.getByRole('button', { name: 'Save overview' }).click()
    await expect(second.getByText('Revised survey memo', { exact: true })).toBeVisible()
  } finally {
    await second.close()
  }

  await page.getByRole('button', { name: 'Save overview' }).click()
  await expect(page.getByRole('alert')).toContainText('The Wiki changed in another tab')
  await expect(firstOverview).toHaveValue('Older unsaved memo')
  expect((await readWiki(page, '/entries/' + entryId)).article?.overview).toBe('Revised survey memo')
  await page.getByRole('button', { name: 'Reload and discard edit' }).click()
  await expect(firstOverview).toHaveCount(0)
  await expect(page.getByText('Revised survey memo', { exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(entryId)
})

test('recovers a Timeline save with exactly one event and one dated effect', async ({ page }) => {
  await openWiki(page, 'Workspace save recovery')
  await createEntry(page, 'Calibration gate', 'Place')
  const placeId = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Status', 'Closed', { from: 1 })
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const form = page.getByRole('form', { name: 'New event', exact: true })
  await form.getByLabel('Event name').fill('Calibration gate opens')
  await form.getByLabel('Event time').fill('6')
  await form.getByRole('button', { name: 'Add a state change', exact: true }).click()
  await form.getByRole('combobox', { name: 'Affected entry', exact: true }).selectOption({ label: 'Calibration gate' })
  await form.getByLabel('Value', { exact: true }).fill('Open')

  const attempts: { key: string; id: string }[] = []
  const changePath = '**/api/v1/worlds/*/wiki/changes'
  await page.route(changePath, async (route) => {
    const response = await route.fetch()
    expect(response.ok()).toBeTruthy()
    const saved = await response.json()
    attempts.push({ key: route.request().headers()['idempotency-key'], id: saved.record_id })
    if (attempts.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })
  await form.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('couldn’t confirm the save')
  await page.reload()
  await page.getByRole('button', { name: 'Retry save', exact: true }).click()
  const timeline = page.getByRole('region', { name: 'World timeline', exact: true })
  const event = timeline.getByRole('article', { name: 'Calibration gate opens', exact: true })
  await expect(event).toHaveCount(1)
  await expect(event).toHaveAttribute('data-selected', 'true')
  await page.unroute(changePath)
  expect(attempts).toHaveLength(2)
  expect(attempts[0].id).toBeTruthy()
  expect(attempts[0]).toEqual(attempts[1])
  expect(new URL(page.url()).searchParams.get('event')).toBe(attempts[0].id)
  await expect(event.getByRole('region', { name: 'State changes' })).toContainText('Open')

  const records = (await readWiki(page, '/entries/' + placeId, { at: 6 })).article?.assertions?.filter(row => row.field === 'status')
  expect(records).toEqual([
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 1, until_tick: 6 }), value: 'Closed', event_id: null }),
    expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 6, until_tick: null }), value: 'Open', event_id: attempts[0].id }),
  ])
})

test('uses the redesigned Wiki catalogs, global search, contextual history, and saved bookmarks', async ({ page, browser }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  const menu = page.getByRole('navigation', { name: 'Wiki sections' })
  const catalog = page.getByRole('navigation', { name: 'Wiki entries' })
  const views = page.getByRole('navigation', { name: 'Article views' })
  const choose = (name: string) => menu.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('region', { name: 'World Wiki overview' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Calendar settings' })).toHaveCount(0)
  await expect(page.getByLabel('View state at time')).toHaveCount(0)

  const search = page.getByRole('searchbox', { name: 'Search this world' })
  await search.fill('missing')
  await search.press('Enter')
  await expect(page.getByRole('region', { name: 'Search results' })).toContainText('No matching articles.')
  await page.getByRole('button', { name: 'Clear', exact: true }).click()

  await choose('Items')
  await expect(catalog).toContainText('No articles in this section yet.')
  await page.getByRole('button', { name: 'New item', exact: true }).click()
  const item = page.getByRole('form', { name: 'New item' })
  await item.getByLabel('Entry name').fill('Survey weight')
  await item.getByLabel('Mass (kg)').fill('12.5')
  await item.getByRole('button', { name: 'Save entry' }).click()
  await expect(item.getByRole('alert')).toContainText('Choose when the initial facts apply')
  await expect(item.getByLabel('Initial facts start at time')).toBeFocused()
  await item.getByLabel('Initial facts start at time').fill('7')
  await item.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Facts at time 7' })).toBeVisible()
  const weightId = new URL(page.url()).searchParams.get('entry')!
  await page.getByRole('button', { name: 'Record dated change', exact: true }).click()
  const event = page.getByRole('form', { name: 'Record dated change' })
  await event.getByLabel('Event name').fill('Inventory arrives')
  await event.getByLabel('Event time').fill('8')
  await event.getByLabel('Value', { exact: true }).fill('Stocked')
  await event.getByRole('button', { name: 'Save dated change' }).click()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('Stocked')
  await showTime(page, 8)
  await page.getByRole('region', { name: 'Fact history' }).getByRole('button', { name: 'View event', exact: true }).click()
  const timelineEvent = page.getByRole('region', { name: 'World timeline' }).getByRole('article', { name: 'Inventory arrives' })
  await expect(timelineEvent).toHaveAttribute('data-selected', 'true')
  await expect(page).toHaveURL(/event=/)
  await page.reload()
  await expect(timelineEvent).toHaveAttribute('data-selected', 'true')

  await choose('Vehicles')
  await page.getByRole('button', { name: 'New vehicle', exact: true }).click()
  const vehicle = page.getByRole('form', { name: 'New vehicle' })
  await vehicle.getByLabel('Entry name').fill('Survey ferry')
  await vehicle.getByLabel('Overview').fill('Carries survey equipment across the harbor.')
  await vehicle.getByLabel('Mass (kg)').fill('52.5')
  await vehicle.getByRole('button', { name: 'Save entry' }).click()
  await expect(vehicle.getByRole('alert')).toContainText('Choose when the initial facts apply')
  await expect(vehicle.getByLabel('Initial facts start at time')).toBeFocused()
  await vehicle.getByLabel('Initial facts start at time').fill('7')
  await vehicle.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Survey ferry', exact: true })).toBeVisible()
  const ferryId = new URL(page.url()).searchParams.get('entry')
  expect(ferryId).toBeTruthy()
  await views.getByRole('button', { name: 'Overview', exact: true }).click()
  expect(new URL(page.url()).searchParams.has('at')).toBe(false)
  await expect(page.getByLabel('View state at time')).toHaveCount(0)
  await page.getByRole('button', { name: 'Read', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Edit overview' })).toHaveCount(0)
  await expect(page.getByText('Carries survey equipment across the harbor.')).toBeVisible()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await page.getByRole('button', { name: 'Edit overview', exact: true }).click()
  await page.getByRole('textbox', { name: 'Overview', exact: true }).fill('Carries surveying crews and equipment.')
  await page.getByRole('button', { name: 'Save overview' }).click()
  await expect(page.getByText('Carries surveying crews and equipment.')).toBeVisible()
  await page.reload()
  await expect(page.getByText('Carries surveying crews and equipment.')).toBeVisible()
  await choose('Items')
  await catalog.getByRole('link', { name: 'Survey ferry Vehicle', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Survey ferry', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(ferryId)

  await choose('Places')
  await createEntry(page, 'Survey terminal', 'Place')
  await search.fill('survey ferry')
  await search.press('Enter')
  await page.getByRole('region', { name: 'Search results' }).getByRole('link', { name: 'Survey ferry Vehicle' }).click()
  await expect(page.getByRole('heading', { name: 'Survey ferry', exact: true })).toBeVisible()
  await expect(menu.getByRole('link', { name: 'Vehicles', exact: true })).toHaveAttribute('aria-current', 'page')
  expect(new URL(page.url()).searchParams.get('entry')).toBe(ferryId)
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('vehicle-workspace.png') })

  for (const [name, kind, plural, mass, contextualName, contextualId, contextualMass] of [
    ['Brass weight', 'Item', 'Items', '15.5', 'Survey weight', weightId, '12.5'],
    ['Survey sled', 'Vehicle', 'Vehicles', '65.5', 'Survey ferry', ferryId!, '52.5'],
  ]) {
    await choose('All articles')
    await page.getByRole('button', { name: 'New entry', exact: true }).click()
    const global = page.getByRole('form', { name: 'New entry' })
    await global.getByLabel('Entry type').selectOption({ label: kind })
    await global.getByLabel('Entry name').fill(name)
    await global.getByLabel('Mass (kg)').fill(mass)
    await global.getByRole('button', { name: 'Save entry' }).click()
    await expect(global.getByRole('alert')).toContainText('Choose when the initial facts apply')
    await expect(global.getByLabel('Initial facts start at time')).toBeFocused()
    await global.getByLabel('Initial facts start at time').fill('7')
    await global.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    const id = new URL(page.url()).searchParams.get('entry')!
    await choose(plural)
    for (const [articleName, articleId, expectedMass] of [[name, id, mass], [contextualName, contextualId, contextualMass]]) {
      await openEntry(page, articleName, kind)
      await showTime(page, 7)
      await page.reload()
      expect(new URL(page.url()).searchParams.get('entry')).toBe(articleId)
      const massRow = page.getByRole('region', { name: 'Facts at the selected time' })
        .getByText('Mass (kg)', { exact: true }).locator('..')
      await expect(massRow.locator('dd')).toHaveText(expectedMass)
      expect((await readWiki(page, '/entries/' + articleId, { at: 7 })).article?.assertions).toContainEqual(
        expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 7 }), field: 'mass_kg', value: expectedMass, }),
      )
    }
  }
  await choose('All articles')
  await page.getByRole('button', { name: 'New entry', exact: true }).click()
  const legacy = page.getByRole('form', { name: 'New entry' })
  await legacy.getByLabel('Entry name').fill('Old survey cart')
  await legacy.getByLabel('Entry type').selectOption('item')
  await legacy.getByLabel('Item type').selectOption({ label: 'Vehicle' })
  await legacy.getByLabel('Initial facts start at time').fill('0')
  await legacy.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Old survey cart', exact: true })).toBeVisible()
  const article = new URL(page.url())
  article.searchParams.set('section', 'library')
  await page.goto(article.href)
  await expect(menu.getByRole('link', { name: 'Vehicles', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByRole('heading', { name: 'Facts at time 0' })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('at')).toBe('0')
  expect(new URL(page.url()).searchParams.get('entry')).toBe(article.searchParams.get('entry'))
  await views.getByRole('button', { name: 'Overview', exact: true }).click()
  await expect(page.getByLabel('View state at time')).toHaveCount(0)
  await views.getByRole('button', { name: 'History', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('Vehicle')
  await showTime(page, 0)
  await expect(page.getByRole('heading', { name: 'Facts at time 0' })).toBeVisible()

  await choose('Maps')
  await expect(catalog).toContainText('measured layout in History')
  await page.getByRole('button', { name: 'Add map reference', exact: true }).click()
  const map = page.getByRole('form', { name: 'Add map reference' })
  await map.getByLabel('Entry name').fill('Survey chart')
  await map.getByLabel('Asset location').fill('documents/survey-chart.png')
  await map.getByLabel('Initial facts start at time').fill('4')
  await map.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Survey chart', exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('documents/survey-chart.png')

  const mobile = await browser.newContext({
    storageState: await page.context().storageState(), viewport: { width: 320, height: 840 }, hasTouch: true,
  })
  try {
    const phone = await mobile.newPage()
    await phone.goto(page.url())
    const mobileMenu = phone.getByRole('button', { name: 'Menu', exact: true })
    const mobileNav = phone.getByRole('navigation', { name: 'Wiki sections' })
    await expect(mobileNav).toBeHidden()
    await mobileMenu.tap()
    await expect(mobileMenu).toHaveAttribute('aria-expanded', 'true')
    for (const section of ['Characters', 'Places', 'Items', 'Vehicles', 'Maps', 'Timeline']) {
      await expect(mobileNav.getByRole('link', { name: section, exact: true })).toBeVisible()
    }
    await mobileNav.getByRole('link', { name: 'Vehicles', exact: true }).press('Enter')
    await expect(phone.getByRole('heading', { name: 'Vehicles', exact: true })).toBeVisible()
    await expect(mobileNav).toBeHidden()
    expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
    await phone.getByRole('button', { name: 'New entry', exact: true }).tap()
    const create = phone.getByRole('form', { name: 'New entry', exact: true })
    await create.getByLabel('Entry name').fill('Phone proof profile')
    await create.getByLabel('Height (cm)').fill('174')
    await create.getByRole('button', { name: 'Save entry', exact: true }).tap()
    await expect(create.getByRole('alert')).toContainText('Choose when the initial facts apply')
    const date = create.getByLabel('Initial facts start at time')
    await expect(date).toBeFocused()
    await date.fill('3')
    await create.getByRole('button', { name: 'Save entry', exact: true }).tap()
    await expect(phone.getByRole('heading', { name: 'Phone proof profile', exact: true })).toBeVisible()
    await mobileMenu.tap()
    const searchbox = phone.getByRole('searchbox', { name: 'Search this world' })
    await searchbox.fill('Phone proof profile')
    await searchbox.press('Enter')
    await phone.getByRole('region', { name: 'Search results', exact: true }).getByRole('link', { name: /Phone proof profile/ }).tap()
    await expect(phone.getByRole('heading', { name: 'Phone proof profile', exact: true })).toBeVisible()
    await showTime(phone, 3)
    await phone.reload()
    await expect(phone.getByRole('region', { name: 'Physical traits and condition' })).toContainText('174')
    if (process.env.CGS_E2E_CAPTURE === '1') await phone.screenshot({ path: info.outputPath('wiki-mobile.png') })
  } finally {
    await mobile.close()
  }
})

test('saves the world introduction and ordered encyclopedia sections through the Wiki', async ({ page }, info) => {
  await openWiki(page)
  const home = page.getByRole('region', { name: 'World Wiki overview' })
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  const worldPath = new URL(page.url()).pathname.replace(/wiki\/$/, '')
  await page.getByRole('button', { name: 'Edit world home' }).click()
  const introduction = 'A river valley where ferries, archives and farms share a changing landscape.'
  await page.getByRole('textbox', { name: 'Introduction', exact: true }).fill(introduction)
  await page.getByRole('button', { name: 'Save world home' }).click()
  await expect(home).toContainText(introduction)

  await nav.getByRole('link', { name: 'Groups & cultures', exact: true }).click()
  await page.getByRole('button', { name: 'New culture', exact: true }).click()
  await page.getByLabel('Entry name').fill('River cooperatives')
  await page.getByLabel('Overview', { exact: true }).fill('A network of independent towns that share transport and records.')
  await page.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'River cooperatives', exact: true })).toBeVisible()
  const articleUrl = page.url()
  await expect(page.getByRole('complementary', { name: 'Article facts' })).toContainText('Culture')
  await page.getByRole('button', { name: 'Edit sections', exact: true }).click()
  const editor = page.getByRole('form', { name: 'Edit article sections' })
  for (const [index, heading, body] of [
    [1, 'Archives', 'The riverside archive maintains the public ferry ledgers.'],
    [2, 'Origins', 'The towns began sharing routes after a long flood.'],
  ] as const) {
    await editor.getByRole('button', { name: 'Add section', exact: true }).click()
    const section = editor.getByRole('group', { name: 'Section ' + index })
    await section.getByLabel('Section heading').fill(heading)
    await section.getByLabel('Section text').fill(body)
  }
  await editor.getByRole('button', { name: 'Move section 2 up' }).click()
  await editor.getByRole('button', { name: 'Save sections' }).click()
  const contents = page.getByRole('navigation', { name: 'Article contents' })
  await expect(contents.getByRole('link')).toHaveText(['Origins', 'Archives'])
  const link = contents.getByRole('link', { name: 'Archives' })
  const hash = await link.getAttribute('href')
  expect(hash).toMatch(/^#section-[0-9a-f-]+$/)
  await link.click()
  expect(new URL(page.url()).hash).toBe(hash)
  await page.reload()
  await expect(contents.getByRole('link')).toHaveText(['Origins', 'Archives'])
  await expect(page.getByText('The riverside archive maintains the public ferry ledgers.')).toBeVisible()
  await page.getByRole('button', { name: 'Read', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Edit sections' })).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('button', { name: 'Read', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('button', { name: 'Edit sections' })).toHaveCount(0)
  await expect(contents).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Search this world' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: info.outputPath('wiki-article.png'), fullPage: true })
  }

  await page.getByRole('navigation', { name: 'Article location' }).getByRole('link', { name: 'Groups & cultures' }).click()
  await expect(page.getByRole('heading', { name: 'Groups & cultures' })).toBeVisible()
  await page.goBack()
  await expect(contents).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(new URL(articleUrl).searchParams.get('entry'))
  await nav.getByRole('link', { name: 'World overview' }).click()
  await page.reload()
  await expect(home).toContainText(introduction)
  await expect(home.getByRole('link', { name: /Groups & cultures 1 article/ })).toBeVisible()
  await page.goto(worldPath)
  await page.getByRole('link', { name: 'Edit world home' }).click()
  await page.getByLabel('Choose an article').selectOption({ label: 'River cooperatives (Culture)' })
  await page.getByRole('button', { name: 'Feature article' }).click()
  await page.getByRole('button', { name: 'Save world home' }).click()
  await expect(home.getByRole('region', { name: 'Featured articles' })).toContainText('River cooperatives')
  await page.goto(worldPath)
  const featured = page.getByRole('region', { name: 'Featured articles' })
  await expect(featured.getByRole('link', { name: 'Culture River cooperatives' })).toHaveAttribute('href', /entry=/)
  await expect(page.getByText(introduction)).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('world-home.png'), fullPage: true })
  await featured.getByRole('link', { name: 'Culture River cooperatives' }).click()
  await expect(page.getByRole('heading', { name: 'River cooperatives' })).toBeVisible()
})

test('authors sources and approximate dates in the browser', async ({ page }) => {
  test.setTimeout(60_000)
  await openWiki(page)
  const nav = page.getByRole('navigation', { name: 'Wiki sections' })
  await nav.getByRole('link', { name: 'Sources', exact: true }).click()
  await page.getByRole('button', { name: 'New source' }).click()
  const source = page.getByRole('form', { name: 'New source' })
  await source.getByLabel('Entry name').fill('Surveyor ledger')
  await source.getByRole('combobox', { name: 'Medium', exact: true }).selectOption({ label: 'Document' })
  await source.getByLabel('Locator', { exact: true }).fill('Box 3, page 6')
  await source.getByRole('spinbutton', { name: 'Initial facts start at time' }).fill('0')
  await source.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Surveyor ledger' })).toBeVisible()

  await nav.getByRole('link', { name: 'Timeline', exact: true }).click()
  const timeline = page.getByRole('region', { name: 'World timeline' })
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Survey expedition')
  await event.getByLabel('Date precision').selectOption('bounded')
  await event.getByLabel('Earliest possible time').fill('21')
  await event.getByLabel('Latest possible time').fill('28')
  await event.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Surveyor ledger' })
  await expect(event.getByText('Applying a dated state change requires an exact effective time.')).toBeVisible()
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(timeline.getByRole('region', { name: 'Approximate dates' })).toContainText('Possible time 21 to 28')
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  await event.getByLabel('Event name').fill('Uncatalogued letter')
  await event.getByLabel('Date precision').selectOption('unknown')
  await event.getByRole('button', { name: 'Save event', exact: true }).click()
  await expect(event).toHaveCount(0)
  await page.reload()
  await expect(timeline.getByRole('region', { name: 'Unknown dates' })).toContainText('Uncatalogued letter')
  const savedDates = (await readWiki(page, '/timeline')).timeline!
  expect(savedDates.find(row => row.name === 'Survey expedition')).toMatchObject({
    date_precision: 'bounded', tick: null, start_tick: 21, end_tick: 28,
  })
  expect(savedDates.find(row => row.name === 'Uncatalogued letter')).toMatchObject({
    date_precision: 'unknown', tick: null, start_tick: null, end_tick: null,
  })
  await timeline.getByRole('link', { name: 'Surveyor ledger', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Surveyor ledger' })).toBeVisible()
  await createEntry(page, 'East floodgate', 'Place')
  await page.getByRole('button', { name: 'Record claim', exact: true }).click()
  const claim = page.getByRole('form', { name: 'Record claim', exact: true })
  await claim.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Status' })
  await claim.getByLabel('Value', { exact: true }).fill('Inspection pending')
  await claim.getByRole('combobox', { name: 'Statement date precision' }).selectOption('unknown')
  await claim.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: 'Surveyor ledger' })
  await claim.getByRole('button', { name: 'Save claim', exact: true }).click()
  await expect(claim).toHaveCount(0)
  const claims = page.getByRole('region', { name: 'Attributed claims' })
  await expect(claims).toContainText('Statement date unknown')
  const claimAnchor = await claims.getByRole('listitem').getAttribute('id')
  await claims.getByRole('button', { name: 'Correct claim', exact: true }).click()
  const correction = page.getByRole('form', { name: 'Correct claim', exact: true })
  await correction.getByLabel('Value', { exact: true }).fill('Inspection completed')
  await correction.getByRole('button', { name: 'Save correction', exact: true }).click()
  await expect(correction).toHaveCount(0)
  await page.reload()
  await expect(claims.getByRole('listitem')).toHaveAttribute('id', claimAnchor!)
  await expect(claims).toContainText('Inspection completed')
  await expect(claims.getByRole('link', { name: 'Surveyor ledger', exact: true })).toBeVisible()
})

test('reopens competing claims, private observations and a belief with multiple sources', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  await createEntry(page, 'Courier', 'Character')
  const actorUrl = page.url()
  await createEntry(page, 'Station clerk', 'Character')
  await createEntry(page, 'Shift ledger', 'Source')
  await fact(page, 'Locator', 'Archive shelf 3')
  await createEntry(page, 'Dispatch bulletin', 'Source')
  await createEntry(page, 'Dispatch gate', 'Place')
  await fact(page, 'Status', 'Open')
  const subjectUrl = page.url()
  const subjectId = new URL(subjectUrl).searchParams.get('entry')!
  const claims = page.getByRole('region', { name: 'Attributed claims' })
  for (const [speaker, assessment, source] of [
    ['Station clerk', 'Closed', 'Shift ledger'], [null, 'Awaiting inspection', 'Dispatch bulletin'],
  ] as const) {
    await page.getByRole('button', { name: 'Record claim', exact: true }).click()
    const form = page.getByRole('form', { name: 'Record claim' })
    await form.getByLabel('Value', { exact: true }).fill(assessment)
    if (speaker) await form.getByRole('combobox', { name: 'Speaker', exact: true }).selectOption({ label: speaker })
    await form.getByRole('combobox', { name: 'Source article', exact: true }).selectOption({ label: source })
    if (assessment === 'Closed') await form.getByRole('group', { name: 'Additional source articles' })
      .getByRole('checkbox', { name: 'Dispatch bulletin' }).check()
    await form.getByLabel('Statement time').fill('2')
    await form.getByRole('button', { name: 'Save claim' }).click()
    await expect(claims.getByRole('listitem').filter({ hasText: assessment })).toContainText(source)
  }
  await page.reload()
  const unattributed = claims.getByRole('listitem').filter({ hasText: 'Awaiting inspection' })
  await expect(unattributed.getByRole('link', { name: 'Dispatch bulletin', exact: true })).toBeVisible()
  expect((await readWiki(page, '/entries/' + subjectId, { at: 2 })).article?.claims).toContainEqual(
    expect.objectContaining({ field: 'status', value: 'Awaiting inspection', speaker_id: null, citation_id: expect.any(String) }),
  )
  const clerkClaim = claims.getByRole('listitem').filter({ hasText: 'Station clerk' })
  await expect(clerkClaim.getByRole('link', { name: 'Dispatch bulletin' })).toBeVisible()
  await expect(clerkClaim.getByRole('link', { name: 'Shift ledger' })).toBeVisible()
  const observe = async (button: ReturnType<Page['getByRole']>, time: string, note: string, restricted = false) => {
    await button.click()
    const form = page.getByRole('form', { name: 'Record observation' })
    await form.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Courier' })
    await form.getByLabel('Learned at').fill(time)
    await form.getByLabel('How they learned it (optional)').fill(note)
    if (restricted) await expect(form.getByLabel('Author only')).toBeChecked()
    await form.getByRole('button', { name: 'Save observation' }).click()
    await expect(page.getByRole('region', { name: 'Recorded observations' })).toContainText(note)
  }
  await observe(clerkClaim.getByRole('button', { name: 'Record observation' }), '3', 'Heard the clerk at the counter.')
  await clerkClaim.getByRole('button', { name: 'Correct claim' }).click()
  const correction = page.getByRole('form', { name: 'Correct claim' })
  await expect(correction.getByRole('group', { name: 'Additional source articles' })
    .getByRole('checkbox', { name: 'Dispatch bulletin' })).toBeChecked()
  await correction.getByLabel('Value', { exact: true }).fill('May close later')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(clerkClaim).toContainText('May close later')
  await expect(page.getByRole('region', { name: 'Recorded observations' })).toContainText('Closed')

  const history = page.getByRole('region', { name: 'Fact history' })
  await createEntry(page, 'Signal board', 'Place')
  await fact(page, 'Status', 'Service suspended', { from: 3 })
  await observe(history.getByRole('listitem').filter({ hasText: 'Service suspended' }).getByRole('button', { name: 'Record observation' }),
    '4', 'Read the signal board.')
  await createEntry(page, 'Restricted log', 'Place')
  await fact(page, 'Status', 'Restricted route', { secret: true })
  await observe(history.getByRole('listitem').filter({ hasText: 'Restricted route' }).getByRole('button', { name: 'Record observation' }),
    '4', 'Read an author-only record.', true)

  await page.goto(actorUrl)
  await showTime(page, 4)
  await page.getByRole('button', { name: 'Record belief', exact: true }).click()
  const belief = page.getByRole('form', { name: 'Record belief', exact: true })
  await belief.getByRole('combobox', { name: 'Subject', exact: true }).selectOption({ label: 'Dispatch gate' })
  await belief.getByLabel('Value', { exact: true }).fill('Closed')
  await belief.getByLabel('Confidence (0–1, optional)').fill('0.65')
  await belief.getByLabel('Effective until (optional)').fill('8')
  await belief.getByRole('combobox', { name: 'Evidence (optional)', exact: true }).selectOption({ label: 'Dispatch gate · Status · Learned at 3' })
  await belief.getByRole('group', { name: 'Additional observations' }).getByRole('checkbox', { name: 'Signal board · Status · Learned at 4' }).check()
  await belief.getByRole('button', { name: 'Save belief' }).click()
  const beliefs = page.getByRole('region', { name: 'Beliefs', exact: true })
  await expect(beliefs).toContainText('Confidence 0.65')
  await page.reload()
  await expect(beliefs.getByRole('link', { name: 'Signal board · Learned at time 4' })).toBeVisible()
  await showAs(page, 'Courier', 3)
  await expect(beliefs).toContainText('No beliefs recorded for this time.')
  await showAs(page, 'Courier', 4)
  await expect(beliefs).toContainText('Confidence 0.65')
  const knowledge = page.getByRole('region', { name: 'Character knowledge' })
  await expect(knowledge).toContainText('Read the signal board.')
  await expect(knowledge).not.toContainText('Read an author-only record.')
  await expect(page.getByText('Restricted log', { exact: true })).toHaveCount(0)
  if (process.env.CGS_E2E_CAPTURE === '1') await beliefs.screenshot({ path: info.outputPath('scoped-belief-evidence.png') })
  await beliefs.getByRole('link', { name: 'Dispatch gate', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Dispatch gate', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Character knowledge' })).not.toContainText('Awaiting inspection')
  await beliefs.getByRole('link', { name: 'Additional observation' }).click()
  await expect(page.getByRole('heading', { name: 'Courier', exact: true })).toBeVisible()
  await expect(page).toHaveURL(/view_as=.*#wiki-record-/)
  await expect(knowledge).toContainText('Read the signal board.')

  await page.goto(subjectUrl)
  await showTime(page, 4)
  await expect(page.getByRole('region', { name: 'Facts at the selected time' })).toContainText('Open')
  await expect(claims).toContainText('Awaiting inspection')
  await observe(history.getByRole('listitem').filter({ hasText: 'Open' }).getByRole('button', { name: 'Record observation' }),
    '7', 'Saw the gate open.')

  await page.goto(actorUrl)
  await showTime(page, 4)
  await beliefs.getByRole('button', { name: 'Record belief change', exact: true }).click()
  const change = page.getByRole('form', { name: 'Record belief change' })
  await expect(change).toContainText('Dispatch gate · Status')
  await expect(change.getByLabel('Effective from')).toHaveValue('')
  await expect(change.getByLabel('Effective until (optional)')).toHaveValue('8')
  const desktop = page.viewportSize()
  if (desktop) await page.setViewportSize({ width: 390, height: 844 })
  await expect(change.getByRole('button', { name: 'Save belief change' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await change.screenshot({ path: info.outputPath('belief-change-narrow.png') })
  if (desktop) await page.setViewportSize(desktop)
  await change.getByLabel('Value', { exact: true }).fill('Open')
  await change.getByLabel('Effective from').fill('4')
  await change.getByLabel('Confidence (0–1, optional)').fill('0.9')
  await change.getByRole('combobox', { name: 'Evidence (optional)', exact: true }).selectOption({ label: 'Dispatch gate · Status · Learned at 7' })
  await change.getByRole('button', { name: 'Save belief change' }).click()
  await expect(page.getByText('Choose a time after the belief started and before it ended.', { exact: true })).toBeVisible()
  await expect(change.getByLabel('Value', { exact: true })).toHaveValue('Open')
  await change.getByLabel('Effective from').fill('7')
  await change.getByRole('button', { name: 'Save belief change' }).click()
  await expect(page).toHaveURL(/[?&]at=7(?:&|$)/)
  await expect(beliefs).toContainText('Dispatch gate · Status · Open')
  await expect(beliefs).toContainText('Confidence 0.9')
  await page.reload()
  await expect(beliefs).toContainText('From time 7 until time 8')
  await showAs(page, 'Courier', 6)
  await expect(beliefs).toContainText('Dispatch gate · Status · Closed')
  await expect(beliefs).toContainText('From time 4 until time 7')
  await expect(beliefs.getByRole('link', { name: 'Signal board · Learned at time 4' })).toBeVisible()
  await showAs(page, 'Courier', 7)
  await expect(beliefs).toContainText('Dispatch gate · Status · Open')
  await expect(beliefs.getByRole('button', { name: 'Record belief change' })).toHaveCount(0)
  await showAs(page, 'Courier', 8)
  await expect(beliefs).toContainText('No beliefs recorded for this time.')
})

test('authors biography, family, and related actions while keeping independent world history', async ({ page }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(8_000)
  await openWiki(page)
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Definitions' }).click()
  await createEntry(page, 'Ranger', 'Class')
  await createEntry(page, 'Ward Step', 'Ability')
  await createEntry(page, 'Tide Bell', 'Item')
  await createEntry(page, 'Harbor cooperative', 'Group')
  await sections.getByRole('link', { name: 'Places' }).click()
  await page.getByRole('button', { name: 'New place' }).click()
  const place = page.getByRole('form', { name: 'New place' })
  await place.getByLabel('Entry name').fill('Harbor Hall')
  await place.getByRole('combobox', { name: 'Place type' }).selectOption({ label: 'Building' })
  await place.getByLabel('Overview').fill('An old watch station overlooking the harbor.')
  await place.getByLabel('Initial facts start at time').fill('0')
  await place.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Harbor Hall', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'New place' }).click()
  await place.getByLabel('Entry name').fill('Upper Landing')
  await place.getByRole('combobox', { name: 'Place type' }).selectOption({ label: 'Room' })
  await place.getByRole('combobox', { name: 'Parent place' }).selectOption({ label: 'Harbor Hall' })
  await place.getByLabel('Initial facts start at time').fill('0')
  await place.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Upper Landing', exact: true })).toBeVisible()
  await createEntry(page, 'Quay', 'Place')

  await sections.getByRole('link', { name: 'Characters' }).click()
  await createEntry(page, 'Eleni', 'Character')
  await createEntry(page, 'Keeper', 'Character')
  await page.getByRole('button', { name: 'New character' }).click()
  const character = page.getByRole('form', { name: 'New character' })
  await character.getByLabel('Entry name').fill('Mira')
  await character.getByLabel('Overview').fill('A watch recruit who knows the harbor routes.')
  await character.getByLabel('Filter choices for Class').fill('Rang')
  await character.getByRole('combobox', { name: 'Class', exact: true }).selectOption({ label: 'Ranger' })
  const initialFacts = character.getByRole('group', { name: 'Initial facts' })
  await expect(initialFacts.getByLabel('Initial facts start at time')).toHaveValue('')
  await initialFacts.getByLabel('Initial facts start at time').fill('2')
  await expect(initialFacts.getByRole('combobox', { name: /location/i })).toHaveCount(0)
  await initialFacts.getByRole('combobox', { name: 'Birthplace', exact: true }).selectOption({ label: 'Upper Landing' })
  await initialFacts.getByRole('combobox', { name: 'Place of origin', exact: true }).selectOption({ label: 'Quay' })
  await initialFacts.getByText('Family and nationality', { exact: true }).click()
  await initialFacts.getByRole('group', { name: 'Nationality or citizenship' })
    .getByRole('checkbox', { name: 'Harbor cooperative' }).check()
  await initialFacts.getByRole('group', { name: 'Parents' }).getByRole('checkbox', { name: 'Eleni' }).check()
  await initialFacts.getByRole('group', { name: 'Siblings' }).getByRole('checkbox', { name: 'Keeper' }).check()
  await character.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Mira', exact: true })).toBeVisible()
  const miraUrl = new URL(page.url()).searchParams.get('entry')
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const spatial = facts.getByRole('region', { name: 'Spatial relationships' })
  const family = page.getByRole('region', { name: 'Family', exact: true })
  await expect(facts.getByRole('heading', { name: 'Facts at time 2' })).toBeVisible()
  await expect(facts.getByRole('link', { name: 'Ranger', exact: true })).toBeVisible()
  for (const article of ['Upper Landing', 'Quay', 'Harbor cooperative']) {
    await expect(facts.getByRole('link', { name: article, exact: true })).toBeVisible()
  }
  await expect(family.getByRole('link', { name: 'Eleni', exact: true })).toBeVisible()
  await expect(family.getByRole('link', { name: 'Keeper', exact: true })).toBeVisible()
  await expect(spatial.getByText('Location at this time', { exact: true })).toHaveCount(0)
  await fact(page, 'Location', 'Harbor Hall', { reference: true })
  await expect(spatial.getByRole('link', { name: 'Harbor Hall', exact: true })).toBeVisible()
  await showTime(page, 1)
  await expect(facts.getByRole('heading', { name: 'Facts at time 1' })).toBeVisible()
  await expect(spatial.getByRole('link', { name: 'Harbor Hall', exact: true })).toHaveCount(0)
  await showTime(page, 2)
  await expect(spatial.getByRole('link', { name: 'Harbor Hall', exact: true })).toBeVisible()
  await family.getByRole('link', { name: 'Keeper', exact: true }).click()
  await expect(family.getByRole('link', { name: 'Mira', exact: true })).toBeVisible()
  await family.getByRole('link', { name: 'Mira', exact: true }).click()
  await page.getByRole('button', { name: 'Record learned ability' }).click()
  const learned = page.getByRole('form', { name: 'Record learned ability' })
  await learned.getByRole('combobox', { name: 'Ability definition' }).selectOption({ label: 'Ward Step' })
  await learned.getByLabel('Learned at').fill('3')
  await learned.getByRole('button', { name: 'Save learned ability' }).click()
  const abilities = page.getByRole('region', { name: 'Learned abilities' })
  await expect(abilities).toContainText('No abilities learned by time 2.')
  await showTime(page, 3)
  await expect(abilities.getByRole('button', { name: 'Ward Step' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('character-article.png') })

  await sections.getByRole('link', { name: 'Timeline' }).click()
  await page.getByRole('button', { name: 'New group' }).click()
  const group = page.getByRole('form', { name: 'New event group' })
  await group.getByLabel('Group name').fill('Harbor shift')
  await group.getByRole('button', { name: 'Save event group' }).click()
  await page.getByRole('article', { name: 'Harbor shift' }).getByRole('button', { name: 'Record action' }).click()
  const action = page.getByRole('form', { name: 'Record action' })
  await action.getByLabel('Event name').fill('Mira reaches the landing')
  await action.getByLabel('Event time').fill('10')
  await action.getByLabel('What happened').fill('Mira crosses the final span.')
  await action.getByRole('group', { name: 'Performed by' }).getByRole('checkbox', { name: 'Mira' }).check()
  await action.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'Upper Landing' }).check()
  await action.getByText('Ability used', { exact: true }).click()
  await action.getByRole('combobox', { name: 'Ability definition' }).selectOption({ label: 'Ward Step' })
  await action.getByRole('combobox', { name: 'Used by' }).selectOption({ label: 'Mira' })
  await action.getByRole('button', { name: 'Add a state change' }).click()
  const change = action.getByRole('group', { name: 'Change 1' })
  await change.getByRole('combobox', { name: 'Affected entry' }).selectOption({ label: 'Mira' })
  await change.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Location' })
  await change.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: 'Upper Landing' })
  await action.getByRole('button', { name: 'Save action' }).click()
  const arrival = page.getByRole('article', { name: 'Mira reaches the landing' })
  await expect(arrival).toBeVisible()

  await page.getByRole('button', { name: 'New event' }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Evening bell')
  await event.getByLabel('Event time').fill('10')
  await event.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Keeper' }).check()
  await event.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'Quay' }).check()
  await event.getByRole('group', { name: 'Performed by' }).getByRole('checkbox', { name: 'Tide Bell' }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  await page.getByRole('region', { name: 'World timeline' }).getByRole('button', { name: 'Chronology' }).click()
  const sameTime = page.getByRole('region', { name: 'Time 10', exact: true })
  await expect(sameTime.getByRole('article')).toHaveCount(2)
  const bell = sameTime.getByRole('article', { name: 'Evening bell' })
  await expect(bell.getByRole('link', { name: 'Tide Bell' })).toBeVisible()
  await expect(bell.getByRole('region', { name: 'State changes' })).toHaveCount(0)
  await expect(arrival.getByRole('region', { name: 'State changes' })).toContainText('Location')
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('world-timeline.png') })

  await arrival.getByRole('region', { name: 'State changes' }).getByRole('link', { name: 'Mira', exact: true }).click()
  await expect(spatial.getByRole('link', { name: 'Upper Landing', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(miraUrl)
  const related = page.getByRole('region', { name: 'Dated events' })
  await expect(related.getByRole('article', { name: 'Harbor shift' })).toContainText('Enclosing event')
  await expect(related.getByRole('article', { name: 'Mira reaches the landing' })).toContainText('Performed by')
  await expect(related.getByRole('article', { name: 'Evening bell' })).toHaveCount(0)
  await page.reload()
  await expect(related.getByRole('article', { name: 'Mira reaches the landing' })).toBeVisible()
  await facts.getByRole('link', { name: 'Location history' }).click()
  const history = page.getByRole('region', { name: 'Fact history' })
  await expect(history.getByRole('listitem').filter({ hasText: 'From time 2 until time 10' })).toContainText('Harbor Hall')
  await expect(history.getByRole('listitem').filter({ hasText: 'From time 10' })).toContainText('Upper Landing')
  await showTime(page, 9)
  await expect(spatial.getByRole('link', { name: 'Harbor Hall', exact: true })).toBeVisible()
  await spatial.getByRole('link', { name: 'Harbor Hall', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Here at the selected time' }).getByRole('link', { name: 'Upper Landing' })).toBeVisible()
  await sections.getByRole('link', { name: 'Timeline' }).click()
  await showAs(page, 'Mira', 9)
  await expect(page.getByRole('region', { name: 'Character event reports' })).toContainText('No event reports learned by this time.')
  await expect(page.getByRole('region', { name: 'World timeline' })).toHaveCount(0)
  await expect(page.getByRole('article', { name: 'Evening bell' })).toHaveCount(0)
})

test('separates learned class identity, properties and relationship endpoints by observer and date', async ({ page }) => {
  test.setTimeout(90_000)
  await openWiki(page, 'Watershed records')
  await createEntry(page, 'Field witness', 'Character')
  const witnessId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'New colleague', 'Character')
  const colleagueId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Trail mentor', 'Organism')
  const mentorId = new URL(page.url()).searchParams.get('entry')!
  await discover(page, 'Field witness', 2)
  await discover(page, 'New colleague', 2)
  await createEntry(page, 'Route companion', 'Role or title')
  const companionRoleId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Survey crew class', 'Class')
  const classId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Willow post', 'Place')
  const postId = new URL(page.url()).searchParams.get('entry')!
  await page.getByRole('button', { name: 'New entry', exact: true }).click()
  const hidden = page.getByRole('form', { name: 'New entry' })
  await hidden.getByRole('combobox', { name: 'Entry type', exact: true }).selectOption({ label: 'Place' })
  await hidden.getByLabel('Entry name').fill('Private workshop')
  await hidden.getByLabel('Author only').check()
  await hidden.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Private workshop', exact: true })).toBeVisible()
  const hiddenId = new URL(page.url()).searchParams.get('entry')!
  await createEntry(page, 'Roving surveyor', 'Character')
  const subjectId = new URL(page.url()).searchParams.get('entry')!
  const subjectUrl = page.url()
  await discover(page, 'Field witness', 2)
  await discover(page, 'New colleague', 2)
  await fact(page, 'Class', 'Survey crew class', { reference: true, from: 1 })
  await fact(page, 'Location', 'Willow post', { reference: true, from: 1 })
  await fact(page, 'Residence', 'Private workshop', { reference: true, from: 1 })
  await fact(page, 'Status', 'On duty', { from: 1 })
  await fact(page, 'Personal relationship', 'Trail mentor', {
    reference: true, from: 1, qualifier: { label: 'Role or title', entry: 'Route companion' },
  })
  const history = page.getByRole('region', { name: 'Fact history', exact: true })
  const row = (label: string) => history.getByRole('listitem').filter({ has: page.getByText(label, { exact: true }) })

  for (const [label, time] of [['Class', '3'], ['Location', '6'], ['Status', '7'], ['Residence', '8'], ['Personal relationship', '9']]) {
    await row(label).getByRole('button', { name: 'Record observation' }).click()
    const observation = page.getByRole('form', { name: 'Record observation' })
    await observation.getByRole('combobox', { name: 'Observer', exact: true }).selectOption({ label: 'Field witness' })
    await observation.getByLabel('Learned at', { exact: true }).fill(time)
    await observation.getByRole('button', { name: 'Save observation' }).click()
    if (label === 'Residence') {
      await expect(page.getByRole('alert')).toContainText('Mark this observation author only to reference a protected entry')
      await observation.getByLabel('Author only').check()
      await observation.getByRole('button', { name: 'Save observation' }).click()
    }
    await expect(observation).toHaveCount(0)
  }
  await row('Status').getByRole('button', { name: 'Correct value' }).click()
  const correction = page.getByRole('form', { name: 'Correct value' })
  await correction.getByLabel('Value', { exact: true }).fill('Available on call')
  await correction.getByRole('button', { name: 'Save correction' }).click()
  await expect(correction).toHaveCount(0)
  await expect(row('Status')).toContainText('Available on call')

  const subjectPath = '/entries/' + subjectId
  const early = await readWiki(page, subjectPath, { at: 2, view_as: witnessId })
  expect(early.article?.observations).toEqual([])
  expect(early.entries.some(entry => entry.id === mentorId)).toBe(true)
  expect(early.entries.some(entry => entry.id === classId)).toBe(false)
  const classOnly = await readWiki(page, subjectPath, { at: 3, view_as: witnessId })
  expect(classOnly.article?.observations).toMatchObject([{ field: 'character_class', value: classId, learned_at: 3 }])
  expect(classOnly.entries.some(entry => entry.id === classId)).toBe(true)
  expect(classOnly.entries.some(entry => entry.id === postId)).toBe(false)
  const known = await readWiki(page, subjectPath, { at: 8, view_as: witnessId })
  expect(known.article?.observations).toMatchObject([
    { field: 'character_class', value: classId, learned_at: 3 },
    { field: 'located_in', value: postId, learned_at: 6 },
    { field: 'status', value: 'On duty', learned_at: 7 },
  ])
  expect(JSON.stringify(known)).not.toContain(hiddenId)
  expect(JSON.stringify(known)).not.toContain('Private workshop')
  const denied = await page.request.get(wikiApi(page) + '/entries/' + hiddenId, { params: { at: 8, view_as: witnessId } })
  expect(denied.status()).toBe(404)
  const colleague = await readWiki(page, subjectPath, { at: 8, view_as: colleagueId })
  expect(colleague.article?.observations).toEqual([])
  expect(colleague.entries.some(entry => entry.id === mentorId)).toBe(true)
  for (const id of [classId, postId, hiddenId]) expect(colleague.entries.some(entry => entry.id === id)).toBe(false)

  await showAs(page, 'Field witness', 8)
  const knowledge = page.getByRole('region', { name: 'Character knowledge', exact: true })
  await expect(knowledge.getByText('On duty', { exact: true })).toBeVisible()
  await expect(knowledge).not.toContainText('Available on call')
  await expect(knowledge).not.toContainText('Private workshop')
  await expect(knowledge.getByRole('link', { name: 'Survey crew class', exact: true })).toBeVisible()
  await knowledge.getByRole('link', { name: 'Willow post', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Willow post', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('view_as')).toBe(witnessId)
  expect(new URL(page.url()).searchParams.get('at')).toBe('8')
  await page.goto(subjectUrl)
  await showTime(page, 8)
  await showAs(page, 'Field witness', 8)
  await expect(knowledge.getByText('Personal relationship', { exact: true })).toHaveCount(0)
  await showTime(page, 9)
  const relationship = knowledge.getByRole('listitem').filter({ hasText: 'Personal relationship' })
  await expect(relationship.getByRole('link', { name: 'Trail mentor', exact: true })).toBeVisible()
  await expect(relationship.getByRole('link', { name: 'Route companion', exact: true })).toBeVisible()
  expect((await readWiki(page, subjectPath, { at: 9, view_as: witnessId })).article?.observations).toContainEqual(
    expect.objectContaining({ field: 'personal_link', value: mentorId, qualifier_id: companionRoleId, learned_at: 9 }),
  )
  expect((await readWiki(page, subjectPath, { at: 9, view_as: colleagueId })).article?.observations).toEqual([])
})

test('keeps event reports separate from the author timeline and other characters', async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page)
  await createEntry(page, 'Lane observer', 'Character')
  await createEntry(page, 'Watch member', 'Character')
  await createEntry(page, 'Old pier', 'Place')
  await createEntry(page, 'Locked storehouse', 'Place')
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'New event', exact: true }).click()
  const event = page.getByRole('form', { name: 'New event' })
  await event.getByLabel('Event name').fill('Watch opens storehouse')
  await event.getByLabel('Event time').fill('7')
  await event.getByRole('group', { name: 'Participants' }).getByRole('checkbox', { name: 'Watch member', exact: true }).check()
  await event.getByRole('group', { name: 'Places' }).getByRole('checkbox', { name: 'Locked storehouse', exact: true }).check()
  await event.getByRole('button', { name: 'Save event' }).click()
  const canonical = page.getByRole('article', { name: 'Watch opens storehouse', exact: true })
  await canonical.getByRole('button', { name: 'Record character report' }).click()
  const record = page.getByRole('form', { name: 'Record character report' })
  await record.getByRole('combobox', { name: 'Character', exact: true }).selectOption({ label: 'Lane observer' })
  await record.getByLabel('Report title').fill('Noise at the pier')
  await record.getByLabel('What they learned').fill('An empty barrel rolled into the river.')
  await record.getByLabel('How they learned it').fill('A letter from a merchant')
  await record.getByLabel('Learned at').fill('8')
  await record.getByLabel('Reported date precision').selectOption({ label: 'Bounded date' })
  await record.getByLabel('Earliest reported time').fill('2')
  await record.getByLabel('Latest reported time').fill('5')
  await record.getByRole('group', { name: 'Articles explicitly disclosed' }).getByRole('checkbox', { name: 'Old pier' }).check()
  await record.getByRole('button', { name: 'Save character report' }).click()
  await expect(canonical.getByRole('article', { name: 'Noise at the pier' })).toContainText('Learned by Lane observer')
  await page.reload()
  await expect(canonical.getByRole('article', { name: 'Noise at the pier' })).toContainText('A letter from a merchant')

  const reports = page.getByRole('region', { name: 'Character event reports' })
  await showAs(page, 'Lane observer', 7)
  await expect(reports).toContainText('No event reports learned by this time.')
  expect(new URL(page.url()).searchParams.has('event')).toBe(false)
  await showAs(page, 'Lane observer', 8)
  const report = reports.getByRole('article', { name: 'Noise at the pier' })
  await expect(report).toContainText('Learned at time 8 · Reported between time 2 and 5')
  await expect(report).toContainText('An empty barrel rolled into the river.')
  await expect(page.getByRole('region', { name: 'World timeline' })).toHaveCount(0)
  await expect(page.getByText('Locked storehouse', { exact: true })).toHaveCount(0)
  await page.reload()
  await expect(report).toContainText('A letter from a merchant')
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('character-event-report.png') })
  await report.getByRole('link', { name: 'Old pier' }).click()
  await expect(page.getByRole('heading', { name: 'Old pier', exact: true })).toBeVisible()
  await expect(page).toHaveURL(/view_as=/)

  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  await showAs(page, 'Author', 8)
  await expect(canonical).toBeVisible()
  await showAs(page, 'Watch member', 8)
  await expect(reports).toContainText('No event reports learned by this time.')
  await showAs(page, 'Author', 8)
  await canonical.getByRole('button', { name: 'Correct character report' }).click()
  const correction = page.getByRole('form', { name: 'Correct character report' })
  await expect(correction.getByLabel('Report title')).toHaveValue('Noise at the pier')
  await correction.getByLabel('Withhold from character view').check()
  await correction.getByRole('button', { name: 'Save character report' }).click()
  await expect(canonical.getByRole('article', { name: 'Noise at the pier' })).toContainText('Withheld from character view')
  await showAs(page, 'Lane observer', 8)
  await expect(reports).toContainText('No event reports learned by this time.')
})

test('opens working tools and saves through direct creation on both Wiki homes', async ({ page, browser }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  const overviewUrl = page.url()
  const worldUrl = new URL('../', overviewUrl).href
  const tools = page.getByRole('region', { name: 'World tools' })
  const create = page.getByRole('region', { name: 'Create in this world' })
  await expect(tools.getByRole('link', { name: /Timeline.*Nested events/ })).toBeVisible()
  await expect(tools.getByRole('link', { name: /Maps.*Image maps/ })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('wiki-home-tools.png'), fullPage: true })
  await create.getByRole('link', { name: 'New place', exact: true }).click()
  const place = page.getByRole('form', { name: 'New place', exact: true })
  await place.getByLabel('Entry name').fill('Workshop annex')
  await place.getByLabel('Place type').selectOption({ label: 'Building' })
  await expect(place.getByLabel('Initial facts start at time')).toHaveValue('')
  await place.getByLabel('Initial facts start at time').fill('2')
  await place.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Workshop annex', exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('region', { name: 'Fact history' })).toContainText('Building')

  await page.goto(worldUrl)
  await page.setViewportSize({ width: 390, height: 820 })
  await expect(tools.getByRole('link', { name: /Definitions/ })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('world-home-tools-mobile.png'), fullPage: true })
  const vehicleLink = create.getByRole('link', { name: 'New vehicle', exact: true })
  await vehicleLink.focus()
  await vehicleLink.press('Enter')
  const vehicle = page.getByRole('form', { name: 'New vehicle', exact: true })
  await vehicle.getByLabel('Entry name').fill('Archive shuttle')
  await vehicle.getByRole('button', { name: 'Save entry' }).click()
  await expect(page.getByRole('heading', { name: 'Archive shuttle', exact: true })).toBeVisible()
  const vehicleId = new URL(page.url()).searchParams.get('entry')
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Archive shuttle', exact: true })).toBeVisible()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(vehicleId)

  for (const [label, formName] of [['New map', 'New map'], ['New event', 'New event'], ['More entry types', 'New entry']]) {
    await page.goto(worldUrl)
    await create.getByRole('link', { name: label, exact: true }).click()
    const form = page.getByRole('form', { name: formName, exact: true })
    await expect(form).toBeVisible()
    if (label === 'New event') await expect(form.getByLabel('Event time')).toHaveValue('')
    await form.getByRole('button', { name: 'Cancel', exact: true }).click()
    await expect(form).toHaveCount(0)
  }

  await page.goto(overviewUrl)
  await page.getByRole('button', { name: 'Read', exact: true }).click()
  await expect(create).toHaveCount(0)
  await expect(tools.getByRole('link', { name: /Timeline/ })).toBeVisible()

  const outside = await browser.newPage()
  try {
    await outside.goto('/')
    await outside.getByLabel('Username').fill('e2e-other')
    await outside.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
    await outside.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(outside.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
    await outside.goto(overviewUrl + '?section=places&create=place')
    await expect(outside.getByRole('heading', { name: 'Wiki unavailable', exact: true })).toBeVisible()
    await expect(outside.getByRole('form', { name: 'New place' })).toHaveCount(0)
  } finally {
    await outside.close()
  }
})

test('opens exact article history panels and filters an authorized catalog by type', async ({ page }, info) => {
  test.setTimeout(90_000)
  await openWiki(page)
  await createEntry(page, 'West archive', 'Place')
  const overviewUrl = page.url()
  const navigation = page.getByRole('navigation', { name: 'Article navigation' })
  await expect(page.getByLabel('View state at time')).toHaveCount(0)
  await expect(navigation.getByRole('link', { name: 'Place hierarchy' })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('place-overview-tools.png') })
  await navigation.getByRole('link', { name: 'Layout and routes' }).click()
  const time = page.getByLabel('View state at time')
  await expect(page).toHaveURL(/panel=layout/)
  await expect(time).toBeFocused()
  await expect(time).toHaveValue('')
  await time.fill('4')
  await page.getByRole('button', { name: 'Show time' }).click()
  const layout = page.getByRole('region', { name: 'Place layout' })
  await layout.getByRole('button', { name: 'Add layout' }).click()
  const form = page.getByRole('form', { name: 'Add layout' })
  await form.getByLabel('Layout name').fill('Archive plan')
  await form.getByLabel('Width (cm)').fill('300')
  await form.getByLabel('Height (cm)').fill('200')
  await expect(form.getByLabel('Effective from')).toHaveValue('4')
  await form.getByRole('button', { name: 'Save layout' }).click()
  await expect(layout).toContainText('Archive plan · 3 m × 2 m')
  const layoutUrl = page.url()
  await page.reload()
  await expect(layout).toContainText('Archive plan · 3 m × 2 m')
  await expect(page.locator('#wiki-history-layout')).toBeFocused()

  await navigation.getByRole('link', { name: 'Place hierarchy' }).click()
  await expect(page.getByRole('region', { name: 'Place hierarchy' })).toContainText('No enclosing places recorded at this time.')
  await expect(navigation.getByRole('link', { name: 'Place hierarchy' })).toHaveAttribute('aria-current', 'location')
  await page.goBack()
  await expect(page).toHaveURL(layoutUrl)
  await expect(page.locator('#wiki-history-layout')).toBeFocused()

  await page.goto(overviewUrl)
  await navigation.getByRole('link', { name: 'Related events' }).click()
  await expect(page.locator('#wiki-history-events')).toBeFocused()
  await navigation.getByRole('link', { name: 'Claims and evidence' }).click()
  await expect(page.getByRole('region', { name: 'Attributed claims' })).toBeFocused()
  await navigation.getByRole('link', { name: 'Consistency findings' }).click()
  await expect(page.getByRole('region', { name: 'Consistency findings' })).toBeFocused()
  expect(new URL(page.url()).searchParams.has('at')).toBe(false)

  await createEntry(page, 'Archive lead', 'Role or title')
  await createEntry(page, 'Archive cartography', 'Skill')
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Definitions', exact: true }).click()
  const catalog = page.getByRole('navigation', { name: 'Wiki entries' })
  await catalog.getByRole('searchbox', { name: 'Find an entry' }).fill('Archive')
  await catalog.getByRole('combobox', { name: 'Article type' }).selectOption('Skill')
  await expect(catalog.getByRole('link', { name: 'Archive lead Role or title', exact: true })).toHaveCount(0)
  await catalog.getByRole('link', { name: 'Archive cartography Skill', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Archive cartography', exact: true })).toBeVisible()
  await expect(page.getByLabel('View state at time')).toHaveCount(0)

  await page.setViewportSize({ width: 390, height: 820 })
  await page.goto(overviewUrl)
  await expect(navigation.getByRole('link', { name: 'Layout and routes' })).toBeInViewport()
  const dimensions = await navigation.boundingBox()
  expect(dimensions!.x + dimensions!.width).toBeLessThanOrEqual(390)
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('place-overview-tools-mobile.png') })
})

test('preserves qualified physical traits, item links and ability domains', async ({ page }) => {
  test.setTimeout(120_000)
  await openWiki(page, 'Field inventory')
  page.setDefaultTimeout(8_000)

  const ids: Record<string, string> = {}
  const urls: Record<string, string> = {}
  for (const [name, kind] of [
    ['Survey ledger', 'Source'], ['Station discipline', 'Class'], ['Maker mark', 'Trait'],
    ['Right hand', 'Body part'], ['Survey use', 'Role or title'], ['Supply cart', 'Item'],
    ['Ash board', 'Item'], ['Survey gauge', 'Item'], ['Station inspector', 'Character'],
  ]) {
    await createEntry(page, name, kind)
    urls[name] = page.url()
    ids[name] = new URL(page.url()).searchParams.get('entry')!
  }
  const fromLedger = { from: 2, citation: 'Survey ledger' }
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  const openRecord = async (name: string) => {
    await page.goto(urls[name])
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  const savedFacts = async (name: string) => (await readWiki(page, '/entries/' + ids[name], { at: 4 })).article!.assertions!
  const citedFact = (field: string, value: string | number, extra: Record<string, unknown> = {}) => {
    const { until_tick, ...details } = extra
    return expect.objectContaining({ field, value, citation_id: ids['Survey ledger'], ...details,
      declared_interval: expect.objectContaining({ from_tick: 2, ...('until_tick' in extra ? { until_tick } : {}) }),
    })
  }

  await openRecord('Station discipline')
  await fact(page, 'Physical trait', 'Striped badge', {
    ...fromLedger, qualifier: { label: 'Trait', entry: 'Maker mark' },
  })
  await fact(page, 'Inventory quantity', '3', {
    ...fromLedger, qualifier: { label: 'Item', entry: 'Ash board' },
  })
  await openRecord('Station inspector')
  await fact(page, 'Additional class', 'Station discipline', { ...fromLedger, reference: true })
  await fact(page, 'Physical function', 'Can hold the gauge', {
    ...fromLedger, until: 5, qualifier: { label: 'Body part', entry: 'Right hand' },
  })
  await fact(page, 'Physical condition', 'Knuckle bruising', {
    ...fromLedger, until: 5, qualifier: { label: 'Body part', entry: 'Right hand' },
  })
  await fact(page, 'Related item', 'Survey gauge', {
    ...fromLedger, reference: true, until: 5, qualifier: { label: 'Role or title', entry: 'Survey use' },
  })
  await showTime(page, 4)
  await page.reload()
  await expect(facts).toContainText('Striped badge')
  await expect(facts).toContainText('Can hold the gauge')
  await expect(facts).toContainText('Knuckle bruising')
  await expect(facts.getByRole('link', { name: 'Survey gauge', exact: true })).toBeVisible()
  const inventory = facts.getByRole('region', { name: 'Resources and inventory' }).locator('dl > div')
    .filter({ hasText: 'Inventory quantity' })
  await expect(inventory.getByRole('link', { name: 'Ash board', exact: true })).toBeVisible()
  await expect(inventory.locator('dd')).toContainText('3')
  expect(await savedFacts('Station inspector')).toEqual(expect.arrayContaining([
    citedFact('extra_class', ids['Station discipline']),
    citedFact('functionality', 'Can hold the gauge', { until_tick: 5, qualifier_id: ids['Right hand'] }),
    citedFact('condition', 'Knuckle bruising', { until_tick: 5, qualifier_id: ids['Right hand'] }),
    citedFact('item_affiliation', ids['Survey gauge'], { until_tick: 5, qualifier_id: ids['Survey use'] }),
  ]))
  expect(await savedFacts('Station discipline')).toEqual(expect.arrayContaining([
    citedFact('physical_trait', 'Striped badge', { qualifier_id: ids['Maker mark'] }),
    citedFact('inventory', 3, { qualifier_id: ids['Ash board'] }),
  ]))
  await showTime(page, 5)
  await expect(facts).toContainText('Striped badge')
  await expect(facts).not.toContainText('Can hold the gauge')
  await expect(facts).not.toContainText('Knuckle bruising')
  await expect(facts.getByRole('link', { name: 'Survey gauge', exact: true })).toHaveCount(0)

  await openRecord('Survey gauge')
  await fact(page, 'Contained in item', 'Supply cart', { ...fromLedger, reference: true, until: 5 })
  await fact(page, 'Material or component', 'Ash board', { ...fromLedger, reference: true })
  await fact(page, 'Title', 'Survey use', { ...fromLedger, reference: true })
  await showTime(page, 4)
  await expect(page.getByRole('region', { name: 'Related entries', exact: true })
    .getByRole('link', { name: 'Station inspector', exact: true })).toBeVisible()
  const itemFacts = await savedFacts('Survey gauge')
  expect(itemFacts).toEqual(expect.arrayContaining([
    citedFact('item_container', ids['Supply cart'], { until_tick: 5 }), citedFact('material', ids['Ash board']),
    citedFact('title', ids['Survey use']),
  ]))
  expect(itemFacts.some(row => ['owner', 'possessor'].includes(row.field))).toBe(false)
  await openRecord('Survey use')
  await showTime(page, 4)
  await expect(page.getByRole('region', { name: 'Title holders', exact: true })
    .getByRole('link', { name: 'Survey gauge', exact: true })).toBeVisible()
  await openRecord('Supply cart')
  await showTime(page, 4)
  const beforeCycle = await savedFacts('Supply cart')
  await page.getByRole('button', { name: 'Record fact', exact: true }).click()
  const container = page.getByRole('form', { name: 'Record fact' })
  await container.getByRole('combobox', { name: 'Field', exact: true }).selectOption({ label: 'Contained in item' })
  await container.getByRole('combobox', { name: 'Value', exact: true }).selectOption({ label: 'Survey gauge' })
  await container.getByLabel('Effective from').fill('3')
  await container.getByRole('button', { name: 'Save fact', exact: true }).click()
  await expect(container.getByRole('combobox', { name: 'Value', exact: true })).toHaveValue(ids['Survey gauge'])
  await expect(page.getByRole('alert').filter({ hasText: /cycle/i })).toBeVisible()
  expect(await savedFacts('Supply cart')).toEqual(beforeCycle)
  await container.getByRole('button', { name: 'Cancel', exact: true }).click()
  await page.getByRole('region', { name: 'Contents', exact: true })
    .getByRole('link', { name: 'Survey gauge', exact: true }).click()
  await showTime(page, 5)
  await expect(facts.getByRole('link', { name: 'Supply cart', exact: true })).toHaveCount(0)
  await facts.getByRole('link', { name: 'Ash board', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Used in items', exact: true })
    .getByRole('link', { name: 'Survey gauge', exact: true })).toBeVisible()

  await createEntry(page, 'Inspection technique', 'Ability')
  ids['Inspection technique'] = new URL(page.url()).searchParams.get('entry')!
  await fact(page, 'Ability type', 'Technique', { ...fromLedger, choice: true })
  const domains = ['Physical', 'Mental', 'Financial']
  for (const domain of domains) await fact(page, 'Ability domain', domain, { ...fromLedger, choice: true })
  await showTime(page, 4)
  await page.reload()
  for (const domain of domains) await expect(facts).toContainText(domain)
  expect(await savedFacts('Inspection technique')).toEqual(expect.arrayContaining([
    citedFact('ability_type', 'Technique'), ...domains.map(domain => citedFact('ability_domain', domain)),
  ]))
  await openRecord('Station inspector')
  await showTime(page, 2)
  const learned = page.getByRole('region', { name: 'Learned abilities', exact: true })
  await learned.getByRole('button', { name: 'Record learned ability', exact: true }).click()
  const acquisition = page.getByRole('form', { name: 'Record learned ability' })
  await acquisition.getByRole('combobox', { name: 'Ability definition', exact: true })
    .selectOption({ label: 'Inspection technique' })
  await acquisition.getByLabel('Learned at').fill('3')
  await acquisition.getByLabel('Source (optional)').fill('Survey ledger')
  await acquisition.getByRole('button', { name: 'Save learned ability', exact: true }).click()
  await expect(acquisition).toHaveCount(0)
  await showTime(page, 4)
  await page.reload()
  await expect(learned).toContainText('Learned at time 3 · Survey ledger')
  const actorPath = '/entries/' + ids['Station inspector']
  expect((await readWiki(page, actorPath, { at: 2 })).article!.learned_abilities).toEqual([])
  expect((await readWiki(page, actorPath, { at: 4 })).article!.learned_abilities).toContainEqual(expect.objectContaining({
    ability_id: ids['Inspection technique'], learned_at: 3, source: 'Survey ledger',
  }))
  await learned.getByRole('button', { name: 'Inspection technique', exact: true }).click()
  expect(new URL(page.url()).searchParams.get('entry')).toBe(ids['Inspection technique'])
})

test('reopens independent society, territory and map associations from Wiki page two', async ({ page }) => {
  test.setTimeout(120_000)
  await openWiki(page, 'Atlas inventory')
  page.setDefaultTimeout(8_000)

  const urls: Record<string, string> = {}
  const ids: Record<string, string> = {}
  for (const [name, kind] of [
    ['Estuary atlas', 'Map reference'], ['Outer marsh', 'Territory'], ['Survey pier', 'Place'],
    ['High dunes', 'Place'], ['Tide traditions', 'Culture'], ['Coastal society', 'Group'],
    ['Northeast nation', 'Group'], ['Rowan', 'Character'],
  ]) {
    await createEntry(page, name, kind)
    urls[name] = page.url()
    ids[name] = new URL(page.url()).searchParams.get('entry')!
  }
  const openRecord = async (name: string) => {
    await page.goto(urls[name])
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  const expectLinks = async (region: string, names: string[]) => {
    const links = page.getByRole('region', { name: region, exact: true })
    for (const name of names) await expect(links.getByRole('link', { name, exact: true })).toBeVisible()
  }
  const atThree = { from: 3, reference: true }
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })

  await fact(page, 'Location', 'Survey pier', atThree)
  await fact(page, 'Destination', 'High dunes', { ...atThree, until: 6 })
  await showTime(page, 4)
  await expectLinks('Facts at the selected time', ['Survey pier', 'High dunes'])
  await showTime(page, 6)
  await expectLinks('Facts at the selected time', ['Survey pier'])
  await expect(facts.getByRole('link', { name: 'High dunes', exact: true })).toHaveCount(0)
  await openRecord('High dunes')
  await fact(page, 'Place type', 'Terrain', { from: 3, choice: true })
  await openRecord('Survey pier')
  await fact(page, 'Map', 'Estuary atlas', atThree)
  await fact(page, 'Territory', 'Outer marsh', atThree)
  await openRecord('Outer marsh')
  await fact(page, 'Map', 'Estuary atlas', atThree)
  await fact(page, 'Terrain reference', 'High dunes', atThree)
  await fact(page, 'Landscape', 'Sheltered flats', { from: 3 })
  await openRecord('Coastal society')
  await fact(page, 'Group type', 'Society', { from: 3, choice: true })
  await fact(page, 'Map', 'Estuary atlas', atThree)
  await fact(page, 'Territory', 'Outer marsh', atThree)
  await fact(page, 'Group place', 'Survey pier', atThree)
  await fact(page, 'Cultural affiliation', 'Tide traditions', { ...atThree, until: 6 })
  await showTime(page, 4)
  await page.reload()
  await expect(facts).toContainText('Society')
  await expectLinks('Facts at the selected time', ['Estuary atlas', 'Outer marsh', 'Survey pier', 'Tide traditions'])
  await openRecord('Northeast nation')
  await fact(page, 'Group type', 'Nation', { from: 3, choice: true })
  await showTime(page, 4)
  await expect(facts).toContainText('Nation')

  for (const [name, inverse, names] of [
    ['Estuary atlas', 'Mapped entries', ['Coastal society', 'Outer marsh', 'Survey pier']],
    ['Outer marsh', 'Places and groups in this territory', ['Coastal society', 'Survey pier']],
    ['Survey pier', 'Associated groups', ['Coastal society']],
    ['Tide traditions', 'Affiliated entries', ['Coastal society']],
  ] as const) {
    await openRecord(name)
    await showTime(page, 4)
    if (name === 'Outer marsh') {
      await expect(facts).toContainText('Sheltered flats')
      await expectLinks('Facts at the selected time', ['High dunes'])
    }
    await expectLinks(inverse, [...names])
  }
  await showTime(page, 6)
  await expect(page.getByRole('region', { name: 'Affiliated entries', exact: true })).toHaveCount(0)

  for (const [name, fields] of [
    ['Rowan', [['located_in', ids['Survey pier']], ['destination', ids['High dunes'], 6]]],
    ['High dunes', [['place_type', 'Terrain']]],
    ['Survey pier', [['map', ids['Estuary atlas']], ['territory', ids['Outer marsh']]]],
    ['Outer marsh', [['map', ids['Estuary atlas']], ['terrain', ids['High dunes']], ['landscape', 'Sheltered flats']]],
    ['Coastal society', [['group_type', 'Society'], ['territory', ids['Outer marsh']], ['map', ids['Estuary atlas']],
      ['group_place', ids['Survey pier']], ['culture', ids['Tide traditions'], 6]]],
    ['Northeast nation', [['group_type', 'Nation']]],
  ] as const) {
    const saved = (await readWiki(page, '/entries/' + ids[name], { at: 4 })).article!.assertions
    expect(saved).toEqual(expect.arrayContaining(fields.map(([field, value, until_tick = null]) =>
      expect.objectContaining({ declared_interval: expect.objectContaining({ from_tick: 3, until_tick }), field, value })
    )))
  }
})

test('reopens dated visual descriptions across all supported Wiki types', async ({ page }) => {
  test.setTimeout(90_000)
  await openWiki(page, 'Visual descriptions')
  page.setDefaultTimeout(8_000)
  const facts = page.getByRole('region', { name: 'Facts at the selected time' })
  for (const [name, kind, appearance] of [
    ['Rowan', 'Character', 'Round glasses'], ['Estuary tern', 'Organism', 'White tail feathers'],
    ['River birds', 'Species', 'Pointed wings'], ['Dock inspectors', 'Class', 'Striped sleeve'],
    ['Supply cabinet', 'Item', 'Brass clasps'], ['Chart room', 'Place', 'Glass skylight'],
    ['Flight feather', 'Body part', 'Dark tip'],
  ]) {
    await createEntry(page, name, kind)
    const entryId = new URL(page.url()).searchParams.get('entry')!
    await fact(page, 'Appearance', appearance, { from: 2, until: 5 })
    await showTime(page, 4)
    await page.reload()
    await expect(facts).toContainText(appearance)
    const saved = (await readWiki(page, '/entries/' + entryId, { at: 4 })).article!.assertions
    expect(saved).toContainEqual(expect.objectContaining({
      declared_interval: expect.objectContaining({ from_tick: 2, until_tick: 5 }), field: 'appearance', value: appearance,
    }))
    await showTime(page, 5)
    await expect(facts).not.toContainText(appearance)
  }
})


async function discoveryWriter(page: Page) {
  const api = wikiApi(page)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const saved = await response.json()
    edit = saved.edit_counter
    return saved.record_id as string
  }
  return write
}

test('preserves intersecting direct scope terms on an unchanged edit', async ({ page }) => {
  test.setTimeout(130_000)
  page.setDefaultTimeout(10_000)
  await openWiki(page, 'Direct entry discovery')
  const write = await discoveryWriter(page)
  const charter = await write({ op: 'create_entry', kind: 'requirement', name: 'Lift charter' })
  await write({ op: 'create_entry', kind: 'item', name: 'Cargo lift' })
  await write({ op: 'create_entry', kind: 'item', name: 'Cargo crate' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Lift inspection' })
  const family = crypto.randomUUID()
  const constant = (value: object) => ({ kind: 'const', value })
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
    entry: charter, family, purpose: 'compliance', result_domain: 'compliance', roles: { subject: 'item' },
    registry: '00000000-0000-4000-8000-000000000019', source: [{ id: source, kind: 'source' }],
    effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
    expression: { kind: 'call', operator: 'O03.LE', clause: crypto.randomUUID(), args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
        subject: { kind: 'role', name: 'subject' }, field: constant({ kind: 'text', value: 'mass_kg' }),
      } }, constant({ kind: 'quantity', decimal: '0.5', unit: 'tonne' }),
    ], bindings: {} },
  } })
  const terms = [{ kind: 'lower', tick: 0, inclusive: true }, { kind: 'lower', tick: 8, inclusive: false },
    { kind: 'upper', tick: 15, inclusive: false }]
  const definition = {
    entry: charter, family: crypto.randomUUID(), purpose: 'discovery', result_domain: 'applicability',
    roles: { subject: 'item' }, registry: '00000000-0000-4000-8000-000000000019',
    source: [{ id: source, kind: 'source' }], effective: { kind: 'constraints', terms },
    expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(),
      args: [constant({ kind: 'boolean', value: true })], bindings: {
        rule_family: constant({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
        role_subject: constant({ kind: 'text', value: 'subject' }),
        node_kinds: constant({ kind: 'collection', members: [{ kind: 'text', value: 'entry' }] }),
      } },
  }
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition })
  await page.reload()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await openEntry(page, 'Lift charter', 'Requirement')
  await page.getByRole('button', { name: 'Edit direct-entry scope', exact: true }).click()
  const reply = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Save direct-entry scope', exact: true }).click()
  const response = await reply
  expect(response.status(), await response.text()).toBe(200)
  expect(response.request().postDataJSON().command.definition).toEqual(definition)
  await page.reload()
  await page.getByRole('button', { name: 'Edit direct-entry scope', exact: true }).click()
  const form = page.getByRole('form', { name: 'Edit direct-entry scope' })
  await expect(form).toContainText('Effective from tick 9 through 14')
  const lower = form.getByLabel('Effective from', { exact: true })
  await expect(lower).toHaveCount(2)
  await expect(lower.nth(1)).toHaveValue('8')
  await lower.nth(1).fill('15')
  await form.getByRole('button', { name: 'Save direct-entry scope' }).press('Enter')
  await expect(form.getByRole('alert')).toContainText('do not overlap')
  await expect(lower.nth(1)).toHaveValue('15')
  await lower.nth(1).fill('10')
  await expect(form).toContainText('Effective from tick 11 through 14')
  const updated = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save direct-entry scope' }).press('Enter')
  const changed = await updated
  expect(changed.status(), await changed.text()).toBe(200)
  terms[1].tick = 10
  expect(changed.request().postDataJSON().command.definition).toEqual(definition)
})

for (const kind of ['item', 'character'] as const) {
  test('checks a new blank ' + kind + ' against a universal scope', async ({ page }, info) => {
    test.setTimeout(120_000)
    await openWiki(page, 'Seal register')
    const write = await discoveryWriter(page)
    const entry = await write({ op: 'create_entry', kind: 'requirement', name: 'Seal required' })
    const type = kind === 'item' ? 'item' : 'person'
    await write({ op: 'create_entry', kind: type, name: 'Before the charter' })
    const family = crypto.randomUUID()
    const constant = (value: object) => ({ kind: 'const', value })
    const rule = { entry, family, roles: { subject: kind }, registry: '00000000-0000-4000-8000-000000000019',
      source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] } }
    await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
      ...rule, purpose: 'compliance', result_domain: 'compliance',
      expression: { kind: 'call', operator: 'O03.EQ', clause: crypto.randomUUID(), bindings: {},
        args: ['open', 'sealed'].map(value => constant({ kind: 'text', value })) },
    } })
    await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition: {
      ...rule, family: crypto.randomUUID(), purpose: 'discovery', result_domain: 'applicability',
      expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(),
        args: [constant({ kind: 'boolean', value: true })], bindings: {
          rule_family: constant({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
          role_subject: constant({ kind: 'text', value: 'subject' }),
          node_kinds: constant({ kind: 'collection', members: [{ kind: 'text', value: 'entry' }] }),
        } },
    } })
    if (kind === 'item') {
      await write({ op: 'set_rule_policy', policy: 'strict' })
      await page.reload()
      await page.getByRole('link', { name: 'Items', exact: true }).first().click()
      await page.getByRole('button', { name: 'New item', exact: true }).first().click()
      const form = page.getByRole('form', { name: 'New item' })
      await form.getByLabel('Entry name').fill('After the charter')
      const rejected = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
      await form.getByRole('button', { name: 'Save entry' }).click()
      expect((await rejected).status()).toBe(422)
      await expect(form.getByLabel('Entry name')).toHaveValue('After the charter')
      await expect(page.getByText(/Resolve the scoped rule finding/).first()).toBeVisible()
      await form.screenshot({ path: info.outputPath('blocked-entry.png') })
      await form.getByRole('button', { name: 'Cancel' }).click()
    }
    await write({ op: 'set_rule_policy', policy: 'flag' })
    await write({ op: 'create_entry', kind: type, name: 'After the charter' })
    await page.reload()
    await page.getByRole('link', { name: kind === 'item' ? 'Items' : 'Characters', exact: true }).first().click()
    for (const name of ['Before the charter', 'After the charter']) {
      await openEntry(page, name, kind === 'item' ? 'Item' : 'Character')
      await page.reload()
      const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
      await expect(findings.getByRole('region', { name: 'Rule result', exact: true })).toContainText('Failed')
    }
  })
}

test('retains separate performer and target findings after event scope editing', async ({ page }, info) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(12_000)
  await page.setViewportSize({ width: 390, height: 844 })
  await openWiki(page, 'Harbor register')
  const write = await discoveryWriter(page)
  const create = (name: string, kind: string) => write({ op: 'create_entry', name, kind })
  const performer = await create('Eider', 'person')
  const target = await create('Sol', 'person')
  const entry = await create('Registration', 'requirement')
  const source = [{ id: await create('Ledger', 'source'), kind: 'source' },
    { id: await create('Register', 'source'), kind: 'source' }]
  for (const [entry_id, value] of [[performer, 'Cleared'], [target, 'Denied']]) {
    await write({ op: 'record_fact', entry_id, field: 'status', value, from_tick: 0 })
  }
  const family = crypto.randomUUID()
  const c = (value: object) => ({ kind: 'const', value })
  const terms = [{ kind: 'lower', tick: 8, inclusive: false }, { kind: 'lower', tick: 0, inclusive: true },
    { kind: 'upper', tick: 15, inclusive: false }, { kind: 'upper', tick: 20, inclusive: true }]
  const base = { entry, roles: { subject: 'character' }, registry: '00000000-0000-4000-8000-000000000019',
    source, effective: { kind: 'constraints', terms } }
  const save = (definition: object) => write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition })
  await save({ ...base, family, purpose: 'compliance', result_domain: 'compliance',
    expression: { kind: 'call', operator: 'O03.EQ', clause: crypto.randomUUID(), bindings: {}, args: [
      { kind: 'call', operator: 'O02', clause: crypto.randomUUID(), args: [], bindings: {
        subject: { kind: 'role', name: 'subject' }, field: c({ kind: 'text', value: 'status' }) } },
      c({ kind: 'text', value: 'Cleared' }),
    ] } })
  const scopes = ['performer', 'target'].map(value => ({ ...base, family: crypto.randomUUID(),
    purpose: 'discovery', result_domain: 'applicability',
    expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(), args: [c({ kind: 'boolean', value: true })],
      bindings: { rule_family: c({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
        match_performer: c({ kind: 'collection', members: [{ kind: 'ref', ref: { id: performer, kind: 'character' } }] }),
        role_subject: c({ kind: 'text', value }), node_kinds: c({ kind: 'collection', members: [{ kind: 'text', value: 'occurrence' }] }) } },
  }))
  for (const scope of scopes) await save(scope)
  const eventId = await write({ op: 'record_event', name: 'Harbor exchange', tick: 10,
    performer_ids: [performer], target_ids: [target] })
  await page.reload()
  await page.getByRole('button', { name: 'Menu', exact: true }).click()
  await page.getByRole('link', { name: 'Definitions', exact: true }).first().click()
  await openEntry(page, 'Registration', 'Requirement')
  await page.getByRole('button', { name: 'Edit event discovery scope', exact: true }).first().click()
  const editor = page.getByRole('form', { name: 'Edit event discovery scope' })
  await expect(editor).toContainText('Effective from tick 9 through 14')
  await expect(editor.getByLabel('Scope source 2')).toHaveValue(source[1].id)
  await editor.screenshot({ path: info.outputPath('narrow-event-scope.png') })
  const reply = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
  await editor.getByRole('button', { name: 'Save event scope' }).press('Enter')
  const response = await reply
  expect(response.status(), await response.text()).toBe(200)
  expect(scopes).toContainEqual(response.request().postDataJSON().command.definition)
  await expect(editor).toHaveCount(0)
  await page.getByRole('button', { name: 'Menu', exact: true }).click()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const event = page.getByRole('article', { name: 'Harbor exchange', exact: true })
  const review = page.getByRole('form', { name: 'Review discovered rule' })
  for (const name of ['Eider', 'Sol']) {
    const proposal = event.getByRole('region', { name: /^(Missing rule|Binding correction) for Registration$/ })
      .filter({ hasText: 'Proposed subject: ' + name })
    await proposal.getByRole('button', { name: 'Review discovery' }).click()
    if (name === 'Sol') {
      await expect(review).toContainText('Both assignments have support')
      await expect(review).toContainText('Passed')
      await expect(review).toContainText('Failed')
      await review.getByLabel('Review decision').selectOption('independent')
      await review.screenshot({ path: info.outputPath('two-supported-roles.png') })
    }
    await review.getByLabel('Review reason').fill(name + ' needs separate registration.')
    await review.getByRole('button', { name: 'Save rule review' }).click()
    await expect(review).toHaveCount(0)
  }
  await page.reload()
  const confirmed = event.getByRole('region', { name: 'Association confirmed for Registration' })
  await expect(confirmed).toHaveCount(2)
  const view = await (await page.request.get(wikiApi(page) + '/timeline')).json() as WikiView
  const saved = view.timeline!.find(row => row.id === eventId)!.rule_discovery!
  expect(saved.associations.map(row => row.bindings.subject.id).sort()).toEqual([performer, target].sort())
  expect(saved.reviews.filter(row => row.receipt_id)).toHaveLength(2)
  await event.getByRole('link', { name: 'Eider', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History' }).click()
  await expect(confirmed).toHaveCount(2)
  await event.getByText('Rule review history', { exact: true }).click()
  await expect(event).toContainText('Sol needs separate registration.')
})

for (const replacement of ['Kite', 'Brook']) test(`reviews lost support after a roster-only change to ${replacement} without rewriting past decisions`, async ({ page }, info) => {
  test.setTimeout(120_000)
  await openWiki(page, 'Tide review')
  const write = await discoveryWriter(page)
  const create = (name: string, kind: string) => write({ op: 'create_entry', name, kind })
  const kite = await create('Kite', 'person')
  const cloud = await create('Cloud', 'person')
  const nextTarget = replacement === 'Brook' ? await create('Brook', 'person') : kite
  const entry = await create('Tide permits', 'requirement')
  const family = crypto.randomUUID()
  const c = (value: object) => ({ kind: 'const', value })
  const base = { entry, roles: { subject: 'character' }, registry: '00000000-0000-4000-8000-000000000019',
    source: [], effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] } }
  const save = (definition: object) => write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'flag', definition })
  await save({ ...base, family, purpose: 'compliance', result_domain: 'compliance',
    expression: { kind: 'call', operator: 'O03.EQ', clause: crypto.randomUUID(), bindings: {},
      args: ['open', 'sealed'].map(value => c({ kind: 'text', value })) } })
  for (const value of ['performer', 'target']) await save({ ...base, family: crypto.randomUUID(),
    purpose: 'discovery', result_domain: 'applicability',
    expression: { kind: 'call', operator: 'O24', clause: crypto.randomUUID(), args: [c({ kind: 'boolean', value: true })],
      bindings: { rule_family: c({ kind: 'ref', ref: { id: family, kind: 'rule_family' } }),
        role_subject: c({ kind: 'text', value }), node_kinds: c({ kind: 'collection', members: [{ kind: 'text', value: 'occurrence' }] }) } } })
  const id = await write({ op: 'record_event', name: 'Tide crossing', tick: 4, performer_ids: [kite], target_ids: [cloud] })
  await page.reload()
  await page.getByRole('link', { name: 'Timeline', exact: true }).first().click()
  const event = page.getByRole('article', { name: 'Tide crossing', exact: true })
  const review = page.getByRole('form', { name: 'Review discovered rule' })
  const decide = async (reason: string) => {
    await review.getByLabel('Review reason').fill(reason)
    await review.getByRole('button', { name: 'Save rule review' }).press('Enter')
    await expect(review).toHaveCount(0)
  }
  const order = replacement === 'Kite' ? ['Cloud', 'Kite'] : ['Kite', 'Cloud']
  for (const name of order) {
    await event.getByRole('region', { name: /^(Missing rule|Binding correction) for Tide permits$/ })
      .filter({ hasText: 'Proposed subject: ' + name }).getByRole('button', { name: 'Review discovery' }).click()
    if (name === order[1]) await review.getByLabel('Review decision').selectOption('independent')
    await decide(name + ' needs a permit.')
  }
  const confirmed = event.getByRole('region', { name: 'Association confirmed for Tide permits' })
  await expect(confirmed).toHaveCount(2)
  await event.getByRole('button', { name: 'Edit details' }).click()
  const form = page.getByRole('form', { name: 'Edit event details' })
  const targets = form.getByRole('group', { name: 'Targets', exact: true })
  await targets.getByRole('checkbox', { name: 'Cloud', exact: true }).uncheck()
  await targets.getByRole('checkbox', { name: replacement, exact: true }).check()
  const response = page.waitForResponse(r => r.url().endsWith('/changes') && r.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save event details' }).click()
  const edited = await response
  expect(edited.status()).toBe(200)
  const command = edited.request().postDataJSON().command
  expect(command).toMatchObject({ op: 'edit_event', event_id: id, target_ids: [nextTarget] })
  expect(command).not.toHaveProperty('manual_rules')
  await expect(form).toHaveCount(0)
  await page.reload()
  await expect(confirmed).toHaveCount(1)
  const read = async () => (await readWiki(page, '/timeline')).timeline!.find(row => row.id === id)!.rule_discovery!
  const before = await read()
  expect(before.associations).toHaveLength(2)
  expect(before.run?.complete).toBe(true)
  console.log('TIDE', wikiApi(page), id, before.run?.source_edit, before.candidates.map(row => row.action))
  const loss = event.getByRole('region', { name: 'Review stale association for Tide permits' })
  await expect(loss).toHaveCount(1)
  await expect(loss).toContainText('Cloud')
  if (replacement === 'Brook') {
    const missing = event.getByRole('region', { name: 'Missing rule for Tide permits' })
    await expect(missing).toContainText('Brook')
    await missing.getByRole('button', { name: 'Review discovery' }).click()
    await decide('Brook also needs a permit.')
    await page.reload()
    await expect(confirmed).toHaveCount(2)
    await expect(loss).toHaveCount(1)
    expect((await read()).associations).toHaveLength(3)
  }
  await event.getByRole('link', { name: 'Kite', exact: true }).first().click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History' }).click()
  await expect(loss).toHaveCount(1)
  await loss.getByRole('button', { name: 'Review discovery' }).click()
  await review.getByLabel('Review decision').selectOption('reject')
  await decide('Retain for investigation.')
  await page.reload()
  await expect(loss).toContainText('Earlier decision: reject')
  expect((await read()).associations).toHaveLength(order.length + Number(replacement === 'Brook'))
  await loss.getByRole('button', { name: 'Review discovery' }).click()
  await expect(review).toContainText('Outside authored scope')
  await expect(review).not.toContainText('Outside effective interval')
  await review.getByLabel('Review decision').selectOption({ label: 'Remove saved association' })
  await review.screenshot({ path: info.outputPath('review-departure.png') })
  await decide('Cloud is no longer on the roster.')
  await page.reload()
  const remaining = [...new Set([kite, nextTarget])]
  await expect(confirmed).toHaveCount(remaining.length)
  await expect(loss).toHaveCount(0)
  const after = await read()
  expect(after.associations.map(row => row.bindings.subject.id).sort()).toEqual(remaining.sort())
  expect(after.reviews.filter(row => row.receipt_id)).toHaveLength(remaining.length + 3)
})
