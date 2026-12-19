import { useEffect, useRef, useState } from 'react'
import { ApiError } from './api'
import { getOperationalRepairHistory, previewOperationalRepair, type WikiEntry, type WikiOperationalCheck,
  type WikiOperationalRepairApplication, type WikiOperationalRepairPreview, type WikiRepairMeasurementEdit,
  type WikiRuleValue } from './wiki-api'
import type { FormActions } from './wiki-forms'
import { reasonOperands } from './wiki-authority-result'

type EntryHref = (id: string, tick: number | null) => string

function valueText(value: WikiRuleValue | null, entries: WikiEntry[]) {
  if (value?.kind === 'quantity') return `${value.decimal} ${entries.find(entry => entry.id === value.unit)?.name ?? value.unit}`
  if (value?.ref) return entries.find(entry => entry.id === value.ref?.id)?.name ?? 'Referenced entry'
  return value?.reason ?? String(value?.value ?? 'Unknown')
}

function measurementCount(count: number) {
  return `${count} ${count === 1 ? 'measurement' : 'measurements'}`
}

function CandidateChecks({ candidate, entries, entryHref }: { candidate: WikiOperationalRepairPreview; entries: WikiEntry[]; entryHref: EntryHref }) {
  return <ul aria-label="Candidate checks">{candidate.checks.map(check => <li key={check.check_id}>
    <a href={check.id ? entryHref(check.subject_id, check.tick) + '#wiki-rule-check-' + check.id : entryHref(check.entry_id, null)}>
      {entries.find(row => row.id === check.entry_id)?.name ?? 'Rule finding'}
    </a>{` at time ${check.tick} · ${check.status}`}
    {check.prior_status === null ? ' · Newly applicable' : check.prior_status !== check.status ? ` · Previously ${check.prior_status}` : ''}
    {check.source.map(source => <span key={source.id}> · <a href={entryHref(source.id, null)}>
      {entries.find(row => row.id === source.id)?.name ?? 'Rule source'}
    </a></span>)}
    {check.reasons.some(reason => reason.actual || reason.expected) && <ul>{check.reasons.filter(reason => reason.actual || reason.expected).map(reason =>
      <li key={reason.id}>{reasonOperands(reason, value => valueText(value, entries))}</li>)}</ul>}
  </li>)}</ul>
}

