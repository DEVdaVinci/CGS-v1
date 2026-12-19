import { expect, test } from '@playwright/test'

const apiContainer = process.env.CGS_E2E_AUTHORING_API

test('reviews a real legacy scenario group, imports stable draft records and reopens the unchanged original', async ({ page }, info) => {
  test.skip(apiContainer !== 'cgs-authoring-test-api-1', 'Use the dedicated offline authoring test installation.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  await page.goto('/')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const tag = crypto.randomUUID().slice(0, 8)
  const worldName = 'Legacy scenario import ' + tag
  const placeName = 'Legacy hall ' + tag
  const itemName = 'Legacy lantern ' + tag
  const privateName = 'Restricted legacy item ' + tag
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: worldName, exact: true }).click()
  const worldId = new URL(page.url()).pathname.split('/')[2]
  expect(worldId).toMatch(/^[0-9a-f-]{36}$/)
  const accountResponse = await page.request.get('/api/v1/session')
  expect(accountResponse.ok()).toBeTruthy()
  const account = await accountResponse.json() as { account_id: string; csrf_token: string }
  const headers = { 'X-CSRFToken': account.csrf_token, 'X-CGS-Account': account.account_id, 'Idempotency-Key': crypto.randomUUID() }
  const draftPath = `/api/v1/worlds/${worldId}/draft`
  const placeId = crypto.randomUUID()
  const itemId = crypto.randomUUID()
  const privateId = crypto.randomUUID()
  const linkId = crypto.randomUUID()
  const sourceEdits = [
    { op: 'add', pointer: `/entities/${placeId}`, value: { id: placeId, kind: 'place', name: placeName, visibility: 'public',
      bounds: { x_min_cm: 0, y_min_cm: 0, x_max_cm: 400, y_max_cm: 300 } } },
    { op: 'add', pointer: `/entities/${itemId}`, value: { id: itemId, kind: 'item', name: itemName, visibility: 'public', description: 'A brass lantern.' } },
    { op: 'add', pointer: `/entities/${privateId}`, value: { id: privateId, kind: 'item', name: privateName, visibility: 'author' } },
    { op: 'add', pointer: `/links/${linkId}`, value: { id: linkId, kind: 'located_in', from_id: itemId, to_id: placeId, visibility: 'public' } },
  ]
  const savedSource = await page.request.post(draftPath + '/edits', { headers, data: { mode: 'manual', expected_revision: 0, edits: sourceEdits } })
  expect(savedSource.status()).toBe(200)
  const sourceReceipt = await savedSource.json() as { draft_id: string; revision: number }
  expect(sourceReceipt.revision).toBe(1)
  const sourceBefore = await page.request.get(draftPath, { headers: { 'X-CGS-Account': account.account_id } })
  expect(sourceBefore.ok()).toBeTruthy()
  const original = (await sourceBefore.json()).source

  await page.getByRole('link', { name: 'Authoring', exact: true }).click()
  await page.getByLabel('Session name').fill('Review legacy scenario ' + tag)
  await page.getByRole('button', { name: 'Capture ideas' }).click()
  await expect.poll(() => new URL(page.url()).searchParams.get('session')).toMatch(/^[0-9a-f-]{36}$/)
  const sessionId = new URL(page.url()).searchParams.get('session')
  await page.getByRole('tab', { name: 'Saved material' }).click()
  const panel = page.getByRole('region', { name: 'Legacy scenario import' })
  await panel.getByRole('button', { name: 'Review legacy scenario' }).click()
  const originalLink = panel.getByRole('link', { name: 'Open original scenario revision 1' })
  await expect(originalLink).toBeVisible()
  const originalHref = new URL((await originalLink.getAttribute('href')) || '', page.url())
  expect(originalHref.pathname).toBe(`/worlds/${worldId}/draft/`)
  expect(originalHref.searchParams.get('draft')).toBe(sourceReceipt.draft_id)
  expect(originalHref.searchParams.get('revision')).toBe('1')
  const eligible = panel.locator('article').filter({ hasText: placeName })
  await expect(eligible).toContainText(itemName)
  await expect(eligible).toContainText('Eligible group')
  await expect(eligible).toContainText('This scenario field remains in the original')
  const held = panel.locator('article').filter({ has: page.getByRole('heading', { name: 'Held group' }) })
  await expect(held).toContainText('visibility needs separate review')
  await expect(held.getByRole('checkbox')).toHaveCount(0)
  await expect(panel.getByRole('button', { name: 'Import selected groups to draft' })).toBeDisabled()
  await eligible.getByRole('checkbox').check()
  await page.screenshot({ path: info.outputPath('legacy-import-review.png'), fullPage: true })
  await panel.getByRole('button', { name: 'Import selected groups to draft' }).click()
  await expect(panel.getByRole('status')).toContainText('3 draft records imported; 0 already imported.')
  await expect(page.getByRole('heading', { name: placeName, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: itemName, exact: true })).toBeVisible()
  const relationshipTitle = `${itemName} located in ${placeName}`
  const relationship = page.locator('article').filter({ has: page.getByRole('heading', { name: relationshipTitle, exact: true }) })
  await expect(relationship).toContainText('located_in')
  await expect(relationship).toContainText(itemName)
  await expect(relationship).toContainText(placeName)
  await expect(page.getByRole('heading', { name: privateName, exact: true })).toHaveCount(0)

  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await panel.getByRole('button', { name: 'Review legacy scenario' }).click()
  await expect(eligible).toContainText('Already imported, revision 1')
  await eligible.getByRole('checkbox').check()
  await panel.getByRole('button', { name: 'Import selected groups to draft' }).click()
  await expect(panel.getByRole('status')).toContainText('0 draft records imported; 3 already imported.')
  await expect(page.getByRole('heading', { name: relationshipTitle, exact: true })).toHaveCount(1)

  const authoringRead = await page.request.get(`/api/v1/authoring/sessions/${sessionId}`, { headers: { 'X-CGS-Account': account.account_id } })
  expect(authoringRead.ok()).toBeTruthy()
  const records = (await authoringRead.json()).records as { kind: string; revision: number; canonical_id: string | null; evidence: { record_id?: string; relation: string }[] }[]
  expect(records).toHaveLength(3)
  expect(records.every(record => record.revision === 1 && record.canonical_id === null)).toBeTruthy()
  expect(records.find(record => record.kind === 'relationship')?.evidence[0]).toMatchObject({ relation: 'legacy_draft_import', record_id: linkId })
  const sourceAfter = await page.request.get(draftPath, { headers: { 'X-CGS-Account': account.account_id } })
  expect(sourceAfter.ok()).toBeTruthy()
  expect((await sourceAfter.json()).source).toEqual(original)
  const wiki = await page.request.get(`/api/v1/worlds/${worldId}/wiki/search?q=${encodeURIComponent(placeName)}`, { headers: { 'X-CGS-Account': account.account_id } })
  expect(wiki.ok()).toBeTruthy()
  expect((await wiki.json()).entries).toEqual([])

  const originalPage = await page.context().newPage()
  await originalPage.goto(originalHref.toString())
  await expect(originalPage.getByText('Historical draft · Revision 1')).toBeVisible()
  await expect(originalPage.getByRole('button', { name: placeName + ' · Place', exact: true })).toBeVisible()
  await originalPage.close()
})
