import { expect, test } from '@playwright/test'

test('authors and reopens an instantaneous fact at an ordered position without assigning a date', async ({ page, baseURL }, info) => {
  test.setTimeout(100_000)
  const target = new URL(baseURL!)
  if (target.hostname !== '127.0.0.1' || target.port === '8000') throw new Error('Use an isolated E08 target.')
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME!)
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Ordered inspection ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()

  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', {
      data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    })
    expect(response.status(), await response.text()).toBe(200)
    const result = await response.json()
    edit = result.edit_counter
    return result.record_id as string
  }
  const subject = await write({ op: 'create_entry', kind: 'place', name: 'Inspection door' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Inspection report' })
  const event = await write({ op: 'record_event', name: 'Undated inspection', date_precision: 'unknown', tick: null })
  await page.reload()
  await page.getByRole('link', { name: /^Places\b/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Inspection door\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Canonical history', exact: true })

  async function save(form: ReturnType<typeof panel.locator>) {
    await form.getByRole('combobox', { name: 'Canonical source', exact: true }).selectOption(source)
    await form.getByRole('checkbox', { name: /I am recording a canonical account/ }).check()
    await form.getByRole('button', { name: 'Review canonical evidence', exact: true }).click()
    const review = form.getByRole('region', { name: 'Canonical history review' })
    await expect(review).toBeVisible()
    const saved = page.waitForResponse(response => new URL(response.url()).pathname === wiki + '/changes'
      && response.request().method() === 'POST')
    await form.getByRole('button', { name: 'Save canonical evidence', exact: true }).click()
    const response = await saved
    expect(response.status(), await response.text()).toBe(200)
    return (await response.json()).record_id as string
  }

  const addPosition = panel.getByRole('button', { name: 'Add position in occurrence', exact: true })
  const form = panel.locator('form.wiki-form')
  await addPosition.click()
  await form.getByRole('combobox', { name: 'Position occurrence', exact: true }).selectOption(event)
  await form.getByRole('textbox', { name: 'Position name', exact: true }).fill('Inspection flash')
  await form.getByRole('spinbutton', { name: 'Order within occurrence', exact: true }).fill('2')
  const step = await save(form)

  await panel.getByRole('button', { name: 'Record canonical history', exact: true }).click()
  await form.getByRole('combobox', { name: 'Declaration occurrence', exact: true }).selectOption(event)
  await form.getByRole('combobox', { name: 'Declaration occurrence position', exact: true }).selectOption(step)
  await form.getByRole('combobox', { name: 'History field', exact: true }).selectOption('status')
  await form.getByRole('combobox', { name: 'Persistence', exact: true }).selectOption('instant')
  await form.getByLabel('Value', { exact: true }).fill('Brief flash')
  const assertion = await save(form)
  await expect(panel.getByText(/Brief flash.*Undated inspection.*Inspection flash only/)).toBeVisible()
  await panel.screenshot({ path: info.outputPath('ordered-history.png') })
  await page.reload()
  await expect(panel.getByText(/Brief flash.*Undated inspection.*Inspection flash only/)).toBeVisible()

  const response = await page.request.get(wiki + '/history-evidence', { params: { kind: 'assertions', subject } })
  expect(response.status(), await response.text()).toBe(200)
  const history = await response.json()
  expect(history.items).toContainEqual(expect.objectContaining({
    id: assertion, from_tick: null, until_tick: null, opened_by_id: event, persistence: 'instant', step_id: step,
  }))
  expect(history.occurrences).toContainEqual(expect.objectContaining({ id: event, date_precision: 'unknown', tick: null }))
})
