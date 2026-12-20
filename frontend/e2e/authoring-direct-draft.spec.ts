import { execFileSync } from 'node:child_process'
import { expect, test, type Page } from '@playwright/test'

const apiContainer = process.env.CGS_E2E_AUTHORING_API
const sourceText = 'Ada visits Jo. A scene depicts the visit.'

function fixture(code: string) {
  if (apiContainer !== 'cgs-authoring-test-api-1') throw new Error('Use the dedicated authoring test stack.')
  const running = execFileSync('docker', ['inspect', 'cgs-authoring-test-authoring-worker-1', '--format', '{{.State.Running}}'], { encoding: 'utf8' }).trim()
  if (running !== 'false') throw new Error('Stop the disposable provider worker before running this test.')
  return execFileSync('docker', ['exec', '-i', apiContainer, 'python', 'manage.py', 'shell'], {
    input: code, encoding: 'utf8', windowsHide: true, timeout: 60_000,
  })
}

const result = <T,>(output: string): T => JSON.parse(output.trim().split(/\r?\n/).at(-1)!)

type SessionFixture = { session: string; world: string; workspace: string }
type RunSnapshot = {
  state: string; method: string; error_code: string
  budget: { limit_tokens: number; charged_tokens: number; reserved_tokens: number }
  proposals: { id: string; kind: string; decision: string; record_id: string; routine_eligible: boolean
    payload: { title: string; links: { relation: string; target: string }[] }; evidence: { quote: string }[] }[]
}

async function openSource(page: Page): Promise<SessionFixture> {
  const suffix = crypto.randomUUID().slice(0, 8)
  const password = process.env.CGS_E2E_PASSWORD
  if (!password) throw new Error('Set the disposable account password.')
  const ids = result<SessionFixture>(fixture(`import json
from uuid import uuid4
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from cgs.authoring.direct_pipeline import enabled
from cgs.authoring.models import AuthoringConnection
from cgs.worlds.services import create_world
assert enabled(), 'This disposable test requires the experimental strategy feature gate.'
owner = get_user_model().objects.get(username='cgs-author')
AuthoringConnection.objects.update_or_create(owner=owner, subject='synthetic-direct-draft-e2e', defaults=dict(client_id='synthetic-direct-draft-e2e', label='Offline direct drafting model', enabled=True, plan_enabled=True, spending_confirmed=True, catalog=[{'id':'test-model','label':'Synthetic model'}]))
_, world = create_world(owner.pk, uuid4(), 'Direct draft world ${suffix}')
world_id = world['world']['id']
client = APIClient(HTTP_HOST='localhost')
client.force_authenticate(owner)
reply = client.post('/api/v1/authoring/sessions', {'title':'Direct draft ${suffix}', 'world_id':world_id}, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
assert reply.status_code == 201, reply.status_code
session = reply.data
print(json.dumps({'session':str(session['id']), 'world':str(world_id), 'workspace':str(session['workspace_id'])}))
`))
  await page.goto(`/authoring/?session=${ids.session}`)
  await page.getByLabel('Username').fill('cgs-author')
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByRole('tab', { name: 'Sources & analysis' }).click()
  await page.getByLabel('Exact source text').fill(sourceText)
  await page.getByRole('button', { name: 'Save source', exact: true }).click()
  await expect(page.getByRole('status')).toContainText('Source saved')
  await page.getByLabel('Connected account').selectOption({ label: 'Offline direct drafting model' })
  await page.getByRole('combobox', { name: 'Model', exact: true }).selectOption({ label: 'Synthetic model' })
  await page.getByLabel('Interpretation method').selectOption('direct_draft')
  return ids
}

