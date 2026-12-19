import { useState } from 'react'
import type { WikiEntry, WikiRatingRule } from './wiki-api'

type Term = WikiRatingRule['effective']['terms'][number]
type Citation = { id: string; kind: string }

export function useRuleFrame(rule: WikiRatingRule | undefined, at: number | null) {
  const [terms, setTerms] = useState<Term[]>(() => rule?.effective.terms ??
    [{ kind: 'lower', tick: at ?? 0, inclusive: true }])
  const [sources, setSources] = useState(() => (rule?.source ?? []) as Citation[])
  return { terms, setTerms, sources, setSources,
    fields: { effective: { ...rule?.effective, kind: 'constraints' as const, terms }, source: sources.filter(s => s.id) } }
}

export function RuleFrame({ frame, entries, disabled, sourceLabel = 'Rule source', repeatedTerms = false }: {
  frame: ReturnType<typeof useRuleFrame>; entries: WikiEntry[]; disabled?: boolean; sourceLabel?: string; repeatedTerms?: boolean
}) {
  const { terms, setTerms, sources, setSources } = frame
  const options = entries.filter(item => item.kind === 'source')
  return <>
    <fieldset disabled={disabled}><legend>Effective dates</legend>
      {terms.map((term, i) => {
        const replace = (next: Term) => setTerms(terms.map((item, j) => j === i ? next : item))
        const label = term.kind === 'lower' ? 'Effective from' : term.kind === 'upper' ? 'Effective until' : 'Exact time'
        return <div key={i}>
          <label className="field">{label}<input required type="number" min="0" max={Number.MAX_SAFE_INTEGER}
            value={Number.isNaN(term.tick) ? '' : term.tick}
            onChange={event => replace({ ...term, tick: event.currentTarget.valueAsNumber })} /></label>
          {term.kind !== 'exact' && <label><input type="checkbox" checked={term.inclusive}
            onChange={event => replace({ ...term, inclusive: event.currentTarget.checked })} />Include {term.kind === 'lower' ? 'start' : 'end'} time</label>}
          <button type="button" className="button secondary" disabled={repeatedTerms && terms.length === 1}
            onClick={() => setTerms(terms.filter((_, j) => j !== i))}>Remove {label.toLowerCase()}</button>
        </div>
      })}
      {(['lower', 'upper', 'exact'] as const).map(kind => (repeatedTerms || !terms.some(term => term.kind === kind)) &&
        <button key={kind} type="button" className="button secondary" disabled={terms.length >= 512} onClick={() => setTerms([...terms,
          kind === 'exact' ? { kind, tick: NaN } : { kind, tick: NaN, inclusive: kind === 'lower' }])}>
          Add {kind === 'lower' ? 'start' : kind === 'upper' ? 'end' : 'exact time'}
        </button>)}
    </fieldset>
    <fieldset disabled={disabled}><legend>Sources in citation order</legend>
      {(sources.length ? sources : [{ kind: 'source', id: '' }]).map((source, i) => <div key={i}>
        <label className="field">{sourceLabel}{i ? ' ' + (i + 1) : ''}<select value={source.id} required={sources.length > 0}
          onChange={event => {
            const next = [...sources]
            next[i] = { ...source, id: event.currentTarget.value, kind: 'source' }
            setSources(next)
          }}>
          <option value="">No source selected</option>
          {source.id && !options.some(item => item.id === source.id) && <option value={source.id}>
            {entries.find(item => item.id === source.id)?.name ?? source.id} ({source.kind})
          </option>}
          {options.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        {sources.length > 0 && <button type="button" className="button secondary"
          onClick={() => setSources(sources.filter((_, j) => j !== i))}>Remove source {i + 1}</button>}
      </div>)}
      {sources.length > 0 && <button type="button" className="button secondary" disabled={sources.some(item => !item.id)}
        onClick={() => setSources([...sources, { kind: 'source', id: '' }])}>Add another source</button>}
    </fieldset>
  </>
}
