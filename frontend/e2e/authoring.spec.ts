import { execFileSync } from 'node:child_process'
import { expect, test, type Locator, type Page } from '@playwright/test'

const apiContainer = process.env.CGS_E2E_AUTHORING_API

function syntheticFixture(code: string) {
  if (apiContainer !== 'cgs-authoring-test-api-1') throw new Error('Synthetic inference requires the dedicated test stack.')
  const workerRunning = execFileSync('docker', ['inspect', 'cgs-authoring-test-authoring-worker-1', '--format', '{{.State.Running}}'], { encoding: 'utf8' }).trim()
  if (workerRunning !== 'false') throw new Error('Stop the disposable provider worker before inserting synthetic fixtures.')
  return execFileSync('docker', ['exec', '-i', apiContainer, 'python', 'manage.py', 'shell'], {
    input: code, encoding: 'utf8', timeout: 60_000, windowsHide: true,
  })
}

async function dropFirstCommittedMutation(page: Page, pattern: string, status: number) {
  const keys: string[] = []
  await page.route(pattern, async route => {
    if (route.request().method() !== 'POST') { await route.continue(); return }
    keys.push((await route.request().allHeaders())['idempotency-key'])
    const response = await route.fetch()
    expect(response.status()).toBe(status)
    if (keys.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })
  return keys
}

test('reviews linked interpretation, saves and reopens it, corrects a draft and publishes the world event', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  syntheticFixture(`from django.contrib.auth import get_user_model
from cgs.authoring.models import AuthoringConnection
owner = get_user_model().objects.get(username='cgs-author')
AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
`)
  await page.goto('/')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const world = 'Offline authoring benchmark with a long project name ' + crypto.randomUUID().slice(0, 8)
  const sessionName = 'Synthetic linked visit ' + crypto.randomUUID().slice(0, 8)
  await page.getByRole('button', { name: 'Create world' }).click()
  await page.getByLabel('World name').fill(world)
  await page.getByRole('button', { name: 'Save world' }).click()
  await page.getByRole('link', { name: world, exact: true }).click()
  await page.getByRole('link', { name: 'Authoring', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Automatic authoring' })).toBeVisible()
  const sidebar = page.locator('.authoring-layout aside')
  const fitsSidebar = () => sidebar.evaluate(panel => [...panel.querySelectorAll('input, select, button')]
    .every(control => control.getBoundingClientRect().right <= panel.getBoundingClientRect().right + 1))
  await expect.poll(fitsSidebar).toBe(true)
  await page.setViewportSize({ width: 700, height: 900 })
  await expect.poll(fitsSidebar).toBe(true)
  await page.screenshot({ path: info.outputPath('narrow-session-layout.png'), fullPage: true })
  await page.setViewportSize({ width: 1240, height: 840 })
  await page.getByLabel('Session name').fill(sessionName)
  await page.getByRole('button', { name: 'Capture ideas' }).click()
  await sidebar.locator('.authoring-session-list').getByText(world, { exact: true }).waitFor()
  await expect.poll(fitsSidebar).toBe(true)
  await page.setViewportSize({ width: 700, height: 900 })
  await expect.poll(fitsSidebar).toBe(true)
  await page.screenshot({ path: info.outputPath('narrow-active-session-layout.png'), fullPage: true })
  await page.setViewportSize({ width: 1240, height: 840 })
  await page.getByLabel('Exact source text').fill('Ada visits Jo. A scene depicts the visit.')
  await page.getByRole('button', { name: 'Save source' }).click()
  await expect(page.getByRole('status')).toContainText('Source saved')
  await page.getByLabel('Connected account').selectOption({ label: 'Offline test model' })
  await page.getByRole('combobox', { name: 'Model', exact: true }).selectOption({ label: 'Synthetic model' })
  await page.getByLabel('Send the selected sources and context to OpenAI').check()
  await page.getByRole('button', { name: 'Analyze selected sources' }).click()
  await expect.poll(() => syntheticFixture(`from cgs.authoring.models import AuthoringRun
print(AuthoringRun.objects.filter(session__title='${sessionName}',state='queued').exists())
`)).toContain('True')
  syntheticFixture(`from unittest.mock import patch
from cgs.authoring.analysis import claim_run, process_run
from cgs.authoring.models import AuthoringRun
from cgs.authoring.test_workflow import AuthoringWorkflowTests
with patch('cgs.authoring.analysis.provider.access_token',return_value='synthetic'), patch('cgs.authoring.analysis.provider.infer',side_effect=AuthoringWorkflowTests.synthetic_model):
    for i in range(20):
        run = AuthoringRun.objects.get(session__title='${sessionName}')
        if run.state != 'queued':
            break
        claimed = claim_run()
        assert claimed, 'The synthetic run could not be claimed.'
        process_run(*claimed)
run = AuthoringRun.objects.get(session__title='${sessionName}')
assert run.state == 'complete', f'Synthetic analysis ended in {run.state}, {run.error_code}.'
event = run.proposals.get(kind='event')
event.payload['attributes'] = [{'field':'Visit occurs','value_kind':'boolean','value':False,'unit':'','polarity':'denied','commitment':'asserted','holder':'','qualifier':'','time':event.payload['time']}]
event.save(update_fields=['payload'])
`)
  const event = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Visit', exact: true }) })
  const scene = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Visit scene', exact: true }) })
  await page.setViewportSize({ width: 700, height: 900 })
  await expect(event).toBeVisible({ timeout: 30_000 })
  await expect(scene).toContainText('depicts → Visit')
  const fitsReview = () => page.locator('.authoring-main').evaluate(panel => {
    const bounds = panel.getBoundingClientRect()
    return bounds.left >= 0 && bounds.right <= window.innerWidth + 1 && panel.scrollWidth <= panel.clientWidth + 1
  })
  async function tabTo(control: Locator, backwards = false) {
    await expect(control).toBeVisible()
    const limit = await page.locator('a,button,input,select,textarea,summary,[tabindex]').count() + 2
    for (let step = 0; step < limit; step++) {
      if (await control.evaluate(element => element === element.ownerDocument.activeElement)) break
      await page.keyboard.press(backwards ? 'Shift+Tab' : 'Tab')
    }
    await expect(control).toBeFocused()
  }
  async function activate(control: Locator, backwards = false) {
    await tabTo(control, backwards)
    await page.keyboard.press('Enter')
  }
  const selectionCount = (count: number) => page.getByRole('heading', { name: `2 proposals · ${count} selected`, exact: true })
  const evidence = event.locator('summary').filter({ hasText: /^Evidence \(/ })
  await expect.poll(fitsReview).toBe(true)
  await expect(selectionCount(0)).toBeVisible()
  await activate(evidence)
  await expect(evidence).toBeFocused()
  await expect(event).toContainText('Ada visits Jo.')
  await tabTo(event.getByRole('link', { name: 'Open original passage' }))
  await activate(event.getByRole('button', { name: 'Edit proposal' }))
  await expect(event.getByRole('textbox', { name: 'Joint review group (leave blank for separate review)' })).toHaveValue('visit')
  await expect(event.getByRole('combobox', { name: 'Add prerequisite', exact: true })).toBeVisible()
  await expect.poll(fitsReview).toBe(true)
  await activate(event.getByRole('button', { name: 'Cancel edit' }))

  await activate(scene.getByRole('button', { name: 'Defer', exact: true }))
  await expect(scene.locator('.authoring-status')).toHaveText('defer')
  await expect(selectionCount(0)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save approved changes' })).toBeDisabled()
  await activate(scene.getByRole('button', { name: 'Edit proposal' }))
  const sceneDescription = scene.getByRole('textbox', { name: 'Description', exact: true })
  const correctedScene = 'The scene depicts Ada visiting Jo.'
  await tabTo(sceneDescription, true)
  await page.keyboard.press('Control+A')
  await page.keyboard.type(correctedScene)
  await expect(sceneDescription).toHaveValue(correctedScene)
  await activate(scene.getByRole('button', { name: 'Apply correction for review' }))
  await expect(scene.locator('.authoring-status')).toHaveText('pending')
  await expect(scene.locator('p.authoring-prose')).toHaveText(correctedScene)
  await expect(selectionCount(0)).toBeVisible()

  await expect(event.getByRole('button', { name: 'Accept', exact: true })).toBeDisabled()
  const polarity = event.getByLabel('I reviewed the evidence and confirm')
  await tabTo(polarity)
  await page.keyboard.press('Space')
  await expect(polarity).toBeChecked()
  await expect(event.getByRole('button', { name: 'Accept', exact: true })).toBeEnabled()
  await page.screenshot({ path: info.outputPath('interpretation-review.png'), fullPage: true })
  await activate(event.getByRole('button', { name: 'Accept', exact: true }))
  await expect(selectionCount(1)).toBeVisible()
  await activate(scene.getByRole('button', { name: 'Accept', exact: true }))
  await expect(selectionCount(2)).toBeVisible()
  const includeScene = page.getByRole('checkbox', { name: 'Include Visit scene in this save' })
  await tabTo(includeScene, true)
  await expect(includeScene).toBeChecked()
  await page.keyboard.press('Space')
  await expect(includeScene).not.toBeChecked()
  await expect(selectionCount(1)).toBeVisible()
  await page.keyboard.press('Space')
  await expect(includeScene).toBeChecked()
  await expect(selectionCount(2)).toBeVisible()
  await expect(page.getByText('Filter counts cover the full analysis. 2 approved for this save across all pages.')).toBeVisible()
  await activate(page.getByRole('button', { name: 'Save approved changes' }), true)
  await expect(page.getByText('2 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  const savedTab = page.getByRole('tab', { name: 'Saved material' })
  await activate(savedTab)
  await expect(savedTab).toBeFocused()
  await expect(savedTab).toHaveAttribute('aria-selected', 'true')
  await expect(scene).toContainText('depicts → Visit')
  await expect(scene.locator('p.authoring-prose')).toHaveText(correctedScene)
  await expect(event).toContainText('revision 1')
  await expect(event).toContainText('Visit occurs · false · stated value denied')
  await expect.poll(fitsReview).toBe(true)
  await page.screenshot({ path: info.outputPath('narrow-saved-reopen.png'), fullPage: true })
  await page.setViewportSize({ width: 1240, height: 840 })
  await event.getByRole('button', { name: 'Edit saved record' }).click()
  await event.getByLabel('Title').fill('Revised visit')
  await event.getByRole('button', { name: 'Save correction' }).click()
  const revised = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Revised visit', exact: true }) })
  await expect(revised).toContainText('revision 2')
  await expect(scene).toContainText('depicts → Revised visit')
  await revised.getByRole('button', { name: 'History' }).click()
  await expect(revised).toContainText('Revision 1')
  const initialRevision = revised.getByText('Revision 1', { exact: true }).locator('..').locator('..')
  await initialRevision.getByText('Structured values and evidence', { exact: true }).click()
  await expect(initialRevision.getByText('Visit occurs', { exact: true })).toBeVisible()
  await initialRevision.getByText('Evidence (1)', { exact: true }).click()
  await expect(initialRevision.locator('blockquote').getByText('Ada visits Jo.', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('saved-revision.png'), fullPage: true })
  await initialRevision.getByRole('link', { name: 'Open saved proposal decision' }).click()
  await expect(event).toBeFocused()
  await expect(page.getByText('Linked proposal decision — Visit', { exact: true })).toBeVisible()
  await expect(event.getByText('Review history', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await page.getByLabel('Include Revised visit in Wiki publication').check()
  await page.getByRole('button', { name: 'Review Wiki publication' }).click()
  await expect(page.getByRole('heading', { name: 'Review canonical publication' })).toBeVisible()
  await page.screenshot({ path: info.outputPath('publication-review.png'), fullPage: true })
  await page.getByRole('button', { name: 'Publish reviewed world changes' }).click()
  await expect(page.getByRole('status')).toContainText('1 world records published and verified')
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(revised.getByRole('link', { name: 'Open Wiki record' })).toBeVisible()
  await revised.getByRole('link', { name: 'Open Wiki record' }).click()
  await expect(page.getByText('Revised visit', { exact: true }).first()).toBeVisible()
  const eventOrigin = page.getByRole('link', { name: 'Open authoring draft — Revised visit', exact: true })
  await expect(eventOrigin).toBeVisible()
  const originHref = await eventOrigin.getAttribute('href')
  await eventOrigin.click()
  await expect(page.getByRole('tab', { name: 'Saved material' })).toHaveAttribute('aria-selected', 'true')
  await expect(revised).toBeFocused()
  await expect(page.locator('.authoring-main article')).toHaveCount(1)
  await expect(revised.locator('blockquote').getByText('Ada visits Jo.', { exact: true })).toBeVisible()
  const originalPassage = revised.getByRole('link', { name: 'Open original passage' })
  const sourceHref = await originalPassage.getAttribute('href')
  await originalPassage.click()
  await expect(page.locator('mark#source-passage')).toHaveText('Ada visits Jo.')
  const unavailableSource = new URL(sourceHref!, page.url())
  unavailableSource.searchParams.set('source', crypto.randomUUID())
  await page.goto(unavailableSource.pathname + unavailableSource.search)
  await expect(page.getByText('The linked original source is unavailable.', { exact: true })).toBeVisible()
  await expect(page.locator('mark#source-passage')).toHaveCount(0)
  const unavailableRecord = new URL(originHref!, page.url())
  unavailableRecord.searchParams.set('record', crypto.randomUUID())
  await page.goto(unavailableRecord.pathname + unavailableRecord.search)
  await expect(page.getByText('The linked saved record is unavailable.', { exact: true })).toBeVisible()
  await expect(page.locator('.authoring-main article')).toHaveCount(0)
})

test('opens exact saved authoring provenance through a canonical article and search', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(120_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const worldName = 'Provenance article world ' + suffix
  const entryTitle = 'Published subject ' + suffix
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringRun, AuthoringProposal, AuthoringSource, AuthoringRecord
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), '${worldName}')
world_id = world['world']['id']
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected=200):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, f'Provenance fixture returned HTTP {response.status_code}, expected {expected}'
    return response.data
session = post('/sessions', {'title':'Published article provenance', 'world_id':world_id}, 201)
session_path = '/sessions/' + session['id']
source_text = 'Aster carries the lantern.'
source_id = post(session_path + '/sources', {'label':'Article provenance source', 'kind':'transcript', 'text':source_text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(session_path + '/runs', {'connection_id':str(connection.pk), 'model':'test-model', 'method':'direct', 'source_ids':[source_id], 'allow_provider':True, 'include_workspace':True, 'include_wiki':False}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
payload = content('${entryTitle}', kind='person')
payload.pop('kind')
payload['description'] = source_text
proposal = AuthoringProposal.objects.create(run=run, kind='person', payload=payload, original=payload, evidence=quote_anchors(source, 0, len(source_text), source_text, 'supports'))
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.save(update_fields=['state'])
run_path = session_path + '/runs/' + run_id
post(run_path + '/proposals/' + str(proposal.pk), {'decision':'accept', 'expected_revision':0})
proposal.refresh_from_db()
post(run_path + '/save', {'selection':[{'id':str(proposal.pk), 'revision':proposal.review_revision}]})
record = AuthoringRecord.objects.get(pk=proposal.record_id)
path = '/workspaces/' + session['workspace_id'] + '/publication'
selection = [{'id':str(record.pk), 'revision':record.revision}]
preview = post(path, {'operation':'preview', 'selection':selection})
post(path, {'operation':'publish', 'selection':selection, 'reviewed_digest':preview['digest']})
print(json.dumps({'world_id':str(world_id), 'record_id':str(record.pk), 'session_id':str(session['id'])}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { world_id: string; record_id: string; session_id: string }
  await page.goto('/')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Sign out', exact: true })).toBeVisible()
  await page.goto(`/worlds/${identity.world_id}/wiki/`)
  await page.getByPlaceholder('Search this world').fill(entryTitle)
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('region', { name: 'Search results', exact: true }).getByRole('link', { name: new RegExp(entryTitle) }).click()
  await expect(page.getByRole('heading', { name: entryTitle, exact: true })).toBeVisible()
  const origin = page.getByRole('link', { name: 'Open authoring draft — ' + entryTitle, exact: true })
  await expect(origin).toHaveAttribute('href', `/authoring/?session=${identity.session_id}&record=${identity.record_id}`)
  await page.getByRole('group', { name: 'Wiki mode' }).getByRole('button', { name: 'Read', exact: true }).click()
  await expect(origin).toBeVisible()
  await origin.click()
  const saved = page.locator('article').filter({ has: page.getByRole('heading', { name: entryTitle, exact: true }) })
  await expect(saved).toBeFocused()
  await expect(saved.locator('blockquote').getByText('Aster carries the lantern.', { exact: true })).toBeVisible()
  await expect(page.getByText(identity.record_id, { exact: true })).toHaveCount(0)
  await saved.getByRole('link', { name: 'Open Wiki record' }).click()
  await expect(origin).toBeVisible()
  await origin.click()
  await saved.getByRole('link', { name: 'Open original passage' }).click()
  await expect(page.locator('mark#source-passage')).toHaveText('Aster carries the lantern.')
})

test('reopens queued Wiki publication receipts, waits for readback, and cancels pending validation', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(120_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
_, world = create_world(owner.pk, uuid4(), 'Queued publication UI fixture ' + str(uuid4())[:8])
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == 201, f'Queued UI fixture returned HTTP {response.status_code}'
    return response.data
session = post('/sessions', {'title':'Queued publication UI fixture', 'world_id':world['world']['id']})
ids = []
for revision, title in enumerate(('Queued subject one', 'Queued subject two')):
    payload = content(title, kind='person')
    payload.pop('kind')
    result = post('/workspaces/' + session['workspace_id'] + '/records', {'kind':'person', 'payload':payload, 'expected_revision':revision})
    ids.append(result['record']['id'])
print(json.dumps({'session':str(session['id']), 'workspace':str(session['workspace_id']), 'records':ids}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; workspace: string; records: string[] }
  const receipts = new Map<string, { record: string; state: 'queued' | 'running' | 'complete' | 'cancelled'; readback: boolean }>()
  const published: string[] = []
  const cancelled: string[] = []
  const exactReads: string[] = []
  let hideActiveListing = false
  const status = (id: string) => {
    const receipt = receipts.get(id)!
    const active = receipt.state === 'queued' || receipt.state === 'running'
    return { receipt_id: id, state: active ? 'queued' : receipt.state, wiki_revision: 0, workspace_revision: 2,
      effects: receipt.state === 'complete' ? [{ id: receipt.record }] : [],
      readback: receipt.state === 'complete' && receipt.readback ? [{ id: receipt.record, status: 'current_confirmed' }] : [],
      ...(active ? { pending: { id, work_id: id, state: receipt.state === 'running' ? 'running' : 'pending',
        processed: receipt.state === 'running' ? 2 : 0, checks: receipt.state === 'running' ? 7 : 0, validation_complete: false } } : {}),
      ...(receipt.state === 'cancelled' ? { error: { code: 'AUTHORING_PUBLICATION_CANCELLED', message: 'The authoring draft is intact.' } } : {}) }
  }
  // Intercept only the publication API to exercise progress and network/reload UI deterministically.
  // The session and saved records above use ordinary backend routes.
  await page.route(`**/api/v1/authoring/workspaces/${identity.workspace}/publication*`, async route => {
    const request = route.request()
    if (request.method() === 'GET') {
      const id = new URL(request.url()).searchParams.get('receipt')
      if (id) {
        exactReads.push(id)
        if (!receipts.has(id)) { await route.fulfill({ status: 404, json: { code: 'RESOURCE_UNAVAILABLE' } }); return }
        await route.fulfill({ json: status(id) })
      } else {
        const active = [...receipts].filter(([, receipt]) => ['queued','running'].includes(receipt.state)).map(([id]) => status(id))
        await route.fulfill({ json: { publications: hideActiveListing ? [] : active } })
      }
      return
    }
    const body = request.postDataJSON() as { operation: string; selection?: { id: string; revision: number }[]; reviewed_digest?: string; receipt_id?: string }
    if (body.operation === 'preview') {
      const record = body.selection![0]
      const title = record.id === identity.records[0] ? 'Queued subject one' : 'Queued subject two'
      await route.fulfill({ json: { digest: 'reviewed-' + record.id, wiki_revision: 0,
        items: [{ id: record.id, revision: record.revision, kind: 'person', prior: null, mapped: { name: title }, retained_in_draft: {} }] } })
    } else if (body.operation === 'publish') {
      const record = body.selection![0]
      if (body.reviewed_digest !== 'reviewed-' + record.id) { await route.fulfill({ status: 409, json: { code: 'AUTHORING_CHANGED' } }); return }
      const id = crypto.randomUUID()
      receipts.set(id, { record: record.id, state: 'queued', readback: false })
      published.push(id)
      await route.fulfill({ status: 202, json: status(id) })
    } else if (body.operation === 'cancel' && body.receipt_id && receipts.has(body.receipt_id)) {
      receipts.get(body.receipt_id)!.state = 'cancelled'
      cancelled.push(body.receipt_id)
      await route.fulfill({ json: status(body.receipt_id) })
    } else await route.fulfill({ status: 400, json: { code: 'INVALID_AUTHORING_INPUT' } })
  })
  await page.goto(`/authoring/?session=${identity.session}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  async function submit(title: string) {
    await page.getByLabel('Include ' + title + ' in Wiki publication').check()
    await page.getByRole('button', { name: 'Review Wiki publication' }).click()
    await expect(page.getByRole('heading', { name: 'Review canonical publication' })).toBeVisible()
    await page.getByRole('button', { name: 'Publish reviewed world changes' }).click()
  }
  await submit('Queued subject one')
  const panel = page.getByRole('region', { name: 'Wiki publication status' })
  await expect(panel.getByText('Publication queued for validation')).toBeVisible()
  await expect(panel.getByText(/published and verified/)).toHaveCount(0)
  expect(published).toHaveLength(1)
  const first = published[0]
  // When reopening, an empty active listing does not discard the exact remembered receipt.
  hideActiveListing = true
  await page.reload()
  await expect(panel.getByText('Publication queued for validation')).toBeVisible()
  expect(exactReads).toContain(first)
  receipts.get(first)!.state = 'running'
  await expect(panel.getByText('Publication validation running')).toBeVisible()
  await expect(panel.getByText('2 contexts processed · 7 checks')).toBeVisible()
  receipts.get(first)!.state = 'complete'
  await expect(panel.getByText('Independent Wiki publication readback is incomplete.')).toBeVisible()
  await expect(panel.getByText(/published and verified/)).toHaveCount(0)
  receipts.get(first)!.readback = true
  await expect(panel.getByText('1 world records published and verified.')).toBeVisible()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  hideActiveListing = false
  await submit('Queued subject two')
  await expect(panel.getByText('Publication queued for validation')).toBeVisible()
  expect(published).toHaveLength(2)
  await panel.getByRole('button', { name: 'Cancel pending publication' }).click()
  await expect(panel.getByText('Publication cancelled')).toBeVisible()
  await expect(panel.getByText('The authoring draft is intact.')).toBeVisible()
  expect(cancelled).toEqual([published[1]])
  await expect(panel.getByText('1 world records published and verified.')).toHaveCount(1)
})

test('recovers a committed source after a dropped response and reuses the exact request on retry', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(120_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
_, world = create_world(owner.pk, uuid4(), 'Interrupted source fixture ' + str(uuid4())[:8])
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
response = client.post('/api/v1/authoring/sessions', {'title':'Interrupted source fixture', 'world_id':world['world']['id']}, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
assert response.status_code == 201
print(json.dumps({'session':str(response.data['id'])}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string }
  const seenKeys: string[] = []
  let dropNextResponse = true
  let receiptVisible = false
  await page.route(`**/api/v1/authoring/sessions/${identity.session}/sources`, async route => {
    const headers = await route.request().allHeaders()
    seenKeys.push(headers['idempotency-key'])
    const response = await route.fetch()
    expect(response.status()).toBe(201)
    if (dropNextResponse) {
      dropNextResponse = false
      await route.abort('failed')
    } else await route.fulfill({ response })
  })
  await page.route('**/api/v1/authoring/receipts/*', async route => {
    if (receiptVisible) await route.continue()
    else await route.fulfill({ status: 404, json: { code: 'RESOURCE_UNAVAILABLE' } })
  })
  await page.goto(`/authoring/?session=${identity.session}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Interrupted authoring requests' })
  const firstText = 'The exact retry retains this original passage once.'
  await page.getByLabel('Label', { exact: true }).fill('Exact retry source')
  await page.getByLabel('Exact source text').fill(firstText)
  await page.getByRole('button', { name: 'Save source' }).click()
  await expect(panel.getByText(/A saved receipt could not be verified/)).toBeVisible()
  await page.getByRole('button', { name: 'Save source' }).click()
  await expect(page.getByText('Source saved.', { exact: true })).toBeVisible()
  expect(seenKeys).toHaveLength(2)
  expect(seenKeys[0]).toBe(seenKeys[1])
  await expect(panel).toHaveCount(0)
  const secondText = 'The reload recovery opens this exact committed source.'
  dropNextResponse = true
  await page.getByLabel('Label', { exact: true }).fill('Reload recovery source')
  await page.getByLabel('Exact source text').fill(secondText)
  await page.getByRole('button', { name: 'Save source' }).click()
  await expect(panel.getByText(/A saved receipt could not be verified/)).toBeVisible()
  const stored = await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('cgs.authoring.pending.'))
    .flatMap(key => JSON.parse(sessionStorage.getItem(key) || '[]')))
  expect(stored).toEqual([expect.objectContaining({ key: seenKeys[2], path: `/sessions/${identity.session}/sources`, digest: expect.stringMatching(/^[a-f0-9]{64}$/) })])
  expect(JSON.stringify(stored)).not.toContain(secondText)
  receiptVisible = true
  await page.reload()
  await expect(panel.getByText('Saved receipt found. Reopen the confirmed authoring result.')).toBeVisible()
  await panel.getByRole('button', { name: 'Open recovered source' }).click()
  await expect(page.getByText(secondText, { exact: true })).toBeVisible()
  await expect(page.getByRole('tab', { name: 'Sources & analysis' })).toHaveAttribute('aria-selected', 'true')
  await expect(panel).toHaveCount(0)
  expect(seenKeys).toHaveLength(3)
  await page.evaluate(() => {
    const setItem = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith('cgs.authoring.pending.')) throw new DOMException('Blocked fixture storage', 'QuotaExceededError')
      return setItem.call(this, key, value)
    }
  })
  await page.getByLabel('Label', { exact: true }).fill('Storage-blocked source')
  await page.getByLabel('Exact source text').fill('This source requires a durable request identity.')
  await page.getByRole('button', { name: 'Save source' }).click()
  await expect(page.getByText('Browser session storage is unavailable. Enable it before retrying this authoring action.')).toBeVisible()
  expect(seenKeys).toHaveLength(3)
  expect(syntheticFixture(`from cgs.authoring.models import AuthoringSession
print(AuthoringSession.objects.get(pk='${identity.session}').sources.count())`).trim().split(/\r?\n/).at(-1)).toBe('2')
})

test('promotes a saved note, retains its evidence, and compares independently changed reused material', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const title = 'Lantern note ' + suffix
  const developed = 'Developed lantern bearer ' + suffix
  const worldName = 'Reuse comparison world ' + suffix
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringRun, AuthoringProposal, AuthoringSource
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
create_world(owner.pk, uuid4(), '${worldName}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected=200):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, f'Development fixture returned HTTP {response.status_code}, expected {expected}'
    return response.data
session = post('/sessions', {'title':'Personal development ${suffix}'}, 201)
session_path = '/sessions/' + session['id']
source_text = 'The lantern bearer is recorded in the original note.'
source_id = post(session_path + '/sources', {'label':'Original note source', 'kind':'transcript', 'text':source_text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(session_path + '/runs', {'connection_id':str(connection.pk), 'model':'test-model', 'method':'direct', 'source_ids':[source_id], 'allow_provider':True}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
payload = content('${title}', kind='note')
payload.pop('kind')
payload['description'] = source_text
payload['attributes'] = [{'field':'Weight', 'value_kind':'decimal', 'value':'0', 'unit':'kg', 'polarity':'affirmed', 'commitment':'asserted', 'holder':'', 'qualifier':'', 'time':payload['time']}]
proposal = AuthoringProposal.objects.create(run=run, kind='note', payload=payload, original=payload, evidence=quote_anchors(source, 0, len(source_text), source_text, 'supports'))
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.save(update_fields=['state'])
run_path = session_path + '/runs/' + run_id
post(run_path + '/proposals/' + str(proposal.pk), {'decision':'accept', 'expected_revision':0})
proposal.refresh_from_db()
post(run_path + '/save', {'selection':[{'id':str(proposal.pk), 'revision':proposal.review_revision}]})
print(json.dumps({'session':str(session['id'])}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string }
  await page.goto(`/authoring/?session=${identity.session}&tab=saved`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const card = (name: string) => page.locator('article').filter({ has: page.getByRole('heading', { name, exact: true }) })
  const note = card(title)
  await note.getByRole('button', { name: 'Promote note' }).click()
  const promotion = note.getByRole('region', { name: 'Promote saved note' })
  await promotion.getByLabel('Develop as').selectOption('person')
  await promotion.getByLabel('Title', { exact: true }).fill(developed)
  const promotionKeys = await dropFirstCommittedMutation(page, '**/api/v1/authoring/workspaces/*/records/*/promote', 201)
  const interrupted = page.getByRole('alert').filter({ hasText: 'CGS could not complete this action.' })
  await promotion.getByRole('button', { name: 'Save developed draft' }).click()
  await expect(interrupted).toBeVisible()
  await promotion.getByRole('button', { name: 'Save developed draft' }).click()
  const person = card(developed)
  await expect(person).toContainText('Weight · 0 kg')
  expect(promotionKeys).toHaveLength(2)
  expect(promotionKeys[0]).toBe(promotionKeys[1])
  await expect(interrupted).toHaveCount(0)
  await expect(note).toContainText('revision 1')
  await person.getByText('Evidence (2)', { exact: true }).click()
  await expect(person.locator('blockquote').getByText('The lantern bearer is recorded in the original note.', { exact: true })).toBeVisible()
  await page.getByRole('combobox', { name: 'Project', exact: true }).selectOption({ label: worldName })
  await page.getByLabel('Reuse ' + developed + ' in world').check()
  await page.getByRole('button', { name: 'Reuse selected material in world' }).click()
  await expect(page.getByRole('heading', { name: 'Reused personal material', exact: true })).toBeVisible()
  const reusedSession = new URL(page.url()).searchParams.get('session')!
  expect(reusedSession).not.toBe(identity.session)
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await person.getByRole('button', { name: 'Compare reused material' }).click()
  const comparison = person.getByRole('region', { name: 'Reuse comparison' })
  await expect(comparison.getByText('Current local record · Revision 1 · Active', { exact: true })).toBeVisible()
  await person.getByRole('button', { name: 'Edit saved record' }).click()
  await person.getByRole('textbox', { name: 'Description', exact: true }).fill('The local narrative develops independently.')
  const correctionKeys = await dropFirstCommittedMutation(page, '**/api/v1/authoring/workspaces/*/records/*', 200)
  await person.getByRole('button', { name: 'Save correction' }).click()
  await expect(interrupted).toBeVisible()
  await person.getByRole('button', { name: 'Save correction' }).click()
  await expect(person).toContainText('The local narrative develops independently.')
  expect(correctionKeys).toHaveLength(2)
  expect(correctionKeys[0]).toBe(correctionKeys[1])
  await expect(interrupted).toHaveCount(0)
  await expect(comparison).toHaveCount(0)
  await page.unroute('**/api/v1/authoring/workspaces/*/records/*')

  await page.goto(`/authoring/?session=${identity.session}&tab=saved`)
  await person.getByRole('button', { name: 'Edit saved record' }).click()
  await person.getByRole('textbox', { name: 'Description', exact: true }).fill('The personal origin was separately clarified.')
  await person.getByRole('button', { name: 'Save correction' }).click()
  await expect(person).toContainText('The personal origin was separately clarified.')
  await page.goto(`/authoring/?session=${reusedSession}&tab=saved`)
  await person.getByRole('button', { name: 'Compare reused material' }).click()
  await expect(comparison.getByText('Personal origin changes — description', { exact: false })).toBeVisible()
  await expect(comparison.getByText('Local record changes — description', { exact: false })).toBeVisible()
  const pinned = comparison.getByText('Personal origin at reuse · Revision 1 · Active', { exact: true })
  await pinned.click()
  await pinned.locator('..').getByText('Evidence (2)', { exact: true }).click()
  await expect(pinned.locator('..').locator('blockquote').getByText('The lantern bearer is recorded in the original note.', { exact: true })).toBeVisible()
  const upstream = comparison.getByText('Current personal origin · Revision 2 · Active', { exact: true })
  await upstream.click()
  await expect(upstream.locator('..').getByText('The personal origin was separately clarified.', { exact: true })).toBeVisible()
  const local = comparison.getByText('Current local record · Revision 2 · Active', { exact: true })
  await local.click()
  await expect(local.locator('..').getByText('The local narrative develops independently.', { exact: true })).toBeVisible()
  await expect(person.locator('p.authoring-prose')).toContainText('The local narrative develops independently.')
})

test('selects exact workspace and Wiki context with read-only references before analysis', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(120_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.authoring.models import AuthoringConnection, AuthoringRecord
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Exact context ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected=200):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, f'Context fixture returned HTTP {response.status_code}, expected {expected}'
    return response.data
session = post('/sessions', {'title':'Exact context ${suffix}', 'world_id':world['world']['id']}, 201)
source = post('/sessions/' + session['id'] + '/sources', {'label':'Scope source', 'kind':'transcript', 'text':'A new statement awaits interpretation.'}, 201)
ids = []
for revision, title in enumerate(('Selected workspace identity', 'Selected Wiki identity')):
    payload = content(title, kind='person')
    payload.pop('kind')
    saved = post('/workspaces/' + session['workspace_id'] + '/records', {'kind':'person', 'payload':payload, 'expected_revision':revision}, 201)
    ids.append(saved['record']['id'])
path = '/workspaces/' + session['workspace_id'] + '/publication'
selection = [{'id':ids[1], 'revision':1}]
preview = post(path, {'operation':'preview', 'selection':selection})
post(path, {'operation':'publish', 'selection':selection, 'reviewed_digest':preview['digest']})
wiki_id = AuthoringRecord.objects.get(pk=ids[1]).canonical_id
print(json.dumps({'session':str(session['id']), 'workspace_record':str(ids[0]), 'excluded_workspace_record':str(ids[1]), 'wiki_record':str(wiki_id), 'source':str(source['id'])}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; workspace_record: string; excluded_workspace_record: string; wiki_record: string; source: string }
  let submitted: { context_scope?: { workspace_ids: string[]; wiki_ids: string[]; read_only_ids: string[] }; source_ids?: string[]; token_budget?: number } | undefined
  let runId = ''
  await page.route(`**/api/v1/authoring/sessions/${identity.session}/runs`, async route => {
    submitted = route.request().postDataJSON()
    const response = await route.fetch()
    expect(response.status()).toBe(202)
    runId = (await response.json()).run_id
    await route.fulfill({ response })
  })
  await page.goto(`/authoring/?session=${identity.session}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Connected account').selectOption({ label: 'Offline test model' })
  await page.getByRole('combobox', { name: 'Model', exact: true }).selectOption({ label: 'Synthetic model' })
  const includeWiki = page.getByLabel('Include permitted Wiki names', { exact: false })
  await includeWiki.check()
  await page.getByLabel('Choose individual comparison records and read-only references').check()
  const workspace = page.getByRole('group', { name: 'Saved authoring records' })
  const wiki = page.getByRole('group', { name: 'Wiki records' })
  await workspace.getByLabel('Selected workspace identity (person)', { exact: true }).check()
  await workspace.getByRole('checkbox', { name: 'Read only — Selected workspace identity' }).check()
  await wiki.getByLabel('Selected Wiki identity (person)', { exact: true }).check()
  await wiki.getByRole('checkbox', { name: 'Read only — Selected Wiki identity' }).check()
  const consent = page.getByLabel('Send the selected sources and context to OpenAI', { exact: false })
  await consent.check()
  await includeWiki.uncheck()
  await expect(consent).not.toBeChecked()
  await includeWiki.check()
  await expect(wiki.getByLabel('Selected Wiki identity (person)', { exact: true })).not.toBeChecked()
  await wiki.getByLabel('Selected Wiki identity (person)', { exact: true }).check()
  await wiki.getByRole('checkbox', { name: 'Read only — Selected Wiki identity' }).check()
  await expect(workspace.getByLabel('Selected Wiki identity (person)', { exact: true })).not.toBeChecked()
  const initialBudget = page.getByLabel('Token budget (optional)', { exact: true })
  await initialBudget.fill('12.5')
  await consent.check()
  await expect(page.getByRole('button', { name: 'Analyze selected sources' })).toBeDisabled()
  await expect(page.getByText('Enter a positive whole-number token limit.')).toBeVisible()
  await initialBudget.fill('200000')
  await expect(consent).not.toBeChecked()
  await consent.check()
  await page.getByRole('button', { name: 'Analyze selected sources' }).click()
  await expect.poll(() => runId).not.toBe('')
  expect(submitted!.source_ids).toEqual([identity.source])
  expect(submitted!.token_budget).toBe(200000)
  expect(submitted!.context_scope).toEqual({ workspace_ids: [identity.workspace_record], wiki_ids: [identity.wiki_record],
    read_only_ids: [identity.workspace_record, identity.wiki_record] })
  const durable = syntheticFixture(`import json
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
print(json.dumps({'records':[(row['id'],row.get('write_reserved')) for row in run.context['records']], 'wiki':[(row['id'],row.get('write_reserved')) for row in run.context['wiki_catalog']]}))`)
  expect(JSON.parse(durable.trim().split(/\r?\n/).at(-1)!)).toEqual({ records: [[identity.workspace_record, true]], wiki: [[identity.wiki_record, true]] })
  const runStatus = (state: string) => page.getByRole('status').filter({ hasText: new RegExp('^' + state + ' ·') })
  const pause = page.getByRole('button', { name: 'Pause after current work', exact: true })
  const resume = page.getByRole('button', { name: 'Resume', exact: true })
  const authorPaused = page.getByText('Analysis paused. Completed work is retained and can be resumed.', { exact: true })
  const pausePending = page.getByText('Pause requested. Current analysis work can finish before the analysis pauses.', { exact: true })
  const budgetPanel = page.getByRole('region', { name: 'Analysis token budget' })
  const budgetValue = (label: string) => budgetPanel.getByText(label, { exact: true }).locator('..').locator('dd')
  await expect(runStatus('queued')).toBeVisible()
  await expect(budgetValue('Token limit')).toHaveText('200,000')
  await expect(budgetValue('Charged tokens')).toHaveText('0')
  await expect(budgetValue('Remaining tokens')).toHaveText('200,000')
  await expect(budgetPanel.getByRole('button', { name: 'Increase token budget' })).toHaveCount(0)
  await pause.click()
  await expect(runStatus('paused')).toBeVisible()
  await expect(authorPaused).toBeVisible()
  await page.reload()
  await expect(authorPaused).toBeVisible()
  syntheticFixture(`from uuid import uuid4
from cgs.authoring.models import AuthoringRun, AuthoringBudgetAttempt
run = AuthoringRun.objects.get(pk='${runId}')
assert run.state == 'paused' and run.budget.limit_tokens == 200000
run.error_code = 'token_budget_review_required'
run.save(update_fields=['error_code'])
run.budget.review_required = True
run.budget.next_reservation_tokens = 100000
run.budget.save(update_fields=['review_required','next_reservation_tokens'])
AuthoringBudgetAttempt.objects.create(budget=run.budget, region=run.regions.first(), generation=uuid4(),
    reservation_tokens=80000, output_limit_tokens=32768, charged_tokens=80000, state='unknown')
`)
  await expect(budgetPanel.getByText('Analysis paused for token budget review. Completed work is retained.')).toBeVisible()
  await expect(budgetValue('Charged tokens')).toHaveText('80,000')
  await expect(budgetValue('Reserved tokens')).toHaveText('0')
  await expect(budgetValue('Remaining tokens')).toHaveText('120,000')
  await expect(budgetValue('Attempts with unknown usage')).toHaveText('1')
  await expect(budgetValue('Next operation reservation estimate (tokens)')).toHaveText('100,000')
  await expect(budgetPanel.getByText('Charged tokens include conservative estimated usage for attempts whose actual usage is unavailable.')).toBeVisible()
  await expect(resume).toBeDisabled()
  const acknowledge = budgetPanel.getByRole('button', { name: 'Acknowledge usage within current limit' })
  await expect(acknowledge).toBeVisible()
  await budgetPanel.screenshot({ path: info.outputPath('acknowledge-current-budget.png') })
  const acknowledgeRequest = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith(`/runs/${runId}`) && request.postDataJSON().operation === 'acknowledge_budget')
  await acknowledge.click()
  expect((await acknowledgeRequest).postDataJSON()).toEqual({ operation: 'acknowledge_budget', expected_limit_tokens: 200000, expected_review_token: expect.stringMatching(/^[a-f0-9]{64}$/) })
  await expect(budgetValue('Token limit')).toHaveText('200,000')
  await expect(runStatus('paused')).toBeVisible()
  await expect(resume).toBeEnabled()
  syntheticFixture(`from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
assert run.state == 'paused' and run.budget.limit_tokens == 200000 and not run.budget.review_required
run.budget.next_reservation_tokens = 150000
run.budget.save(update_fields=['next_reservation_tokens'])
`)
  await expect(budgetValue('Next operation reservation estimate (tokens)')).toHaveText('150,000')
  await expect(resume).toBeDisabled()
  const newLimit = budgetPanel.getByLabel('New token limit', { exact: true })
  const increase = budgetPanel.getByRole('button', { name: 'Increase token budget', exact: true })
  await newLimit.fill('210000')
  await expect(increase).toBeDisabled()
  await expect(budgetPanel.getByText('Enter a whole-number limit of at least 230,000 tokens to cover accounted usage and the next reservation.')).toBeVisible()
  await newLimit.fill('250000')
  await page.screenshot({ path: info.outputPath('paused-cumulative-budget.png'), fullPage: true })
  const expandRequest = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith(`/runs/${runId}`) && request.postDataJSON().operation === 'expand_budget')
  await increase.click()
  expect((await expandRequest).postDataJSON()).toEqual({ operation: 'expand_budget', expected_limit_tokens: 200000, limit_tokens: 250000 })
  await expect(budgetValue('Token limit')).toHaveText('250,000')
  await expect(budgetValue('Remaining tokens')).toHaveText('170,000')
  await expect(runStatus('paused')).toBeVisible()
  await expect(resume).toBeEnabled()
  await resume.click()
  await expect(runStatus('queued')).toBeVisible()

  const admitted = syntheticFixture(`import json
from datetime import timedelta
from django.utils import timezone
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
assert run.state == 'queued'
run.state = 'running'
run.lease_until = timezone.now() + timedelta(minutes=10)
run.save(update_fields=['state','lease_until'])
print(json.dumps({'generation':str(run.generation),'lease':run.lease_until.isoformat()}))`)
  const admittedFence = JSON.parse(admitted.trim().split(/\r?\n/).at(-1)!)
  await expect(runStatus('running')).toBeVisible()
  await pause.click()
  await expect(pausePending).toBeVisible()
  await expect(pause).toBeDisabled()
  await expect(resume).toHaveCount(0)
  await page.reload()
  await expect(pausePending).toBeVisible()
  await expect(runStatus('running')).toBeVisible()
  const pending = syntheticFixture(`import json
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
print(json.dumps({'generation':str(run.generation),'lease':run.lease_until.isoformat(), 'pending':run.report.get('pause_requested'), 'attempts':sum(region.attempts for region in run.regions.all())}))`)
  expect(JSON.parse(pending.trim().split(/\r?\n/).at(-1)!)).toEqual({ ...admittedFence, pending: true, attempts: 0 })
  syntheticFixture(`from django.db import transaction
from cgs.authoring.models import AuthoringRun
from cgs.authoring.pause_control import settle_pause_request
with transaction.atomic():
    run = AuthoringRun.objects.select_for_update().get(pk='${runId}')
    run.state = 'queued'
    run.lease_until = None
    assert settle_pause_request(run)
    run.save(update_fields=['state','lease_until','error_code','report'])
`)
  await expect(runStatus('paused')).toBeVisible()
  await expect(authorPaused).toBeVisible()
  await expect(pausePending).toHaveCount(0)
  await resume.click()
  await expect(runStatus('queued')).toBeVisible()
  const heldPlan = syntheticFixture(`import json
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
run.state = 'paused'
run.error_code = 'broader_mapping_review_required'
run.report['broader_mapping_hold'] = {'status':'pending', 'reason':'A wider mapping was requested to check linked events.',
    'planned_mapping_regions':27, 'selected_readings':806, 'total_readings':806, 'affected_candidates':120,
    'estimated_tokens':145000, 'estimate_basis':'Recent completed mapping usage'}
run.save(update_fields=['state','error_code','report'])
print(json.dumps({'hold':run.report['broader_mapping_hold'],'regions':list(run.regions.values_list('ordinal','stage','start','end'))}))`)
  const heldPlanReadback = JSON.parse(heldPlan.trim().split(/\r?\n/).at(-1)!)
  const mappingHold = page.getByRole('region', { name: 'Broader mapping review' })
  await expect(mappingHold.getByRole('heading', { name: 'Broader mapping review required' })).toBeVisible()
  await expect(mappingHold.getByText('A wider mapping was requested to check linked events.')).toBeVisible()
  await expect(mappingHold.getByText('27 planned mapping regions · 806 of 806 readings selected · 120 earlier candidates affected')).toBeVisible()
  await expect(mappingHold.getByText('145,000 estimated tokens · Recent completed mapping usage')).toBeVisible()
  await expect(mappingHold.getByText('Completed work is retained. Resume to run the exact mapping plan shown here.')).toBeVisible()
  await mappingHold.screenshot({ path: info.outputPath('broader-mapping-hold.png') })
  await page.reload()
  await expect(mappingHold).toBeVisible()
  await resume.click()
  await expect(runStatus('queued')).toBeVisible()
  await expect(page.getByText('Broader mapping hold released', { exact: true })).toBeVisible()
  const releasedPlan = syntheticFixture(`import json
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${runId}')
print(json.dumps({'hold':run.report['broader_mapping_hold'],'regions':list(run.regions.values_list('ordinal','stage','start','end'))}))`)
  const releasedReadback = JSON.parse(releasedPlan.trim().split(/\r?\n/).at(-1)!)
  expect(releasedReadback).toEqual({ hold: { ...heldPlanReadback.hold, status: 'released', released_at: expect.any(String) }, regions: heldPlanReadback.regions })
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: /cancelled/ })).toBeVisible()
})

test('opts into experimental packed transport and preserves the pinned analysis choice', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(120_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.authoring.models import AuthoringConnection
owner = get_user_model().objects.get(username='cgs-author')
AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
session = client.post('/api/v1/authoring/sessions', {'title':'Transport choice ${suffix}'}, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
assert session.status_code == 201
session_id = session.data['id']
source = client.post('/api/v1/authoring/sessions/' + session_id + '/sources', {'label':'Transport source', 'kind':'transcript', 'text':'A fixture statement awaits interpretation.'}, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
assert source.status_code == 201
print(json.dumps({'session':session_id,'source':source.data['id']}))
`)
  const identity = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; source: string }
  const submissions: { synthesis_transport?: string; allow_provider: boolean; source_ids: string[] }[] = []
  await page.route(`**/api/v1/authoring/sessions/${identity.session}/runs`, async route => {
    submissions.push(route.request().postDataJSON())
    const response = await route.fetch()
    expect(response.status()).toBe(202)
    await route.fulfill({ response })
  })
  await page.goto(`/authoring/?session=${identity.session}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Connected account').selectOption({ label: 'Offline test model' })
  await page.getByRole('combobox', { name: 'Model', exact: true }).selectOption({ label: 'Synthetic model' })
  const transport = page.getByRole('combobox', { name: 'Synthesis transport', exact: true })
  const experimentalApproval = page.getByRole('checkbox', { name: 'Approve experimental packed transport for this analysis.', exact: true })
  const consent = page.getByLabel('Send the selected sources and context to OpenAI', { exact: false })
  const analyze = page.getByRole('button', { name: 'Analyze selected sources', exact: true })
  await expect(transport).toHaveValue('standard')
  await expect(page.getByText(/Equivalent live quality remains unverified/)).toBeVisible()
  await expect(page.getByText(/Changing transport may require fresh mapping even when completed source readings are reused/)).toBeVisible()
  await expect(page.getByText(/Checkpoint recovery is currently available only from a Standard analysis checkpoint/)).toBeVisible()
  await consent.check()
  await expect(analyze).toBeEnabled()
  await transport.selectOption('packed')
  await expect(consent).not.toBeChecked()
  await expect(experimentalApproval).not.toBeChecked()
  await consent.check()
  await expect(analyze).toBeDisabled()
  await experimentalApproval.check()
  await expect(consent).not.toBeChecked()
  await consent.check()
  await expect(analyze).toBeEnabled()
  await page.screenshot({ path: info.outputPath('experimental-transport-approval.png'), fullPage: true })
  await transport.selectOption('standard')
  await expect(consent).not.toBeChecked()
  await expect(experimentalApproval).toHaveCount(0)
  await consent.check()
  await analyze.click()
  await expect(page.getByText('Pinned synthesis transport · Standard', { exact: true })).toBeVisible()
  expect(submissions).toHaveLength(1)
  expect(submissions[0]).toMatchObject({ synthesis_transport: 'standard', allow_provider: true, source_ids: [identity.source] })
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: /^cancelled ·/ })).toBeVisible()
  await page.getByRole('tab', { name: 'Sources & analysis' }).click()
  await expect(transport).toHaveValue('standard')
  await transport.selectOption('packed')
  await expect(experimentalApproval).not.toBeChecked()
  await experimentalApproval.check()
  await consent.check()
  await analyze.click()
  await expect(page.getByText('Pinned synthesis transport · Packed (experimental)', { exact: true })).toBeVisible()
  expect(submissions).toHaveLength(2)
  expect(submissions[1]).toMatchObject({ synthesis_transport: 'packed', allow_provider: true, source_ids: [identity.source] })
  await page.reload()
  await expect(page.getByText('Pinned synthesis transport · Packed (experimental)', { exact: true })).toBeVisible()
  await expect(transport).toHaveCount(0)
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: /^cancelled ·/ })).toBeVisible()
})

test('reviews a large analysis across pages and saves the exact selected group', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for an offline authoring fixture.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(20_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const sessionName = 'Synthetic paged review ' + crypto.randomUUID().slice(0, 8)
  syntheticFixture(`from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.models import AuthoringConnection, AuthoringRun, AuthoringSource, AuthoringProposal
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), '${sessionName}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, f"Fixture {path.rsplit('/', 1)[-1]} returned HTTP {response.status_code}, expected {expected}"
    return response.data
session = post('/sessions', {'title':'${sessionName}', 'world_id':world['world']['id']}, 201)
session_id = session['id']
session_path = '/sessions/' + session_id
saved_payload = content('Existing saved identity', kind='person')
saved_payload.pop('kind')
saved_identity = post('/workspaces/' + session['workspace_id'] + '/records', {'kind':'person', 'payload':saved_payload, 'expected_revision':0}, 201)['record']
source_text = 'Ada visits Jo. ' + ' '.join(f'Marker {i:02d} is present.' for i in range(1, 25)) + ' A scene depicts the visit.'
source_id = post(session_path + '/sources', {'label':'Review fixture', 'kind':'transcript', 'text':source_text}, 201)['id']
run_id = post(session_path + '/runs', {'connection_id':str(connection.pk), 'model':'test-model', 'method':'selective', 'source_ids':[source_id], 'allow_provider':True, 'include_workspace':True, 'include_wiki':False}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
source = AuthoringSource.objects.get(pk=source_id)
def proposal(title, kind, quote, *, group='', links=None, dependencies=None, polarity=False):
    payload = content(title, kind=kind)
    payload.pop('kind')
    payload['description'] = quote
    payload['links'] = links or []
    if polarity:
        payload['attributes'] = [{'field':'Present', 'value_kind':'boolean', 'value':False, 'unit':'', 'polarity':'denied', 'commitment':'asserted', 'holder':'', 'qualifier':'', 'time':payload['time']}]
    start = source_text.index(quote)
    return AuthoringProposal.objects.create(run=run, kind=kind, payload=payload, original=payload, group=group, dependencies=dependencies or [], evidence=[{'source_id':str(source.pk), 'source_session_id':str(source.session_id), 'source_label':source.label, 'start':start, 'end':start+len(quote), 'quote':quote, 'relation':'supports'}])
event = proposal('Visit', 'event', 'Ada visits Jo.', group='visit')
for i in range(1, 25):
    proposal(f'Marker {i:02d}', 'person', f'Marker {i:02d} is present.', polarity=i == 2)
proposal('Visit scene', 'scene', 'A scene depicts the visit.', group='visit', links=[{'relation':'depicts','target':str(event.record_id),'role':'','qualifier':''}], dependencies=[str(event.record_id)])
run.regions.update(completed_at=timezone.now())
first_extract = run.regions.filter(stage='extract').order_by('ordinal').first()
window_end = len(source_text) // 3
first_extract.end = window_end
first_extract.usage = {'total_tokens':450, 'input_tokens':350, 'output_tokens':100, 'provider_attempts':4, 'cached_input_tokens':120, 'cached_input_tokens_reported':1}
first_extract.save(update_fields=['end','usage'])
next_ordinal = run.regions.order_by('-ordinal').first().ordinal + 1
second_extract = run.regions.create(stage='extract', ordinal=next_ordinal, source=source, start=window_end, end=window_end * 2, completed_at=timezone.now())
third_extract = run.regions.create(stage='extract', ordinal=next_ordinal + 1, source=source, start=window_end * 2, end=len(source_text), completed_at=timezone.now())
run.state = 'complete'
run.report['coverage_status'] = 'reported_checked'
run.report['unresolved'] = ['The visit duration is unspecified.']
run.report['audit_scope'] = [
    {'extract_ordinal':first_extract.ordinal, 'audit':'selected', 'reasons':['partial_coverage']},
    {'extract_ordinal':second_extract.ordinal, 'audit':'reused', 'reasons':['distributed_source_sample']},
    {'extract_ordinal':third_extract.ordinal, 'audit':'not_selected', 'reasons':[]},
]
run.report['scope_history'] = [
    {'mode':'full', 'reason':'initial_or_broader_mapping', 'selected':28, 'total':28, 'affected_targets':0},
    {'mode':'incremental', 'reason':'localized_new_or_challenged_evidence', 'selected':4, 'total':28, 'affected_targets':2},
]
run.report['failed_attempts'] = [{'at':'2026-01-01T12:00:00+00:00', 'code':'interrupted_provider_stream', 'state':'paused', 'ordinal':0, 'stage':'extract', 'attempt':1}]
def feedback(trigger, resolution, action=None, question=''):
    entry = {'route':'P3→P1', 'trigger':trigger, 'resolution':resolution, 'requires_recheck':action == 'source_reread'}
    if action:
        entry.update(action=action, reread_question=question, reread_reading_ids=['visit'] if question else [], reread_reason='recoverable_evidence' if question else 'none')
    return entry
run.report['feedback'] = [
    feedback('Visit reference', 'Linked to the event.', 'resolved'),
    feedback('Rendition comparison', 'Compare the two mentions.', 'context_review'),
    feedback('Visit duration', 'Duration is unspecified.', 'author_clarification'),
    feedback('Visit motive', 'No motive appears in these sources.', 'outside_source'),
    feedback('Arrival wording', 'Check the adjoining sentence.', 'source_reread', 'Does the adjoining sentence name an arrival?'),
    feedback('Legacy reference', 'Matched the prior spelling.'),
]
run.report['feedback_requested'] = [feedback('Original wording', 'Inspect first passage.', 'source_reread', 'Does the first passage name Jo?')]
run.report['previous_candidate_feedback'] = [feedback('Prior placement', 'The earlier interpretation retained a separate placement.', 'context_review')]
run.report['remaining_context_requests'] = [{'reading_ids':['prior-reading-one','prior-reading-two'], 'reason':'The earlier relationship needs additional grounded context.'}]
def context_question(label, reason, workspace=False):
    return {'reading_ids':['internal-context-' + label], 'origin_reading_ids':['internal-context-origin-' + label],
            'workspace_ids':[saved_identity['id']] if workspace else [], 'reason':reason}
scheduled_question = context_question('scheduled', 'Compare ' + saved_identity['id'] + ' with internal-context-scheduled.', workspace=True)
supplied_question = context_question('supplied', 'The relationship remains uncertain after receiving both passages.')
repeated_question = context_question('repeated', 'A previous comparison did not settle the location.')
full_question = context_question('full', 'A wider mapping was requested for linked events.')
exhausted_question = context_question('exhausted', 'The wider mapping did not settle the chronology.')
historic_question = context_question('historic', 'The earlier analysis reached its targeted allowance.')
recovery_source_id = str(uuid4())
recovery_ordinal = 25
recovery_unselected = context_question('unselected', 'The independent arrival comparison remains outside this bounded recovery.')
recovery_held = [{'status':'recovery_unselected', 'request':recovery_unselected}]
historical_pending = context_question('historical-pending', 'The earlier duration comparison using internal-context-historical-pending still requires review.')
run.report['checkpoint_recovery'] = {'source_run_id':recovery_source_id, 'ordinal':recovery_ordinal,
    'checkpoint_digest':'a'*64, 'selected_reading_count':4, 'total_readings':28,
    'pending_request_digests':['b'*64,'c'*64], 'selected_request_digests':['b'*64], 'held_requests':recovery_held,
    'historical_context_requests':[{'status':'historical_review_required','request_digest':'d'*64,'request':historical_pending}],
    'bounded_context_only':True, 'additional_global_mapping_allowed':False, 'additional_source_reread_allowed':False}
run.report['recovery_global_mapping_requested'] = 'A global comparison was requested for ' + saved_identity['id'] + '.'
recovery_reread = feedback('Original internal-recovery-reread', 'The selected context did not address a distinct passage.', 'source_reread', 'Does that passage mention the arrival?')
recovery_reread['reread_reading_ids'] = ['internal-recovery-reread']
run.report['recovery_reread_held'] = [recovery_reread]
run.report['recovery_reconciliation_held'] = [
    {'status':'held', 'code':'checkpoint_merge_outside_scope', 'operation':'identity_merge',
     'request':{'from':'internal-held-merge-a','to':'internal-held-merge-b','reason':'Compare internal-held-merge-a with internal-held-merge-b.'},
     'frozen_keys':['internal-held-merge-a'],'reference_titles':{'internal-held-merge-a':'Marker 02','internal-held-merge-b':'Marker 03'}},
    {'status':'held','code':'checkpoint_link_outside_scope','operation':'additional_link',
     'request':{'from':'internal-held-link-a','link':{'target':'internal-held-link-unknown','relation':'related_to','role':'','qualifier':'Consider internal-held-link-unknown.'}},
     'frozen_keys':['internal-held-link-a'],'reference_titles':{'internal-held-link-a':'Marker 01'}},
    {'status':'held','code':'checkpoint_identity_collision','operation':'candidate',
     'request':{'key':'internal-held-collision','title':'Potential alternate identity','target':saved_identity['id'],'reason':'A competing update requires a separate decision.'},
     'reference_titles':{saved_identity['id']:'Existing saved identity'}},
    {'status':'held','code':'checkpoint_confirmation_outside_scope','operation':'confirmation',
     'request':{'target':saved_identity['id'],'kind':'person','reading_ids':['internal-held-confirmation-reading'],
                'reason':'The confirmation relies on internal-held-confirmation-reading.'},'reference_titles':{saved_identity['id']:'Existing saved identity'}},
]
run.report['context_followup_rounds'] = 2
run.report['context_followup_trace'] = [
    {'run_id':str(uuid4()), 'ordinal':42, 'decision':'held', 'metrics':{}, 'scheduled':[],
     'held':[{'status':'budget_exhausted', 'request':historic_question}]},
    {'run_id':recovery_source_id, 'ordinal':first_extract.ordinal, 'decision':'targeted', 'metrics':{'context_followup_duplicate_requests':1},
     'scheduled':[scheduled_question], 'held':[{'status':'already_supplied', 'request':supplied_question}]},
    {'run_id':recovery_source_id, 'ordinal':second_extract.ordinal, 'decision':'full', 'metrics':{},
     'scheduled':[full_question], 'held':[{'status':'repeated_request', 'request':repeated_question}]},
    {'run_id':recovery_source_id, 'ordinal':third_extract.ordinal, 'decision':'held', 'metrics':{}, 'scheduled':[],
     'held':[{'status':'full_mapping_exhausted', 'request':exhausted_question}]},
    {'run_id':str(run.pk), 'ordinal':recovery_ordinal + 1, 'decision':'recovery_selected', 'metrics':{},
     'scheduled':[scheduled_question], 'held':recovery_held},
]
run.report['remaining_context_requests'] += [supplied_question, repeated_question, exhausted_question, recovery_unselected]
run.report['saved_identity_consolidations'] = [
    {'from':'internal-combined-first', 'to':'internal-combined-second', 'target':saved_identity['id'], 'reason':'The details in internal-combined-first are compatible.', 'consolidated':True},
    {'from':'internal-held-first', 'to':'internal-held-second', 'target':saved_identity['id'], 'reason':'The incompatible alternatives require author review.', 'consolidated':False},
]
run.report['candidate_revisions'] = [
    {'target':'internal-revised-candidate', 'fields':['attributes','requires'], 'reason':'The meaning in internal-revision-reading was clarified.', 'reading_ids':['internal-revision-reading','internal-revision-reading-two']},
]
held_quote = 'Marker 02 is present.'
held_evidence = quote_anchors(source, 0, len(source_text), held_quote, 'supports')
held_target = 'internal-recovery-target'
held_reference = 'internal-recovery-link'
held_reading = 'internal-recovery-reading'
held_metrics = {'revision_groups_held':1, 'revision_groups_merged':0}
run.report['mapping_coverage_status'] = 'requires_review'
run.report['revision_recovery_metrics'] = held_metrics
run.report['revision_recovery'] = [{'run_id':str(run.pk), 'ordinal':first_extract.ordinal, 'limitations':[], 'metrics':held_metrics,
    'diagnostics':[{'status':'held', 'code':'revision_and_substantive_augmentation_overlap', 'prior_title':'Marker 02',
        'supplied_target':held_target, 'origin_reading_ids':[held_reading], 'evidence_ids':[held_evidence[0]['id']],
        'reasons':['Reconsider internal-recovery-target using internal-recovery-reading.', 'Preserve the independent addition.'],
        'revisions':[{'kind':'person', 'reason':'Reconsider internal-recovery-target using internal-recovery-reading.',
                      'changes':{'description':'Held alternate wording.', 'links':[{'relation':'related_to', 'target':held_reference, 'role':'','qualifier':''}], 'requires':[held_reference]}}],
        'augmentations':[{'target':held_target, 'kind':'person', 'reading_ids':[held_reading], 'evidence_ids':[held_evidence[0]['id']],
                          'reason':'Preserve the independent addition.', 'qualifiers':['Held separate qualification.']}],
        'reference_titles':{held_reference:'Marker 01'}, 'evidence':held_evidence}]}]
confirmation_quote = 'Marker 24 is present.'
run.report['existing_confirmations'] = [
    {'target':saved_identity['id'], 'kind':'person', 'reason':'The internal-confirmation-reading refers to the established identity.', 'reading_ids':['internal-confirmation-reading'],
     'evidence':quote_anchors(source, 0, len(source_text), confirmation_quote, 'supports')},
]
run.save(update_fields=['state','report'])
`)
  await page.goto('/authoring/')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('button', { name: new RegExp(sessionName) }).click()
  const titles = ['Visit', ...Array.from({ length: 24 }, (_, i) => `Marker ${String(i + 1).padStart(2, '0')}`), 'Visit scene']
  const cards = page.locator('article')
  const card = (title: string) => cards.filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const navigation = page.getByRole('navigation', { name: 'Proposal pages (top)' })
  const status = page.locator('#authoring-review-results')
  await expect(status).toHaveText('Showing 1–12 of 26 matching proposals')
  await expect(page.getByText('450 recorded tokens · 4 recorded provider calls · 120 reported cached input tokens')).toBeVisible()
  await expect(page.getByText(/reported reasoning tokens/)).toHaveCount(0)
  await expect(page.getByText('Independent audit scope · 1 selected · 1 reused · 1 not selected.', { exact: false })).toBeVisible()
  await expect(page.getByText('Source extent reviewed; unresolved questions or source limitations remain.')).toBeVisible()
  const recoveredCheckpoint = page.getByRole('region', { name: 'Recovered mapping checkpoint' })
  await expect(recoveredCheckpoint.getByRole('heading', { name: 'Recovered mapping checkpoint' })).toBeVisible()
  await expect(recoveredCheckpoint.getByText('Earlier analysis · Mapping checkpoint region 26')).toBeVisible()
  await expect(recoveredCheckpoint.getByText('Bounded context-only recovery · 4 of 28 readings selected')).toBeVisible()
  await expect(recoveredCheckpoint.getByText('1 of 2 pending context questions selected · 1 held outside this recovery')).toBeVisible()
  await recoveredCheckpoint.getByText('Earlier context questions requiring review (1)', { exact: true }).click()
  await expect(recoveredCheckpoint.getByText('These questions remain part of the earlier analysis record and require author review.')).toBeVisible()
  await expect(recoveredCheckpoint.getByText('The earlier duration comparison using referenced reading still requires review. · 1 referenced reading · 1 originating reading')).toBeVisible()
  await expect(recoveredCheckpoint.getByText('Additional full mapping request held for review')).toBeVisible()
  await expect(recoveredCheckpoint.getByText('A global comparison was requested for Existing saved identity.')).toBeVisible()
  await recoveredCheckpoint.getByText('Additional source reread requests held for review (1)', { exact: true }).click()
  await expect(recoveredCheckpoint.getByText('Reread question — Does that passage mention the arrival?', { exact: false })).toBeVisible()
  const heldReconciliation = recoveredCheckpoint.getByText('Reconciliation actions held for review (4)', { exact: true })
  await heldReconciliation.click()
  const reconciliation = heldReconciliation.locator('..')
  await expect(reconciliation.getByText('Identity merge · Merge extends beyond the selected recovery scope')).toBeVisible()
  await expect(reconciliation.getByText('Marker 02 · Marker 03', { exact: true })).toBeVisible()
  await expect(reconciliation.getByText('Compare Marker 02 with Marker 03.', { exact: true })).toBeVisible()
  await expect(reconciliation.getByText('Relationship · related to · Consider referenced identity.')).toBeVisible()
  await expect(reconciliation.getByText('Competing saved or Wiki identity', { exact: false })).toBeVisible()
  await expect(reconciliation.getByText('Potential alternate identity · Existing saved identity', { exact: true })).toBeVisible()
  await expect(reconciliation.getByText('Existing record reference · Supporting reading is outside the selected recovery scope')).toBeVisible()
  await expect(reconciliation.getByText('The confirmation relies on referenced reading.')).toBeVisible()
  await expect(recoveredCheckpoint.getByText(/internal-(recovery-reread|context-historical|held-)|[0-9a-f]{64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/i)).toHaveCount(0)
  await expect(recoveredCheckpoint.getByRole('button')).toHaveCount(0)
  await recoveredCheckpoint.screenshot({ path: info.outputPath('checkpoint-recovery-review.png') })
  await page.getByText('Coverage and interpretation checks', { exact: true }).click()
  await expect(page.getByText('Full mapping · 28 of 28 readings selected', { exact: false })).toBeVisible()
  await expect(page.getByText('Incremental mapping · 4 of 28 readings selected · 2 earlier candidates affected', { exact: false })).toBeVisible()
  const contextFollowup = page.getByText('Context follow-up · Recovered checkpoint · 1 held unresolved', { exact: true })
  await contextFollowup.click()
  const followup = contextFollowup.locator('..')
  await expect(followup.getByText('Supplying exact context or requesting it again does not establish a resolution.', { exact: false })).toBeVisible()
  const recoveryDecision = followup.getByText('Region 27 · Selected for bounded recovery · 1 scheduled · 1 held', { exact: true })
  await recoveryDecision.click()
  const selectedRecovery = recoveryDecision.locator('..')
  await expect(selectedRecovery.getByText('Outside the selected recovery scope', { exact: true })).toBeVisible()
  await expect(selectedRecovery.getByText('The independent arrival comparison remains outside this bounded recovery.', { exact: false })).toBeVisible()
  await expect(selectedRecovery.getByText('Compare Existing saved identity with referenced reading. · 1 referenced reading · 1 originating reading · 1 permitted workspace reference', { exact: true })).toBeVisible()
  const oldFollowup = followup.getByText('Earlier analysis context follow-up (4)', { exact: true })
  await oldFollowup.click()
  const historyFollowup = oldFollowup.locator('..')
  await historyFollowup.getByText(/Region \d+ · Targeted comparison scheduled · 1 scheduled · 1 held/).click()
  await expect(historyFollowup.getByText('Exact context was already supplied', { exact: true })).toBeVisible()
  await expect(historyFollowup.getByText('The relationship remains uncertain after receiving both passages.', { exact: false })).toBeVisible()
  await expect(historyFollowup.getByText('Repeated identical requests in this decision · 1')).toBeVisible()
  await historyFollowup.getByText(/Region \d+ · Full mapping requested · 1 scheduled · 1 held/).click()
  await expect(historyFollowup.getByText('Context was previously requested', { exact: true })).toBeVisible()
  await historyFollowup.locator(':scope > details > summary').filter({ hasText: /Region \d+ · Kept unresolved for review · 0 scheduled · 1 held/, hasNotText: 'Region 43' }).click()
  await expect(historyFollowup.getByText('Full mapping allowance reached', { exact: true })).toBeVisible()
  await historyFollowup.getByText('Region 43 · Kept unresolved for review · 0 scheduled · 1 held', { exact: true }).click()
  await expect(historyFollowup.getByText('Targeted follow-up allowance reached', { exact: true })).toBeVisible()
  await expect(followup.getByRole('button')).toHaveCount(0)
  await expect(followup.getByText(/internal-context-|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/i)).toHaveCount(0)
  await page.getByText('Failed analysis attempts (1)', { exact: true }).click()
  await expect(page.getByText('extract · Region 1 · Attempt 1 · interrupted provider stream · paused', { exact: false })).toBeVisible()
  await page.getByText('Saved identity updates · 1 combined · 1 held separately', { exact: true }).click()
  await expect(page.getByText('Existing saved identity · Combined candidates for review — The details in earlier candidate are compatible.', { exact: false })).toBeVisible()
  await expect(page.getByText('Existing saved identity · Held separately for review — The incompatible alternatives require author review.', { exact: false })).toBeVisible()
  await page.getByText('Candidate revisions (1)', { exact: true }).click()
  await expect(page.getByText('Candidate · Changed fields — attributes, prerequisites · 2 supporting readings · The meaning in referenced reading was clarified.', { exact: false })).toBeVisible()
  await expect(page.getByText(/internal-(combined|held|revised|revision)/)).toHaveCount(0)
  await expect(page.getByRole('alert').filter({ hasText: 'proposed revisions were held for review' })).toBeVisible()
  const recovery = page.getByText('Revision recovery · 0 combined · 1 held for review', { exact: true })
  await recovery.click()
  await expect(page.getByText('Held revisions and additions remain unapplied.', { exact: false })).toBeVisible()
  const held = page.getByText('Held revision — Marker 02', { exact: true })
  await held.click()
  const heldGroup = held.locator('..')
  await expect(heldGroup.getByText('Overlapping revision and substantive addition', { exact: true })).toBeVisible()
  await expect(heldGroup.getByText('Reconsider Marker 02 using referenced reading.', { exact: true })).toBeVisible()
  await expect(heldGroup.getByText('Held alternate wording.', { exact: true })).toBeVisible()
  await expect(heldGroup.getByText('Marker 01', { exact: true })).toHaveCount(2)
  await expect(heldGroup.getByText('Held separate qualification.', { exact: true })).toBeVisible()
  await expect(heldGroup.getByRole('button')).toHaveCount(0)
  await heldGroup.getByText('Evidence (1)', { exact: true }).click()
  await expect(heldGroup.getByText('Review fixture', { exact: true })).toBeVisible()
  await expect(heldGroup.getByText('Marker 02 is present.', { exact: true })).toBeVisible()
  await expect(heldGroup.getByRole('link', { name: 'Open original passage' })).toHaveAttribute('href', /\?session=[^&]+&source=[^&]+&start=\d+&end=\d+/)
  await expect(heldGroup.getByText(/internal-recovery-/)).toHaveCount(0)
  await heldGroup.screenshot({ path: info.outputPath('held-revision-review.png') })
  await expect(card('Marker 02')).toContainText('Marker 02 is present.')
  await expect(card('Marker 02')).not.toContainText('Held alternate wording.')
  const confirmationSummary = page.getByText('Existing record references (1)', { exact: true })
  const confirmations = confirmationSummary.locator('..')
  await confirmationSummary.click()
  await expect(confirmations.getByText('Existing saved identity · person', { exact: false })).toBeVisible()
  await expect(confirmations.getByText('The referenced reading refers to the established identity.')).toBeVisible()
  await confirmations.getByText('Evidence (1)', { exact: true }).click()
  await expect(confirmations.getByText('Review fixture', { exact: true })).toBeVisible()
  await expect(confirmations.getByText('Marker 24 is present.', { exact: true })).toBeVisible()
  await expect(confirmations.getByRole('link', { name: 'Open original passage' })).toBeVisible()
  await expect(confirmations.getByText(/internal-confirmation-reading/)).toHaveCount(0)
  await page.getByText('Independent audit windows', { exact: true }).click()
  await expect(page.getByText('selected · partial coverage', { exact: false })).toBeVisible()
  await expect(page.getByText('reused · distributed source sample', { exact: false })).toBeVisible()
  await expect(page.getByText('The earlier relationship needs additional grounded context. · 2 referenced readings')).toBeVisible()
  await expect(page.getByText('prior-reading-one', { exact: false })).toHaveCount(0)
  await page.getByText('Prior candidate feedback', { exact: true }).click()
  await expect(page.getByText('Prior placement — The earlier interpretation retained a separate placement. · Context review', { exact: false })).toBeVisible()
  await expect(page.getByText('The visit duration is unspecified.')).toBeVisible()
  await expect(page.getByText('Visit reference — Linked to the event. · Resolved during interpretation', { exact: false })).toBeVisible()
  await expect(page.getByText('Rendition comparison — Compare the two mentions. · Context review', { exact: false })).toBeVisible()
  await expect(page.getByText('Visit duration — Duration is unspecified. · Author clarification needed', { exact: false })).toBeVisible()
  await expect(page.getByText('Visit motive — No motive appears in these sources. · Evidence outside selected sources', { exact: false })).toBeVisible()
  await expect(page.getByText('Arrival wording — Check the adjoining sentence. · Source reread requested · Reread question — Does the adjoining sentence name an arrival?', { exact: false })).toBeVisible()
  await expect(page.getByText('Legacy reference — Matched the prior spelling. · Resolved during interpretation', { exact: false })).toBeVisible()
  await expect(page.getByText('Resolved during interpretation', { exact: false })).toHaveCount(2)
  await page.getByText('Source reread requests during analysis', { exact: true }).click()
  await expect(page.getByText('Reread question — Does the first passage name Jo?', { exact: false })).toBeVisible()
  const acrossPages: string[] = []
  for (let p = 1; p <= 3; p++) {
    await navigation.getByLabel('Page').selectOption(String(p))
    await expect(status).toHaveText(`Showing ${(p - 1) * 12 + 1}–${Math.min(p * 12, 26)} of 26 matching proposals`)
    await expect(cards).toHaveCount(p === 3 ? 2 : 12)
    await expect(cards.getByText('Evidence (1)', { exact: true })).toHaveCount(p === 3 ? 2 : 12)
    acrossPages.push(...await cards.getByRole('heading', { level: 3 }).allTextContents())
  }
  expect(acrossPages).toEqual(titles)
  const scene = card('Visit scene')
  await expect(scene).toContainText('depicts → Visit')
  await scene.getByText('Evidence (1)', { exact: true }).click()
  await expect(scene).toContainText('A scene depicts the visit.')
  await expect(scene.getByRole('link', { name: 'Open original passage' })).toBeVisible()
  await scene.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByLabel('Include Visit scene in this save')).toBeChecked()
  await navigation.getByLabel('Page').selectOption('1')
  await card('Visit').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByLabel('Include Visit in this save')).toBeChecked()
  await card('Marker 01').getByRole('button', { name: 'Accept', exact: true }).click()
  const excluded = page.getByLabel('Include Marker 01 in this save')
  await expect(excluded).toBeChecked()
  await excluded.uncheck()
  const decision = page.getByRole('combobox', { name: 'Decision', exact: true })
  const kind = page.getByRole('combobox', { name: 'Proposal kind', exact: true })
  const risk = page.getByRole('combobox', { name: 'Review requirement', exact: true })
  await expect(decision.getByRole('option', { name: 'Accepted (3)', exact: true })).toHaveCount(1)
  await decision.selectOption('excluded')
  await expect(cards.getByRole('heading', { level: 3 })).toHaveText(['Marker 01'])
  await expect(excluded).not.toBeChecked()
  await decision.selectOption('pending')
  await kind.selectOption('person')
  await risk.selectOption('individual')
  await expect(cards.getByRole('heading', { level: 3 })).toHaveText(['Marker 02'])
  await risk.selectOption('polarity')
  await expect(card('Marker 02').getByRole('button', { name: 'Accept', exact: true })).toBeDisabled()
  await page.getByLabel('Find proposals').fill('no matching marker here')
  await expect(status).toHaveText('No proposals match these filters.')
  await page.getByRole('button', { name: 'Clear filters' }).click()
  await expect(status).toHaveText('Showing 1–12 of 26 matching proposals')
  await decision.selectOption('included')
  await expect(cards.getByRole('heading', { level: 3 })).toHaveText(['Visit', 'Visit scene'])
  await expect(page.getByText('2 approved for this save across all pages.', { exact: false })).toBeVisible()
  await page.screenshot({ path: info.outputPath('paged-selection.png'), fullPage: true })
  await page.getByRole('button', { name: 'Save approved changes' }).click()
  await expect(page.getByText('2 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(cards.getByRole('heading', { level: 3 })).toHaveText(['Visit', 'Existing saved identity', 'Visit scene'])
  await expect(card('Visit scene')).toContainText('depicts → Visit')
  await card('Visit').getByText('Evidence (1)', { exact: true }).click()
  await expect(card('Visit')).toContainText('Ada visits Jo.')
})

test('reopens prior authoring material disconnected, inspects original passage and makes a manual draft', async ({ page }) => {
  const sessionName = process.env.CGS_E2E_AUTHORING_REOPEN_SESSION
  test.skip(!apiContainer || !sessionName, 'Provide a saved synthetic session from before a service restart.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  syntheticFixture(`from cgs.authoring.models import AuthoringConnection
AuthoringConnection.objects.filter(subject='synthetic-e2e-fixture').update(enabled=False,plan_enabled=False,spending_confirmed=False,catalog=[])
`)
  await page.goto('/authoring/')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('button', { name: new RegExp(sessionName!) }).click()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  const revised = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Revised visit', exact: true }) })
  await expect(revised).toContainText('revision 2')
  await expect(page.getByText('Connection inactive')).toBeVisible()
  await revised.getByText('Evidence (', { exact: false }).click()
  await revised.getByRole('link', { name: 'Open original passage' }).click()
  await expect(page.getByRole('heading', { name: sessionName!, exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('mark#source-passage')).toHaveText('Ada visits Jo.', { timeout: 30_000 })
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await page.getByText('Add material manually', { exact: true }).click()
  const form = page.getByText('Add material manually', { exact: true }).locator('xpath=..').locator('form')
  const title = 'Disconnected manual note ' + crypto.randomUUID().slice(0, 8)
  await form.getByRole('textbox', { name: 'Title', exact: true }).fill(title)
  await form.getByRole('textbox', { name: 'Description', exact: true }).fill('Author-supplied material created after restarting.')
  await form.getByText('Structured attributes (0)', { exact: true }).click()
  await form.getByRole('button', { name: 'Add attribute', exact: true }).click()
  await form.getByRole('textbox', { name: 'Property or predicate' }).fill('Capacity')
  await form.getByRole('combobox', { name: 'Value type', exact: true }).selectOption('decimal')
  await form.getByRole('textbox', { name: 'Value', exact: true }).fill('0')
  await form.getByRole('textbox', { name: 'Unit', exact: true }).fill('kg')
  await form.getByRole('combobox', { name: 'Polarity', exact: true }).selectOption('affirmed')
  await form.getByRole('combobox', { name: 'Attribute commitment', exact: true }).selectOption('asserted')
  const manualKeys = await dropFirstCommittedMutation(page, '**/api/v1/authoring/workspaces/*/records', 201)
  const interrupted = page.getByRole('alert').filter({ hasText: 'CGS could not complete this action.' })
  await form.getByRole('button', { name: 'Create draft record' }).click()
  await expect(interrupted).toBeVisible()
  await form.getByRole('button', { name: 'Create draft record' }).click()
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible({ timeout: 30_000 })
  expect(manualKeys).toHaveLength(2)
  expect(manualKeys[0]).toBe(manualKeys[1])
  await expect(interrupted).toHaveCount(0)
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })).toContainText('Capacity · 0 kg · stated value affirmed · asserted')
  await page.getByLabel('Find saved material').fill('capacity')
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  await expect(revised).toHaveCount(0)
})