async function startAnalysis(page: Page, ids: SessionFixture, limit: number, compact = false) {
  const preflight = page.getByRole('region', { name: 'Before analysis' })
  const approval = page.getByLabel('Approve experimental direct drafting for this analysis.')
  const budget = page.getByLabel('Token budget (required)')
  const providerConsent = page.getByLabel('Send the selected sources and context to OpenAI')
  const analyze = page.getByRole('button', { name: 'Analyze selected sources', exact: true })
  if (compact) {
    await page.getByLabel('Synthesis transport').selectOption('packed')
    await expect(preflight).toContainText('Compact experimental audit, alignment and global review are selected.')
  }
  await expect(preflight).toContainText(/1 source windows? · 3 initial source operations · 1 initial global comparison/)
  await expect(approval).not.toBeChecked()
  await expect(providerConsent).toBeDisabled()
  await budget.fill(String(limit))
  await expect(providerConsent).toBeDisabled()
  await approval.check()
  await budget.fill('')
  await expect(providerConsent).toBeDisabled()
  await expect(analyze).toBeDisabled()
  await budget.fill(String(limit))
  if (compact) {
    const packedApproval = page.getByLabel('Approve experimental packed transport for this analysis.')
    await expect(packedApproval).not.toBeChecked()
    await expect(providerConsent).toBeDisabled()
    await packedApproval.check()
  }
  await expect(providerConsent).toBeEnabled()
  await expect(analyze).toBeDisabled()
  await providerConsent.check()
  await expect(analyze).toBeEnabled()
  const response = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === `/api/v1/authoring/sessions/${ids.session}/runs`)
  await analyze.click()
  const created = await response
  expect(created.status()).toBe(202)
  const request = created.request().postDataJSON()
  expect(request).toMatchObject({ method: 'direct_draft', token_budget: limit, approve_direct_draft: true, allow_provider: true })
  if (compact) expect(request).toMatchObject({ synthesis_transport: 'packed', approve_direct_compact: true })
  expect(typeof request.preflight_token).toBe('string')
  const run = (await created.json()).run_id as string
  return { run, path: `/api/v1/authoring/sessions/${ids.session}/runs/${run}` }
}

async function readRun(page: Page, path: string): Promise<RunSnapshot> {
  const response = await page.request.get(path)
  expect(response.ok()).toBeTruthy()
  return response.json()
}

function processSynthetic(run: string, steps: number, invalid = false) {
  return result<{ stages: [string, number][]; state: string; error: string; receipts: number }>(fixture(`import json
from unittest.mock import patch
from cgs.authoring.analysis import claim_run, process_run
from cgs.authoring.models import AuthoringRun
from cgs.authoring.test_direct_pipeline import DirectPipelineTests
run = AuthoringRun.objects.get(pk='${run}')
assert not AuthoringRun.objects.exclude(pk=run.pk).filter(state__in=['queued','running']).exists(), 'Another analysis is active in this disposable stack.'
stages = []
def infer(*args, **kwargs):
    if ${invalid ? 'True' : 'False'}:
        stages.append(('invalid', kwargs['max_output_tokens']))
        return '["invalid stale key",[],[],[],[],[]]', {'input_tokens':20,'output_tokens':10,'total_tokens':30}
    return DirectPipelineTests().synthetic_infer(stages, *args, **kwargs)
with patch('cgs.authoring.analysis.provider.access_token', return_value='synthetic'), patch('cgs.authoring.analysis.provider.infer', side_effect=infer):
    for _ in range(${steps}):
        claim = claim_run()
        assert claim and claim[0] == run.pk, 'No exact synthetic run was claimed.'
        process_run(*claim)
        run.refresh_from_db()
print(json.dumps({'state':run.state,'error':run.error_code,'stages':stages,'receipts':run.budget.attempts.count()}))
`))
}

