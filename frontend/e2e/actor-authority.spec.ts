import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test, type Locator } from '@playwright/test'

test.use({ trace: 'retain-on-failure' })

function authorityFixture(mode: 'seed' | 'temporal' | 'correction' | 'relative_gap' | 'noninitial_amendment' | 'noninitial_correction' | 'noninitial_pruned' | 'multiple_journal' | 'linked_journal' | 'linked_correction' | 'opaque_future' | 'opaque_retroactive' | 'mixed_waiver_true' | 'mixed_waiver_false' | 'unnamed_waiver' | 'mixed_replacement' | 'audit', data: object = {}) {
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const env = { CGS_E2E_AUTHORITY_MODE: mode, CGS_E2E_AUTHORITY_DATA: JSON.stringify(data), CGS_E2E_AUTHORITY_TEMPORAL: mode === 'temporal' ? '1' : '0' }
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_ALLOW_FIXTURES=1', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD',
    container, 'python', 'manage.py', 'shell'], { input: 'import os\nos.environ.update(' + JSON.stringify(env) + ')\n'
      + readFileSync(new URL('./fixtures/wiki_actor_authority.py', import.meta.url), 'utf8'), encoding: 'utf8', timeout: 120_000 })
  return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_ACTOR_AUTHORITY_NATIVE='))!.slice('CGS_ACTOR_AUTHORITY_NATIVE='.length))
}

