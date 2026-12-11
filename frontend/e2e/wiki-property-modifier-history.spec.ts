import { expect, test } from '@playwright/test'

test('corrects a current modifier and reopens older revisions from its article', async ({ page, baseURL }, info) => {
  test.setTimeout(240_000)
  const target = new URL(baseURL!)
  if (!['localhost', '127.0.0.1'].includes(target.hostname) || target.port === '8000') {
    throw new Error('Use an isolated W2 browser target.')
  }
  const clientErrors: string[] = []
  page.on('pageerror', failure => clientErrors.push(failure.message))
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const title = 'Modifier history ' + crypto.randomUUID().slice(0, 8)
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

  const subject = await write({ op: 'create_entry', kind: 'item', name: 'Sample panel' })
  const property = await write({ op: 'create_entry', kind: 'property', name: 'Resistance' })
  const source = await write({ op: 'create_entry', kind: 'source', name: 'Resistance ledger' })
  const text = (value: string) => ({ kind: 'const', value: { kind: 'text', value } })
  const collection = (...values: string[]) => ({
    kind: 'const', value: { kind: 'collection', members: values.map(value => ({ kind: 'text', value })) },
  })
  await write({ op: 'save_definition_revision', version: 1, supersedes: null, policy: 'strict',
    definition: {
      entry: property, family: crypto.randomUUID(), purpose: 'property', result_domain: 'property', format_version: 5,
      roles: {}, source: [], registry: '00000000-0000-4000-8000-000000000019',
      effective: { kind: 'constraints', terms: [{ kind: 'lower', tick: 0, inclusive: true }] },
      expression: { kind: 'call', clause: crypto.randomUUID(), operator: 'O01', args: [], bindings: {
        unit: text('scalar'), unit_label: text('resistance coefficient'), kinds: collection('item'),
        inheritance: text('none'), inheritance_fields: collection(), source_precedence: text('own_then_peers'),
        modifiers: text('ordered_v1'),
      } },
    },
  })
  const ids: string[] = []
  for (let tick = 0; tick < 102; tick++) {
    ids.push(await write({ op: 'record_property_modifier', subject_id: subject, property_id: property,
      operation: 'multiply', position: 0, from_tick: tick, source_id: source,
      operand: { kind: 'quantity', decimal: tick === 101 ? '7' : '2', unit: 'scalar' },
      supersedes: ids.at(-1) ?? null,
    }))
  }
  const head = ids[101]
  await page.reload()
  await page.getByRole('button', { name: 'Build', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki sections' }).getByRole('link', { name: 'Items', exact: true }).click()
  await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: /^Sample panel\b/ }).click()
  const article = page.url().split('#')[0]
  const section = page.getByRole('region', { name: 'Property modifiers', exact: true })
  const history = section.getByRole('region', { name: 'Modifier history', exact: true })
  const current = section.locator('#wiki-property-modifier-' + head)
  const older = history.getByRole('button', { name: 'Load older modifiers', exact: true })
  await expect(current).toContainText('Multiply by 7')
  await expect(current.getByRole('link', { name: 'Resistance ledger', exact: true })).toBeVisible()
  await expect(section.getByRole('button', { name: 'Correct property modifier', exact: true })).toHaveCount(1)
  await expect(history.locator('details')).toHaveCount(20)
  await expect(history.locator('details').first()).toHaveAttribute('id', 'wiki-property-modifier-' + ids[100])
  await section.screenshot({ path: info.outputPath('modifier-current-and-history.png') })

  const next = page.waitForResponse(response => new URL(response.url()).pathname === wiki + '/entries/' + subject + '/modifier-history')
  await older.click()
  const nextPage = await next
  expect(nextPage.status(), await nextPage.text()).toBe(200)
  expect(new URL(nextPage.url()).searchParams.get('base_edit')).toBe(String(edit))
  expect(new URL(nextPage.url()).searchParams.get('after')).toBe(ids[81])
  await expect(history.locator('details')).toHaveCount(40)
  await expect(current).toContainText('Multiply by 7')

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(article + '#wiki-property-modifier-' + ids[0])
  const first = history.locator('#wiki-property-modifier-' + ids[0])
  await expect(first).toHaveAttribute('open', '')
  await expect(first).toContainText('Superseded')
  await expect(first.getByRole('link', { name: 'Resistance ledger', exact: true })).toBeVisible()
  await first.screenshot({ path: info.outputPath('modifier-oldest-linked.png') })

  await current.getByRole('button', { name: 'Correct property modifier', exact: true }).click()
  const form = page.getByRole('form', { name: 'Correct property modifier', exact: true })
  await expect(form.getByLabel('Operand', { exact: true })).toHaveValue('7')
  await form.getByLabel('Operand', { exact: true }).fill('9')
  const save = page.waitForResponse(response => new URL(response.url()).pathname === wiki + '/changes'
    && response.request().method() === 'POST')
  await form.getByRole('button', { name: 'Save property modifier', exact: true }).click()
  const changed = await save
  expect(changed.status(), await changed.text()).toBe(200)
  expect(changed.request().postDataJSON().command.supersedes).toBe(head)
  const saved = await changed.json()
  await page.reload()
  await expect(section.locator('#wiki-property-modifier-' + saved.record_id)).toContainText('Multiply by 9')
  const archived = history.locator('#wiki-property-modifier-' + head)
  await archived.locator('summary').click()
  await expect(archived).toContainText('Multiply by 7')
  await expect(archived).toContainText('Superseded')
  await archived.screenshot({ path: info.outputPath('modifier-prior-preserved.png') })
  expect(clientErrors).toEqual([])
})
