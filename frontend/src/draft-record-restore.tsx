import { useRef, useState } from 'react'
import { getDraft, type Draft, type Edit } from './draft-api'

const restorableCollections = ['facts', 'rules'] as const

export function DraftRecordRestore({ draft, disabled, onCancel, onSave }: {
  draft: Draft; disabled: boolean; onCancel: () => void; onSave: (edits: Edit[], base: Draft) => void
}) {
  const [earlier, setEarlier] = useState<Draft>()
  const [selected, setSelected] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const source = useRef<HTMLInputElement>(null)
  const candidates = earlier ? restorableCollections.flatMap(collection =>
    Object.values(earlier.source[collection]).filter(record => !draft.source[collection][record.id])
      .map(record => ({
        pointer: '/' + collection + '/' + record.id,
        label: 'predicate' in record
          ? `${record.predicate.replaceAll('_', ' ')} · ${earlier.source.entities[record.subject_id]?.name ?? 'Former subject'} · time ${record.effective_from_tick}`
          : `${record.name} · ${record.template}`,
      }))) : []

  async function loadRevision() {
    const input = source.current
    if (!input || !input.reportValidity()) return
    setLoading(true)
    setError('')
    setEarlier(undefined)
    setSelected([])
    try {
      setEarlier(await getDraft(draft.world_id, { revision: input.valueAsNumber, draftId: draft.draft_id }))
    } catch {
      setError('Could not open that draft revision. Check its number and try again.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <form className="draft-sheet draft-form" aria-label="Restore removed facts or rules" onSubmit={event => {
      event.preventDefault()
      if (earlier && selected.length) {
        onSave(selected.map(pointer => ({ op: 'restore', pointer, from_revision: earlier.revision })), draft)
      }
    }}>
      <h2>Restore removed facts or rules</h2>
      <fieldset disabled={disabled || loading}>
        <label className="field">Saved draft revision
          <input ref={source} type="number" min={0} max={draft.revision - 1} step={1}
            defaultValue={draft.revision - 1} required autoFocus
            onChange={() => { setEarlier(undefined); setSelected([]); setError('') }} />
        </label>
        <button type="button" className="button secondary" onClick={() => void loadRevision()}>View revision</button>
        {error && <p role="alert">{error}</p>}
        {earlier && (candidates.length ? <fieldset>
          <legend>Removed records from revision {earlier.revision}</legend>
          {candidates.map(record => <label key={record.pointer}>
            <input type="checkbox" value={record.pointer} checked={selected.includes(record.pointer)}
              disabled={selected.length >= 40 && !selected.includes(record.pointer)}
              onChange={event => setSelected(event.currentTarget.checked
                ? [...selected, record.pointer] : selected.filter(pointer => pointer !== record.pointer))} />
            {record.label}
          </label>)}
        </fieldset> : <p role="status">This revision has no removed facts or rules.</p>)}
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={!selected.length}>Restore selected records</button>
          <button type="button" className="button secondary" onClick={onCancel}>Cancel</button>
        </div>
      </fieldset>
    </form>
  )
}