for (const variant of ['seed', 'correction', 'noninitial_amendment', 'noninitial_correction', 'noninitial_pruned', 'multiple_journal', 'linked_journal', 'linked_correction', 'opaque_future', 'opaque_retroactive', 'mixed_waiver_true', 'mixed_waiver_false', 'unnamed_waiver', 'mixed_replacement'] as const) {
const replacement = variant === 'mixed_replacement'
const unnamed = variant === 'unnamed_waiver' || replacement
const baseline = unnamed ? 10 : 8
const correction = variant === 'correction'
const opaque = variant === 'opaque_future' || variant === 'opaque_retroactive'
const mixed = variant === 'mixed_waiver_true' || variant === 'mixed_waiver_false'
const linked = variant === 'linked_journal' || variant === 'linked_correction'
const linkedCorrection = variant === 'linked_correction'
const multiple = variant === 'multiple_journal' || linked || mixed || unnamed
const noninitial = variant.startsWith('noninitial_') || multiple || opaque
const pruned = variant === 'noninitial_pruned'
test(replacement ? 'mixed replacement retains an untaught waiver until exact disclosure' : unnamed ? 'unnamed waiver history reveals only explicitly taught revisions' : mixed ? 'mixed governing bodies ' + variant + ' resolve only after both disclosures and reopen earlier knowledge' : opaque ? 'opaque issuing ' + variant + ' retains past adoption and reopens explicit disclosure' : linked ? 'linked journal ' + variant + ' teaches waiver and root bodies and reopens earlier knowledge' : multiple ? 'joint missing journal teaches two exact lessons and reopens earlier knowledge' : noninitial ? 'noninitial journal ' + variant + ' teaches the exact intent and reopens permitted results' : correction ? 'taught amendment resolves a derived correction anchor without the erroneous body' : 'teaches reviewed authority revisions and reopens independent permitted knowledge', async ({ page }, info) => {
  test.setTimeout(300_000)
  page.setDefaultTimeout(25_000)
  const began = performance.now()
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const resume = process.env.CGS_E2E_ACTOR_AUTHORITY_RESUME
  const data = resume ? JSON.parse(readFileSync(resume, 'utf8')) : authorityFixture(variant)
  writeFileSync(info.outputPath('actor-authority-world.json'), JSON.stringify(data, null, 2))
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS!)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(data.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: data.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Rule and award knowledge', exact: true })
  async function character(observer = '') {
    if (!observer && await page.getByRole('button', { name: 'Exit character view', exact: true }).isVisible()) {
      await page.getByRole('button', { name: 'Exit character view', exact: true }).click()
    }
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Mira Character', exact: true }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(observer)
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill(unnamed ? '12' : correction || multiple ? '10' : '9')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await expect(panel).toBeVisible()
  }
  async function save(form: Locator, button: string) {
    let waiting = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: button, exact: true }).click()
    let reply = await waiting
    for (let step = 0; reply.status() === 202 && step < 16; step++) {
      waiting = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST', { timeout: 60_000 })
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      reply = await waiting
    }
    expect(reply.status(), await reply.text()).toBe(200)
    return reply.json()
  }
  let teachStep = 0
  async function teach(article: string, revision: string, learned: number, history = false, ordinal = 1) {
    await panel.getByRole('button', { name: 'Record rule or award knowledge', exact: true }).click()
    const form = panel.getByRole('form', { name: 'Record artifact knowledge', exact: true })
    await form.getByRole('combobox', { name: 'Lesson type', exact: true }).selectOption('authority_definition')
    const catalogue = page.waitForResponse(response => response.url().includes('/authority-definitions?') && response.url().includes('entry_id=' + article))
    await form.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(article)
    const response = await catalogue
    expect(response.status(), await response.text()).toBe(200)
    const choices = await response.json()
    const select = form.getByRole('combobox', { name: 'Captured authority revision', exact: true })
    await expect(select).toBeEnabled()
    if (history && !choices.definitions.some((row: { id: string }) => row.id === revision)) {
      await select.selectOption(choices.definitions[0].id)
      const earlier = page.waitForResponse(reply => reply.url().includes('/authority-definition-families/') && reply.url().includes('/revisions?'))
      await form.getByRole('button', { name: 'Load earlier family revisions', exact: true }).click()
      expect((await earlier).status()).toBe(200)
    }
    await select.selectOption(revision)
    const reviewReply = page.waitForResponse(reply => reply.url().endsWith('/artifact-disclosures') && reply.request().method() === 'POST')
    await form.getByRole('button', { name: 'Review authority disclosure', exact: true }).click()
    const review = await (await reviewReply).json()
    expect(review.disclosure.revision).toBe(revision)
    expect(review.disclosure.lineage.revision).toBe(ordinal)
    await expect(form.getByRole('button', { name: 'Save knowledge', exact: true })).toBeDisabled()
    if (history && !unnamed && ordinal === 2) expect(review.disclosure.definition.expression.args[0].value.value).toBe(mixed && revision === data.missing_revision && variant === 'mixed_waiver_true')
    if (history && !unnamed && !correction && ordinal !== 2) expect(review.disclosure.definition.expression.args[0].value.value).toBe(true)
    await form.getByRole('checkbox', { name: 'Teach this exact definition and lineage', exact: true }).check()
    await form.getByRole('spinbutton', { name: 'Learned at time', exact: true }).fill(String(learned))
    if (noninitial && !(unnamed && ordinal === 1)) {
      const disclosedCorrection = variant === 'noninitial_correction' || linkedCorrection && revision === data.missing_revision
      expect(review.disclosure.definition.revision_intent.kind).toBe(disclosedCorrection ? 'correction' : 'amendment')
      if (disclosedCorrection) await expect(form).toContainText('Correction of recorded revision ' + (linked ? data.root_initial : data.waiver))
      else await expect(form).toContainText('Recorded intent: amendment.')
    }
    await form.screenshot({ path: info.outputPath('authority-lesson-review-' + (++teachStep) + '.png') })
    const saved = await save(form, 'Save knowledge')
    await expect(form).toHaveCount(0)
    return saved.record_id as string
  }
  async function check(lesson: string, learned: number, heading: string) {
    await panel.locator('#wiki-record-' + lesson).getByRole('button', { name: 'Check from this knowledge', exact: true }).click()
    const form = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
    await form.getByRole('spinbutton', { name: 'Rule time', exact: true }).fill('7')
    await form.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true }).fill(String(learned))
    const holder = form.getByRole('combobox', { name: 'Bind holder', exact: true })
    await expect(holder.locator('option[value="' + data.holder + '"]')).toHaveCount(1)
    await holder.selectOption(data.holder)
    await expect(form.getByRole('button', { name: 'Run knowledge check', exact: true })).toBeEnabled()
    const pending = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
    let reply = await pending
    if (reply.status() === 202) {
      const work = await reply.json()
      reply = await page.waitForResponse(response => response.url().endsWith('/rule-work/' + work.id + '/preview') && response.status() === 200, { timeout: 60_000 })
    }
    expect(reply.status(), await reply.text()).toBe(200)
    const result = await reply.json()
    expect(result.kind).toBe('actor_result'); expect(result.computation).toBe('complete')
    expect(JSON.stringify(result)).not.toContain('source_edit')
    expect(JSON.stringify(result)).not.toContain(data.private_source)
    await expect(form.getByRole('heading', { name: heading, exact: true })).toBeVisible()
    if (unnamed && learned === baseline) {
      expect(JSON.stringify(result)).not.toContain(data.waiver)
      await expect(panel.getByLabel('Actor knowledge result')).toContainText(replacement ? 'The lessons leave more than one possible effect' : 'These lessons leave the combined waiver effects')
    }
    if (mixed && heading === 'Unknown from permitted knowledge') {
      await expect(panel.getByLabel('Actor knowledge result')).toContainText('The untaught waiver, its amendment authority or the rule’s effective period remains unresolved from permitted evidence.')
      await expect(panel.getByLabel('Actor knowledge result')).not.toContainText('Review this condition.')
    }
    return result
  }
  await character()
  const existingView = await page.request.get(`/api/v1/worlds/${data.world}/wiki/entries/${data.holder}`, { params: { at: baseline + 1 } })
  expect(existingView.status()).toBe(200)
  const existingQuestion = (await existingView.json()).article.artifact_knowledge.find((item: { id: string; revision?: string; learned_at: number; profile?: string }) =>
    item.revision === data.question && item.learned_at === baseline && item.profile === 'cgs.captured-authority-definition-lesson.v1')
  const questionLesson = existingQuestion?.id ?? await teach(data.ability, data.question, baseline)
  const baselineHeading = pruned ? 'Condition met from permitted knowledge' : 'Unknown from permitted knowledge'
  const unknown = await check(questionLesson, baseline, baselineHeading)
  await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath(pruned ? 'authority-knowledge-proven-order.png' : 'authority-knowledge-unknown.png') })
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Definitions', exact: true }).click()
  const instruments = page.getByRole('region', { name: 'Issuing powers and modifiers', exact: true })
  await instruments.locator('div').filter({ has: page.getByRole('heading', { name: data.power_name, exact: true }) })
    .getByRole('button', { name: 'Edit authority instrument', exact: true }).click()
  const edit = page.getByRole('form', { name: 'Edit authority instrument', exact: true })
  if (linked || opaque || mixed) await edit.getByRole('combobox', { name: 'Meaning of this edit', exact: true }).selectOption('amendment')
  await edit.getByRole('group', { name: 'Beneficiary or issuing scope', exact: true }).getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('false')
  const privateChange = await save(edit, 'Save authority definition')
  await character()
  expect(await check(questionLesson, baseline, baselineHeading)).toEqual(unknown)
  const rootLesson = unnamed ? await teach(data.waiver_entry, data.waiver, baseline + 1, true) : mixed ? await teach(data.power_entry, data.earlier_revision, 9, true, 2) : opaque ? await teach(data.power_entry, data.missing_revision, 9, true, 2) : multiple ? await teach(data.waiver_entry, data.earlier_revision, 9, true, linked ? 3 : 2) : noninitial ? await teach(data.waiver_entry, data.missing_revision, 9, true, 3) : correction ? await teach(data.waiver_entry, data.intervening, 9, true, 2) : await teach(data.power_entry, data.power, 9, true)
  const waiverLesson = correction || noninitial ? rootLesson : await teach(data.waiver_entry, data.waiver, 9)
  await page.reload()
  await expect(panel.locator('#wiki-record-' + rootLesson)).toContainText('Captured family revision ' + (unnamed ? 1 : opaque ? 2 : linked ? 3 : multiple ? 2 : noninitial ? 3 : correction ? 2 : 1))
  await character(data.holder)
  await expect(panel.getByRole('button', { name: 'Record rule or award knowledge', exact: true })).toHaveCount(0)
  let intermediate: unknown
  let finalLesson: string | undefined
  if (multiple) {
    intermediate = await check(questionLesson, baseline + 1, 'Unknown from permitted knowledge')
    await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('joint-knowledge-still-unknown-' + (baseline + 1) + '.png') })
    expect(await check(questionLesson, baseline, baselineHeading)).toEqual(unknown)
    await character()
    finalLesson = await teach(linked ? data.root_entry : data.waiver_entry, data.missing_revision, baseline + 2, true, mixed || unnamed ? 2 : 3)
    await page.reload()
    await expect(panel.locator('#wiki-record-' + finalLesson)).toContainText('Captured family revision ' + (mixed || unnamed ? 2 : 3))
    await character(data.holder)
  }
  const permittedLearned = baseline + (multiple ? 2 : 1)
  const permittedValue = linkedCorrection || variant === 'opaque_retroactive' || variant === 'mixed_waiver_false' ? false : noninitial ? variant !== 'noninitial_correction' : !correction
  const permittedHeading = permittedValue ? 'Condition met from permitted knowledge' : 'Condition unmet from permitted knowledge'
  const permitted = await check(questionLesson, permittedLearned, permittedHeading)
  expect(permitted.outcome.value).toEqual({ kind: 'boolean', value: permittedValue })
  if (replacement) expect(permitted.reasons.map((reason: { code: string }) => reason.code)).toEqual(
    expect.arrayContaining(['REPLACEMENT_APPLIES', 'CLAUSE_WAIVED']))
  expect(JSON.stringify(permitted)).not.toContain(privateChange.record_id)
  expect(permitted.context.evidence_version).not.toBe(unknown.context.evidence_version)
  if (noninitial) {
    expect(await check(questionLesson, baseline, baselineHeading)).toEqual(unknown)
    if (multiple) expect(await check(questionLesson, baseline + 1, 'Unknown from permitted knowledge')).toEqual(intermediate)
    expect(await check(questionLesson, permittedLearned, permittedHeading)).toEqual(permitted)
  }
  await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('authority-knowledge-permitted.png') })
  const beforeReopen = authorityFixture('audit', data)
  if (unnamed) {
    const positional = beforeReopen.queries.filter((row: { public: { context: { learned_by: number } }; capture: { authority: { kind: string; version: number } } }) =>
      row.capture.authority.kind === 'actor_mixed_waiver_snapshot' && row.capture.authority.version === (replacement ? 3 : 2) && row.public.context.learned_by === baseline)
    expect(positional.length).toBeGreaterThan(0)
    for (const row of positional) {
      expect(row.public).toEqual(unknown)
      expect(JSON.stringify(row.capture.authority)).not.toContain(data.waiver)
      expect(row.capture.authority.journal.journals.some((journal: { unnamed_count?: number }) => journal.unnamed_count === 1)).toBe(true)
    }
    for (const [id, revision, learned_at] of [[rootLesson, data.waiver, 11], [finalLesson, data.missing_revision, 12]]) {
      expect(beforeReopen.lessons).toContainEqual(expect.objectContaining({ id, learned_at, snapshot: expect.objectContaining({ revision }) }))
    }
  } else if (mixed) {
    const packets = beforeReopen.queries.map((row: { capture: { authority: { kind: string; records: { id: string }[]; journal: { cases: unknown[] }; proof: { regions: { details: { contexts: boolean[] } }[] } } } }) => row.capture.authority)
      .filter((packet: { kind: string }) => packet.kind === 'actor_mixed_waiver_snapshot')
    expect(packets.length).toBeGreaterThan(0)
    expect(packets.some((packet: { journal: { cases: unknown[] } }) => packet.journal.cases.length === data.expected_order_cases)).toBe(true)
    for (const packet of packets) {
      expect(packet.records.some((row: { id: string }) => row.id === data.missing_revision)).toBe(false)
      expect(packet.proof.regions.some((region: { details: { contexts: boolean[] } }) => region.details.contexts.some(Boolean))).toBe(true)
    }
  } else if (noninitial) {
    const packets = beforeReopen.queries.map((row: { capture: { authority: { kind: string; journal?: { cases: unknown[]; journals?: unknown[] }; authority?: { revisions: { id: string }[] } } } }) => row.capture.authority)
      .filter((packet: { kind: string; journal?: { journals?: unknown[] } }) => packet.kind === (opaque ? 'actor_opaque_issuing_snapshot' : linked ? 'actor_linked_journal_snapshot' : multiple ? 'actor_multiple_journal_snapshot' : 'actor_taught_journal_snapshot') && (!linked || packet.journal?.journals?.length === 2))
    expect(packets.length).toBeGreaterThan(0)
    if (linked) expect(beforeReopen.queries.some((row: { capture: { authority: { kind: string; journal: { journals: unknown[]; cases: unknown[] } } } }) => row.capture.authority.kind === 'actor_linked_journal_snapshot' && row.capture.authority.journal.journals.length === 1 && row.capture.authority.journal.cases.length === 3)).toBe(true)
    for (const packet of packets) {
      expect(packet.journal.cases).toHaveLength(data.expected_order_cases)
      expect(packet.authority.revisions.some((row: { id: string }) => row.id === data.missing_revision || multiple && row.id === data.earlier_revision)).toBe(false)
    }
    if (opaque) {
      const calls = beforeReopen.queries.flatMap((row: { capture: { authority: { kind: string; proof?: { precedence: { alternatives: { calls: { point: unknown[] }[] }[] } }[] } } }) =>
        row.capture.authority.kind === 'actor_opaque_issuing_snapshot'
          ? row.capture.authority.proof!.flatMap(history => history.precedence.alternatives.flatMap(alternative => alternative.calls)) : [])
      expect(calls.length).toBeGreaterThan(0)
      expect(calls.every((call: { point: unknown[] }) => call.point[0] === 'tick' && call.point[1] === 5)).toBe(true)
    }
  }
  await page.reload()
  const reopened = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
  await expect(reopened.getByRole('spinbutton', { name: 'Rule time', exact: true })).toHaveValue('7')
  await expect(reopened.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true })).toHaveValue(String(permittedLearned))
  await expect(reopened.getByRole('combobox', { name: 'Bind holder', exact: true })).toHaveValue(data.holder)
  const cachedReply = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST')
  await reopened.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
  const cached = await cachedReply
  expect(cached.status()).toBe(200)
  expect(await cached.json()).toEqual(permitted)
  await expect(reopened.getByRole('heading', { name: permittedHeading, exact: true })).toBeVisible()
  const afterReopen = authorityFixture('audit', data)
  expect(afterReopen).toEqual(beforeReopen)
  if (multiple) await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('joint-reopened-result.png') })
  if (opaque) await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('opaque-reopened-result.png') })
  if (correction) {
    await character()
    await teach(data.waiver_entry, data.waiver, 10, true)
    await character(data.holder)
    const fullyTaught = await check(questionLesson, 10, permittedHeading)
    expect(fullyTaught.outcome.value).toEqual(permitted.outcome.value)
    expect(await check(questionLesson, baseline, baselineHeading)).toEqual(unknown)
    expect(await check(questionLesson, 9, permittedHeading)).toEqual(permitted)
    const finalAudit = authorityFixture('audit', data)
    expect(finalAudit.queries.every((row: { source_edit: number; capture: { profile: string; _audit: { source_edit: number } } }) =>
      row.capture.profile === data.profile && row.capture._audit.source_edit === row.source_edit)).toBe(true)
    expect(finalAudit.queries.some((row: { capture: { authority: { lineage?: { initial_anchors: Record<string, unknown> } } } }) =>
      row.capture.authority.lineage?.initial_anchors[data.waiver])).toBe(true)
    await page.reload()
    const finalForm = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
    await expect(finalForm.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true })).toHaveValue('9')
    const finalCachedReply = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST')
    await finalForm.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
    const finalCached = await finalCachedReply
    expect(finalCached.status()).toBe(200)
    expect(await finalCached.json()).toEqual(permitted)
    expect(authorityFixture('audit', data)).toEqual(finalAudit)
    await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('correction-reopened-result.png') })
    writeFileSync(info.outputPath('correction-authority-storage.json'), JSON.stringify({ fullyTaught, audit: finalAudit }, null, 2))
  }
  expect(afterReopen.queries.length).toBeGreaterThan(0)
  expect(afterReopen.queries.every((row: { attempts: { receipt_id: string | null; return_code: number }[] }) =>
    row.attempts.some(attempt => attempt.return_code === 0) && row.attempts.every(attempt => attempt.receipt_id === null))).toBe(true)
  writeFileSync(info.outputPath('actor-authority-storage.json'), JSON.stringify(afterReopen, null, 2))
  writeFileSync(info.outputPath('actor-authority-results.json'), JSON.stringify({ world: data.world, questionLesson, rootLesson, waiverLesson,
    privateRevision: privateChange.record_id, unknown, intermediate, finalLesson, permitted }, null, 2))
  expect(errors).toEqual([])
  console.log('ACTOR_AUTHORITY_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - began))
})

}

