import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect as baseExpect, test, type Locator, type Page } from '@playwright/test'

const expect = baseExpect.configure({ timeout: 45_000 })
test.use({ trace: 'retain-on-failure' })

function fixture(mode: 'seed' | 'audit', data: object = {}) {
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const script = readFileSync(new URL('./fixtures/wiki_world_law.py', import.meta.url), 'utf8')
  const env = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_FIXTURE_MODE: mode, CGS_E2E_FIXTURE_DATA: JSON.stringify(data) }
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD', container, 'python', 'manage.py', 'shell'], {
    input: `import os\nos.environ.update(${JSON.stringify(env)})\n` + script, encoding: 'utf8', timeout: 120_000,
  })
  return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_WORLD_LAW_NATIVE='))!.slice('CGS_WORLD_LAW_NATIVE='.length))
}

async function openWiki(page: Page, title: string) {
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  const html = await root!.text()
  expect(html).toContain(process.env.CGS_E2E_EXPECTED_ASSET!)
  expect(html).toContain(process.env.CGS_E2E_EXPECTED_CSS!)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
}

test('authors an impersonal Class law, saves independent adoption and checks permitted Class knowledge', async ({ page }, info) => {
  test.setTimeout(420_000)
  page.setDefaultTimeout(30_000)
  const savedFixture = process.env.CGS_E2E_WORLD_LAW_FIXTURE
  const data = savedFixture ? JSON.parse(readFileSync(savedFixture, 'utf8')) : fixture('seed')
  const issuedAt = process.env.CGS_E2E_WORLD_LAW_ISSUED_AT ?? '0'
  const late = Number(issuedAt) > 6
  const prior = savedFixture ? fixture('audit', data) : undefined
  const resume = Boolean(prior?.definitions.length)
  if (resume) {
    expect(prior.definitions).toHaveLength(3)
    expect(prior.findings[0].result.outcome.value.value).toBe(false)
    expect(prior.findings.at(-1).result.outcome.value.value).toBe(!late)
    expect(prior.actor).toHaveLength(2)
    expect(prior.actor[1].public).toEqual(prior.actor[0].public)
    expect(prior.actor[0].public.outcome.value.kind).toBe('unknown')
  }
  writeFileSync(info.outputPath('world-law-fixture.json'), JSON.stringify(data, null, 2))
  await openWiki(page, data.title)
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })

  async function definitions() {
    await sections.getByRole('link', { name: 'Definitions', exact: true }).click()
    await expect(page.getByRole('button', { name: 'New authority question', exact: true })).toBeVisible()
  }

  async function character() {
    await sections.getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira world-law\b/ }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('7')
    await page.getByRole('button', { name: 'Show time', exact: true }).click()
  }

  async function save(form: Locator, button: string) {
    const posted = () => page.waitForResponse(reply => reply.url().endsWith('/wiki/changes') && reply.request().method() === 'POST', { timeout: 60_000 })
    let pending = posted()
    await form.getByRole('button', { name: button, exact: true }).click()
    let reply = await pending
    for (let step = 0; reply.status() === 202 && step < 16; step++) {
      pending = posted()
      await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
      reply = await pending
    }
    expect(reply.status(), await reply.text()).toBe(200)
    await expect(form).toHaveCount(0)
    return reply.json()
  }

  let original: string, finding: string, lesson: string
  const findings = page.getByRole('region', { name: 'Operational findings', exact: true })
  const panel = page.getByRole('region', { name: 'Rule and award knowledge', exact: true })
  if (!resume) {
    await definitions()
    await page.getByRole('button', { name: 'New authority question', exact: true }).click()
    const draft = page.getByRole('form', { name: 'New authority question', exact: true })
    await draft.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(data.site)
    await draft.getByRole('combobox', { name: 'Source', exact: true }).selectOption(data.source)
    await draft.getByRole('combobox', { name: 'Governing source', exact: true }).selectOption('world_law')
    await draft.getByRole('combobox', { name: 'Class scope', exact: true }).selectOption('character_class')
    await draft.getByRole('combobox', { name: 'Governing Class', exact: true }).selectOption(data.target)
    await draft.getByRole('combobox', { name: 'Jurisdiction or domain', exact: true }).selectOption(data.site)
    await draft.getByLabel('Operation or phase', { exact: true }).fill('entry')
    await expect(draft.getByRole('combobox', { name: 'Issuer', exact: true })).toHaveCount(0)
    await draft.screenshot({ path: info.outputPath('author-world-law.png') })
    original = (await save(draft, 'Save authority definition')).record_id as string
    await expect(page.getByText('World law · Jurisdiction or domain: Class Law Gate', { exact: true })).toBeVisible()
    await expect(page.getByText('Primary Class scope · Guardian Class', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Evaluate authority question', exact: true }).click()
    const authorPreview = page.getByRole('form', { name: 'Evaluate authority question', exact: true })
    await authorPreview.getByRole('combobox', { name: 'Bound subject', exact: true }).selectOption(data.holder)
    await authorPreview.getByLabel('Evaluate at time', { exact: true }).fill('7')
    await authorPreview.getByRole('button', { name: 'Preview authority question', exact: true }).click()
    await expect(authorPreview.getByRole('region', { name: 'Effective authority disposition' })).toContainText('Failed')
    await expect(authorPreview).toContainText('Subject belongs to the governing Class')
    finding = (await save(authorPreview, 'Save authority finding')).record_id as string

    await character()
    await expect(findings.locator(':scope > details').first()).toContainText('failed')
    await findings.getByRole('button', { name: 'Show captured authority finding', exact: true }).first().click()
    await expect(findings).toContainText('Subject belongs to the governing Class')
    await findings.screenshot({ path: info.outputPath('saved-class-finding.png') })
    await panel.getByRole('button', { name: 'Record rule or award knowledge', exact: true }).click()
    const teaching = panel.getByRole('form', { name: 'Record artifact knowledge', exact: true })
    await teaching.getByRole('combobox', { name: 'Lesson type', exact: true }).selectOption('authority_definition')
    await teaching.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(data.site)
    await teaching.getByRole('combobox', { name: 'Captured authority revision', exact: true }).selectOption(original)
    await teaching.getByRole('button', { name: 'Review authority disclosure', exact: true }).click()
    await teaching.getByRole('checkbox', { name: 'Teach this exact definition and lineage', exact: true }).check()
    await teaching.getByLabel('Learned at time', { exact: true }).fill('5')
    lesson = (await save(teaching, 'Save knowledge')).record_id as string
  } else {
    original = prior.definitions[0].id
    finding = prior.findings[0].id
    const dependencies = prior.actor[0].public.visible_dependencies
    expect(dependencies).toHaveLength(1)
    expect(dependencies[0].kind).toBe('artifact_observation')
    lesson = dependencies[0].id
  }

  async function actor(learned: number, heading: string) {
    await panel.locator('#wiki-record-' + lesson).getByRole('button', { name: 'Check from this knowledge', exact: true }).click()
    const form = panel.getByRole('form', { name: 'Check actor knowledge', exact: true })
    await form.getByLabel('Rule time', { exact: true }).fill('7')
    await form.getByLabel('Knowledge as of time', { exact: true }).fill(String(learned))
    await form.getByRole('combobox', { name: 'Bind subject', exact: true }).selectOption(data.holder)
    const pending = page.waitForResponse(reply => reply.url().endsWith('/actor-previews') && reply.request().method() === 'POST', { timeout: 60_000 })
    await form.getByRole('button', { name: 'Run knowledge check', exact: true }).click()
    let response = await pending
    if (response.status() === 202) {
      const work = await response.json()
      response = await page.waitForResponse(reply => reply.url().endsWith('/rule-work/' + work.id + '/preview') && reply.status() === 200, { timeout: 60_000 })
    }
    expect(response.status(), await response.text()).toBe(200)
    await expect(form.getByRole('heading', { name: heading, exact: true })).toBeVisible()
    return response.json()
  }
  let successor: string
  if (!resume) {
    const unknown = await actor(5, 'Unknown from permitted knowledge')
    await definitions()
    await page.getByRole('button', { name: 'New authority instrument', exact: true }).click()
    const power = page.getByRole('form', { name: 'New authority instrument', exact: true })
    await power.getByRole('combobox', { name: 'Definition article', exact: true }).selectOption(data.power_article)
    await power.getByRole('combobox', { name: 'Source', exact: true }).selectOption(data.source)
    await power.getByRole('combobox', { name: 'Instrument effect', exact: true }).selectOption('O14.root')
    await power.getByRole('combobox', { name: 'Issuer', exact: true }).selectOption(data.lawmaker)
    await power.getByRole('combobox', { name: 'Recipient', exact: true }).selectOption(data.lawmaker)
    await power.getByRole('combobox', { name: 'Jurisdiction or domain', exact: true }).selectOption(data.site)
    await power.getByLabel('Operation or phase', { exact: true }).fill('entry')
    await power.getByRole('combobox', { name: 'Issuing permission', exact: true }).selectOption('enact')
    await power.getByRole('combobox', { name: 'Target revision', exact: true }).selectOption(original)
    await power.getByRole('combobox', { name: 'Target clause', exact: true }).selectOption({ label: 'Whole governing revision' })
    await power.getByLabel('Issued at time', { exact: true }).fill(issuedAt)
    await save(power, 'Save authority definition')
    await page.getByRole('button', { name: 'Edit authority question', exact: true }).click()
    const amendment = page.getByRole('form', { name: 'Edit authority question', exact: true })
    await amendment.getByRole('combobox', { name: 'Earlier governing revision', exact: true }).selectOption(original)
    await amendment.getByRole('combobox', { name: 'Acting lawmaker', exact: true }).selectOption(data.lawmaker)
    await amendment.getByRole('combobox', { name: 'Independent lawmaking power', exact: true }).selectOption({ label: 'Class Law Adoption Charter' })
    await amendment.getByLabel('Adopted at time', { exact: true }).fill('6')
    await amendment.getByLabel('Bound time', { exact: true }).fill('6')
    await amendment.getByRole('group', { name: 'Raw criterion', exact: true }).getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('true')
    await amendment.screenshot({ path: info.outputPath('independent-law-adoption.png') })
    successor = (await save(amendment, 'Save authority definition')).record_id as string

    await character()
    expect(await actor(5, 'Unknown from permitted knowledge')).toEqual(unknown)
  } else {
    successor = prior.definitions.at(-1).id
    await character()
  }
  await page.getByRole('button', { name: 'Record belief', exact: true }).click()
  const belief = page.getByRole('form', { name: 'Record belief', exact: true })
  await belief.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(data.holder)
  await belief.getByRole('combobox', { name: 'Field', exact: true }).selectOption('character_class')
  await belief.locator('select[name="value"]').selectOption(data.target)
  await belief.getByLabel('Effective from', { exact: true }).fill('6')
  await belief.getByLabel('About time (optional)', { exact: true }).fill('7')
  const stance = (await save(belief, 'Save belief')).record_id as string
  await character()
  const permitted = await actor(6, 'Condition unmet from permitted knowledge')
  expect(permitted.visible_dependencies).toContainEqual({ kind: 'belief', id: stance })
  expect(JSON.stringify(permitted)).not.toContain(data.private_class)
  expect(JSON.stringify(permitted)).not.toContain(successor)
  expect(JSON.stringify(permitted)).not.toContain('source_edit')
  await panel.getByLabel('Actor knowledge result', { exact: true }).screenshot({ path: info.outputPath('permitted-class-knowledge.png') })

  await page.reload()
  await findings.getByRole('button', { name: 'Show captured authority finding', exact: true }).first().click()
  await expect(findings).toContainText(late ? 'The lawmaking power was first issued after this authority check'
    : 'Independent authority to adopt this law was established')
  await expect(findings.locator(':scope > details').first().locator('summary').first()).toContainText(late ? 'failed' : 'passed')
  await findings.screenshot({ path: info.outputPath('reopened-adoption-finding.png') })
  const audit = fixture('audit', data)
  expect(audit.definitions.find((row: { id: string }) => row.id === successor).definition.expression.bindings.adoption_target.value.ref.id).toBe(original)
  expect(audit.findings.find((row: { id: string }) => row.id === finding).result.outcome.value.value).toBe(false)
  expect(audit.findings.at(-1).result.outcome.value.value).toBe(!late)
  expect(audit.actor.at(-1).public).toEqual(permitted)
  expect(audit.actor.every((row: { receipt: string | null; children: { return_code: number }[] }) => row.receipt === null && row.children.some(child => child.return_code === 0))).toBe(true)
  writeFileSync(info.outputPath('world-law-storage.json'), JSON.stringify(audit, null, 2))
})

