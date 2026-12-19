import { execFileSync } from 'node:child_process'
import { expect as baseExpect, test } from '@playwright/test'

const expect = baseExpect.configure({ timeout: 25000 })

const apiContainer = process.env.CGS_E2E_AUTHORING_API

function syntheticFixture(code: string) {
  if (apiContainer !== 'cgs-authoring-test-api-1') throw new Error('Use the dedicated authoring test stack.')
  const workerRunning = execFileSync('docker', ['inspect', 'cgs-authoring-test-authoring-worker-1', '--format', '{{.State.Running}}'], { encoding: 'utf8' }).trim()
  if (workerRunning !== 'false') throw new Error('Stop the disposable provider worker before creating the graph fixture.')
  return execFileSync('docker', ['exec', '-i', apiContainer, 'python', 'manage.py', 'shell'], {
    input: code, encoding: 'utf8', timeout: 60_000, windowsHide: true,
  })
}

test('reviews exact graph issues, creates an evidenced placement, repairs relationships and reopens the saved draft', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for the disposable graph repair fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const firstQuote = 'The lantern bearer is shown during the visit.'
  const secondQuote = 'The outline places the visit after the introduction.'
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringProposal, AuthoringRun, AuthoringSource
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world

owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-fixture', defaults=dict(client_id='synthetic', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Graph repair world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    result = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert result.status_code == expected, f'Graph fixture request returned HTTP {result.status_code}, expected {expected}'
    return result.data
def link(relation, target):
    return {'relation':relation,'target':str(target),'role':'','qualifier':''}
def timing(domain, exact):
    return {'domain':domain,'description':'','lower':None,'upper':None,'exact':exact}
session = post('/sessions', {'title':'Graph repair ${suffix}','world_id':world['world']['id']}, 201)
session_path = '/sessions/' + session['id']
workspace_path = '/workspaces/' + session['workspace_id']
event_payload = content('Earlier world event', kind='event')
event_payload.pop('kind')
event_payload['time'] = timing('world', 1)
event = post(workspace_path + '/records', {'kind':'event','payload':event_payload,'expected_revision':0}, 201)['record']
scene_payload = content('Existing opening scene', kind='scene')
scene_payload.pop('kind')
scene_payload['time'] = timing('presentation', 0)
scene_payload['links'] = [link('depicts',event['id'])]
post(workspace_path + '/records', {'kind':'scene','payload':scene_payload,'expected_revision':1}, 201)
text = '${firstQuote} ${secondQuote} A witness depends on the lantern bearer. A separate bell rings.'
source_id = post(session_path + '/sources', {'label':'Graph repair source','kind':'transcript','text':text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(session_path + '/runs', {'connection_id':str(connection.pk),'model':'test-model','method':'direct','source_ids':[source_id],'allow_provider':True,'synthesis_transport':'standard'}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
def proposal(title, kind, quote, *, links=None, dependencies=None, time=None):
    payload = content(title, kind=kind)
    payload.pop('kind')
    payload['description'] = quote
    payload['links'] = links or []
    if time is not None:
        payload['time'] = time
    return AuthoringProposal.objects.create(run=run, kind=kind, payload=payload, original=payload,
        dependencies=dependencies or [], evidence=quote_anchors(source,0,len(text),quote,'supports'))
bearer = proposal('Lantern bearer','person','${firstQuote}',links=[link('depicts',event['id'])])
arc = proposal('Visit arc','arc','${secondQuote}',links=[link('before',event['id'])],time=timing('presentation',1))
proposal('Witness','person','A witness depends on the lantern bearer.',links=[link('related_to',bearer.record_id)],dependencies=[str(bearer.record_id)])
proposal('Separate bell','event','A separate bell rings.')
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.report['coverage_status'] = 'reported_checked'
run.save(update_fields=['state','report'])
print(json.dumps({'session':session['id'],'run':str(run.pk),'event':event['id'],'bearer':str(bearer.pk),'arc':str(arc.pk),
    'bearer_evidence':bearer.evidence[0]['id'],'arc_evidence':arc.evidence[0]['id']}))
`)
  const fixtureIds = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as {
    session: string; run: string; event: string; bearer: string; arc: string; bearer_evidence: string; arc_evidence: string
  }
  const runPath = `/api/v1/authoring/sessions/${fixtureIds.session}/runs/${fixtureIds.run}`
  let checks = 0
  await page.route(`**${runPath}/graph-repair`, async route => { checks++; await route.continue() })
  await page.goto(`/authoring/?session=${fixtureIds.session}&run=${fixtureIds.run}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  const loadedRun = page.waitForResponse(response => response.url().endsWith(runPath) && response.ok(), { timeout: 60000 })
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await loadedRun
  const panel = page.getByRole('region', { name: 'Relationship structure review' })
  const count = (roots: number, held: number, admissible: number) => panel.getByText(`${roots} root issues · ${held} held proposals · ${admissible} structurally admissible proposals`, { exact: true })
  const card = (title: string) => page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const showAll = page.getByRole('button', { name: 'Show all proposals', exact: true })
  await expect(panel.getByRole('button', { name: 'Check relationship structure', exact: true })).toBeVisible()
  expect(checks).toBe(0)
  const previewResponse = page.waitForResponse(response => response.url().endsWith(runPath + '/graph-repair') && response.ok())
  await panel.getByRole('button', { name: 'Check relationship structure', exact: true }).click()
  const snapshot = await (await previewResponse).json()
  expect(snapshot).toMatchObject({ candidate_count: 4, existing_count: 2, root_count: 2, held_count: 3, admissible_count: 1 })
  await expect(count(2, 3, 1)).toBeVisible()
  await expect(panel.getByText(/analysis result and still require normal author review/)).toBeVisible()
  await panel.screenshot({ path: info.outputPath('graph-root-issues.png') })
  await page.waitForResponse(response => response.url().endsWith(runPath) && response.request().method() === 'GET')
  await page.waitForResponse(response => response.url().endsWith(runPath) && response.request().method() === 'GET')
  expect(checks).toBe(1)

  const bearerRoot = panel.getByRole('group', { name: 'Root issue — Lantern bearer — depicts' })
  const arcRoot = panel.getByRole('group', { name: 'Root issue — Visit arc — before' })
  await expect(bearerRoot.getByText('This kind of record cannot depict or reveal another record')).toBeVisible()
  await expect(arcRoot.getByText('This ordering mixes world time with presentation order')).toBeVisible()
  await expect(arcRoot.getByText(/Earlier world event · event · World time/)).toBeVisible()
  await panel.getByText('Dependent or other held proposals (1)', { exact: true }).click()
  await expect(panel.getByText(/Witness · A linked proposal is held for review/)).toBeVisible()
  await bearerRoot.getByRole('button', { name: 'Review proposal', exact: true }).click()
  await expect(card('Lantern bearer')).toBeFocused()
  await showAll.click()
  await bearerRoot.getByText('Original evidence (1)', { exact: true }).click()
  await arcRoot.getByText('Original evidence (1)', { exact: true }).click()
  await expect(bearerRoot.getByText(firstQuote, { exact: true })).toBeVisible()
  await expect(arcRoot.getByText(secondQuote, { exact: true })).toBeVisible()
  await expect(bearerRoot.getByRole('link', { name: 'Open original passage' })).toHaveAttribute('href', /source=.*&start=0&end=\d+/)
  await bearerRoot.getByRole('checkbox', { name: /Use supporting evidence for Lantern bearer/ }).check()
  await arcRoot.getByRole('checkbox', { name: /Use supporting evidence for Visit arc/ }).check()
  await expect(panel.getByText('2 exact anchors selected as support.')).toBeVisible()
  await panel.getByRole('button', { name: 'Add supporting proposal', exact: true }).click()

  const supporting = page.getByRole('region', { name: 'Supporting proposal' })
  const placementTitle = 'Lantern presentation placement'
  await expect(supporting).toBeFocused()
  await expect(supporting.getByRole('combobox', { name: 'Material kind' })).toHaveValue('placement')
  await supporting.getByRole('textbox', { name: 'Title', exact: true }).fill(placementTitle)
  await supporting.getByRole('textbox', { name: 'Description', exact: true }).fill('The outline places this depiction of the earlier visit after the introduction.')
  await supporting.getByRole('combobox', { name: 'Time / order', exact: true }).selectOption('presentation')
  await supporting.getByRole('spinbutton', { name: 'exact', exact: true }).fill('2')
  await supporting.getByRole('button', { name: 'Add link', exact: true }).click()
  await supporting.getByRole('combobox', { name: 'Relationship', exact: true }).selectOption('depicts')
  await supporting.getByRole('combobox', { name: 'Target', exact: true }).selectOption({ label: 'Earlier world event' })
  const creation = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith(runPath + '/repair-proposals'))
  await supporting.getByRole('button', { name: 'Create supporting proposal', exact: true }).click()
  const request = (await creation).postDataJSON()
  expect(request).toMatchObject({ snapshot_token: snapshot.snapshot_token, kind: 'placement', support: [
    { proposal_id: fixtureIds.bearer, review_revision: 0, evidence_ids: [fixtureIds.bearer_evidence] },
    { proposal_id: fixtureIds.arc, review_revision: 0, evidence_ids: [fixtureIds.arc_evidence] },
  ] })
  await expect(card(placementTitle).getByText('Author-created supporting proposal', { exact: false })).toBeVisible()
  await expect(card(placementTitle)).toBeFocused()
  await expect(count(2, 3, 2)).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Add supporting proposal' })).toBeDisabled()
  await showAll.click()

  await bearerRoot.getByRole('button', { name: 'Review proposal', exact: true }).click()
  const bearerCard = card('Lantern bearer')
  await expect(bearerCard).toBeFocused()
  await bearerCard.getByRole('button', { name: 'Edit proposal', exact: true }).click()
  await bearerCard.getByRole('combobox', { name: 'Relationship', exact: true }).selectOption('related_to')
  await bearerCard.getByRole('combobox', { name: 'Target', exact: true }).selectOption({ label: placementTitle })
  await bearerCard.getByRole('button', { name: 'Apply correction for review', exact: true }).click()
  await expect(count(1, 1, 4)).toBeVisible()
  await showAll.click()
  await arcRoot.getByRole('button', { name: 'Review proposal', exact: true }).click()
  const arcCard = card('Visit arc')
  await expect(arcCard).toBeFocused()
  await arcCard.getByRole('button', { name: 'Edit proposal', exact: true }).click()
  await arcCard.getByRole('combobox', { name: 'Target', exact: true }).selectOption({ label: placementTitle })
  await arcCard.getByRole('button', { name: 'Apply correction for review', exact: true }).click()
  await expect(count(0, 0, 5)).toBeVisible()
  await showAll.click()
  await expect(page.getByRole('heading', { name: '5 proposals · 0 selected' })).toBeVisible()
  await panel.getByRole('button', { name: 'Recheck relationship structure', exact: true }).click()
  await expect(count(0, 0, 5)).toBeVisible()
  await panel.screenshot({ path: info.outputPath('graph-repaired-preview.png') })

  for (const title of ['Lantern bearer', 'Visit arc', 'Witness', 'Separate bell', placementTitle]) {
    await card(title).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(page.getByLabel(`Include ${title} in this save`, { exact: true })).toBeChecked()
  }
  await expect(page.getByRole('heading', { name: '5 proposals · 5 selected' })).toBeVisible()
  await page.getByRole('button', { name: 'Save approved changes', exact: true }).click()
  await expect(page.getByText('5 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(card('Lantern bearer')).toContainText(`related_to → ${placementTitle}`)
  await expect(card('Visit arc')).toContainText(`before → ${placementTitle}`)
  const placement = card(placementTitle)
  await expect(placement).toContainText('depicts → Earlier world event')
  await placement.locator('summary').filter({ hasText: /^Evidence \(/ }).click()
  await expect(placement.locator('blockquote').getByText(firstQuote, { exact: true })).toBeVisible()
  await expect(placement.locator('blockquote').getByText(secondQuote, { exact: true })).toBeVisible()
  await placement.screenshot({ path: info.outputPath('graph-repair-saved-placement.png') })
})
