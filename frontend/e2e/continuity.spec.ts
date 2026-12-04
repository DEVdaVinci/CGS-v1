import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect as baseExpect, test, type Locator, type Page } from '@playwright/test'

const expect = baseExpect.configure({ timeout: 45_000 })
test.use({ trace: 'retain-on-failure' })

function fixture(mode: 'seed' | 'audit', data: object = {}) {
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const script = readFileSync(new URL('./fixtures/wiki_continuity.py', import.meta.url), 'utf8')
  const env = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_FIXTURE_MODE: mode, CGS_E2E_FIXTURE_DATA: JSON.stringify(data) }
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD', container, 'python', 'manage.py', 'shell'], {
    input: `import os\nos.environ.update(${JSON.stringify(env)})\n` + script, encoding: 'utf8', timeout: 120_000,
  })
  return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_CONTINUITY_NATIVE='))!.slice('CGS_CONTINUITY_NATIVE='.length))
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


test('keeps the original grant through destructive relocation and checks use at the destination', async ({ page }, info) => {
  test.setTimeout(240_000)
  const data = fixture('seed')
  writeFileSync(info.outputPath('continuity-fixture.json'), JSON.stringify(data, null, 2))
  await openWiki(page, data.title)
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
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


  await sections.getByRole('link', { name: 'Definitions', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Subject continuity', exact: true })
  await panel.getByRole('button', { name: 'Define continuity question' }).click()
  const form = panel.locator('form')
  async function choose(scope: Locator, name: string, value: string) {
    await scope.getByRole('combobox', { name, exact: true }).selectOption(value)
  }
  await choose(form, 'Ability to assess', data.ability)
  await choose(form, 'Source for the transition', data.source)
  await choose(form, 'Does the original subject continue?', data.law)
  await choose(form, 'Does the destination permit use?', data.gate)
  await form.screenshot({ path: info.outputPath('question.png') })
  const question = await save(form, 'Save continuity question')
  await expect(panel).toContainText('Ward Step · relocation')
  await sections.getByRole('link', { name: 'Timeline', exact: true }).click()
  const occurrence = page.getByRole('article', { name: 'Destructive relocation', exact: true })
  await occurrence.getByRole('button', { name: 'Destructive relocation', exact: true }).click()
  await occurrence.getByRole('button', { name: 'Assess subject continuity' }).click()
  const binding = occurrence.getByRole('region', { name: 'Continuity at occurrence' }).locator('form')
  await choose(binding, 'Continuity question', question.record_id)
  await choose(binding, 'Original subject', data.subject)
  await choose(binding, 'Distinct subject candidate', data.derived_subject)
  await choose(binding, 'Origin', data.origin)
  await choose(binding, 'Destination', data.destination)
  await choose(binding, 'Occurrence evidence', data.source)
  await choose(binding, 'Complete grant register at this occurrence', data.source)
  await choose(binding, 'Save policy', 'flag')
  const oldBody = await binding.getByLabel('Earlier embodiment').inputValue()
  const newBody = await binding.getByLabel('New embodiment').inputValue()
  expect(oldBody).not.toEqual(newBody)
  const assessment = await save(binding, 'Save continuity assessment')
  const finding = page.getByRole('region', { name: 'Subject continuity finding', exact: true })
  await expect(finding).toContainText('Same subject · Original')
  await page.reload()
  await expect(finding).toContainText('Original learned at 5')
  await expect(finding).toContainText('Use at destination · no')
  await finding.getByText('Governing evidence and identities', { exact: true }).click()
  for (const value of [oldBody, newBody, data.grant]) await expect(finding).toContainText(value)
  await finding.screenshot({ path: info.outputPath('reopened.png') })
  const audit = fixture('audit', data)
  expect(audit.rows).toHaveLength(1)
  expect(audit.rows[0]).toMatchObject({ id: assessment.record_id, revision: question.record_id, snapshot: {
    decision: { identity: 'continuing', alternatives: [{ subject: data.subject, direct_grant: data.grant,
      ends_body: oldBody, begins_body: newBody, access: true, destination_permitted: false, use: false }] },
  } })
  writeFileSync(info.outputPath('continuity-storage.json'), JSON.stringify(audit, null, 2))
  await inspectLinkedHistory(page, data, audit, info.outputPath('ability-history.png'))
})

async function inspectLinkedHistory(page: Page, data: ReturnType<typeof fixture>, audit: ReturnType<typeof fixture>, screenshot: string) {
  const sections = page.getByRole('navigation', { name: 'Wiki sections' })
  const finding = page.getByRole('region', { name: 'Subject continuity finding', exact: true })
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Original\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await expect(finding).toContainText('Use at destination · no')
  await page.locator('#wiki-rule-check-' + audit.rows[0].id).getByRole('link', { name: 'Ward Step', exact: true }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await expect(finding).toContainText('Original learned at 5')
  await page.reload()
  await expect(finding).toContainText('Use at destination · no')
  await expect(finding).toHaveCount(1)
  await finding.screenshot({ path: screenshot })
  await sections.getByRole('link', { name: 'Characters', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Identical traits\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await expect(finding).toHaveCount(1)
  await expect(finding).toContainText('Same subject · Original')
  await page.locator('#wiki-rule-check-' + audit.rows[0].id).getByRole('button', { name: 'View assessment occurrence' }).click()
  await expect(finding).toContainText('Use at destination · no')
  expect(fixture('audit', data)).toEqual(audit)
}

test('reopens preserved continuity evidence across all linked articles', async ({ page }, info) => {
  test.skip(!process.env.CGS_CONTINUITY_SAVED_DIR, 'Requires the earlier saved browser case')
  test.setTimeout(150_000)
  const read = (name: string) => JSON.parse(readFileSync(process.env.CGS_CONTINUITY_SAVED_DIR + '/' + name + '.json', 'utf8'))
  const data = read('continuity-fixture'), audit = read('continuity-storage')
  await openWiki(page, data.title)
  await inspectLinkedHistory(page, data, audit, info.outputPath('ability-history.png'))
})
