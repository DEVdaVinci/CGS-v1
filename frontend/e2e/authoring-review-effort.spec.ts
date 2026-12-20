import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'

const apiContainer = process.env.CGS_E2E_AUTHORING_API

test('navigates review sets and exact save prerequisites, corrects with clarification, and selectively saves linked records', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for the disposable authoring fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  if (apiContainer !== 'cgs-authoring-test-api-1') throw new Error('Use the dedicated authoring test stack.')
  const running = execFileSync('docker', ['inspect', 'cgs-authoring-test-authoring-worker-1', '--format', '{{.State.Running}}'], { encoding: 'utf8' }).trim()
  if (running !== 'false') throw new Error('Stop the disposable provider worker.')
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const originalQuote = 'A scene depicts the visit.'
  const correction = 'The scene depicts Ada visiting Jo.'
  const clarification = 'The visit is Ada visiting Jo; the scene depicts it.'
  const output = execFileSync('docker', ['exec', '-i', apiContainer, 'python', 'manage.py', 'shell'], {
    encoding: 'utf8', timeout: 60_000, windowsHide: true,
    input: `import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringProposal, AuthoringRun, AuthoringSource
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world
owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-review-effort', defaults=dict(client_id='synthetic-review-effort', label='Offline review model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Review effort world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path,payload,expected):
    response = client.post('/api/v1/authoring' + path,payload,format='json',HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, response.status_code
    return response.data
session=post('/sessions',{'title':'Review effort ${suffix}','world_id':world['world']['id']},201)
path='/sessions/'+session['id']
text='Ada visits Jo. ${originalQuote} A separate bell rings.'
source=post(path+'/sources',{'label':'Visit evidence','kind':'transcript','text':text},201)
run_id=post(path+'/runs',{'connection_id':str(connection.pk),'model':'test-model','method':'direct','source_ids':[source['id']],'allow_provider':True,'synthesis_transport':'standard'},202)['run_id']
run=AuthoringRun.objects.get(pk=run_id)
source=AuthoringSource.objects.get(pk=source['id'])
def proposal(title,kind,quote,group='',links=None,dependencies=None):
    payload=content(title,kind=kind)
    payload.pop('kind')
    payload['description']=quote
    payload['links']=links or []
    return AuthoringProposal.objects.create(run=run,kind=kind,payload=payload,original=payload,
        evidence=quote_anchors(source,0,len(text),quote,'supports'),group=group,dependencies=dependencies or [])
event=proposal('Visit','event','Ada visits Jo.')
scene=proposal('Visit scene','scene','${originalQuote}',group='scene review',links=[{'relation':'depicts','target':str(event.record_id),'role':'','qualifier':''}],dependencies=[str(event.record_id)])
bell=proposal('Separate bell','event','A separate bell rings.')
run.regions.update(completed_at=timezone.now())
run.state='complete'
run.save(update_fields=['state'])
print(json.dumps({'session':str(session['id']),'run':str(run.pk),'scene':str(scene.pk),'event':str(event.pk),'bell':str(bell.pk)}))
`,
  })
  const ids = JSON.parse(output.trim().split(/\r?\n/).at(-1)!) as { session: string; run: string; scene: string; event: string; bell: string }
  const sessionPath = `/api/v1/authoring/sessions/${ids.session}`
  const path = sessionPath + '/runs/' + ids.run
  type Row = { id: string; record_id: string; decision: string; original: unknown; evidence: { source_id?: string; purpose?: string; quote?: string }[] }
  async function snapshot(): Promise<Row[]> {
    const response = await page.request.get(path)
    expect(response.ok()).toBeTruthy()
    return (await response.json()).proposals
  }
  const card = (title: string) => page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const scene = card('Visit scene')
  const event = card('Visit')
  const bell = card('Separate bell')
  const selectedPanel = page.getByRole('region', { name: 'Inspect selected save requirements' })
  const groupPanel = page.getByRole('region', { name: "Inspect this set's save requirements" })
  const group = page.getByRole('combobox', { name: 'Review set' })
  await page.goto(`/authoring/?session=${ids.session}&run=${ids.run}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: '3 proposals · 0 selected' })).toBeVisible()
  const before = await snapshot()
  const sceneBefore = before.find(row => row.id === ids.scene)!
  await expect(group.getByRole('option')).toHaveCount(4)
  await group.focus()
  await page.keyboard.press('Home')
  await page.keyboard.press('ArrowDown')
  await expect(group).toBeFocused()
  await expect(group).toHaveValue('joint:scene review')
  await expect(scene).toBeVisible()
  await expect(event).toHaveCount(0)
  await expect(bell).toHaveCount(0)
  const inspectGroup = groupPanel.getByRole('button', { name: "Inspect this set's save requirements" })
  const groupResponse = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === path + '/save-dependencies')
  await inspectGroup.focus()
  await page.keyboard.press('Enter')
  const closure = await groupResponse
  expect(closure.ok()).toBeTruthy()
  expect(closure.request().postDataJSON()).toEqual({ proposal_ids: [ids.scene] })
  expect(await closure.json()).toMatchObject({ selected_count: 1, closure_count: 2, additional_count: 1,
    additional: [expect.objectContaining({ id: ids.event, decision: 'pending' })] })
  await expect(groupPanel).toContainText('2 proposals in the required save set')
  await groupPanel.getByText('Additional required proposals (1)', { exact: true }).click()
  await groupPanel.getByRole('button', { name: 'Review Visit', exact: true }).first().click()
  await expect(event).toBeFocused()
  await page.getByRole('button', { name: 'Show all proposals', exact: true }).click()
  expect(await snapshot()).toEqual(before)
  await expect(scene).toBeVisible()
  await expect(bell).toBeVisible()
  await scene.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('heading', { name: '3 proposals · 1 selected' })).toBeVisible()
  await selectedPanel.getByRole('button', { name: 'Inspect selected save requirements' }).click()
  await expect(selectedPanel).toContainText('2 proposals in the required save set')
  await page.getByLabel('Include Visit scene in this save').uncheck()
  await expect(selectedPanel).toHaveCount(0)
  await page.getByLabel('Include Visit scene in this save').check()
  await selectedPanel.getByRole('button', { name: 'Inspect selected save requirements' }).click()
  await expect(selectedPanel).toContainText('2 proposals in the required save set')
  await scene.getByRole('button', { name: 'Edit proposal' }).click()
  await scene.getByRole('textbox', { name: 'Description', exact: true }).fill(correction)
  await scene.getByLabel('Author clarification (optional)').fill(clarification)
  await scene.getByRole('button', { name: 'Apply correction for review' }).click()
  await expect(scene.locator('.authoring-status')).toHaveText('pending')
  await expect(selectedPanel).toHaveCount(0)
  await expect(scene.locator('p.authoring-prose')).toHaveText(correction)
  const after = await snapshot()
  const revised = after.find(row => row.id === ids.scene)!
  expect(revised.decision).toBe('pending')
  expect(revised.original).toEqual(sceneBefore.original)
  expect(revised.evidence.filter(anchor => anchor.source_id)).toEqual(sceneBefore.evidence)
  expect(revised.evidence).toContainEqual(expect.objectContaining({ purpose: 'author_clarification', quote: clarification }))
  expect(after.find(row => row.id === ids.event)).toEqual(before.find(row => row.id === ids.event))
  expect(after.find(row => row.id === ids.bell)).toEqual(before.find(row => row.id === ids.bell))
  await scene.locator('summary').filter({ hasText: /^Evidence \(/ }).click()
  await expect(scene.locator('blockquote').getByText(originalQuote, { exact: true })).toBeVisible()
  await expect(scene.locator('blockquote').getByText(clarification, { exact: true })).toBeVisible()
  await event.getByRole('button', { name: 'Accept', exact: true }).click()
  await scene.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('heading', { name: '3 proposals · 2 selected' })).toBeVisible()
  await selectedPanel.getByRole('button', { name: 'Inspect selected save requirements' }).click()
  await expect(selectedPanel).toContainText('2 proposals in the required save set')
  await expect(selectedPanel).toContainText('0 additional')
  await page.getByRole('button', { name: 'Save approved changes' }).click()
  await expect(page.getByText('2 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(scene).toContainText('depicts → Visit')
  await expect(scene.locator('p.authoring-prose')).toHaveText(correction)
  await expect(bell).toHaveCount(0)
  const detail = await page.request.get(sessionPath)
  expect(detail.ok()).toBeTruthy()
  const records = (await detail.json()).records
  expect(records).toHaveLength(2)
  expect(records.find((record: { id: string }) => record.id === revised.record_id)).toMatchObject({
    canonical_id: null, payload: { description: correction }, evidence: expect.arrayContaining([expect.objectContaining({ quote: clarification })]),
  })
  expect((await snapshot()).find(row => row.id === ids.bell)).toEqual(before.find(row => row.id === ids.bell))
})
