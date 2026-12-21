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

test('scoped global reuse is an explicit packed option and changes reset consent', async ({ page }) => {
  test.skip(!apiContainer, 'Requires the disposable authoring fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import grounded_region, canonical
from cgs.authoring.incremental import reading_basis
from cgs.authoring.models import AuthoringConnection, AuthoringRun
from cgs.authoring.test_contracts import content
owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-scoped-global', defaults=dict(client_id='synthetic-scoped-global', label='Scoped global fixture', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Scoped global model'}]))
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, (response.status_code, response.data)
    return response.data
session = post('/sessions', {'title':'Scoped global reuse ${suffix}'}, 201)
path = '/sessions/' + session['id']
quote = 'The bell rings once.'
source_id = post(path + '/sources', {'label':'Bell recording','kind':'transcript','text':quote}, 201)['id']
options = {'model':'test-model','method':'selective','source_ids':[source_id],'include_workspace':True,'include_wiki':False,
           'synthesis_transport':'packed','experimental_optimizations':True,'parallel_workers':2}
preview = post(path + '/analysis-preflight', options, 200)
run_id = post(path + '/runs', {**options,'connection_id':str(connection.pk),'allow_provider':True,'token_budget':100000,'preflight_token':preview['token']}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
region = run.regions.get(stage='extract')
row = {'key':'bell',**content('Clock bell',kind='event'),'description':quote,'evidence':[{'quote':quote,'relation':'supports'}]}
region.result = grounded_region(region, canonical({'readings':[row],'coverage':'checked','unresolved':[],'limits':[]}))
region.completed_at = timezone.now()
region.save(update_fields=['result','completed_at'])
readings = region.result['readings']
read = readings[0]
record = {**content('Clock bell',kind='event'),'key':'bell','description':quote,'reading_ids':[read['key']],
          'evidence_ids':[a['id'] for a in read['evidence']],'operation':'create','target':'','group':'','requires':[],'canonical_ref':''}
checkpoint = {'records':[record],'feedback':[],'unresolved':[],'limitations':[],'reading_ids':[read['key']],
              'reading_basis':reading_basis(readings),'confirmations':[]}
run.regions.create(stage='reconcile',ordinal=20,result={'candidate_checkpoint':checkpoint},completed_at=timezone.now())
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.save(update_fields=['state'])
print(json.dumps({'session':session['id'],'run':str(run.pk)}))
`)
  const ids = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; run: string }
  const path = '/api/v1/authoring/sessions/' + ids.session
  let submitted = 0
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith(path + '/runs')) submitted++
  })
  await page.goto('/authoring/?session=' + ids.session)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('tab', { name: 'Sources & analysis' }).click()
  const panel = page.getByRole('region', { name: 'Before analysis' })
  const reuse = page.getByLabel('Reuse completed readings')
  const scoped = page.getByLabel('Use experimental scoped global review for reused interpretation.')
  const consent = page.getByLabel('Send the selected sources and context')
  await page.getByLabel('Connected account').selectOption({ label: 'Scoped global fixture' })
  await page.getByRole('combobox', { name: 'Model', exact: true }).selectOption('test-model')
  await expect(scoped).toHaveCount(0)
  await page.getByLabel('Synthesis transport').selectOption('packed')
  await page.getByLabel('Approve experimental packed transport for this analysis.').check()
  await page.getByLabel('Use experimental interpretation optimizations for this analysis.').check()
  await page.getByLabel('Token budget (required)').fill('100000')
  await expect(scoped).toHaveCount(0)
  const defaultPreview = page.waitForResponse(response => response.url().endsWith(path + '/analysis-preflight') &&
    response.ok() && response.request().postDataJSON().reuse_completed_reads === true)
  await reuse.check()
  const before = await defaultPreview
  expect(before.request().postDataJSON()).not.toHaveProperty('compact_incremental_global_context')
  expect((await before.json()).base.run_id).toBe(ids.run)
  await expect(scoped).not.toBeChecked()
  await expect(panel).toContainText('Eligible mapping checkpoint')
  await consent.check()
  const selectedPreview = page.waitForResponse(response => response.url().endsWith(path + '/analysis-preflight') &&
    response.ok() && response.request().postDataJSON().compact_incremental_global_context === true)
  await scoped.check()
  const selected = await selectedPreview
  expect(selected.request().postDataJSON()).toMatchObject({ compact_incremental_global_context: true,
    synthesis_transport: 'packed', experimental_optimizations: true, reuse_completed_reads: true })
  expect((await selected.json()).base.run_id).toBe(ids.run)
  await expect(consent).not.toBeChecked()
  await expect(panel).toContainText('Eligible mapping checkpoint')
  await consent.check()
  const offPreview = page.waitForResponse(response => response.url().endsWith(path + '/analysis-preflight') &&
    response.ok() && response.request().postDataJSON().reuse_completed_reads === false)
  await reuse.uncheck()
  expect((await offPreview).request().postDataJSON()).not.toHaveProperty('compact_incremental_global_context')
  await expect(consent).not.toBeChecked()
  await expect(scoped).toHaveCount(0)
  await reuse.check()
  await expect(scoped).not.toBeChecked()
  await expect(panel).toContainText('Eligible mapping checkpoint')
  expect(submitted).toBe(0)
  const detail = await page.request.get(path)
  expect(detail.ok()).toBeTruthy()
  expect((await detail.json()).runs.map((row: { id: string }) => row.id)).toEqual([ids.run])
})

test('creates a pending supporting proposal from a structurally valid donor with selected exact evidence', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for the disposable supporting proposal fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const selectedQuote = 'A traveler offers help to an unnamed recipient.'
  const unselectedQuote = 'The traveler also carries a lantern.'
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
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-support-donor', defaults=dict(client_id='synthetic-support-donor', label='Offline support fixture', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Supporting donor world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    response = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == expected, response.status_code
    return response.data
session = post('/sessions', {'title':'Supporting donor ${suffix}','world_id':world['world']['id']}, 201)
path = '/sessions/' + session['id']
text = '${selectedQuote} ${unselectedQuote} A separate flower blooms.'
source_id = post(path + '/sources', {'label':'Original evidence','kind':'transcript','text':text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(path + '/runs', {'connection_id':str(connection.pk),'model':'test-model','method':'direct','source_ids':[source_id],'allow_provider':True,'synthesis_transport':'standard'}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
def anchor(quote):
    return quote_anchors(source,0,len(text),quote,'supports')
def proposal(title, kind, evidence, decision='pending'):
    payload = content(title, kind=kind)
    payload.pop('kind')
    return AuthoringProposal.objects.create(run=run, kind=kind, payload=payload, original=payload, evidence=evidence, decision=decision)
selected = anchor('${selectedQuote}')
donor = proposal('An offer of help','event',selected + anchor('${unselectedQuote}'),decision='defer')
other = proposal('Unrelated flowering','event',anchor('A separate flower blooms.'),decision='accept')
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.report['coverage_status'] = 'reported_checked'
run.save(update_fields=['state','report'])
print(json.dumps({'session':session['id'],'run':str(run.pk),'donor':str(donor.pk),'selected':selected[0]['id'],'other':str(other.pk)}))
`)
  const ids = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as {
    session: string; run: string; donor: string; selected: string; other: string
  }
  const sessionPath = `/api/v1/authoring/sessions/${ids.session}`
  const runPath = sessionPath + '/runs/' + ids.run
  const card = (title: string) => page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const donor = card('An offer of help')
  const supporting = page.getByRole('region', { name: 'Supporting proposal', exact: true })
  const select = donor.getByRole('region', { name: 'Select source support' })
  const load = async (path: string) => {
    const result = await page.request.get(path)
    expect(result.ok()).toBeTruthy()
    return result.json()
  }
  let writes = 0
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes(sessionPath)) writes++
  })
  await page.goto(`/authoring/?session=${ids.session}&run=${ids.run}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: '2 proposals · 1 selected' })).toBeVisible()
  const prior = await load(runPath)
  const priorSession = await load(sessionPath)
  const graph = await load(runPath + '/graph-repair')
  expect(graph).toMatchObject({ root_count: 0, held_count: 0, admissible_count: 2 })
  await donor.getByRole('button', { name: 'Add supporting proposal', exact: true }).click()
  await expect(select.getByRole('checkbox')).toHaveCount(2)
  for (const checkbox of await select.getByRole('checkbox').all()) await expect(checkbox).not.toBeChecked()
  const prepare = select.getByRole('button', { name: 'Prepare supporting proposal', exact: true })
  await expect(prepare).toBeDisabled()
  await select.getByRole('button', { name: 'Cancel evidence selection' }).click()
  expect(writes).toBe(0)
  await donor.getByRole('button', { name: 'Add supporting proposal', exact: true }).click()
  const chosen = select.locator('blockquote').filter({ hasText: selectedQuote })
  const excluded = select.locator('blockquote').filter({ hasText: unselectedQuote })
  await chosen.getByRole('checkbox', { name: 'Use this evidence as support' }).check()
  await expect(excluded.getByRole('checkbox')).not.toBeChecked()
  await prepare.click()
  await expect(supporting).toBeFocused()
  await expect(supporting.getByText(selectedQuote, { exact: true })).toBeVisible()
  await expect(supporting.getByText(unselectedQuote, { exact: true })).toHaveCount(0)
  await supporting.getByRole('button', { name: 'Cancel supporting proposal' }).click()
  expect(writes).toBe(0)
  await donor.getByRole('button', { name: 'Add supporting proposal', exact: true }).click()
  await chosen.getByRole('checkbox', { name: 'Use this evidence as support' }).check()
  await prepare.click()
  await expect(supporting).toBeFocused()
  await supporting.getByRole('combobox', { name: 'Material kind' }).selectOption('person')
  await supporting.getByRole('textbox', { name: 'Title', exact: true }).fill('Unidentified recipient')
  await supporting.getByRole('textbox', { name: 'Description', exact: true }).fill('The offer is addressed to a person whose identity is unknown.')
  const creation = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith(runPath + '/repair-proposals'))
  await supporting.getByRole('button', { name: 'Create supporting proposal', exact: true }).click()
  expect((await creation).postDataJSON()).toMatchObject({ kind: 'person', support: [
    { proposal_id: ids.donor, review_revision: 0, evidence_ids: [ids.selected] },
  ] })
  const created = card('Unidentified recipient')
  await expect(created).toBeFocused()
  await expect(created.locator('.authoring-status')).toHaveText('pending')
  const after = await load(runPath)
  expect(after.proposals).toHaveLength(3)
  for (const original of prior.proposals) expect(after.proposals.find((row: { id: string }) => row.id === original.id)).toEqual(original)
  const newRow = after.proposals.find((row: { id: string }) => !prior.proposals.some((original: { id: string }) => original.id === row.id))
  expect(newRow).toMatchObject({ kind: 'person', decision: 'pending', payload: { commitment: 'open' } })
  expect(newRow.evidence.filter((item: { source_id?: string }) => item.source_id)).toHaveLength(1)
  expect(newRow.evidence[0]).toMatchObject({ id: ids.selected, quote: selectedQuote })
  const afterSession = await load(sessionPath)
  expect(afterSession.records).toEqual(priorSession.records)
  expect(writes).toBe(1)
  await page.reload()
  await expect(created).toBeVisible()
  await expect(created.locator('.authoring-status')).toHaveText('pending')
  expect((await load(runPath)).proposals).toEqual(after.proposals)
})

test('reviews an open ordering question and corrects only the affected proposals', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for the disposable ordering review fixture.')
  test.setTimeout(180_000)
  page.setDefaultTimeout(25_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const firstQuote = 'The lantern is lit.'
  const secondQuote = 'The bell rings; their order is open.'
  const qualifier = 'The relative order remains unresolved.'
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
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-order-review', defaults=dict(client_id='synthetic-order-review', label='Offline ordering model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Ordering question world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    result = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert result.status_code == expected, f'Ordering fixture returned HTTP {result.status_code}, expected {expected}'
    return result.data
def link(relation, target):
    return {'relation':relation,'target':str(target),'role':'','qualifier':''}
session = post('/sessions', {'title':'Ordering question ${suffix}','world_id':world['world']['id']}, 201)
session_path = '/sessions/' + session['id']
text = '${firstQuote} ${secondQuote} A witness responds. A separate flower blooms.'
source_id = post(session_path + '/sources', {'label':'Ordering evidence','kind':'transcript','text':text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(session_path + '/runs', {'connection_id':str(connection.pk),'model':'test-model','method':'direct','source_ids':[source_id],'allow_provider':True,'synthesis_transport':'standard'}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
def anchors(quote):
    return quote_anchors(source,0,len(text),quote,'supports')
def proposal(title, kind, evidence, *, links=None, commitment='asserted', decision='pending'):
    payload = content(title, kind=kind)
    payload.pop('kind')
    payload['description'] = title
    payload['time'] = {'domain':'world','description':'','lower':None,'upper':None,'exact':None}
    payload['commitment'] = commitment
    payload['links'] = links or []
    return AuthoringProposal.objects.create(run=run, kind=kind, payload=payload, original=payload,
        evidence=evidence, dependencies=[row['target'] for row in payload['links']], decision=decision)
first = anchors('${firstQuote}')
second = anchors('${secondQuote}')
lantern = proposal('Lantern lighting','event',first)
bell = proposal('Bell ringing','event',second,links=[link('after',lantern.record_id)])
question = proposal('Which event comes first?','question',first+second,links=[link('related_to',lantern.record_id)],commitment='open')
dependent = proposal('Witness response','event',anchors('A witness responds.'),links=[link('depends_on',bell.record_id)],decision='accept')
unrelated = proposal('Separate flowering','event',anchors('A separate flower blooms.'),decision='accept')
run.regions.update(completed_at=timezone.now())
run.state = 'complete'
run.report['coverage_status'] = 'reported_checked'
run.save(update_fields=['state','report'])
print(json.dumps({'session':session['id'],'run':str(run.pk),'bell':str(bell.pk),'lantern':str(lantern.pk),
                  'question':str(question.pk),'dependent':str(dependent.pk),'unrelated':str(unrelated.pk)}))
`)
  const ids = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as {
    session: string; run: string; bell: string; lantern: string; question: string; dependent: string; unrelated: string
  }
  const sessionPath = `/api/v1/authoring/sessions/${ids.session}`
  const runPath = sessionPath + '/runs/' + ids.run
  const card = (title: string) => page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const panel = page.getByRole('region', { name: 'Relationship structure review' })
  const check = () => panel.getByRole('button', { name: 'Check relationship structure', exact: true })
  const showAll = () => page.getByRole('button', { name: 'Show all proposals', exact: true }).click()
  type ProposalSnapshot = {
    id: string; original: unknown; evidence: { source_id?: string }[]
  }
  const loadRun = async (): Promise<{ proposals: ProposalSnapshot[] }> => {
    const result = await page.request.get(runPath)
    expect(result.ok()).toBeTruthy()
    return result.json()
  }
  const row = (run: { proposals: ProposalSnapshot[] }, id: string) => run.proposals.find(proposal => proposal.id === id)!
  const sessionSnapshot = async () => {
    const result = await page.request.get(sessionPath)
    expect(result.ok()).toBeTruthy()
    return result.json()
  }
  let writes = 0
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes(sessionPath)) writes++
  })
  await page.goto(`/authoring/?session=${ids.session}&run=${ids.run}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: '5 proposals · 2 selected' })).toBeVisible()
  const before = await loadRun()
  const initialSession = await sessionSnapshot()

  await check().click()
  await expect(panel.getByText('0 root issues · 0 held proposals · 5 structurally admissible proposals', { exact: true })).toBeVisible()
  await expect(panel.getByRole('heading', { name: 'Ordering questions (1)' })).toBeVisible()
  await expect(panel.getByText('Bell ringing · after → Lantern lighting', { exact: true })).toBeVisible()
  await expect(panel.getByText('Open question · Which event comes first?', { exact: true })).toBeVisible()
  const evidence = panel.locator('details').filter({ hasText: 'Evidence · Which event comes first?' })
  await evidence.locator('summary').click()
  await expect(evidence.locator('blockquote').getByText(firstQuote, { exact: true })).toBeVisible()
  await expect(evidence.locator('blockquote').getByText(secondQuote, { exact: true })).toBeVisible()
  await expect(evidence.getByRole('link', { name: 'Open original passage', exact: true })).toHaveCount(2)
  await expect(panel.getByText('1 previously approved or open proposals would return to pending if this proposal is edited without changing its joint group.')).toBeVisible()
  await panel.getByText('Dependent reviews to revisit (1)', { exact: true }).click()
  await expect(panel.getByRole('button', { name: 'Witness response', exact: true })).toBeVisible()
  await panel.screenshot({ path: info.outputPath('ordering-question-evidence.png') })
  expect(writes).toBe(0)

  await panel.getByRole('button', { name: 'Review open question', exact: true }).click()
  await expect(card('Which event comes first?')).toBeFocused()
  await showAll()
  await panel.getByRole('button', { name: 'Review linked proposal', exact: true }).click()
  await expect(card('Lantern lighting')).toBeFocused()
  await showAll()
  await panel.getByRole('button', { name: 'Review ordering', exact: true }).click()
  const bellCard = card('Bell ringing')
  await expect(bellCard).toBeFocused()
  await bellCard.getByRole('button', { name: 'Edit proposal', exact: true }).click()
  await bellCard.getByRole('button', { name: 'Remove link', exact: true }).click()
  await bellCard.getByLabel('Qualifiers (one per line)', { exact: true }).fill(qualifier)
  await bellCard.getByRole('button', { name: 'Apply correction for review', exact: true }).click()
  await expect(bellCard.locator(':scope > ul').getByText(qualifier, { exact: true })).toBeVisible()
  await showAll()
  await panel.getByRole('button', { name: 'Recheck relationship structure', exact: true }).click()
  await expect(panel.getByText('0 root issues · 0 held proposals · 5 structurally admissible proposals', { exact: true })).toBeVisible()
  await expect(panel.getByRole('heading', { name: /^Ordering questions/ })).toHaveCount(0)
  await expect(card('Witness response').locator('.authoring-status')).toHaveText('pending')
  await expect(card('Separate flowering').locator('.authoring-status')).toHaveText('accept')
  await expect(page.getByRole('heading', { name: '5 proposals · 1 selected' })).toBeVisible()

  await page.reload()
  await expect(page.getByRole('heading', { name: '5 proposals · 1 selected' })).toBeVisible()
  await expect(card('Bell ringing').locator(':scope > ul').getByText(qualifier, { exact: true })).toBeVisible()
  await check().click()
  await expect(panel.getByText('0 root issues · 0 held proposals · 5 structurally admissible proposals', { exact: true })).toBeVisible()
  await expect(panel.getByRole('heading', { name: /^Ordering questions/ })).toHaveCount(0)
  const after = await loadRun()
  expect(row(after, ids.bell)).toMatchObject({
    decision: 'pending', review_revision: 1, dependencies: [],
    original: row(before, ids.bell).original,
    payload: { links: [], qualifiers: [qualifier] },
  })
  const exactCitations = (value: ProposalSnapshot) => value.evidence.filter(entry => entry.source_id)
  expect(exactCitations(row(after, ids.bell))).toEqual(exactCitations(row(before, ids.bell)))
  expect(row(after, ids.dependent)).toMatchObject({ decision: 'pending', review_revision: 1 })
  expect(row(after, ids.lantern)).toEqual(row(before, ids.lantern))
  expect(row(after, ids.question)).toEqual(row(before, ids.question))
  expect(row(after, ids.unrelated)).toEqual(row(before, ids.unrelated))
  const reopenedSession = await sessionSnapshot()
  expect(reopenedSession.workspace).toEqual(initialSession.workspace)
  expect(reopenedSession.records).toEqual(initialSession.records)
  expect(reopenedSession.runs.map((run: { id: string }) => run.id)).toEqual(initialSession.runs.map((run: { id: string }) => run.id))
  expect(writes).toBe(1)
})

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

test('refreshes unchanged completed reviews cheaply and rejects outdated responses after decisions or revocation', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for the disposable review fixture.')
  test.setTimeout(120_000)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringProposal, AuthoringRun, AuthoringSource
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world
owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-e2e-refresh', defaults=dict(client_id='synthetic-refresh', label='Offline test model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Refresh world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    result = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert result.status_code == expected, result.status_code
    return result.data
session = post('/sessions', {'title':'Refresh ${suffix}', 'world_id':world['world']['id']}, 201)
path = '/sessions/' + session['id']
text = 'A separate bell rings.'
source_id = post(path + '/sources', {'label':'Refresh source','kind':'transcript','text':text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(path + '/runs', {'connection_id':str(connection.pk),'model':'test-model','method':'direct','source_ids':[source_id],'allow_provider':True}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
payload = content('Separate bell', kind='event'); payload.pop('kind')
proposal = AuthoringProposal.objects.create(run=run, kind='event', payload=payload, original=payload, evidence=quote_anchors(source,0,len(text),text,'supports'))
run.state = 'complete'; run.save(update_fields=['state','updated_at'])
print(json.dumps({'session':session['id'],'run':str(run.pk),'proposal':str(proposal.pk),'world':world['world']['id']}))
`)
  const ids = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; run: string; proposal: string; world: string }
  const path = `/api/v1/authoring/sessions/${ids.session}/runs/${ids.run}`
  await page.goto(`/authoring/?session=${ids.session}&run=${ids.run}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  const initial = page.waitForResponse(response => response.url().endsWith(path) && response.ok())
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  const first = await (await initial).json()
  expect(first.refresh_token).toBeTruthy()
  const bell = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Separate bell', exact: true }) })
  await expect(bell.locator('.authoring-status')).toHaveText('pending')
  const idle = await page.waitForResponse(response => response.url().endsWith(path) && response.ok() &&
    Boolean(response.request().headers()['x-cgs-run-refresh']))
  expect(await idle.json()).toEqual({ unchanged: true, refresh_token: first.refresh_token })

  let release!: () => void, arrived!: () => void, finished!: () => void
  const hold = new Promise<void>(resolve => { release = resolve })
  const ready = new Promise<void>(resolve => { arrived = resolve })
  const delivered = new Promise<void>(resolve => { finished = resolve })
  let pendingPolls = 0
  await page.route('**' + path, async route => {
    const conditional = route.request().headers()['x-cgs-run-refresh']
    if (!conditional || pendingPolls) { if (conditional) pendingPolls++; await route.continue(); return }
    pendingPolls++
    // Force an old full snapshot to arrive late, as it can when another tab changes a run.
    const old = await route.fetch({ headers: { ...route.request().headers(), 'x-cgs-run-refresh': '' } })
    expect((await old.json()).proposals.find((proposal: { id: string }) => proposal.id === ids.proposal).decision).toBe('pending')
    arrived()
    await hold
    try { await route.fulfill({ response: old }) } catch { /* The manual reload is allowed to abort this poll. */ }
    finally { finished() }
  })
  await ready
  try {
    // Slow polling must not start a second request while the first is outstanding.
    await page.waitForTimeout(2900)
    expect(pendingPolls).toBe(1)
    await bell.getByRole('button', { name: 'Defer', exact: true }).click()
    await expect(bell.locator('.authoring-status')).toHaveText('defer')
  } finally { release() }
  await delivered
  await page.unroute('**' + path)
  await expect(bell.locator('.authoring-status')).toHaveText('defer')

  // Independent author update on the same session is picked up by the normal poll.
  syntheticFixture(`from django.contrib.auth import get_user_model
from cgs.authoring.services import review
owner = get_user_model().objects.get(username='cgs-author')
review(owner, '${ids.session}', '${ids.run}', '${ids.proposal}', {'decision':'reject','expected_revision':1})`)
  await expect(bell.locator('.authoring-status')).toHaveText('reject')
  const fresh = await (await page.request.get(path)).json()
  expect(fresh.proposals.find((proposal: { id: string }) => proposal.id === ids.proposal).decision).toBe('reject')
  syntheticFixture(`from django.contrib.auth import get_user_model
from cgs.worlds.models import WorldAccess
owner = get_user_model().objects.get(username='cgs-author')
WorldAccess.objects.filter(world_id='${ids.world}',account=owner).update(enabled=False)`)
  await expect(bell).toHaveCount(0)
  await expect(page.getByRole('alert')).toBeVisible()
})

test('checks analysis reuse and reopens the exact review without dispatch or losing edits', async ({ page }, info) => {
  test.skip(!apiContainer, 'Requires the disposable authoring fixture.')
  // Include two separate cold Docker fixture calls in the overall budget.
  test.setTimeout(240_000)
  page.setDefaultTimeout(25_000)
  let previous = Date.now()
  function elapsed(stage: string) {
    const now = Date.now()
    console.log('Analysis preflight', stage, now - previous, 'ms')
    previous = now
  }
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const suffix = crypto.randomUUID().slice(0, 8)
  const fixture = syntheticFixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from cgs.authoring.contracts import quote_anchors
from cgs.authoring.models import AuthoringConnection, AuthoringProposal, AuthoringRun, AuthoringSource, AuthoringRecord
from cgs.authoring.services import review
from cgs.authoring.test_contracts import content
from cgs.worlds.services import create_world
owner = get_user_model().objects.get(username='cgs-author')
connection, _ = AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-preflight', defaults=dict(
    client_id='synthetic-preflight', label='Preflight account', enabled=True, plan_enabled=True, spending_confirmed=True,
    catalog=[{'id':'model-a','label':'Model A'},{'id':'model-b','label':'Model B'}]))
_, world = create_world(owner.pk, uuid4(), 'Preflight world ${suffix}')
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
def post(path, payload, expected):
    result = client.post('/api/v1/authoring' + path, payload, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert result.status_code == expected, result.status_code
    return result.data
session = post('/sessions', {'title':'Preflight ${suffix}', 'world_id':world['world']['id']}, 201)
path = '/sessions/' + session['id']
text = 'The bell rings once.'
source_id = post(path + '/sources', {'label':'Bell recording','kind':'transcript','text':text}, 201)['id']
source = AuthoringSource.objects.get(pk=source_id)
run_id = post(path + '/runs', {'connection_id':str(connection.pk),'model':'model-a','method':'selective',
    'source_ids':[source_id],'allow_provider':True}, 202)['run_id']
run = AuthoringRun.objects.get(pk=run_id)
run.regions.filter(stage='extract').update(result={'coverage':'checked'}, completed_at=timezone.now())
run.regions.create(stage='reconcile', ordinal=2, result={'candidate_checkpoint':{'synthetic':True}}, completed_at=timezone.now())
payload = content('Clock bell', kind='event'); payload.pop('kind')
proposal = AuthoringProposal.objects.create(run=run, kind='event', payload=payload, original=payload, evidence=quote_anchors(source,0,len(text),text,'supports'))
run.state = 'complete'; run.save(update_fields=['state','updated_at'])
review(owner, session['id'], run.pk, proposal.pk, {'decision':'defer','expected_revision':0})
AuthoringRecord.objects.create(workspace=run.session.workspace, kind='event', payload={**payload,'title':'Later comparison'})
print(json.dumps({'session':session['id'],'run':str(run.pk),'world':world['world']['id']}))`)
  const ids = JSON.parse(fixture.trim().split(/\r?\n/).at(-1)!) as { session: string; run: string; world: string }
  const path = '/api/v1/authoring/sessions/' + ids.session
  elapsed('fixture')
  expect((await page.request.get('/authoring/')).ok()).toBeTruthy()
  elapsed('relay health')
  let previews = 0, submissions = 0
  page.context().on('request', req => {
    if (req.url().endsWith(path + '/analysis-preflight')) previews++
    if (req.method() === 'POST' && req.url().endsWith(path + '/runs')) submissions++
  })
  await page.goto('/authoring/?session=' + ids.session)
  elapsed('page load')
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('tab', { name: 'Sources & analysis' }).click()
  const panel = page.getByRole('region', { name: 'Before analysis' })
  const link = panel.getByRole('link', { name: 'Reopen review in a new tab' })
  await expect(link).toHaveAttribute('href', '/authoring/?session=' + ids.session + '&run=' + ids.run)
  await expect(panel).toContainText('Includes author decisions')
  const draft = page.getByLabel('Exact source text')
  await draft.fill('Unsaved clarification')
  const next = page.context().waitForEvent('page')
  await link.click()
  const reopened = await next
  await expect(reopened.getByRole('combobox', { name: 'Analysis', exact: true })).toHaveValue(ids.run)
  const bell = reopened.locator('article').filter({ hasText: 'Clock bell' })
  await expect(bell.locator('.authoring-status')).toHaveText('defer')
  elapsed('sign in and reopen')
  await page.bringToFront()
  await expect(draft).toHaveValue('Unsaved clarification')
  const workspace = page.getByLabel('Include current saved authoring records')
  const reuse = page.getByLabel('Reuse completed readings')
  const consent = page.getByLabel('Send the selected sources and context')
  await expect(workspace).toBeChecked()
  await expect(reuse).not.toBeChecked()
  await page.getByLabel('Connected account').selectOption({ label: 'Preflight account' })
  const model = page.getByRole('combobox', { name: 'Model', exact: true })
  await model.selectOption('model-a')
  await expect(panel).toContainText('1 of 1 source regions')
  await expect(panel).toContainText('comparison context has changed')
  await expect(panel).toContainText('No eligible mapping checkpoint')
  await expect(panel).toContainText('With reuse off')
  await panel.screenshot({ path: info.outputPath('changed-context.png') })
  await consent.check()
  await workspace.uncheck()
  await expect(consent).not.toBeChecked()
  await reuse.check()
  await expect(panel).toContainText('Eligible mapping checkpoint')
  await expect(panel).toContainText('reconciliation')
  await expect(panel).toContainText('predates review')
  await model.selectOption('model-b')
  await expect(panel).toContainText('Different model')
  await expect(panel).toContainText('0 of 1 source regions')
  const source = page.getByRole('checkbox', { name: 'Bell recording', exact: true })
  await source.uncheck()
  await expect(panel).toHaveCount(0)
  await source.check()
  await model.selectOption('model-a')
  await expect(panel).toContainText('Eligible mapping checkpoint')
  const count = previews
  await page.waitForTimeout(3200)
  expect(previews).toBe(count)
  await expect(consent).not.toBeChecked()
  await expect(draft).toHaveValue('Unsaved clarification')
  expect(submissions).toBe(0)
  const beforeStart = await (await page.request.get(path)).json()
  expect(beforeStart.runs.map((run: { id: string }) => run.id)).toEqual([ids.run])
  await consent.check()
  await reopened.bringToFront()
  await bell.getByRole('button', { name: 'Reject', exact: true }).click()
  await expect(bell.locator('.authoring-status')).toHaveText('reject')
  await reopened.close()
  const stale = page.waitForResponse(response => response.url().endsWith(path + '/runs') && response.status() === 409)
  await page.getByRole('button', { name: 'Analyze selected sources' }).click()
  await stale
  await expect(page.getByText(/No analysis started/)).toBeVisible()
  await expect(consent).not.toBeChecked()
  await expect(panel).toContainText('Eligible mapping checkpoint')
  await expect(draft).toHaveValue('Unsaved clarification')
  elapsed('selection and stale consent checks')
  const afterStart = syntheticFixture(`from cgs.authoring.models import AuthoringRun
from cgs.worlds.models import WorldAccess
print(*AuthoringRun.objects.filter(session_id='${ids.session}').values_list('id', flat=True))
WorldAccess.objects.filter(world_id='${ids.world}').update(enabled=False)`)
  expect(afterStart.trim().split(/\r?\n/).at(-1)).toBe(ids.run)
  elapsed('database verification and access revocation')
  await expect(link).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Analyze selected sources', exact: true })).toHaveCount(0)
  elapsed('revocation visible')
})
