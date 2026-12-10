import { expect, test } from '@playwright/test'

test('a late world list cannot remove a world that just saved', async ({ page }) => {
  const name = 'Library race ' + crypto.randomUUID().slice(0, 8)
  let releaseList = () => {}
  let captureList = () => {}
  let settleList = () => {}
  const captured = new Promise<void>((resolve) => { captureList = resolve })
  const held = new Promise<void>((resolve) => { releaseList = resolve })
  const settled = new Promise<void>((resolve) => { settleList = resolve })
  let delayed = false
  await page.route('**/api/v1/worlds', async (route) => {
    if (delayed || route.request().method() !== 'GET') return route.continue()
    delayed = true
    try {
      const beforeSave = await route.fetch()
      expect(beforeSave.status()).toBe(200)
      expect(await beforeSave.text()).not.toContain(name)
      captureList()
      await held
      await route.fulfill({ response: beforeSave }).catch(() => undefined)
    } finally {
      settleList()
    }
  })

  try {
    await page.goto('/')
    await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
    await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await captured
    await page.getByRole('button', { name: 'Create world', exact: true }).click()
    await page.getByLabel('World name').fill(name)
    await page.getByRole('button', { name: 'Save world', exact: true }).click()
    const world = page.getByRole('link', { name, exact: true })
    await expect(world).toHaveCount(1)
    releaseList()
    await settled
    await expect(page.getByText('Loading worlds…')).toHaveCount(0)
    await expect(world).toHaveCount(1)
    await world.click()
    await page.reload()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  } finally {
    releaseList()
  }
})