for (const relativeGap of [false, true]) {
test(relativeGap ? 'relative predecessor remains unknown until explicitly taught and saved results reopen' : 'reported occurrence time enables taught authority and reopens its actor Timeline evidence', async ({ page }, info) => {
  test.setTimeout(240_000)
  page.setDefaultTimeout(25_000)
  const began = performance.now()
  const resume = process.env.CGS_E2E_ACTOR_TEMPORAL_RESUME
  const data = resume ? JSON.parse(readFileSync(resume, 'utf8')) : authorityFixture(relativeGap ? 'relative_gap' : 'temporal')
  writeFileSync(info.outputPath('actor-authority-world.json'), JSON.stringify(data, null, 2))
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(await root!.text()).toContain(process.env.CGS_E2E_EXPECTED_CSS!)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(data.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: data.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Rule and award knowledge', exact: true })
  async function character(actor: string) {
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: 'Mira Character', exact: true }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption(actor)
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill(relativeGap ? '10' : '9')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await expect(panel).toBeVisible()
  }
  async function check(learned: number, heading: string) {
    await panel.locator('#wiki-record-' + data.lesson).getByRole('button', { name: 'Check from this knowledge', exact: true }).click()
    const form = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
    await form.getByRole('spinbutton', { name: 'Rule time', exact: true }).fill('7')
    await form.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true }).fill(String(learned))
    await form.getByRole('combobox', { name: 'Bind holder', exact: true }).selectOption(data.holder)
    const pending = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
    let reply = await pending
    if (reply.status() === 202) {
      const work = await reply.json()
      reply = await page.waitForResponse(response => response.url().endsWith('/rule-work/' + work.id + '/preview') && response.status() === 200, { timeout: 60_000 })
    }
    expect(reply.status(), await reply.text()).toBe(200)
    const result = await reply.json()
    expect(result.computation).toBe('complete')
    expect(JSON.stringify(result)).not.toContain('source_edit')
    expect(JSON.stringify(result)).not.toContain(data.private_source)
    await expect(form.getByRole('heading', { name: heading, exact: true })).toBeVisible()
    return result
  }
  await character(data.holder)
  const unknown = await check(8, 'Unknown from permitted knowledge')
  await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption('')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Timeline', exact: true }).click()
  await page.getByRole('button', { name: 'Outline', exact: true }).click()
  const opening = page.getByRole('article', { name: 'Opening', exact: true })
  await expect(opening).toContainText('Time 9')
  await opening.getByRole('button', { name: 'Record character report', exact: true }).click()
  const form = page.getByRole('form', { name: 'Record character report', exact: true })
  await form.getByRole('combobox', { name: 'Character', exact: true }).selectOption(data.holder)
  await form.getByRole('textbox', { name: 'Report title', exact: true }).fill('Mira learned Opening at4')
  await form.getByLabel('Learned at', { exact: true }).fill('9')
  await form.getByRole('combobox', { name: 'Reported date precision', exact: true }).selectOption('exact')
  await form.getByLabel('Reported time', { exact: true }).fill('4')
  let pending = page.waitForResponse(reply => reply.url().endsWith('/wiki/changes') && reply.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save character report', exact: true }).click()
  let reply = await pending
  for (let step = 0; reply.status() === 202 && step < 16; step++) {
    pending = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
    reply = await pending
  }
  expect(reply.status(), await reply.text()).toBe(200)
  const report = (await reply.json()).record_id
  await expect(form).toHaveCount(0)
  await character(data.holder)
  expect(await check(8, 'Unknown from permitted knowledge')).toEqual(unknown)
  let missingLesson: string | undefined
  let reportedUnknown: unknown
  if (relativeGap) {
    reportedUnknown = await check(9, 'Unknown from permitted knowledge')
    await expect(panel.getByLabel('Actor knowledge result')).toContainText('The untaught waiver, its amendment authority or the rule’s effective period remains unresolved from permitted evidence.')
    await expect(panel.getByLabel('Actor knowledge result')).not.toContainText('Review this condition.')
    await panel.getByLabel('Actor knowledge result').screenshot({ path: info.outputPath('missing-relative-unknown.png') })
    await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption('')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
    await panel.getByRole('button', { name: 'Record rule or award knowledge', exact: true }).click()
    const disclosure = panel.getByRole('form', { name: 'Record artifact knowledge', exact: true })
    await disclosure.getByRole('combobox', { name: 'Lesson type', exact: true }).selectOption('authority_definition')
    const catalogue = page.waitForResponse(response => response.url().includes('/authority-definitions?') && response.url().includes('entry_id=' + data.waiver_entry))
    await disclosure.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(data.waiver_entry)
    const choices = await (await catalogue).json()
    const revisions = disclosure.getByRole('combobox', { name: 'Captured authority revision', exact: true })
    if (!choices.definitions.some((row: { id: string }) => row.id === data.missing_revision)) {
      await revisions.selectOption(choices.definitions[0].id)
      const history = page.waitForResponse(response => response.url().includes('/authority-definition-families/') && response.url().includes('/revisions?'))
      await disclosure.getByRole('button', { name: 'Load earlier family revisions', exact: true }).click()
      expect((await history).status()).toBe(200)
    }
    await revisions.selectOption(data.missing_revision)
    const review = page.waitForResponse(response => response.url().endsWith('/artifact-disclosures') && response.request().method() === 'POST')
    await disclosure.getByRole('button', { name: 'Review authority disclosure', exact: true }).click()
    const reviewed = await (await review).json()
    expect(reviewed.disclosure.revision).toBe(data.missing_revision)
    expect(reviewed.disclosure.lineage.revision).toBe(2)
    await disclosure.getByRole('checkbox', { name: 'Teach this exact definition and lineage', exact: true }).check()
    await disclosure.getByRole('spinbutton', { name: 'Learned at time', exact: true }).fill('10')
    await disclosure.screenshot({ path: info.outputPath('missing-relative-disclosure.png') })
    pending = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
    await disclosure.getByRole('button', { name: 'Save knowledge', exact: true }).click()
    reply = await pending
    for (let step = 0; reply.status() === 202 && step < 16; step++) {
      pending = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST')
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      reply = await pending
    }
    expect(reply.status(), await reply.text()).toBe(200)
    missingLesson = (await reply.json()).record_id
    await expect(disclosure).toHaveCount(0)
    await page.reload()
    await expect(panel.locator('#wiki-record-' + missingLesson)).toContainText('Learned at time 10')
    await character(data.holder)
    expect(await check(8, 'Unknown from permitted knowledge')).toEqual(unknown)
    expect(await check(9, 'Unknown from permitted knowledge')).toEqual(reportedUnknown)
  }
  const permitted = await check(relativeGap ? 10 : 9, 'Condition met from permitted knowledge')
  expect(permitted.outcome.value).toEqual({ kind: 'boolean', value: true })
  expect(permitted.visible_dependencies).toContainEqual({ kind: 'event_report', id: report })
  for (const id of data.unused_reports ?? []) expect(permitted.visible_dependencies).not.toContainEqual({ kind: 'event_report', id })
  const articleUrl = page.url()
  const before = authorityFixture('audit', data)
  await panel.getByRole('link', { name: 'View event report', exact: true }).first().click()
  await expect(page).toHaveURL(new RegExp('view_as=' + data.holder))
  const reported = page.locator('#wiki-record-' + report)
  await expect(reported).toContainText('Mira learned Opening at4')
  await expect(reported).toContainText('Learned at time 9 · Reported time 4')
  await expect(page.locator('main')).not.toContainText('Time 9 · Occurrence')
  await reported.screenshot({ path: info.outputPath('actor-authority-reported-time.png') })
  await page.goto(articleUrl)
  const reopened = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
  await expect(reopened.getByRole('spinbutton', { name: 'Knowledge as of time', exact: true })).toHaveValue(relativeGap ? '10' : '9')
  const cached = page.waitForResponse(response => response.url().endsWith('/actor-previews') && response.request().method() === 'POST')
  await reopened.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
  const reopenedReply = await cached
  expect(reopenedReply.status()).toBe(200)
  expect(await reopenedReply.json()).toEqual(permitted)
  expect(authorityFixture('audit', data)).toEqual(before)
  await reopened.screenshot({ path: info.outputPath('actor-authority-temporal-reopened.png') })
  expect(errors).toEqual([])
  writeFileSync(info.outputPath('actor-authority-temporal-results.json'), JSON.stringify({ ...data, report, missingLesson, unknown, reportedUnknown, permitted, storage: before }, null, 2))
  console.log('ACTOR_AUTHORITY_TEMPORAL_NATIVE_ELAPSED_MS=' + Math.round(performance.now() - began))
})

}
