import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'

const apiContainer = process.env.CGS_E2E_AUTHORING_API

function syntheticFixture(code: string) {
  if (apiContainer !== 'cgs-authoring-test-api-1') throw new Error('Synthetic inference requires the dedicated test stack.')
  const workerRunning = execFileSync('docker', ['inspect', 'cgs-authoring-test-authoring-worker-1', '--format', '{{.State.Running}}'], { encoding: 'utf8' }).trim()
  if (workerRunning !== 'false') throw new Error('Stop the disposable provider worker before inserting synthetic fixtures.')
  return execFileSync('docker', ['exec', '-i', apiContainer, 'python', 'manage.py', 'shell'], {
    input: code, encoding: 'utf8', timeout: 60_000, windowsHide: true,
  })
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
  await expect(event).toBeVisible({ timeout: 30_000 })
  await expect(scene).toContainText('depicts → Visit')
  await event.getByText('Evidence (', { exact: false }).click()
  await expect(event).toContainText('Ada visits Jo.')
  await event.getByRole('button', { name: 'Edit proposal' }).click()
  await expect(event.getByRole('textbox', { name: 'Joint review group (leave blank for separate review)' })).toHaveValue('visit')
  await expect(event.getByRole('combobox', { name: 'Add prerequisite', exact: true })).toBeVisible()
  await event.getByRole('button', { name: 'Cancel edit' }).click()
  await expect(event.getByRole('button', { name: 'Accept', exact: true })).toBeDisabled()
  await event.getByLabel('I reviewed the evidence and confirm').check()
  await expect(event.getByRole('button', { name: 'Accept', exact: true })).toBeEnabled()
  await page.screenshot({ path: info.outputPath('interpretation-review.png'), fullPage: true })
  await event.getByRole('button', { name: 'Accept', exact: true }).click()
  await scene.getByRole('button', { name: 'Accept', exact: true }).click()
  await page.getByRole('button', { name: 'Save approved changes' }).click()
  await expect(page.getByText('2 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(scene).toContainText('depicts → Visit')
  await expect(event).toContainText('revision 1')
  await expect(event).toContainText('Visit occurs · false · stated value denied')
  await event.getByRole('button', { name: 'Edit saved record' }).click()
  await event.getByLabel('Title').fill('Revised visit')
  await event.getByRole('button', { name: 'Save correction' }).click()
  const revised = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Revised visit', exact: true }) })
  await expect(revised).toContainText('revision 2')
  await expect(scene).toContainText('depicts → Revised visit')
  await revised.getByRole('button', { name: 'History' }).click()
  await expect(revised).toContainText('Revision 1')
  await page.screenshot({ path: info.outputPath('saved-revision.png'), fullPage: true })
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
run.report['saved_identity_consolidations'] = [
    {'from':'internal-combined-first', 'to':'internal-combined-second', 'target':saved_identity['id'], 'reason':'The details in internal-combined-first are compatible.', 'consolidated':True},
    {'from':'internal-held-first', 'to':'internal-held-second', 'target':saved_identity['id'], 'reason':'The incompatible alternatives require author review.', 'consolidated':False},
]
run.report['candidate_revisions'] = [
    {'target':'internal-revised-candidate', 'fields':['attributes','requires'], 'reason':'The meaning in internal-revision-reading was clarified.', 'reading_ids':['internal-revision-reading','internal-revision-reading-two']},
]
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
  await page.getByText('Coverage and interpretation checks', { exact: true }).click()
  await expect(page.getByText('Full mapping · 28 of 28 readings selected', { exact: false })).toBeVisible()
  await expect(page.getByText('Incremental mapping · 4 of 28 readings selected · 2 earlier candidates affected', { exact: false })).toBeVisible()
  await page.getByText('Saved identity updates · 1 combined · 1 held separately', { exact: true }).click()
  await expect(page.getByText('Existing saved identity · Combined candidates for review — The details in earlier candidate are compatible.', { exact: false })).toBeVisible()
  await expect(page.getByText('Existing saved identity · Held separately for review — The incompatible alternatives require author review.', { exact: false })).toBeVisible()
  await page.getByText('Candidate revisions (1)', { exact: true }).click()
  await expect(page.getByText('Candidate · Changed fields — attributes, prerequisites · 2 supporting readings · The meaning in referenced reading was clarified.', { exact: false })).toBeVisible()
  await expect(page.getByText(/internal-(combined|held|revised|revision)/)).toHaveCount(0)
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
  const form = page.locator('details').filter({ has: page.getByText('Add material manually', { exact: true }) }).locator('form')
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
  await form.getByRole('button', { name: 'Create draft record' }).click()
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible({ timeout: 30_000 })
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })).toContainText('Capacity · 0 kg · stated value affirmed · asserted')
  await page.getByLabel('Find saved material').fill('capacity')
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  await expect(revised).toHaveCount(0)
})
