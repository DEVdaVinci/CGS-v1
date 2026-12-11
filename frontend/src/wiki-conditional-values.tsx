import type { WikiRuleValue } from './wiki-api'

export function ConditionalValues({ reasons, describe }: {
  reasons: { code: string; actual?: unknown }[]
  describe: (value: WikiRuleValue) => string
}) {
  const choices = reasons.filter(reason => reason.code === 'CONDITIONAL_VALUE_ALTERNATIVES')
  if (!choices.length) return null

  return <section aria-label="Possible conditional values">
    <h4>Possible conditional values</h4>
    {choices.map((reason, index) => {
      const members = (reason.actual as WikiRuleValue | null)?.members ?? []
      const values = Object.fromEntries(members.flatMap((member, position) =>
        position % 2 === 0 && member.kind === 'text' && members[position + 1]
          ? [[String(member.value), members[position + 1]]] : [])) as Record<string, WikiRuleValue>
      return <div key={index}>
        {values.output?.kind === 'text' && <h5>{values.output.value}</h5>}
        {values.needs_common_unit?.value === true && <p>Choose a common unit before using this output in a calculation.</p>}
        <dl>
          {(['when_true', 'when_false'] as const).map(arm => {
            const value = values[arm]
            return <div key={arm}>
              <dt>{arm === 'when_true' ? 'If the condition is true' : 'If the condition is false'}</dt>
              <dd>{value?.kind === 'unknown' ? value.reason : value && describe(value)}</dd>
            </div>
          })}
        </dl>
      </div>
    })}
  </section>
}
