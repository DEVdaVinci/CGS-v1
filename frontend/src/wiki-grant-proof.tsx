import { useEffect, useRef, useState } from 'react'
import { getWikiGrantProof, type WikiEntry, type WikiGrantEvaluation, type WikiGrantProof, type WikiTemporalEvidence } from './wiki-api'
import { TemporalEvidence } from './wiki-temporal-evidence'
import { AuthorityConclusion } from './wiki-authority-result'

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
  return <CapturedGrantHistory proof={proof} at={at} entries={entries} entryHref={entryHref} />
}

export function CapturedGrantHistory({ proof, at, entries, entryHref }: { proof: WikiGrantProof; at: number; entries: WikiEntry[]; entryHref: (id: string, at: number | null) => string }) {
  const [caseLimit, setCaseLimit] = useState(8)
  const snapshot = proof.snapshot
  if (proof.version !== snapshot.version || (snapshot.version === 1 ? snapshot.profile !== 'cgs.grant-shared-history.v1'
    : snapshot.profile !== 'cgs.grant-authority-shared-history.v1')) return <p role="alert">This captured grant needs its compatible reader.</p>
  const legacy = snapshot.version === 1 ? snapshot : snapshot.legacy
  const authorities = snapshot.version === 2 ? snapshot.authorities : []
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
    reads: [...legacy.reads, ...authorities.flatMap(row => row.temporal_reads ?? [])], positions: authorities.flatMap(row => row.positions ?? []),
    regions: cases.map(row => ({ state: row.state })), diagnostics }
  return <section aria-label="Captured grant history">
    <p>{snapshot.query.kind === 'tick' ? `Captured assessment at time ${snapshot.query.tick}.`
      : `These conclusions hold throughout time ${interval.from_tick}${interval.until_tick === null ? ' onward' : ' until ' + interval.until_tick + ' (exclusive)'}.`}
      {' '}Occurrence dates retain their captured uncertainty.</p>
    {interval.conflict && <p role="status">The captured temporal constraints conflict.</p>}
    {cases.some(row => row.details?.conflicting_traits?.length || row.details?.legacy?.conflicting_traits?.length) && <p role="status">Some captured rating evidence conflicts; inspect the affected histories.</p>}
    <TemporalEvidence capture={capture} entries={entries} entryHref={entryHref} />
    {snapshot.version === 2 && <section aria-label="Captured authority grant cases"><h4>Joint qualification cases</h4>
      <p>Each case combines rating criteria and authority in one captured history.</p>
      {cases.slice(0, caseLimit).map((row, index) => {
        const packet: { status: string; rules: WikiGrantEvaluation['rules'] } | null = row.value_json ? JSON.parse(row.value_json) : null
        return <details key={index} open><summary>Qualification case {index + 1} · {packet?.status ?? row.state}</summary>
          {packet?.rules.filter(rule => rule.mode === 'authority').map(rule => rule.authority && 'outcome' in rule.authority
            ? <AuthorityConclusion key={rule.revision_id} conclusion={rule.authority} entries={entries} status={rule.status} /> : null)}
        </details>
      })}
      {caseLimit < cases.length && <button type="button" className="button secondary" onClick={() => setCaseLimit(current => current + 8)}>Show more qualification cases</button>}
    </section>}
  </section>
}
