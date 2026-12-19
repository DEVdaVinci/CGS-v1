import type { WikiEntry, WikiGrantAuthorityConclusion, WikiRuleValue } from './wiki-api'

export function reasonOperands({ actual, expected }: { actual: WikiRuleValue | null; expected: WikiRuleValue | null },
  display: (value: WikiRuleValue | null) => string) {
  const inputs = [actual, expected].filter(value => value !== null)
  if (!inputs.length) return ''
  if (inputs.every(value => value.kind === 'boolean' || value.kind === 'unknown')) {
    return 'Inputs ' + inputs.map(display).join(', ')
  }
  return `Actual ${display(actual)} · Required ${display(expected)}`
}

export const authorityReasonLabels: Record<string, string> = {
  RAW_CONDITION_MET: 'Raw criterion met', RAW_CONDITION_UNMET: 'Raw criterion not met', RAW_INPUT_UNRESOLVED: 'Raw criterion needs evidence',
  CONDITION_MET: 'Criterion met', CONDITION_UNMET: 'Criterion not met', INPUT_UNRESOLVED: 'Input needs evidence',
  CLAUSE_WAIVED: 'Requirement waived', INSTRUMENT_UNAUTHORIZED: 'Issuing authority not established', INSTRUMENT_OUTSIDE_EFFECTIVE_TIME: 'Instrument outside its effective interval',
  INSTRUMENT_BENEFICIARY_OUTSIDE: 'Instrument applicability predicate not met', INSTRUMENT_SCOPE_MISMATCH: 'Instrument jurisdiction or operation does not match',
  INSTRUMENT_TARGET_REVIEW_REQUIRED: 'Target meaning needs review', INSTRUMENT_DISPLACED: 'Instrument displaced by a governing instrument',
  AUTHORITY_ADOPTION_REJECTED: 'Attempted amendment cannot establish its adoption', AUTHORITY_ADOPTION_UNRESOLVED: 'Amendment adoption needs independent evidence',
  SELF_AUTHORITY_EXCLUDED: 'Self-authorization excluded', CLAUSE_WAIVER_UNRESOLVED: 'Waiver needs evidence', REPLACEMENT_APPLIES: 'Replacement condition applies',
  REPLACEMENT_UNRESOLVED: 'Replacement needs evidence', PRIORITY_APPLIES: 'Authorized priority applies', PRIORITY_UNRESOLVED: 'Priority needs evidence',
  AUTHORITY_PRECEDENCE_CYCLE: 'Authority precedence cycle', CONDITIONAL_PRECEDENCE_CYCLE: 'Conditional precedence cycle',
  RECORDED_CORRECTION_APPLIED: 'Named editorial correction applied', AUTHORITY_REPLACEMENT_CONFLICT: 'Surviving replacements conflict',
  ENACTMENT_OUTSIDE_DISPLACEMENT_SCOPE: 'This successor is outside the named beneficiary scope; only applicable prior force is considered',
  AUTHORITY_TEMPORAL_PROVEN: 'Authority conclusion determined across captured histories',
  AUTHORITY_TEMPORAL_UNDETERMINED: 'Authority conclusion depends on unresolved history',
  AUTHORITY_TEMPORAL_CONFLICT: 'Conflicting captured authority history',
  LAW_CLASS_SCOPE_MATCH: 'Subject belongs to the governing Class', LAW_CLASS_SCOPE_OUTSIDE: 'Subject is outside the governing Class',
  LAW_CLASS_SCOPE_UNRESOLVED: 'Membership in the governing Class needs evidence',
  LAW_SCOPE_OUTSIDE: 'The subject is outside the governing scope in every captured history',
  LAW_ADOPTION_PROVEN: 'Independent authority to adopt this law was established',
  LAW_ADOPTION_REJECTED: 'The amendment lacks authority to displace the earlier governing law',
  LAW_ADOPTION_UNRESOLVED: 'Adoption of the amendment needs independent evidence',
  LAW_POWER_NOT_YET_ISSUED: 'The lawmaking power was first issued after this authority check',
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
  const disposition = conclusion.outcome?.type === 'decision' && result?.kind === 'boolean'
    ? result.value ? 'permitted' : 'forbidden'
    : status ?? (result?.kind === 'boolean' ? result.value ? 'passed' : 'failed' : 'unresolved')
  return <section aria-label="Captured authority conclusion">
    {'raw_value' in conclusion.precedence && <p>Combined raw criterion: {conclusion.precedence.raw_value === true ? 'satisfied' : conclusion.precedence.raw_value === false ? 'not satisfied' : 'unresolved'}.</p>}
    <p>Effective authority disposition: <strong>{disposition}</strong>.</p>
    <ul>{conclusion.reasons.map(reason => {
      const operands = reasonOperands(reason, value)
      return <li key={reason.id}>{authorityReasonLabels[reason.code] ?? reason.code.replaceAll('_', ' ').toLowerCase()}
        {operands && ' · ' + operands}
      </li>
    })}</ul>
    <details><summary>Captured issuing and precedence evidence</summary>
      {conclusion.precedence.governing_revision && <p>Applicable governing revision {conclusion.precedence.governing_revision.id}</p>}
      {conclusion.precedence.enactments && <section aria-label="Captured enactment scope">
        {Object.entries(conclusion.precedence.enactments).map(([revision, enactment]) => <div key={revision}>
          <p>{enactment.scope.kind === 'exact_scope' ? 'Exact displacement scope: ' + Object.entries(enactment.scope.bindings ?? {}).map(([role, party]) =>
            `${role}: ${entries.find(entry => entry.id === party.id)?.name ?? 'Saved beneficiary'}`).join(', ') : enactment.scope.kind === 'universal_scope'
            ? 'All beneficiaries under independently established scope.' : 'Earlier recorded amendment scope.'}</p>
          <p>{enactment.outside_scope ? 'Outside this query’s displacement scope. Adoption was not assessed for this query.'
            : enactment.adopted === true ? 'Independent issuance established.' : enactment.adopted === false ? 'Independent issuance rejected; only applicable prior force is considered.' : 'Independent issuance needs evidence.'}</p>
          {!enactment.outside_scope && enactment.adopted === true && enactment.predecessor && conclusion.reasons.some(reason =>
            reason.code === 'INSTRUMENT_BENEFICIARY_OUTSIDE' && reason.evidence.some(evidence => evidence.id === revision)) &&
            <p>The adopted successor’s applicability predicate is not met. Its predecessor stays displaced within this scope.</p>}
          <details><summary>Saved instrument references</summary><p>Instrument revision {revision}</p>
            {enactment.predecessor && <p>Prior governing revision {enactment.predecessor}</p>}
            {enactment.issuance_path.map(id => <p key={id}>Issuing evidence revision {id}</p>)}
          </details>
        </div>)}
      </section>}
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