test('direct drafting requires explicit consent, preserves budgeted checkpoints, reconciles and saves linked evidence before separate Wiki publication', async ({ page }, info) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for offline authoring verification.')
  test.setTimeout(210_000)
  page.setDefaultTimeout(25_000)
  const ids = await openSource(page)
  const { run, path } = await startAnalysis(page, ids, 1)
  const status = page.locator('.authoring-heading').getByRole('status')
  const accounting = page.getByRole('region', { name: 'Analysis token budget' })
  await expect(status).toHaveText('paused · 0/4 regions')
  await expect(accounting).toContainText('Analysis paused for token budget review')
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeDisabled()
  expect(await readRun(page, path)).toMatchObject({
    state: 'paused', method: 'direct_draft', budget: { limit_tokens: 1, charged_tokens: 0, reserved_tokens: 0 },
    proposals: [],
  })
  expect(processSynthetic(run, 0).receipts).toBe(0)
  await page.getByLabel('New token limit').fill('200000')
  await page.getByRole('button', { name: 'Increase token budget' }).click()
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeEnabled()
  await expect(status).toHaveText('paused · 0/4 regions')
  await page.getByRole('button', { name: 'Resume', exact: true }).click()
  await expect(status).toHaveText('queued · 0/4 regions')
  expect(processSynthetic(run, 1)).toMatchObject({ state: 'queued', receipts: 1, stages: [['draft', 3072]] })
  await expect(status).toHaveText('queued · 1/4 regions')
  await page.getByRole('button', { name: 'Pause after current work' }).click()
  await expect(status).toHaveText('paused · 1/4 regions')
  await page.reload()
  await expect(status).toHaveText('paused · 1/4 regions')
  expect(await readRun(page, path)).toMatchObject({ budget: { limit_tokens: 200000, charged_tokens: 200, reserved_tokens: 0 }, proposals: [] })
  await page.screenshot({ path: info.outputPath('direct-draft-resumable-budget.png') })
  await page.getByRole('button', { name: 'Resume', exact: true }).click()
  await expect(status).toHaveText('queued · 1/4 regions')
  expect(processSynthetic(run, 4)).toMatchObject({
    state: 'complete', receipts: 4, stages: [['audit', 4096], ['alignment', 3072], ['reconcile', 32768]],
  })
  const review = await readRun(page, path)
  expect(review.budget).toMatchObject({ limit_tokens: 200000, charged_tokens: 800, reserved_tokens: 0 })
  const eventRow = review.proposals.find(proposal => proposal.kind === 'event')!
  const sceneRow = review.proposals.find(proposal => proposal.kind === 'scene')!
  expect(review.proposals).toHaveLength(2)
  for (const row of [eventRow, sceneRow]) expect(row).toMatchObject({ decision: 'pending', routine_eligible: false })
  expect(sceneRow.payload.links).toContainEqual(expect.objectContaining({ relation: 'depicts', target: eventRow.record_id }))
  expect(eventRow.evidence).toContainEqual(expect.objectContaining({ quote: 'Ada visits Jo.' }))
  expect(sceneRow.evidence).toContainEqual(expect.objectContaining({ quote: 'A scene depicts the visit.' }))
  const card = (title: string) => page.locator('article').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const event = card(eventRow.payload.title)
  const scene = card(sceneRow.payload.title)
  await expect(event).toBeVisible()
  await expect(scene).toContainText('depicts → ' + eventRow.payload.title)
  await expect(page.getByText(/^Review \d+ routine proposals together$/)).toHaveCount(0)
  const findings = page.getByRole('region', { name: 'Experimental direct interpretation review' })
  await findings.getByRole('button', { name: 'Inspect retained findings' }).click()
  const omission = findings.locator('.authoring-proposal').filter({ has: page.getByRole('heading', { name: 'audit risk · omission', exact: true }) })
  await expect(omission).toContainText('Draft did not represent the scene')
  await omission.locator('summary').filter({ hasText: /^Exact evidence \(/ }).click()
  await expect(omission.locator('blockquote')).toContainText('A scene depicts the visit.')
  await expect(omission.getByRole('link', { name: 'Open original passage' })).toHaveAttribute('href', /source=.*&start=\d+&end=\d+/)
  await omission.getByRole('button', { name: 'Review ' + sceneRow.payload.title, exact: true }).click()
  await expect(scene).toBeFocused()
  await page.getByRole('button', { name: 'Show all proposals', exact: true }).click()
  for (const [proposal, quote] of [[event, 'Ada visits Jo.'], [scene, 'A scene depicts the visit.']] as const) {
    await proposal.locator('summary').filter({ hasText: /^Evidence \(/ }).click()
    await expect(proposal.locator('blockquote').getByText(quote, { exact: true }).first()).toBeVisible()
  }
  await event.getByRole('button', { name: 'Accept', exact: true }).click()
  await scene.getByRole('button', { name: 'Accept', exact: true }).click()
  const save = page.getByRole('button', { name: 'Save approved changes' })
  await page.getByLabel('Include ' + sceneRow.payload.title + ' in this save').uncheck()
  await expect(page.getByRole('heading', { name: '2 proposals · 1 selected', exact: true })).toBeVisible()
  await save.click()
  await expect(page.getByText('1 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(event).toBeVisible()
  await expect(scene).toHaveCount(0)
  await expect(event.getByRole('link', { name: 'Open Wiki record' })).toHaveCount(0)
  await page.getByRole('tab', { name: 'Review' }).click()
  await expect(scene).toBeVisible()
  await page.getByLabel('Include ' + sceneRow.payload.title + ' in this save').check()
  await save.click()
  await expect(page.getByText('1 changes saved to the authoring draft.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await expect(scene).toContainText('depicts → ' + eventRow.payload.title)
  await expect(event.getByRole('link', { name: 'Open Wiki record' })).toHaveCount(0)
  await expect(scene.getByRole('link', { name: 'Open Wiki record' })).toHaveCount(0)
  const reopened = await page.request.get('/api/v1/authoring/sessions/' + ids.session)
  expect(reopened.ok()).toBeTruthy()
  const session = await reopened.json()
  expect(session.records).toHaveLength(2)
  expect(session.runs).toHaveLength(1)
  for (const row of [eventRow, sceneRow]) {
    expect(session.records.find((record: { id: string }) => record.id === row.record_id)).toMatchObject({
      canonical_id: null, evidence: expect.arrayContaining([expect.objectContaining({ quote: row.evidence[0].quote })]),
    })
  }
  expect(session.records.find((record: { id: string }) => record.id === sceneRow.record_id).payload.links)
    .toContainEqual(expect.objectContaining({ relation: 'depicts', target: eventRow.record_id }))
  await page.getByLabel('Include ' + eventRow.payload.title + ' in Wiki publication').check()
  await page.getByRole('button', { name: 'Review Wiki publication' }).click()
  await expect(page.getByRole('heading', { name: 'Review canonical publication' })).toBeVisible()
  await expect(event.getByRole('link', { name: 'Open Wiki record' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Publish reviewed world changes' }).click()
  await expect(page.getByRole('status')).toContainText('1 world records published and verified')
  await page.reload()
  await page.getByRole('tab', { name: 'Saved material' }).click()
  await event.getByRole('link', { name: 'Open Wiki record' }).click()
  const provenance = page.getByRole('link', { name: 'Open authoring draft — ' + eventRow.payload.title })
  await expect(provenance).toBeVisible()
  await provenance.click()
  await expect(event).toBeFocused()
  await event.getByRole('link', { name: 'Open original passage' }).first().click()
  await expect(page.locator('mark#source-passage')).toHaveText('Ada visits Jo.')
})

test('malformed direct output is charged once and retained through cancellation', async ({ page }) => {
  test.skip(!apiContainer, 'Set CGS_E2E_AUTHORING_API for offline authoring verification.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(25_000)
  const ids = await openSource(page)
  const { run, path } = await startAnalysis(page, ids, 200000)
  const status = page.locator('.authoring-heading').getByRole('status')
  await expect(status).toHaveText('queued · 0/4 regions')
  expect(processSynthetic(run, 1, true)).toMatchObject({ state: 'paused', receipts: 1, stages: [['invalid', 3072]] })
  await expect(status).toHaveText('paused · 0/4 regions')
  await page.reload()
  await expect(status).toHaveText('paused · 0/4 regions')
  expect(await readRun(page, path)).toMatchObject({ state: 'paused', budget: { charged_tokens: 30, reserved_tokens: 0 }, proposals: [] })
  const heldPanel = page.getByRole('region', { name: 'Experimental direct interpretation review' })
  await heldPanel.getByRole('button', { name: 'Inspect retained findings' }).click()
  await heldPanel.getByText('Retained response (10 output tokens)', { exact: true }).click()
  await expect(heldPanel.locator('pre')).toHaveText('["invalid stale key",[],[],[],[],[]]')
  const resume = page.getByRole('button', { name: 'Resume', exact: true })
  if (await resume.isEnabled()) {
    const rejected = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === path)
    await resume.click()
    expect((await rejected).status()).toBe(400)
  } else {
    await expect(resume).toBeDisabled()
  }
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(status).toHaveText('cancelled · 0/4 regions')
  const retained = result<{ state: string; receipts: number; raw: string; proposals: number }>(fixture(`import json
from cgs.authoring.models import AuthoringRun
run = AuthoringRun.objects.get(pk='${run}')
region = run.regions.order_by('ordinal').first()
assert region.completed_at is None and region.result['status'] == 'held_for_repair'
print(json.dumps({'state':run.state,'receipts':run.budget.attempts.count(),'raw':region.result['raw_response'],'proposals':run.proposals.count()}))
`))
  expect(retained).toEqual({ state: 'cancelled', receipts: 1, raw: '["invalid stale key",[],[],[],[],[]]', proposals: 0 })
})

test('compact direct drafting is separately consented and retains linked review evidence', async ({ page }) => {
  test.skip(!apiContainer || process.env.CGS_E2E_DIRECT_COMPACT !== '1', 'Set the disposable compact strategy gate.')
  test.setTimeout(150_000)
  page.setDefaultTimeout(25_000)
  const ids = await openSource(page)
  const { run, path } = await startAnalysis(page, ids, 200000, true)
  expect(processSynthetic(run, 5)).toMatchObject({ state: 'complete', receipts: 4,
    stages: [['draft', 3072], ['compact_audit', 4096], ['compact_alignment', 3072], ['compact_reconcile', 32768]] })
  const snapshot = await readRun(page, path)
  expect(snapshot.budget).toMatchObject({ charged_tokens: 800, reserved_tokens: 0 })
  expect(snapshot.proposals).toHaveLength(2)
  const event = snapshot.proposals.find(row => row.kind === 'event')!
  const scene = snapshot.proposals.find(row => row.kind === 'scene')!
  expect(scene.payload.links).toContainEqual(expect.objectContaining({ relation: 'depicts', target: event.record_id }))
  expect(scene.evidence).toContainEqual(expect.objectContaining({ quote: 'A scene depicts the visit.' }))
  await page.reload()
  await page.getByRole('tab', { name: 'Review' }).click()
  await expect(page.getByText('Pinned synthesis transport · Packed (experimental)', { exact: true })).toBeVisible()
  const findings = page.getByRole('region', { name: 'Experimental direct interpretation review' })
  await findings.getByRole('button', { name: 'Inspect retained findings' }).click()
  const omission = findings.locator('.authoring-proposal').filter({ has: page.getByRole('heading', { name: 'audit risk · omission', exact: true }) })
  await omission.locator('summary').filter({ hasText: /^Exact evidence \(/ }).click()
  await expect(omission.locator('blockquote')).toContainText('A scene depicts the visit.')
  await expect(omission.getByRole('button', { name: 'Review ' + scene.payload.title, exact: true })).toBeVisible()
})
