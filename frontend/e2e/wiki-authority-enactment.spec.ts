import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('authors one beneficiary reissue and reopens the unaffected prior waiver', async ({ page }, info) => {
  test.setTimeout(240_000)
  page.setDefaultTimeout(25_000)
  const began = performance.now()
  const expiry = process.env.CGS_E2E_ENACTMENT_EXPIRY === '1'
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use disposable W2 only')
  const output = execFileSync('docker', ['exec', '-i', '-e', 'CGS_E2E_ALLOW_FIXTURES=1', '-e', 'CGS_E2E_ENACTMENT_EXPIRY', '-e', 'CGS_E2E_USERNAME', '-e', 'CGS_E2E_PASSWORD',
    container, 'python', 'manage.py', 'shell'], { input: readFileSync(new URL('./fixtures/wiki_authority_enactment.py', import.meta.url), 'utf8'), encoding: 'utf8', timeout: 120_000 })
  const data = JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_ENACTMENT_NATIVE='))!.slice('CGS_ENACTMENT_NATIVE='.length))
  writeFileSync(info.outputPath('enactment-world.json'), JSON.stringify(data, null, 2))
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
  const api = `/api/v1/worlds/${data.world}/wiki`
  const endpoint = api + '/operational-findings/' + data.original_mira + '/authority-evidence'
  const original = await page.request.get(endpoint, { params: { historical: 'true' } })
  expect(original.status()).toBe(200)
  const before = await original.json()
  async function definitions() {
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Definitions', exact: true }).click()
  }
  async function editWaiver() {
    const instruments = page.getByRole('region', { name: 'Issuing powers and modifiers', exact: true })
    await instruments.locator('div').filter({ has: page.getByRole('heading', { name: "Mira's B waiver", exact: true }) })
      .getByRole('button', { name: 'Edit authority instrument', exact: true }).click()
    return page.getByRole('form', { name: 'Edit authority instrument', exact: true })
  }
  await definitions()
  let form = await editWaiver()
  await form.getByRole('combobox', { name: 'Scope of this reissue', exact: true }).selectOption('exact_scope')
  await form.getByRole('combobox', { name: 'Enacted beneficiary', exact: true }).selectOption(data.holder)
  await form.getByRole('combobox', { name: 'Independent issuing chain', exact: true }).selectOption(data.power_family)
  await form.getByLabel('Issued at time', { exact: true }).fill('6')
  await form.getByLabel('Bound time', { exact: true }).first().fill('6')
  if (expiry) await form.getByLabel('Bound time', { exact: true }).nth(1).fill('30')
  await form.getByRole('group', { name: 'Beneficiary or issuing scope', exact: true })
    .getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption(expiry ? 'true' : 'false')
  await form.screenshot({ path: info.outputPath('explicit-enactment-editor.png') })
  let savedReply = page.waitForResponse(reply => reply.url().endsWith('/wiki/changes') && reply.request().method() === 'POST', { timeout: 60_000 })
  await form.getByRole('button', { name: 'Save authority definition', exact: true }).click()
  let reply = await savedReply
  for (let step = 0; reply.status() === 202 && step < 16; step++) {
    savedReply = page.waitForResponse(response => response.url().endsWith('/wiki/changes') && response.request().method() === 'POST', { timeout: 60_000 })
    await page.getByRole('button', { name: 'Continue validation', exact: true }).click()
    reply = await savedReply
  }
  expect(reply.status(), await reply.text()).toBe(200)
  const save = await reply.json()
  await expect(form).toHaveCount(0)
  await page.reload()
  form = await editWaiver()
  await expect(form.getByRole('combobox', { name: 'Scope of this reissue', exact: true })).toHaveValue('exact_scope')
  await expect(form.getByRole('combobox', { name: 'Enacted beneficiary', exact: true })).toHaveValue(data.holder)
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  async function character(name: string) {
    await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Characters', exact: true }).click()
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: name + ' Character', exact: true }).click()
    await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
    const findings = page.getByRole('region', { name: 'Operational findings', exact: true }).locator(':scope > details')
    const finding = expiry ? findings.filter({ has: page.locator('summary').filter({ hasText: /time 21 ·/ }) }).first() : findings.first()
    await finding.getByRole('button', { name: 'Show captured authority finding', exact: true }).click()
    await finding.getByText('Captured issuing and precedence evidence', { exact: true }).click()
    return finding
  }
  const mira = await character('Mira')
  await expect(mira.locator('summary').first()).toContainText(expiry ? 'passed' : 'failed')
  const miraScope = mira.getByRole('region', { name: 'Captured enactment scope', exact: true })
  await expect(miraScope).toContainText('Exact displacement scope: subject: Mira')
  await expect(miraScope).toContainText('Independent issuance established.')
  if (!expiry) await expect(miraScope).toContainText('Its predecessor stays displaced within this scope.')
  await page.screenshot({ path: info.outputPath('mira-scoped-reissue.png') })
  const tarin = await character('Tarin')
  await expect(tarin.locator('summary').first()).toContainText(expiry ? 'failed' : 'passed')
  if (expiry) await expect(tarin).toContainText('Instrument outside its effective interval')
  await expect(tarin.getByRole('region', { name: 'Captured enactment scope', exact: true })).toContainText('Adoption was not assessed for this query.')
  await page.screenshot({ path: info.outputPath('tarin-prior-force.png') })
  const current = await page.request.get(api + '/entries/' + data.holder, { params: { at: 7 } })
  expect(current.status()).toBe(200)
  const view = await current.json()
  expect(view.read_version).toBe(10)
  const finding = view.article.rule_evaluations.find((row: { check_id: string }) => row.check_id === data.mira_check)
  expect(finding.status).toBe(expiry ? 'passed' : 'failed')
  const evidence = await page.request.get(api + '/operational-findings/' + finding.id + '/authority-evidence', { params: { historical: 'true' } })
  expect(evidence.status()).toBe(200)
  const packet = await evidence.json()
  expect(packet.profile).toBe('cgs.selected-enactment-authority.v1')
  const captured = packet.items[0].details.precedence.enactments[save.record_id]
  expect(captured.scope).toEqual({ kind: 'exact_scope', bindings: { subject: { kind: 'person', id: data.holder } } })
  expect(captured.predecessor).toBe(expiry ? null : data.prior)
  expect((await page.request.get(endpoint, { params: { historical: 'true' } })).status()).toBe(200)
  expect(await (await page.request.get(endpoint, { params: { historical: 'true' } })).json()).toEqual(before)
  expect(errors).toEqual([])
  console.log('ENACTMENT_BROWSER_EXPIRY=' + expiry + '; ELAPSED_MS=' + Math.round(performance.now() - began))
})
