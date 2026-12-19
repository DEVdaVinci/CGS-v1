import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('a hidden quest award changes author findings while actor payloads and screens remain identical', async ({ page }, info) => {
  test.setTimeout(240_000)
  page.setDefaultTimeout(30_000)
  const container = process.env.CGS_E2E_QUEUE_CONTAINER
  if (!container?.startsWith('cgs-w2-') || !process.env.CGS_E2E_URL?.includes(':8076')) throw new Error('Use only the disposable W2 app')
  const script = readFileSync(new URL('./fixtures/wiki_audience_pair.py', import.meta.url), 'utf8')
  function fixture(mode: string, data: object = {}) {
    const env = { CGS_E2E_ALLOW_FIXTURES: '1', CGS_E2E_FIXTURE_MODE: mode, CGS_E2E_FIXTURE_DATA: JSON.stringify(data) }
    const output = execFileSync('docker', ['exec', '-i', container!, 'python', 'manage.py', 'shell'], {
      input: `import os\nos.environ.update(${JSON.stringify(env)})\n` + script, encoding: 'utf8', timeout: 90_000,
    })
    return JSON.parse(output.split(/\r?\n/).find(line => line.startsWith('CGS_AUDIENCE_PAIR='))!.slice('CGS_AUDIENCE_PAIR='.length))
  }
  let data = fixture('seed')
  expect(data.evaluations[0].status).toBe('failed')
  await page.goto('/')
  await page.getByLabel('Username').fill('e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Find a world', exact: true }).fill(data.title)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('link', { name: data.title, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki', exact: true }).click()
  await page.getByRole('link', { name: /^Characters/ }).first().click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Mira\b/ }).click()
  await page.getByRole('navigation', { name: 'Article views' }).getByRole('button', { name: 'History', exact: true }).click()
  await page.getByRole('combobox', { name: 'View as', exact: true }).selectOption({ label: 'Mira' })
  await page.getByRole('spinbutton', { name: 'View state at time', exact: true }).fill('0')
  await page.getByRole('button', { name: 'Show time', exact: true }).click()
  await expect(page.getByText('Viewing as Mira at time 0.', { exact: true })).toBeVisible()
  const wiki = `/worlds/${data.world}/wiki/`
  const api = `/api/v1/worlds/${data.world}/wiki`
  async function capture(actor: string, name: string, tick: number) {
    const results: Record<string, object> = {}
    for (const [section, entry, suffix] of [
      ['all', '', ''], ['characters', data.holder, `/entries/${data.holder}`],
      ['definitions', data.ability, `/entries/${data.ability}`], ['timeline', '', '/timeline'],
    ]) {
      await page.goto(`${wiki}?section=${section}&entry=${entry}&at=${tick}&view_as=${actor}&history=1`)
      await expect(page.getByText(`Viewing as ${name} at time ${tick}.`, { exact: true })).toBeVisible()
      const response = await page.request.get(api + suffix, { params: { at: tick, view_as: actor } })
      expect(response.status()).toBe(200)
      const body = await response.json()
      for (const key of ['edit_counter', 'analysis_indexes', 'shared_library', 'mechanisms', 'operational_rules']) expect(body).not.toHaveProperty(key)
      const main = page.getByRole('main')
      results[section] = { body, text: await main.innerText(), hrefs: await main.getByRole('link').evaluateAll(links => links.map(link => link.getAttribute('href'))),
        buttons: await main.getByRole('button').allTextContents(), values: await main.locator('input,select').evaluateAll(fields => fields.map(field => ({ name: field.getAttribute('name'), value: (field as HTMLInputElement).value }))) }
      await expect(main).not.toContainText('Private award ledger')
      await expect(main.getByRole('button', { name: /Preview mechanism|Preview activation|Evaluate rule|Preview shared response|Review repairs/ })).toHaveCount(0)
    }
    return results
  }
  const before: Record<string, object> = {}
  for (const [actor, name] of [[data.holder, 'Mira'], [data.peer, 'Tarin']]) for (const tick of [4, 5]) before[actor + ':' + tick] = await capture(actor, name, tick)
  await page.screenshot({ path: info.outputPath('actor-before-hidden-award.png'), fullPage: true })
  data = fixture('award', data)
  expect(data.evaluations[0].status).toBe('passed')
  expect(data.evaluations.some((evaluation: { status: string }) => evaluation.status === 'failed')).toBeTruthy()
  for (const [actor, name] of [[data.holder, 'Mira'], [data.peer, 'Tarin']]) for (const tick of [4, 5]) {
    expect(await capture(actor, name, tick)).toEqual(before[actor + ':' + tick])
    const hidden = await page.request.get(`${api}/entries/${data.private}`, { params: { at: tick, view_as: actor } })
    const missing = await page.request.get(`${api}/entries/${crypto.randomUUID()}`, { params: { at: tick, view_as: actor } })
    expect([hidden.status(), missing.status()]).toEqual([404, 404])
    expect(await hidden.json()).toEqual(await missing.json())
  }
  await page.screenshot({ path: info.outputPath('actor-after-hidden-award.png'), fullPage: true })
  for (const path of ['/home', `/definitions/revisions/${data.revision}`, ...data.work_ids.map((id: string) => `/rule-work/${id}`)]) {
    const response = await page.request.get(api + path, { params: { view_as: data.holder, at: 4 } })
    expect(response.status()).toBe(400)
    expect(await response.text()).not.toContain(data.private)
  }
  data = fixture('disclose', data)
  expect(await capture(data.holder, 'Mira', 4)).toEqual(before[data.holder + ':4'])
  expect(await capture(data.peer, 'Tarin', 5)).toEqual(before[data.peer + ':5'])
  const disclosed = await capture(data.holder, 'Mira', 5)
  expect(disclosed).not.toEqual(before[data.holder + ':5'])
  expect(JSON.stringify(disclosed)).toContain(data.notice)
  expect(JSON.stringify(disclosed)).not.toContain(data.private)
  await info.attach('audience-pair-identities', { body: JSON.stringify(data), contentType: 'application/json' })
})