export function OperationalRepairReview({ finding, worldId, token, edit, entries, entryHref, canSave, busy, onSave, onCancel }: FormActions & {
  finding: WikiOperationalCheck; worldId: string; token: string; edit: number; entries: WikiEntry[]; entryHref: EntryHref; canSave: boolean
}) {
  const [preview, setPreview] = useState<WikiOperationalRepairPreview>()
  const [values, setValues] = useState<Record<string, string>>({})
  const [variable, setVariable] = useState('')
  const [source, setSource] = useState('')
  const [acknowledgedPlan, setAcknowledgedPlan] = useState<string | null>(null)
  const [pending, setPending] = useState(true)
  const [problem, setProblem] = useState('')
  const [review, setReview] = useState<{ input: string; edits: WikiRepairMeasurementEdit[] }>()
  const [comparison, setComparison] = useState<{ preview: WikiOperationalRepairPreview; edits: WikiRepairMeasurementEdit[] }>()
  const request = useRef<AbortController | null>(null)
  const edits = Object.entries(values).filter(([, value]) => value.trim()).map(([assertion_id, value]) => ({ assertion_id, value: value.trim() }))
  const input = JSON.stringify([edit, variable, edits])
  const current = review?.input === input && preview?.source_edit === edit

  useEffect(() => {
    const controller = new AbortController()
    previewOperationalRepair(worldId, finding.id, token, edit, [], '', controller.signal)
      .then(result => { if (!controller.signal.aborted) setPreview(result) })
      .catch(error => { if (!controller.signal.aborted) setProblem(previewError(error)) })
      .finally(() => { if (!controller.signal.aborted) setPending(false) })
    return () => { controller.abort(); request.current?.abort() }
  }, [worldId, finding.id, token, edit])

  async function reviewCandidate() {
    if (pending || busy) return
    const controller = new AbortController()
    request.current?.abort()
    request.current = controller
    setPending(true)
    setProblem('')
    setReview(undefined)
    try {
      const result = await previewOperationalRepair(worldId, finding.id, token, edit, edits, variable, controller.signal)
      if (!controller.signal.aborted) {
        setPreview(result)
        setReview({ input, edits })
      }
    } catch (error) {
      if (!controller.signal.aborted) setProblem(previewError(error))
    } finally {
      if (!controller.signal.aborted) setPending(false)
    }
  }

  const measures = preview?.measurements ?? []
  const measure = measures.find(row => row.id === preview?.variable)
  const currentPass = current && preview.plan && review.edits.length > 0
  const comparedPass = comparison?.preview.plan
  const affectsObservations = !!preview?.preserved_observations.length
  const observationAcknowledged = !!preview?.plan && acknowledgedPlan === preview.plan
  return <section className="wiki-form" aria-label="Review operational repair">
    <h2>Review operational repair</h2>
    <p>Finding at time {finding.tick} · <a href={entryHref(finding.subject_id, finding.tick) + '#wiki-rule-check-' + finding.id}>Open saved finding</a></p>
    <form onSubmit={event => { event.preventDefault(); void reviewCandidate() }}>
      {measures.length > 0 && <fieldset disabled={busy || pending}>
        <legend>Captured measurements</legend>
        {measures.map(row => <div className="wiki-repair-option" key={row.id}>
          <p><a href={entryHref(row.entry_id, row.from_tick) + '#wiki-record-' + row.id}>{row.entry} · {row.label}</a>
            {` · ${row.value} ${valueText({ kind: 'quantity', decimal: '', unit: row.unit }, entries).trim()} · From time ${row.from_tick}`}
            {row.until_tick !== null && ` until time ${row.until_tick}`}
            {row.source && ` · ${row.source}`}
            {row.citation_id && <> · <a href={entryHref(row.citation_id, null)}>{entries.find(source => source.id === row.citation_id)?.name ?? 'Measurement source'}</a></>}
          </p>
          <label>Proposed {row.label} for {row.entry}{' '}
            <input inputMode="decimal" value={values[row.id] ?? ''} maxLength={26} placeholder="Keep saved value"
              onChange={event => setValues({ ...values, [row.id]: event.target.value })} />
          </label>
        </div>)}
        <label>Calculate a conditional range for
          <select value={variable} onChange={event => setVariable(event.target.value)}>
            <option value="">Forward checks only</option>
            {measures.map(row => <option key={row.id} value={row.id}>{row.entry} · {row.label}</option>)}
          </select>
        </label>
        <button className="button secondary" type="submit" disabled={edits.length > 8 || (!edits.length && !variable)}>Preview candidate</button>
        {edits.length > 8 && <p>Review up to eight measurement edits together.</p>}
        {preview?.more_measurements && <p>More related measurements may be available beyond the review limit.</p>}
      </fieldset>}
      {pending && <p role="status">Checking the captured evidence…</p>}
      {problem && <p role="alert">{problem}</p>}
      {preview && measures.length === 0 && <p>The finding has no editable captured measurement.</p>}
    </form>
    {preview && (!review && !problem || current) && <section aria-label={current ? 'Candidate result' : 'Saved measurements and checks'}>
      <h3>{current ? 'Candidate result' : 'Saved measurements and checks'}</h3>
      {preview.range_status === 'unsupported' && <p>An exact inverse is unavailable. The candidate checks below show what was established.</p>}
      {preview.intervals && measure && (preview.intervals.length > 0 ? <p>
        Conditional range {preview.intervals.map(row => `${row.lower_inclusive ? '[' : '('}${row.lower}, ${row.upper}${row.upper_inclusive ? ']' : ')'}`).join(' or ')} {entries.find(row => row.id === measure.unit)?.name ?? measure.unit} · Input step {preview.step}
      </p> : <p>The checked constraints have no common value in the measurement's range.</p>)}
      {preview.unchecked.length > 0 && <ul aria-label="Outstanding checks">{preview.unchecked.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
      <CandidateChecks candidate={preview} entries={entries} entryHref={entryHref} />
      {current && affectsObservations && <details className="wiki-repair-option">
        <summary>Earlier observations affected by this correction</summary>
        <p>These observers keep the values they learned. The correction records the difference in author findings.</p>
        <ul>{preview.preserved_observations.map(row => <li key={row.id}>
          {measures.find(measurement => measurement.id === row.assertion_id)?.entry} · Learned at time {row.learned_at}
        </li>)}</ul>
      </details>}
      {current && preview.checks.some(check => check.status === 'failed' || check.status === 'unresolved') &&
        <p>Adjust this candidate's measurements and preview again to keep reviewing this branch.</p>}
      <p>Saving also checks affected access, event associations and shared responses against canon.</p>
      {current && review.edits.length > 0 && <button type="button" className="button secondary" disabled={busy || pending}
        onClick={() => setComparison({ preview, edits: review.edits })}>Keep for comparison</button>}
    </section>}
    {comparison && <details className="wiki-repair-option" open>
      <summary>Comparison candidate</summary>
      <ul>{comparison.edits.map(row => <li key={row.assertion_id}>{measures.find(item => item.id === row.assertion_id)?.entry} · {row.value}</li>)}</ul>
      <CandidateChecks candidate={comparison.preview} entries={entries} entryHref={entryHref} />
      {currentPass && comparedPass && comparison.preview.plan !== preview.plan && <>
        <p>Both candidates satisfy the displayed checks. The current candidate changes {measurementCount(preview.changed_measurements)}.
          {' '}The comparison changes {measurementCount(comparison.preview.changed_measurements)}.</p>
        <p>No minimum repair cost was established.</p>
      </>}
      <button type="button" className="button secondary" onClick={() => {
        setValues(Object.fromEntries(comparison.edits.map(row => [row.assertion_id, row.value])))
        setVariable(comparison.preview.variable ?? '')
      }}>Use these values</button>
    </details>}
    {canSave && current && preview?.plan && <label>Evidence for the correction
      <select value={source} onChange={event => setSource(event.target.value)} disabled={busy}>
        <option value="">Choose a Source</option>
        {entries.filter(entry => entry.kind === 'source').map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
      </select>
    </label>}
    {canSave && current && preview?.plan && affectsObservations && <label>
      <input type="checkbox" checked={observationAcknowledged} disabled={busy}
        onChange={event => setAcknowledgedPlan(event.target.checked ? preview.plan : null)} />
      Keep earlier observations and record their differences as findings
    </label>}
    <div className="form-actions">
      {canSave && current && preview?.plan && <button type="button" className="button primary"
        disabled={busy || pending || !source || (affectsObservations && !observationAcknowledged)}
        onClick={() => onSave({ op: 'apply_operational_repair', base_evaluation: finding.id,
          source_id: source, plan: preview.plan!, measurements: review.edits,
          acknowledge_observation_findings: observationAcknowledged })}>Apply reviewed repair</button>}
      <button type="button" className="button secondary" onClick={onCancel} disabled={busy}>Cancel</button>
    </div>
  </section>
}

function previewError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) return 'Reopen the current finding before reviewing this repair.'
    if (error.status === 503) return 'The review did not finish. Try a smaller set of measurements.'
    if (error.fieldErrors[0]) return error.fieldErrors[0].message
  }
  return 'Could not review the saved finding.'
}

export function SavedOperationalRepair({ worldId, finding, entries, entryHref }: {
  worldId: string; finding: WikiOperationalCheck; entries: WikiEntry[]; entryHref: EntryHref
}) {
  const [saved, setSaved] = useState<WikiOperationalRepairApplication | null>()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState(false)
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    getOperationalRepairHistory(worldId, finding.id, controller.signal)
      .then(result => { if (!controller.signal.aborted) setSaved(result.application) })
      .catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [worldId, finding.id, open])
  return <details className="wiki-repair-option" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Saved repair evidence</summary>
    <div aria-live="polite">{error ? <p>Could not open saved repair evidence.</p> : saved === undefined ? <p>Loading saved repair…</p> : saved === null
      ? <p>No repair is linked to this finding.</p> : <>
        <p>Applied in review revision {saved.source_edit} · <a href={entryHref(saved.source_id, null)}>{entries.find(row => row.id === saved.source_id)?.name ?? 'Correction source'}</a></p>
        <ul>{saved.measurements.map(({ before, value }) => <li key={before.id}>
          <a href={entryHref(before.entry_id, before.from_tick) + '#wiki-record-' + before.id}>{before.entry} · {before.label}</a>
          {` · ${before.value} → ${value} ${entries.find(row => row.id === before.unit)?.name ?? before.unit}`}
        </li>)}</ul>
        {!!saved.preserved_observations?.length && <p>Earlier observations retained with source-changed findings.</p>}
        <ul aria-label="Linked findings">{saved.checked.map(row => <li key={row.check_id}>
          {row.entry_id && <>{entries.find(entry => entry.id === row.entry_id)?.name ?? 'Rule'}{' · '}</>}
          {row.id && <><a href={entryHref(row.subject_id, row.tick) + '#wiki-rule-check-' + row.id}>Prior finding at time {row.tick}</a>{' · '}</>}
          <a href={entryHref(row.subject_id, row.tick) + '#wiki-rule-check-' + row.result_id}>Resulting finding · {row.status}</a>
        </li>)}</ul>
      </>}</div>
  </details>
}
