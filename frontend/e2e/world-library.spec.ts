import { expect, test, type Page } from '@playwright/test'

async function signIn(page: Page, username: string, password: string) {
  await expect(page.getByRole('heading', { name: 'Sign in to CGS' })).toBeVisible()
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
}

function testPassword() {
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set CGS_E2E_PASSWORD for the two disposable browser test accounts.')
  return password
}

test('signs in, creates and reopens a world, and hides it from another account', async ({ page, browser }, info) => {
  const password = testPassword()
  const worldName = 'Northbridge Archive ' + crypto.randomUUID().slice(0, 6)
  await page.goto('/')
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await expect(page.getByRole('heading', { name: 'Sign in to CGS' })).toBeVisible()
    await page.screenshot({ path: info.outputPath('sign-in.png') })
  }
  await signIn(page, 'e2e-owner', password + '-wrong')
  await expect(page.getByRole('alert')).toHaveText('The username or password is incorrect.')
  await signIn(page, 'e2e-owner', password)
  await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Create world' }).press('Enter')
  await expect(page.getByLabel('World name')).toBeFocused()
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  const worldLink = page.getByRole('link', { name: worldName, exact: true })
  await expect(worldLink).toHaveCount(1)
  if (process.env.CGS_E2E_CAPTURE === '1') {
    await page.screenshot({ path: info.outputPath('world-library.png') })
    await page.setViewportSize({ width: 390, height: 780 })
    await page.screenshot({ path: info.outputPath('world-library-mobile.png') })
  }

  await page.reload()
  await page.getByRole('searchbox', { name: 'Find a world' }).fill(worldName)
  await page.getByRole('searchbox', { name: 'Find a world' }).press('Enter')
  await expect(worldLink).toHaveCount(1)
  await worldLink.click()
  await expect(page.getByRole('heading', { name: worldName })).toBeVisible()
  const worldUrl = page.url()
  await page.reload()
  await expect(page.getByRole('heading', { name: worldName })).toBeVisible()
  await expect(page.getByText('Owner', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'All worlds' }).click()
  const search = page.getByRole('searchbox', { name: 'Find a world' })
  await search.fill('no world with this title ' + crypto.randomUUID())
  await search.press('Enter')
  await expect(page.getByText('No worlds match your search.')).toBeVisible()
  await search.fill(worldName)
  await search.press('Enter')
  await expect(page.getByRole('list', { name: 'Your worlds' }).getByRole('link')).toHaveCount(1)
  const resume = page.getByRole('link', { name: 'Continue ' + worldName })
  await expect(resume).toHaveAttribute('href', new URL(worldUrl).pathname)
  await resume.click()
  await expect(page.getByRole('heading', { name: worldName })).toBeVisible()
  if (process.env.CGS_E2E_CAPTURE === '1') await page.screenshot({ path: info.outputPath('world-home-mobile.png'), fullPage: true })

  const other = await browser.newPage()
  try {
    await other.goto(worldUrl)
    await signIn(other, 'e2e-other', password)
    await expect(other.getByRole('heading', { name: 'World unavailable' })).toBeVisible()
    await expect(other.getByText(worldName, { exact: true })).toHaveCount(0)
    await other.getByRole('link', { name: 'All worlds' }).click()
    await expect(other.getByText('No worlds yet.', { exact: false })).toBeVisible()
  } finally {
    await other.close()
  }

  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('heading', { name: 'Sign in to CGS' })).toBeVisible()
  await page.goto(worldUrl)
  await expect(page.getByRole('heading', { name: 'Sign in to CGS' })).toBeVisible()
  await expect(page.getByText(worldName, { exact: true })).toHaveCount(0)
})

test('reuses the creation key after a lost response and a refresh', async ({ page }) => {
  await page.goto('/')
  await signIn(page, 'e2e-owner', testPassword())
  const worldName = 'Recovered Observatory ' + crypto.randomUUID().slice(0, 6)
  const keys: string[] = []

  await page.route('**/api/v1/worlds', async (route) => {
    const request = route.request()
    if (request.method() === 'POST') {
      keys.push(request.headers()['idempotency-key'])
      if (keys.length === 1) {
        const accepted = await route.fetch()
        expect(accepted.status()).toBe(201)
        await route.abort('failed')
        return
      }
    }
    await route.continue()
  })

  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  await expect(page.getByRole('alert')).toContainText('couldn’t confirm the save')
  await page.reload()
  await expect(page.getByLabel('World name')).toHaveValue(worldName)
  await page.getByRole('button', { name: 'Retry save' }).click()
  await expect(page.getByRole('link', { name: worldName, exact: true })).toHaveCount(1)
  await expect(page.getByRole('status').filter({ hasText: 'Created ' + worldName })).toBeVisible()
  expect(keys).toHaveLength(2)
  expect(keys[0]).toBeTruthy()
  expect(keys[1]).toBe(keys[0])
  await page.reload()
  await page.getByRole('searchbox', { name: 'Find a world' }).fill(worldName)
  await page.getByRole('searchbox', { name: 'Find a world' }).press('Enter')
  await expect(page.getByRole('link', { name: worldName, exact: true })).toHaveCount(1)
})

test('returns to sign-in when the session expires during use', async ({ page }) => {
  await page.goto('/')
  await signIn(page, 'e2e-owner', testPassword())
  await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
  await page.context().clearCookies()
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill('Session recovery check')
  await page.getByRole('button', { name: 'Save world' }).click()
  await expect(page.getByRole('heading', { name: 'Sign in to CGS' })).toBeVisible()
  await expect(page.getByRole('status')).toHaveText('Your session expired. Sign in again.')
  await expect(page.getByRole('list', { name: 'Your worlds' })).toHaveCount(0)
})

