import { useEffect, useRef, useState } from 'react'
import { getWikiGrantProof, type WikiEntry, type WikiGrantEvaluation, type WikiGrantProof, type WikiTemporalEvidence } from './wiki-api'
import { TemporalEvidence } from './wiki-temporal-evidence'

export function GrantTemporalProof({ worldId, proofId, at, entries, entryHref }: {
  worldId: string; proofId: string; at: number; entries: WikiEntry[]; entryHref: (id: string, at: number | null) => string
}) {
  const [proof, setProof] = useState<WikiGrantProof>(), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const active = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => active.current?.abort(), [proofId])
  async function open() {
    active.current?.abort()
    const controller = new AbortController(); active.current = controller
    setBusy(true); setError('')
    try { setProof(await getWikiGrantProof(worldId, proofId, controller.signal)) }
    catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not reopen the captured grant history.') }
    finally { if (!controller.signal.aborted) setBusy(false) }
  }
  if (!proof) return <><button type="button" className="button secondary" disabled={busy} onClick={() => void open()}>
    {busy ? 'Opening captured history…' : 'Show captured grant history'}</button>{error && <p role="alert">{error}</p>}</>
  const snapshot = proof.snapshot
  const interval = snapshot.intervals.find(row => row.from_tick <= at && (row.until_tick === null || at < row.until_tick))
  if (!interval) return <p role="alert">The captured proof does not cover this query. This result needs a compatible reader.</p>
  const cases = interval.cases.map(index => snapshot.regions[index])
  const diagnostics: NonNullable<WikiTemporalEvidence['diagnostics']> = cases.map(row => {
    const packet: { status: string; rules: WikiGrantEvaluation['rules'] } | null = row.value_json ? JSON.parse(row.value_json) : null
    return { reasons: packet ? packet.rules.flatMap(rule => rule.checks.map(check => ({
      id: rule.revision_id + '.' + check.clause, code: check.status === 'passed' ? 'CONDITION_MET' : check.status === 'failed' ? 'CONDITION_UNMET' : 'INPUT_UNRESOLVED',
      actual: check.actual === null ? { kind: 'unknown' as const, reason: 'The actual rating is unresolved in this captured history.' }
        : { kind: 'quantity' as const, decimal: check.actual, unit: 'rating_level' },
      expected: { kind: 'quantity' as const, decimal: check.minimum, unit: 'rating_level' },
    }))) : [{ id: 'conflict', code: 'INPUT_UNRESOLVED', actual: { kind: 'unknown', reason: 'Captured temporal evidence conflicts.' }, expected: null }] }
  })
  const capture: WikiTemporalEvidence = { kind: 'canonical_temporal_expression_snapshot', version: 2, id: proof.id,
    reads: snapshot.reads, positions: [], regions: cases.map(row => ({ state: row.state })), diagnostics }
  return <section aria-label="Captured grant history">
    <p>{snapshot.query.kind === 'tick' ? `Captured assessment at time ${snapshot.query.tick}.`
      : `These conclusions hold throughout time ${interval.from_tick}${interval.until_tick === null ? ' onward' : ' until ' + interval.until_tick + ' (exclusive)'}.`}
      {' '}Occurrence dates retain their captured uncertainty.</p>
    {interval.conflict && <p role="status">The captured temporal constraints conflict.</p>}
    {cases.some(row => row.details?.conflicting_traits?.length) && <p role="status">Some captured rating evidence conflicts; inspect the affected histories.</p>}
    <TemporalEvidence capture={capture} entries={entries} entryHref={entryHref} />
  </section>
}
