import { useEffect, useState } from 'react'
import { ApiError } from './api'
import { getWikiWorkingHistory, type WikiRuleValue, type WikiWorkingHistory } from './wiki-api'

export function WorkingHistory({ worldId, captureId, display }: {
  worldId: string; captureId: string; display: (value: WikiRuleValue) => string
}) {
  const [history, setHistory] = useState<WikiWorkingHistory>()
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [historical, setHistorical] = useState(false)
  useEffect(() => { setHistory(undefined); setError(''); setHistorical(false) }, [captureId, worldId])
  async function load(past = false, offset = 0) {
    setBusy(true); setError('')
    try {
      const next = await getWikiWorkingHistory(worldId, captureId, past, offset)
      setHistory(previous => offset && previous ? { ...next, cases: [...previous.cases, ...next.cases] } : next)
      setHistorical(past)
    }
    catch (failure) {
      if (failure instanceof ApiError && failure.code === 'STALE_WIKI') { setHistorical(true); setError('The Wiki changed. These proposal histories belong to an earlier captured source.') }
      else setError('The captured proposal histories could not be read.')
    } finally { setBusy(false) }
  }
  const position = (point: string) => point === '@clock-origin' ? 'time 0'
    : point.startsWith('@query-position:') ? 'query time ' + point.slice(16)
      : history?.events.find(row => row.id === point)?.name ?? 'captured occurrence'
  const condition = (term: { left: string; right: string; upper: number }) => {
    const left = position(term.left), right = position(term.right)
    return term.upper === 0 ? `${left} is at or before ${right}` : term.upper === -1 ? `${left} is before ${right}`
      : term.upper < 0 ? `${left} is at least ${-term.upper} ticks before ${right}` : `${left} is no later than ${term.upper} ticks after ${right}`
  }
  const argumentOrder = ['holder', 'subject', 'resource', 'field', 'before', 'delta', 'value', 'after', 'origin', 'destination']
  return <section aria-label="Captured proposal histories">
    <p>These cases keep each balance, operation and conclusion together. They do not spend resources or assign dates to unknown occurrences.</p>
    {!history && <button type="button" className="button secondary" disabled={busy} onClick={() => void load(historical)}>
      {busy ? 'Reading captured histories…' : historical ? 'Read earlier captured histories' : 'Show captured proposal histories'}</button>}
    {error && <p role="status">{error}</p>}
    {history && <>
      <p>Captured source {history.source_edit} · query time {history.tick}{historical ? ' · historical' : ''} · {history.cases.length} of {history.total_cases} cases</p>
      <ol>{history.cases.map((row, index) => <li key={index}>
        <strong>Case {index + 1}: {row.result?.allowed === true ? 'Eligible' : row.result?.allowed === false ? 'Ineligible'
          : row.result?.code === 'MECHANISM_READY' ? 'Ready' : 'Unresolved'}</strong>
        <p>{row.result?.code.replaceAll('_', ' ').toLowerCase() ?? row.state}</p>
        {row.conditions.length > 0 && <ul aria-label={'Case ' + (index + 1) + ' conditions'}>{row.conditions.map((term, termIndex) => <li key={termIndex}>
          {condition(term)}
        </li>)}</ul>}
        {row.result && <>
          {(row.result.gates ?? []).map(gate => <div key={gate.purpose}>
            <p>{gate.purpose === 'acquisition' ? 'Acquisition' : 'Retention'} at time {gate.tick}: {gate.assessment.status === 'outside' ? 'no governing rule' : gate.assessment.status}</p>
            {gate.assessment.rules.map((rule, ruleIndex) => <ul key={ruleIndex}>{rule.checks.map((check, checkIndex) => <li key={checkIndex}>
              {display({ kind: 'ref', ref: { id: check.trait_id, kind: 'trait' } })}: actual {check.actual ?? 'Unresolved'} · required {check.minimum} · {check.status}
            </li>)}</ul>)}
          </div>)}
          {row.result.effects.length === 0 && row.result.provisional.length > 0 && <p>Provisional steps only; excluded from the complete effects bundle.</p>}
          <ol>{(row.result.effects.length ? row.result.effects : row.result.provisional).map((effect, effectIndex) => <li key={effectIndex}>
            {Object.entries(effect.arguments).sort(([first], [second]) => {
              const rank = (name: string) => argumentOrder.includes(name) ? argumentOrder.indexOf(name) : argumentOrder.length
              return rank(first) - rank(second) || first.localeCompare(second)
            }).map(([name, value]) => `${name.replaceAll('_', ' ')}: ${display(value)}`).join(' · ')}
          </li>)}</ol>
          {Object.keys(row.result.outputs ?? {}).length > 0 && <ul>{Object.entries(row.result.outputs ?? {}).map(([name, value]) => <li key={name}>{name}: {display(value)}</li>)}</ul>}
        </>}
      </li>)}</ol>
      {history.next_offset !== null && <button type="button" className="button secondary" disabled={busy} onClick={() => void load(historical, history.next_offset!)}>
        {busy ? 'Reading more histories…' : 'Show more captured cases'}</button>}
    </>}
  </section>
}