test('holds back the previous account results through a late response and an offline return', async ({ page }) => {
  test.setTimeout(90_000)
  const password = testPassword()
  const title = 'Private transit log ' + crypto.randomUUID().slice(0, 8)
  await page.goto('/')
  await signIn(page, 'e2e-owner', password)
  await page.getByRole('button', { name: 'Create world', exact: true }).press('Enter')
  await page.getByLabel('World name', { exact: true }).fill(title)
  await page.getByRole('button', { name: 'Save world', exact: true }).press('Enter')
  const visible = page.getByRole('link', { name: title, exact: true })
  await expect(visible).toBeVisible()
  const privateWorld = await visible.getAttribute('href')

  let release = () => {}
  const pause = new Promise<void>(resolve => { release = resolve })
  let captured = () => {}
  const capture = new Promise<void>(resolve => { captured = resolve })
  const matches = (url: URL) => url.pathname === '/api/v1/worlds' && url.searchParams.get('q') === title
  await page.route(matches, async route => {
    const authorized = await route.fetch()
    expect(authorized.status()).toBe(200)
    expect((await authorized.json()).items.map((world: { name: string }) => world.name)).toContain(title)
    captured()
    await pause
    await route.fulfill({ response: authorized }).catch(() => {
      // An account change may already have aborted the original browser request.
    })
  }, { times: 1 })
  try {
    const search = page.getByRole('searchbox', { name: 'Find a world', exact: true })
    await search.fill(title)
    await search.press('Enter')
    await capture
    await page.getByRole('button', { name: 'Sign out', exact: true }).press('Enter')
    await signIn(page, 'e2e-other', password)
    await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
    release()
    await expect(search).toHaveValue('')
    await expect(visible).toHaveCount(0)

    await page.goto(privateWorld!)
    await expect(page.getByRole('heading', { name: 'World unavailable', exact: true })).toBeVisible()
    await page.getByRole('link', { name: 'All worlds' }).press('Enter')
    await expect(search).toHaveValue('')
    await page.context().setOffline(true)
    await search.fill(title)
    await search.press('Enter')
    await expect(page.getByRole('alert')).toHaveText('CGS couldn’t load your worlds.')
    await expect(visible).toHaveCount(0)
    await page.context().setOffline(false)
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
    await expect(visible).toHaveCount(0)
  } finally {
    release()
    await page.context().setOffline(false)
    await page.unroute(matches)
  }
})

test('keeps a just-created world openable when a refreshed first page excludes it', async ({ page }) => {
  await page.goto('/')
  await signIn(page, 'e2e-owner', testPassword())
  await expect(page.getByRole('heading', { name: 'Worlds', exact: true })).toBeVisible()
  const root = new URL(page.url()).origin
  const sessionResponse = await page.request.get(root + '/api/v1/session')
  expect(sessionResponse.status()).toBe(200)
  const { csrf_token } = await sessionResponse.json()
  const control = await page.request.post(root + '/api/v1/worlds', {
    headers: { 'X-CSRFToken': csrf_token, 'Idempotency-Key': crypto.randomUUID() },
    data: { name: 'World before refresh ' + crypto.randomUUID().slice(0, 9) },
  })
  expect(control.status()).toBe(201)
  const { world: oldWorld } = await control.json()
  const title = 'Paged world ' + crypto.randomUUID().slice(0, 9)
  const currentFirstPage = (url: URL) => url.pathname === '/api/v1/worlds' && !url.searchParams.has('cursor') && !url.searchParams.has('q')
  await page.route(currentFirstPage, async route => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const fresh = await response.json()
    expect(response.status()).toBe(200)
    const remaining = fresh.items.filter((world: { id: string; name: string }) => world.id !== oldWorld.id && world.name !== title)
    const items = [oldWorld, ...remaining].slice(0, fresh.items.length)
    await route.fulfill({ response, json: { ...fresh, items } })
  })
  await page.getByRole('button', { name: 'Create world', exact: true }).click()
  await page.getByLabel('World name', { exact: true }).fill(title)
  const refresh = page.waitForResponse(response => currentFirstPage(new URL(response.url())) && response.request().method() === 'GET')
  await page.getByRole('button', { name: 'Save world', exact: true }).click()
  expect((await (await refresh).json()).items.some((world: { name: string }) => world.name === title)).toBeFalsy()
  await expect(page.getByRole('status').filter({ hasText: 'Created ' + title })).toBeVisible()
  const confirmed = page.getByRole('list', { name: 'Your worlds', exact: true }).getByRole('link', { name: title, exact: true })
  await confirmed.press('Enter')
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  await page.getByRole('link', { name: '← All worlds', exact: true }).press('Enter')
  const search = page.getByRole('searchbox', { name: 'Find a world', exact: true })
  await search.fill('Zebra filter ' + crypto.randomUUID().slice(0, 8))
  await search.press('Enter')
  await expect(page.getByRole('status')).toContainText('No worlds match your search.')
  const second = 'Separate world ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world', exact: true }).press('Enter')
  await page.getByLabel('World name', { exact: true }).fill(second)
  await page.getByRole('button', { name: 'Save world', exact: true }).press('Enter')
  const confirmation = page.getByRole('status').filter({ hasText: 'Created ' + second })
  await confirmation.getByRole('link', { name: 'Open ' + second, exact: true }).press('Enter')
  await expect(page.getByRole('heading', { name: second, exact: true })).toBeVisible()
})
