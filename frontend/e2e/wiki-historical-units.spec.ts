import { expect, test } from '@playwright/test'

test('authors a sourced denomination conversion and evaluates its exact historical amount', async ({ page, baseURL }, info) => {
  test.setTimeout(120_000)
  page.setDefaultTimeout(15_000)
  const target = new URL(baseURL!)
  if (!['localhost', '127.0.0.1'].includes(target.hostname) || target.port === '8000') {
    throw new Error('Use an isolated W2 browser target.')
  }
  const pageErrors: string[] = []
  page.on('pageerror', error => pageErrors.push(error.message))
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Historical units ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  const root = new URL(page.url()).pathname
  const api = '/api/v1' + root.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0

  async function save(command: Record<string, unknown>) {
    const response = await page.request.post(api + '/changes', {
      data: { command, expected_edit: edit },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }

  const ledger = await save({ op: 'create_entry', kind: 'source', name: 'Mint ledger' })
  const currency = await save({ op: 'create_entry', kind: 'resource', name: 'Trade account' })
  const holder = await save({ op: 'create_entry', kind: 'person', name: 'Bookkeeper' })
  const formula = await save({ op: 'create_entry', kind: 'requirement', name: 'Historical exchange formula' })
  const coast = await save({ op: 'create_entry', kind: 'place', name: 'Harbor market' })
  await save({ op: 'record_fact', entry_id: currency, field: 'unit', value: 'tokens', from_tick: 0, until_tick: 5, citation_id: ledger })
  await save({ op: 'record_fact', entry_id: currency, field: 'unit', value: 'marks', from_tick: 5, citation_id: ledger })
  await save({ op: 'record_fact', entry_id: holder, field: 'resource_amount', value: '6', qualifier_id: currency, from_tick: 3 })
  const historyUrl = root + '?' + new URLSearchParams({ entry: currency, tab: 'history' })
  const unitData = async () => {
    const response = await page.request.get(api + '/entries/' + currency + '/unit-history?base_edit=' + edit)
    expect(response.status(), await response.text()).toBe(200)
    return response.json()
  }
  const unitVersions = await unitData()
  const tokens = unitVersions.units.find((unit: { label: string }) => unit.label === 'tokens').id
  const marks = unitVersions.units.find((unit: { label: string }) => unit.label === 'marks').id

  await page.goto(historyUrl)
  const build = page.getByRole('button', { name: 'Build', exact: true })
  if (await build.isVisible()) await build.click()
  const history = page.getByRole('region', { name: 'Unit declarations and conversions', exact: true })
  await expect(history).toContainText('tokens')
  await expect(history).toContainText('marks')
  await history.getByRole('button', { name: 'Record conversion', exact: true }).click()
  await history.getByRole('combobox', { name: 'From declaration', exact: true }).selectOption(tokens)
  await history.getByRole('combobox', { name: 'To declaration', exact: true }).selectOption(marks)
  await history.getByRole('listbox', { name: 'Named conversion context', exact: true }).selectOption([coast])
  await history.getByLabel('Multiplier numerator', { exact: true }).fill('2')
  await history.getByRole('combobox', { name: 'Source', exact: true }).selectOption(ledger)
  await history.getByLabel('Effective start time', { exact: true }).fill('5')
  await history.screenshot({ path: info.outputPath('conversion-editor-filled.png') })
  const rateSaved = page.waitForResponse(response => new URL(response.url()).pathname === api + '/changes'
    && response.request().method() === 'POST')
  await history.getByRole('button', { name: 'Save conversion', exact: true }).click()
  const receipt = await rateSaved
  expect(receipt.status(), await receipt.text()).toBe(200)
  edit = (await receipt.json()).edit_counter
  await expect(history).toContainText('× 2/1')
  await expect(history).toContainText('Harbor market')
  await page.setViewportSize({ width: 390, height: 844 })
  await history.screenshot({ path: info.outputPath('rate-history-mobile.png') })
  await page.setViewportSize({ width: 1240, height: 840 })

  await page.goto(root + '?' + new URLSearchParams({ entry: formula, section: 'definitions' }))
  if (await build.isVisible()) await build.click()
  const rules = page.getByRole('region', { name: 'Operational rules', exact: true })
  await rules.getByRole('button', { name: 'New operational rule', exact: true }).click()
  const editor = page.getByRole('form', { name: 'New operational rule', exact: true })
  await editor.getByRole('combobox', { name: 'Result meaning', exact: true }).selectOption('formula')
  await editor.getByRole('combobox', { name: 'Subject type', exact: true }).selectOption('person')
  const expression = editor.getByRole('group', { name: 'Condition', exact: true })
  await expression.locator(':scope > label').getByRole('combobox', { name: 'Expression', exact: true }).selectOption('O08.context')
  await expression.getByRole('combobox', { name: 'Field', exact: true }).selectOption('resource_amount')
  await expression.getByRole('combobox', { name: 'Qualifier', exact: true }).selectOption(currency)
  await expression.getByRole('combobox', { name: 'Convert to a Resource or Trait', exact: true }).selectOption(currency)
  await expression.getByRole('combobox', { name: 'Target declaration version', exact: true }).selectOption(marks)
  await expression.getByRole('listbox', { name: 'Named conversion context', exact: true }).selectOption([coast])
  await editor.getByRole('combobox', { name: 'Rule source', exact: true }).selectOption(ledger)
  await editor.getByRole('button', { name: 'Save operational rule', exact: true }).click()
  await expect(editor).toHaveCount(0)
  await rules.getByRole('button', { name: 'Evaluate rule', exact: true }).click()
  const preview = page.getByRole('form', { name: 'Evaluate operational rule', exact: true })
  await preview.getByRole('combobox', { name: 'Subject', exact: true }).selectOption(holder)
  await preview.getByLabel('Evaluate at time', { exact: true }).fill('6')
  await preview.getByRole('button', { name: 'Preview rule', exact: true }).click()
  const result = preview.getByRole('region', { name: 'Rule result', exact: true })
  await expect(result).toContainText('12 marks', { timeout: 30000 })
  await expect(result).toContainText('Authored conversion applied')
  await expect(result).toContainText('6 tokens converted to 12 marks')
  await result.screenshot({ path: info.outputPath('converted-historical-quantity.png') })
  await preview.getByRole('button', { name: 'Save finding', exact: true }).click()
  await expect(preview).toHaveCount(0)
  expect(pageErrors).toEqual([])
})
