import { expect, test } from '@playwright/test'
import { writeFileSync } from 'node:fs'

test('reopens compatible article and Timeline reads and rejects stale readers uniformly', async ({ page }, info) => {
  test.setTimeout(150_000)
  page.setDefaultTimeout(20_000)
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const root = await page.goto('/')
  expect(root?.status()).toBe(200)
  const served = await root!.text()
  expect(served).toMatch(/index-[\w-]+\.js/)
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Reader contract ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name').fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  await page.getByRole('link', { name: title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  const url = new URL(page.url())
  const api = '/api/v1' + url.pathname.slice(0, -1)
  const token = (await (await page.request.get('/api/v1/session')).json()).csrf_token
  let edit = 0
  async function write(command: object) {
    const response = await page.request.post(api + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.status(), await response.text()).toBe(200)
    const body = await response.json(); edit = body.edit_counter
    return body.record_id as string
  }
  const door = await write({ op: 'create_entry', name: 'Door', kind: 'place' })
  const closed = await write({ op: 'record_fact', entry_id: door, field: 'status', value: 'Closed', from_tick: 0 })
  const opening = await write({ op: 'record_event', name: 'Opening', tick: 5, cause_assertion_ids: [closed],
    changes: [{ entry_id: door, field: 'status', value: 'Open' }] })
  const read = async (suffix: string, at = 0) => {
    const response = await page.request.get(api + suffix, { params: { at } })
    expect(response.status()).toBe(200)
    const body = await response.json(); expect(body.read_version).toBe(10)
    return body
  }
  const before = await read('/entries/' + door)
  for (const suffix of ['', '/timeline', '/entries/' + door, '/entries/' + crypto.randomUUID()]) {
    const legacy = await page.request.get(api + suffix, { headers: { 'X-CGS-Wiki-Read-Version': '' } })
    expect(legacy.status()).toBe(426)
    expect((await legacy.json()).code).toBe('WIKI_READER_UPDATE_REQUIRED')
  }
  url.search = new URLSearchParams({ entry: door, at: '0', history: 'true' }).toString()
  await page.goto(url.toString())
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  const facts = page.getByRole('region', { name: 'Facts at the selected time', exact: true })
  await expect(facts.getByText('Closed', { exact: true })).toBeVisible()
  const history = page.getByRole('region', { name: 'Fact history', exact: true })
  await expect(history).toContainText('From time 0 until time 5')
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('5')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  await expect(facts.getByText('Open', { exact: true })).toBeVisible()
  await page.reload()
  await expect(facts.getByText('Open', { exact: true })).toBeVisible()
  await history.screenshot({ path: info.outputPath('reopened-validity.png') })
  await history.getByRole('button', { name: 'View event', exact: true }).click()
  const event = page.getByRole('article', { name: 'Opening', exact: true })
  await expect(event).toBeVisible()
  await expect(event).toContainText('Closed')
  await expect(event).toContainText('Open')
  await page.reload()
  await expect(event).toBeVisible()
  await event.screenshot({ path: info.outputPath('reopened-timeline.png') })
  const after = await read('/entries/' + door)
  expect(after.edit_counter).toBe(before.edit_counter)
  expect(after.article.assertions).toEqual(before.article.assertions)
  const timeline = await read('/timeline')
  expect(timeline.timeline.find((row: { id: string }) => row.id === opening).cause_state[0]).toMatchObject({
    id: closed, declared_interval: { from_tick: 0, until_tick: 5 },
    effective_interval: { start: { kind: 'tick', tick: 0 }, end: { kind: 'tick', tick: 5 } },
  })
  expect(errors).toEqual([])
  // A compatible browser also refuses an older server's unversioned payload.
  await page.route('**/api/v1/worlds/*/wiki/timeline?*', async route => {
    const body = { ...timeline }; delete body.read_version
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
  })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Wiki reader update required', exact: true })).toBeVisible()
  await expect(page.getByRole('article', { name: 'Opening', exact: true })).toHaveCount(0)
  await page.unroute('**/api/v1/worlds/*/wiki/timeline?*')
  await page.getByRole('button', { name: 'Reload Wiki', exact: true }).click()
  await expect(event).toBeVisible()
  writeFileSync(info.outputPath('reader-evidence.json'), JSON.stringify({ title, api, door, closed, opening,
    asset: served.match(/index-[\w-]+\.js/)?.[0], before, after, timeline, errors }, null, 2))
})
