import { useEffect, useState } from 'react'
import { request } from './api'

export type ContextScope = { workspace_ids: string[]; wiki_ids: string[]; read_only_ids: string[] }
type ContextOption = { id: string; kind: string; title: string; linked_ids?: string[] }
type ContextOptions = { workspace: ContextOption[]; wiki: ContextOption[] }
type SelectionField = 'workspace_ids' | 'wiki_ids'

function emptyScope(): ContextScope {
  return { workspace_ids: [], wiki_ids: [], read_only_ids: [] }
}

export function restrictContextScope(scope: ContextScope | undefined, includeWorkspace: boolean, includeWiki: boolean) {
  if (!scope) return undefined
  const workspace_ids = includeWorkspace ? scope.workspace_ids : []
  const wiki_ids = includeWiki ? scope.wiki_ids : []
  return { workspace_ids, wiki_ids, read_only_ids: scope.read_only_ids.filter(id => workspace_ids.includes(id) || wiki_ids.includes(id)) }
}

export function ContextScopePanel({ sessionId, includeWorkspace, includeWiki, value, onChange, report }: {
  sessionId: string; includeWorkspace: boolean; includeWiki: boolean; value: ContextScope | undefined;
  onChange: (value: ContextScope | undefined) => void; report: (error: unknown) => void
}) {
  const [options, setOptions] = useState<ContextOptions>()
  const [search, setSearch] = useState('')
  const [limit, setLimit] = useState(80)
  const enabled = value !== undefined
  useEffect(() => {
    if (!enabled || !sessionId) return
    const controller = new AbortController()
    setOptions(undefined)
    void request<ContextOptions>('/authoring/sessions/' + sessionId + '/context-options', { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setOptions(result) }, error => { if (!controller.signal.aborted) report(error) })
    return () => controller.abort()
  }, [enabled, sessionId, report])

  function select(field: SelectionField, id: string, checked: boolean) {
    if (!value) return
    const ids = checked ? [...value[field], id] : value[field].filter(item => item !== id)
    onChange({ ...value, [field]: ids, read_only_ids: checked ? value.read_only_ids : value.read_only_ids.filter(item => item !== id) })
  }
  function reserve(id: string, checked: boolean) {
    if (!value) return
    onChange({ ...value, read_only_ids: checked ? [...value.read_only_ids, id] : value.read_only_ids.filter(item => item !== id) })
  }
  const sections: { title: string; field: SelectionField; options: ContextOption[] }[] = []
  if (includeWorkspace) sections.push({ title: 'Saved authoring records', field: 'workspace_ids', options: options?.workspace || [] })
  if (includeWiki) sections.push({ title: 'Wiki records', field: 'wiki_ids', options: options?.wiki || [] })
  const selected = value ? value.workspace_ids.length + value.wiki_ids.length : 0
  return <div className="authoring-fields">
    <label className="authoring-check"><input type="checkbox" checked={enabled}
      disabled={!includeWorkspace && !includeWiki}
      onChange={event => { setSearch(''); setLimit(80); onChange(event.target.checked ? emptyScope() : undefined) }} />Choose individual comparison records and read-only references</label>
    {value && <>
      <p className="muted">{selected} selected · {value.read_only_ids.length} read-only. Only checked records are supplied for comparison. Read-only records can be referenced or confirmed, and their exact identities are protected from proposed changes.</p>
      <p className="muted">For an editable saved record, include every directly linked saved record to preserve its current links. Read-only reference detail omits excluded links.</p>
      <label className="field">Find context records<input value={search} onChange={event => { setSearch(event.target.value); setLimit(80) }} /></label>
      {!options && <p role="status">Loading permitted comparison records…</p>}
      {options && sections.map(section => {
        const matches = section.options.filter(row => (row.title + ' ' + row.kind).toLowerCase().includes(search.toLowerCase()))
        const shown = matches.slice(0, limit)
        return <fieldset key={section.field} className="authoring-fields"><legend>{section.title}</legend>
          {!matches.length && <p className="muted">No matching permitted records.</p>}
          {shown.map(row => {
            const checked = value[section.field].includes(row.id)
            const readOnly = value.read_only_ids.includes(row.id)
            const missing = row.linked_ids?.filter(id => !value.workspace_ids.includes(id)).length || 0
            return <div key={row.id} className="authoring-actions">
              <label className="authoring-check"><input type="checkbox" checked={checked}
                onChange={event => select(section.field, row.id, event.target.checked)} />{row.title} ({row.kind.replaceAll('_', ' ')})</label>
              {checked && <label className="authoring-check"><input type="checkbox" checked={readOnly}
                onChange={event => reserve(row.id, event.target.checked)} aria-label={'Read only — ' + row.title} />Read only</label>}
              {checked && !readOnly && missing > 0 && <span className="muted">{missing} linked record{missing === 1 ? '' : 's'} still required</span>}
            </div>
          })}
          {matches.length > limit && <button className="button secondary" type="button" onClick={() => setLimit(old => old + 80)}>Show more context records</button>}
        </fieldset>
      })}
    </>}
  </div>
}
