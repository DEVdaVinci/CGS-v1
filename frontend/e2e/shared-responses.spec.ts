import { expect as baseExpect, test, type Page } from '@playwright/test'
import type { WikiView } from '../src/wiki-api'
import { activate, activationDiagnostic, inspectActivation, journeyInput, submitEditor } from './form-activation'

const expect = baseExpect.configure({ timeout: 30_000 })

test('authors one shared response for two abilities, preserves history and traces interception', async ({ page }, info) => {
  test.setTimeout(activationDiagnostic ? 300_000 : 180_000)
  page.setDefaultTimeout(10_000)
  await page.goto('/')
  await page.getByLabel('Username').fill(process.env.CGS_E2E_USERNAME ?? 'e2e-owner')
  await page.getByLabel('Password').fill(process.env.CGS_E2E_PASSWORD!)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const worldName = 'Shared responses ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(worldName)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: worldName, exact: true }).click()
  await page.getByRole('link', { name: 'Open Wiki' }).click()
  const wiki = '/api/v1' + new URL(page.url()).pathname.slice(0, -1)
  const session = await (await page.request.get('/api/v1/session')).json()
  let edit = 0
  async function write(command: Record<string, unknown>) {
    const response = await page.request.post(wiki + '/changes', { data: { expected_edit: edit, command },
      headers: { 'X-CSRFToken': session.csrf_token, 'Idempotency-Key': crypto.randomUUID() } })
    expect(response.ok(), await response.text()).toBeTruthy()
    const result = await response.json(); edit = result.edit_counter
    return result.record_id as string
  }
  const ids: Record<string, string> = {}
  for (const [name, kind] of [['Property ledger', 'source'], ['Courtyard', 'place'], ['Ceramic tile', 'item'],
    ['Living moss', 'organism'], ['Caster', 'person'], ['Screen', 'item'], ['Fireball', 'ability'], ['Beam', 'ability']]) {
    ids[name] = await write({ op: 'create_entry', kind, name })
    if (['Ceramic tile', 'Living moss', 'Caster'].includes(name)) await write({ op: 'record_fact', entry_id: ids[name],
      field: 'located_in', value: ids.Courtyard, from_tick: 0 })
  }
  await page.reload()
  async function section(name: string) { await page.getByRole('link', { name, exact: true }).first().click() }
  async function open(name: string, kind: string, destination = 'Definitions') {
    await section(destination)
    await page.getByRole('navigation', { name: 'Wiki entries' }).getByRole('link', { name: `${name} ${kind}`, exact: true }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  async function native(name: string, kind: string) {
    await section('Definitions')
    await page.getByRole('button', { name: 'New definition', exact: true }).click()
    const form = page.getByRole('form', { name: 'New definition' })
    await form.getByLabel('Entry name').fill(name)
    await form.getByRole('combobox', { name: 'Entry type', exact: true }).selectOption({ label: kind })
    await form.getByRole('button', { name: 'Save entry' }).click()
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    ids[name] = new URL(page.url()).searchParams.get('entry')!
  }
  async function finish(form: ReturnType<Page['getByRole']>) {
    const save = form.getByRole('button', { name: 'Save declaration', exact: true })
    if (journeyInput) await submitEditor(page, wiki, form, save, journeyInput)
    else {
      await save.click()
      await expect(form).toHaveCount(0)
    }
  }
  for (const name of ['Sensitivity', 'Warmth']) {
    await native(name, 'Property definition')
    await page.getByRole('button', { name: 'New property declaration' }).click()
    const form = page.getByRole('form', { name: 'New property declaration' })
    await form.getByLabel('Unit label').fill(name === 'Sensitivity' ? 'coefficient' : 'warmth marks')
    if (name === 'Sensitivity') await form.getByRole('combobox', { name: 'Quantity profile', exact: true }).selectOption('scalar')
    await finish(form)
  }
  await native('Thermal', 'Stimulus definition')
  await page.getByRole('button', { name: 'New stimulus declaration' }).click()
  await finish(page.getByRole('form', { name: 'New stimulus declaration' }))
  await native('Warming', 'Shared response')
  await page.getByRole('button', { name: 'New shared response', exact: true }).click()
  const responseForm = page.getByRole('form', { name: 'New shared response', exact: true })
  await responseForm.getByRole('combobox', { name: 'Stimulus', exact: true }).selectOption({ label: 'Thermal' })
  await responseForm.getByRole('combobox', { name: 'Sensitivity property', exact: true }).selectOption({ label: 'Sensitivity' })
  await responseForm.getByRole('combobox', { name: 'Output property', exact: true }).selectOption({ label: 'Warmth' })
  await responseForm.screenshot({ path: info.outputPath('shared-response-editor.png') })
  await finish(responseForm)
  const subjects = [['Ceramic tile', 'Item', 'Items', '1'], ['Living moss', 'Organism', 'Organisms & species', '0.5'],
    ['Caster', 'Character', 'Characters', '0.5'], ['Screen', 'Item', 'Items', '1']]
  for (const [name, kind, destination, coefficient] of subjects) {
    await open(name, kind, destination)
    for (const [property, amount] of [['Sensitivity', coefficient], ['Warmth', '0']]) {
      const trigger = page.getByRole('button', { name: 'Record property value', exact: true })
      const form = page.getByRole('form', { name: 'Record property value' })
      if (name === 'Ceramic tile' && property === 'Sensitivity') await inspectActivation(page, info, wiki, {
        label: 'record-property', trigger, form, usable: form.getByRole('combobox', { name: 'Property', exact: true }),
        verify: async () => {
          await expect(form).toContainText('Ceramic tile')
          await expect(form.getByRole('option', { name: 'Sensitivity', exact: true })).toHaveCount(1)
          await expect(form.getByLabel('Value', { exact: true })).toHaveValue('')
        },
      })
      await activate(trigger, journeyInput ?? 'keyboard')
      await form.getByRole('combobox', { name: 'Property', exact: true }).selectOption({ label: property })
      await form.getByLabel('Value', { exact: true }).fill(amount)
      await form.getByLabel('Effective from', { exact: true }).fill('0')
      await form.getByRole('combobox', { name: 'Property source', exact: true }).selectOption({ label: 'Property ledger' })
      const save = form.getByRole('button', { name: 'Save property value' })
      const saveValue = async () => {
        if (journeyInput) await submitEditor(page, wiki, form, save, journeyInput)
        else {
          await save.click()
          await expect(form).toHaveCount(0)
        }
      }
      if (name !== 'Ceramic tile' || property !== 'Sensitivity') {
        await saveValue()
        continue
      }
      // Exercise the catalogue refresh that used to move the next property button.
      const { edit_counter: beforeSave } = await (await page.request.get(wiki)).json()
      const refreshingCatalogue = (url: URL) => url.pathname === wiki + '/authority-definitions'
        && url.searchParams.get('entry_id') === ids[name] && Number(url.searchParams.get('source_edit')) > beforeSave
      let release = () => {}
      const held = new Promise<void>(resolve => { release = resolve })
      await page.route(refreshingCatalogue, async route => {
        await held
        await route.continue()
      }, { times: 1 })
      try {
        await saveValue()
        await expect(page.getByText('Reading authority definitions…', { exact: true })).toBeVisible()
        await trigger.scrollIntoViewIfNeeded()
        const verticalPosition = () => trigger.evaluate(button => button.getBoundingClientRect().top + window.scrollY)
        const loadingTop = await verticalPosition()
        release()
        await expect(page.getByText('Reading authority definitions…', { exact: true })).toHaveCount(0)
        await expect(page.getByText('No authority questions recorded.', { exact: true })).toBeVisible()
        expect(await verticalPosition()).toBe(loadingTop)
      } finally {
        release()
        await page.unroute(refreshingCatalogue)
      }
    }
  }
  for (const [ability, amount, distribution] of [['Fireball', '4', 'zone'], ['Beam', '6', 'contacts']]) {
    await open(ability, 'Ability')
    await page.getByRole('button', { name: 'New emission', exact: true }).click()
    const form = page.getByRole('form', { name: 'New emission' })
    await form.getByRole('combobox', { name: 'Stimulus', exact: true }).selectOption({ label: 'Thermal' })
    await form.getByRole('combobox', { name: 'Shared response', exact: true }).selectOption({ label: 'Warming' })
    await form.getByLabel('Exposure per contact').fill(amount)
    await form.getByRole('combobox', { name: 'Exposure profile', exact: true }).selectOption(distribution)
    if (distribution === 'zone') await form.getByRole('combobox', { name: 'Zone', exact: true }).selectOption({ label: 'Courtyard' })
    else await form.getByRole('listbox', { name: 'Authored contacts', exact: true }).selectOption([ids['Ceramic tile'], ids['Living moss']])
    await form.getByLabel('The authored exposure set is complete').check()
    await finish(form)
  }
  async function preview(ability: string, tick: number, expectedTile: number, expectedMoss: number, save = false) {
    await open(ability, 'Ability')
    await page.getByRole('button', { name: 'Preview shared response', exact: true }).click()
    const form = page.getByRole('form', { name: 'Preview shared response', exact: true })
    await form.getByRole('listbox', { name: 'Intended targets', exact: true }).selectOption([ids['Ceramic tile']])
    await form.getByLabel('Preview at time').fill(String(tick))
    await form.getByRole('button', { name: 'Run response preview' }).click()
    const result = form.getByRole('region', { name: 'Shared response result' })
    await expect(async () => {
      const continuation = form.getByRole('button', { name: 'Continue preview', exact: true })
      if (await continuation.isVisible() && await continuation.isEnabled()) await continuation.click()
      await expect(result).toBeVisible({ timeout: 1000 })
    }).toPass({ timeout: 90_000, intervals: [1000, 2000] })
    await expect(result.getByRole('region', { name: 'Response for Ceramic tile' })).toContainText(`Proposed increment +${expectedTile}`)
    await expect(result.getByRole('region', { name: 'Response for Living moss' })).toContainText(`Proposed increment +${expectedMoss}`)
    await result.screenshot({ path: info.outputPath(`${ability}-${tick}-${expectedTile}.png`) })
    if (tick === 1) { await expect(result).toContainText('Interceptor'); await expect(result).toContainText('Caster'); await expect(result).toContainText('Known emitted: 12 · Known delivered: 12') }
    await form.getByRole('button', { name: save ? 'Save preview evidence' : 'Close preview', exact: true }).click()
    await expect(form).toHaveCount(0)
  }
  await preview('Fireball', 0, 4, 2, true)
  await preview('Beam', 0, 6, 3, true)
  await open('Screen', 'Item', 'Items')
  await page.getByRole('button', { name: 'New interception' }).click()
  const interception = page.getByRole('form', { name: 'New interception' })
  await interception.getByRole('combobox', { name: 'Stimulus', exact: true }).selectOption({ label: 'Thermal' })
  await interception.getByRole('combobox', { name: 'Emitting ability', exact: true }).selectOption({ label: 'Fireball' })
  await interception.getByRole('combobox', { name: 'Protected receiver', exact: true }).selectOption({ label: 'Living moss' })
  await interception.getByLabel('Maximum exposure redirected per contact').fill('2')
  await interception.getByLabel('Effective from', { exact: true }).fill('1')
  await finish(interception)
  await preview('Fireball', 1, 4, 1)
  async function editWarming(revision: number) {
    await open('Warming', 'Shared response')
    const library = page.getByRole('region', { name: 'Shared library definition' })
    await expect(library).toContainText(`Declaration revision ${revision}`)
    await expect(page.getByRole('region', { name: 'Shared response history' })).toContainText('Beam preview')
    const edit = library.getByRole('button', { name: 'Edit shared response' })
    const form = page.getByRole('form', { name: 'Edit shared response' })
    if (revision === 1) await inspectActivation(page, info, wiki, {
      label: 'edit-shared-response', trigger: edit, form, usable: form.getByLabel('Output marks per exposure mark at sensitivity 1'),
      verify: async () => {
        await expect(form.getByRole('combobox', { name: 'Stimulus', exact: true })).toHaveValue(ids.Thermal)
        await expect(form.getByLabel('Output marks per exposure mark at sensitivity 1')).toHaveValue('1')
      },
    })
    await activate(edit, journeyInput ?? 'keyboard')
    await expect(form).toBeVisible()
    return form
  }
  const editResponse = await editWarming(1)
  await editResponse.getByLabel('Output marks per exposure mark at sensitivity 1').fill('2')
  await finish(editResponse)
  await preview('Fireball', 0, 8, 4)
  await preview('Beam', 0, 12, 6)
  for (const ability of ['Fireball', 'Beam']) {
    await open(ability, 'Ability')
    await page.reload()
    await expect(page.getByRole('region', { name: 'Shared library definition' })).toContainText('Latest response revision 2')
    const history = page.getByRole('region', { name: 'Shared response history' })
    await expect(history).toContainText('Response revision 2')
    await history.getByText(/^Earlier preview/).click()
    await expect(history).toContainText('Response revision 1')
    await history.screenshot({ path: info.outputPath(`${ability}-history.png`) })
    const saved = (await (await page.request.get(wiki + '/entries/' + ids[ability], { params: { overview: 'true' } })).json()) as WikiView
    const versions = saved.article!.response_history!.flatMap(row => row.resource.receivers.map(receiver => receiver.response_version))
    expect(versions).toEqual(expect.arrayContaining([1, 2]))
    expect(saved.article!.response_history!.every(row => row.resource.receivers.every(receiver => receiver.response_id === ids.Warming))).toBeTruthy()
  }
  for (const [name] of subjects) {
    const saved = (await (await page.request.get(wiki + '/entries/' + ids[name], { params: { overview: 'true' } })).json()) as WikiView
    expect(saved.article!.property_values!.find(row => row.property_id === ids.Warmth)?.value.decimal).toBe('0')
  }
  // A custom formula survives editing and readback, including branch selection.
  const custom = await editWarming(2)
  await custom.getByRole('button', { name: 'Edit formula', exact: true }).click()
  let formula = custom.getByRole('group', { name: 'Response formula', exact: true })
  await formula.getByRole('combobox', { name: 'Expression', exact: true }).first().selectOption('O15')
  for (const [branch, amount] of [['Then', '0'], ['Otherwise', '7']]) {
    const group = formula.getByRole('group', { name: branch, exact: true })
    await group.getByLabel('Amount', { exact: true }).fill(amount)
    await group.getByRole('combobox', { name: 'Unit', exact: true }).selectOption({ label: 'Warmth · warmth marks' })
  }
  await finish(custom)
  await preview('Beam', 0, 0, 0)
  await editWarming(3)
  formula = custom.getByRole('group', { name: 'Response formula', exact: true })
  await expect(formula.getByRole('combobox', { name: 'Expression', exact: true }).first()).toHaveValue('O15')
  await expect(formula.getByRole('group', { name: 'Otherwise', exact: true }).getByLabel('Amount', { exact: true })).toHaveValue('7')
  await formula.getByRole('group', { name: 'If', exact: true }).getByRole('combobox', { name: 'Boolean value', exact: true }).selectOption('false')
  await custom.screenshot({ path: info.outputPath('custom-response-editor.png') })
  await finish(custom)
  await preview('Beam', 0, 7, 7)
})
