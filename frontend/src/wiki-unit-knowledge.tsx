import { useEffect, useState } from 'react'
import type { WikiEntry, WikiUnitRate } from './wiki-api'
import { useUnitHistory, type UnitWorkspace } from './wiki-unit-history'

export type UnitRateLessonFields = { source_id: string }

type Selection = {
  onChange: (fields?: UnitRateLessonFields) => void
  onProtectionChange: (protectedLesson: boolean) => void
}

function NumericRateChoices({ workspace, entryId, entries, onChange, onProtectionChange }: Selection & {
  workspace: UnitWorkspace; entryId: string; entries: WikiEntry[]
}) {
  const { history, loading, error, more } = useUnitHistory(workspace, entryId)
  const [selected, setSelected] = useState('')
  const rates = history?.rates ?? []
  const numeric = (rate: WikiUnitRate) => rate.effective.from.kind === 'tick'
    && (rate.effective.until === null || rate.effective.until.kind === 'tick')
  const rate = rates.find(row => row.id === selected)
  const name = (id: string) => entries.find(item => item.id === id)?.name ?? 'Recorded entry'

  return <>
    <label className="field">Conversion revision<select value={selected} required disabled={loading} onChange={event => {
      const candidate = rates.find(item => item.id === event.currentTarget.value)
      setSelected(event.currentTarget.value)
      onChange(candidate && numeric(candidate) ? { source_id: candidate.id } : undefined)
      onProtectionChange(Boolean(candidate?.requires_author_only))
    }}>
      <option value="">{loading ? 'Loading rates…' : 'Choose an exact rate revision'}</option>
      {rates.map(item => <option key={item.id} value={item.id} disabled={!numeric(item)}>
        {item.from_unit.label} → {item.to_unit.label} · × {item.numerator}/{item.denominator} · {item.source_name}
        {item.replaced ? ' · superseded' : ''}{!numeric(item) ? ' · needs disclosed occurrence timing' : ''}
      </option>)}
    </select></label>
    {!loading && !rates.length && <p>No saved conversions from this unit article.</p>}
    {rate?.effective.from.kind === 'tick' && <p className="wiki-field-context">
      Declaration versions {rate.from_unit.revision} and {rate.to_unit.revision} · Effective from {rate.effective.from.tick}
      {rate.effective.until?.kind === 'tick' && ' until ' + rate.effective.until.tick}
      {rate.context_ids.length > 0 && ' · ' + rate.context_ids.map(name).join(', ')}
      {rate.requires_author_only && ' · Choose Author only to record this protected rate.'}
    </p>}
    {history?.next_rate && <button type="button" className="button secondary" disabled={loading}
      onClick={() => void more('rates')}>Load older conversion revisions</button>}
    {error && <p role="alert">{error}</p>}
  </>
}

export function UnitRateLessonPicker({ worldId, sourceEdit, entries, onChange, onProtectionChange }: Selection & {
  worldId: string; sourceEdit: number; entries: WikiEntry[]
}) {
  const [entryId, setEntryId] = useState('')
  useEffect(() => { onChange(undefined); onProtectionChange(false) }, [sourceEdit, onChange, onProtectionChange])
  return <>
    <label className="field">From unit article<select required value={entryId} onChange={event => {
      setEntryId(event.currentTarget.value)
      onChange(undefined)
      onProtectionChange(false)
    }}>
      <option value="">Choose a Resource or Trait</option>
      {entries.filter(item => item.kind === 'resource' || item.kind === 'trait').map(item => (
        <option key={item.id} value={item.id}>{item.name}</option>
      ))}
    </select></label>
    {entryId && <NumericRateChoices key={entryId + ':' + sourceEdit} workspace={{ worldId, sourceEdit }} entryId={entryId}
      entries={entries} onChange={onChange} onProtectionChange={onProtectionChange} />}
  </>
}
