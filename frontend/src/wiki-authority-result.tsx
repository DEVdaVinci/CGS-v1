import type { WikiEntry, WikiGrantAuthorityConclusion, WikiRuleValue } from './wiki-api'

export const authorityReasonLabels: Record<string, string> = {
  RAW_CONDITION_MET: 'Raw criterion met', RAW_CONDITION_UNMET: 'Raw criterion not met', RAW_INPUT_UNRESOLVED: 'Raw criterion needs evidence',
  CONDITION_MET: 'Criterion met', CONDITION_UNMET: 'Criterion not met', INPUT_UNRESOLVED: 'Input needs evidence',
  CLAUSE_WAIVED: 'Requirement waived', INSTRUMENT_UNAUTHORIZED: 'Issuing authority not established', INSTRUMENT_OUTSIDE_EFFECTIVE_TIME: 'Instrument outside its effective interval',
  INSTRUMENT_BENEFICIARY_OUTSIDE: 'Beneficiary outside this instrument’s scope', INSTRUMENT_SCOPE_MISMATCH: 'Instrument jurisdiction or operation does not match',
  INSTRUMENT_TARGET_REVIEW_REQUIRED: 'Target meaning needs review', INSTRUMENT_DISPLACED: 'Instrument displaced by a governing instrument',
  AUTHORITY_ADOPTION_REJECTED: 'Attempted amendment cannot establish its adoption', AUTHORITY_ADOPTION_UNRESOLVED: 'Amendment adoption needs independent evidence',
  SELF_AUTHORITY_EXCLUDED: 'Self-authorization excluded', CLAUSE_WAIVER_UNRESOLVED: 'Waiver needs evidence', REPLACEMENT_APPLIES: 'Replacement condition applies',
  REPLACEMENT_UNRESOLVED: 'Replacement needs evidence', PRIORITY_APPLIES: 'Authorized priority applies', PRIORITY_UNRESOLVED: 'Priority needs evidence',
  AUTHORITY_PRECEDENCE_CYCLE: 'Authority precedence cycle', CONDITIONAL_PRECEDENCE_CYCLE: 'Conditional precedence cycle',
  RECORDED_CORRECTION_APPLIED: 'Named editorial correction applied', AUTHORITY_REPLACEMENT_CONFLICT: 'Surviving replacements conflict',
}

export function AuthorityConclusion({ conclusion, entries, status }: { conclusion: WikiGrantAuthorityConclusion; entries: WikiEntry[]; status?: string }) {
  function value(item: WikiRuleValue | null): string {
    if (!item) return '—'
    if (item.kind === 'quantity') return `${item.decimal} ${item.unit}`
    if (item.kind === 'unknown') return item.reason ?? 'Needs evidence'
    if (item.kind === 'ref') return entries.find(entry => entry.id === item.ref?.id)?.name ?? 'Captured reference'
    if (item.kind === 'collection') return (item.members ?? []).map(value).join(', ')
    return String(item.value)
  }
  const result = conclusion.outcome?.value
  return <section aria-label="Captured authority conclusion">
    {'raw_value' in conclusion.precedence && <p>Combined raw criterion: {conclusion.precedence.raw_value === true ? 'satisfied' : conclusion.precedence.raw_value === false ? 'not satisfied' : 'unresolved'}.</p>}
    <p>Effective authority disposition: <strong>{status ?? (result?.kind === 'boolean' ? result.value ? 'passed' : 'failed' : 'unresolved')}</strong>.</p>
    <ul>{conclusion.reasons.map(reason => <li key={reason.id}>{authorityReasonLabels[reason.code] ?? reason.code.replaceAll('_', ' ').toLowerCase()}
      {(reason.actual || reason.expected) && <> · Actual {value(reason.actual)} · Required {value(reason.expected)}</>}
    </li>)}</ul>
    <details><summary>Captured issuing and precedence evidence</summary>
      <ul>{conclusion.revisions.map(id => <li key={id}>Pinned definition revision {id}</li>)}</ul>
      {conclusion.precedence.graph && <table><thead><tr><th>Captured clause</th><th>Eligible before priority</th><th>Governing</th></tr></thead>
        <tbody>{Object.entries(conclusion.precedence.graph.effective).map(([clause, effective]) => <tr key={clause}>
          <td>{clause}</td><td>{conclusion.precedence.states?.[clause] === null ? 'Unresolved' : conclusion.precedence.states?.[clause] ? 'Yes' : 'No'}</td>
          <td>{effective === null ? 'Unresolved' : effective ? 'Yes' : 'No'}</td></tr>)}</tbody></table>}
      {conclusion.precedence.adoption_cases?.map((candidate, index) => <details key={index}><summary>Possible adoption {index + 1}</summary>
        <ul>{Object.entries(candidate.choices).map(([revision, adopted]) => <li key={revision}>{adopted ? 'Amendment admitted' : 'Prior governing state retained'} · {revision}</li>)}</ul>
        <AuthorityConclusion conclusion={{ outcome: candidate.result.outcome, reasons: candidate.result.reasons,
          revisions: candidate.result.revisions ?? [], precedence: candidate.precedence }} entries={entries} />
      </details>)}
    </details>
  </section>
}