test('reopens the saved world law through the linked article without changing canon', async ({ page }, info) => {
  test.setTimeout(180_000)
  const fixturePath = process.env.CGS_E2E_WORLD_LAW_ARTICLE_FIXTURE
  test.skip(!fixturePath, 'Use a saved fixture from the complete authoring journey.')
  const data = JSON.parse(readFileSync(fixturePath!, 'utf8'))
  const before = fixture('audit', data)
  expect(before.definitions).toHaveLength(3)
  expect(before.findings.at(-1).result.outcome.value.value).toBe(true)
  await openWiki(page, data.title)
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira world-law\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('7')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  const current = page.getByRole('region', { name: 'Operational findings', exact: true }).locator(':scope > details').first()
  await expect(current.locator('summary').first()).toContainText('passed')
  await current.getByRole('link', { name: 'Class Law Gate', exact: true }).click()
  const law = page.getByRole('region', { name: 'Authority definitions', exact: true })
  await expect(law.getByText('World law · Jurisdiction or domain: Class Law Gate', { exact: true })).toBeVisible()
  await expect(law.getByText('Primary Class scope · Guardian Class', { exact: true })).toBeVisible()
  await page.reload()
  await expect(law.getByText('Primary Class scope · Guardian Class', { exact: true })).toBeVisible()
  await law.screenshot({ path: info.outputPath('linked-world-law-article.png') })
  expect(fixture('audit', data)).toEqual(before)
})
