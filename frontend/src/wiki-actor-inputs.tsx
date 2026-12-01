import { isWikiActor, type WikiEntry, type WikiRuleValue } from './wiki-api'

export function referenceDomain(domain: string) {
  return !domain.startsWith('quantity:') && !domain.startsWith('many:') && !['boolean', 'text'].includes(domain)
}

export function emptyActorInput(domain: string): WikiRuleValue {
  if (domain.startsWith('many:')) return { kind: 'collection', members: [] }
  if (domain.startsWith('quantity:')) return { kind: 'quantity', decimal: '0', unit: domain.slice(9) }
  if (domain === 'boolean') return { kind: 'boolean', value: false }
  if (domain === 'text') return { kind: 'text', value: '' }
  return { kind: 'ref', ref: { kind: domain.replace(/^ref:/, ''), id: '' } }
}

export function ActorInput({ label, domain, value, entries, onChange, depth = 0 }: {
  label: string; domain: string; value: WikiRuleValue; entries: WikiEntry[]; onChange: (value: WikiRuleValue) => void; depth?: number
}) {
  const unresolved = value.kind === 'unknown'
  const type = domain.replace(/^ref:/, '')
  return <fieldset><legend>{label}</legend>
    <label><input type="checkbox" checked={unresolved} onChange={event => onChange(event.currentTarget.checked
      ? { kind: 'unknown', reason: 'This mechanism input is unresolved in the knowledge check.' } : emptyActorInput(domain))} />{label} unresolved</label>
    {!unresolved && (domain.startsWith('many:') ? <>
      {(value.members ?? []).map((member, index) => <div key={index}>
        <ActorInput label={`${label} ${index + 1}`} domain={domain.slice(5)} value={member} entries={entries} depth={depth + 1}
          onChange={next => onChange({ kind: 'collection', members: (value.members ?? []).map((item, at) => at === index ? next : item) })} />
        <button type="button" className="button secondary" onClick={() => onChange({ kind: 'collection', members: (value.members ?? []).filter((_, at) => at !== index) })}>Remove {label} {index + 1}</button>
      </div>)}
      <button type="button" className="button secondary" disabled={(value.members?.length ?? 0) >= 512 || depth >= 31}
        onClick={() => onChange({ kind: 'collection', members: [...(value.members ?? []), emptyActorInput(domain.slice(5))] })}>Add {label} member</button>
    </> : domain.startsWith('quantity:') ? <label className="field">{label} · {entries.find(item => item.id === domain.slice(9) && item.kind === 'resource')?.name ?? domain.slice(9)}
      <input required inputMode="decimal" value={value.decimal ?? ''} onChange={event => onChange({ kind: 'quantity', decimal: event.currentTarget.value, unit: domain.slice(9) })} /></label>
      : domain === 'boolean' ? <label className="field">{label}<select value={String(value.value ?? false)} onChange={event => onChange({ kind: 'boolean', value: event.currentTarget.value === 'true' })}>
        <option value="true">True</option><option value="false">False</option></select></label>
        : domain === 'text' ? <label className="field">{label}<input maxLength={2048} value={String(value.value ?? '')} onChange={event => onChange({ kind: 'text', value: event.currentTarget.value })} /></label>
          : <label className="field">{label}<select required value={value.ref?.id ?? ''} onChange={event => onChange({ kind: 'ref', ref: { kind: type, id: event.currentTarget.value } })}>
            <option value="">Choose a known entry</option>{entries.filter(item => type === 'character' ? isWikiActor(item) : item.kind === type).map(item =>
              <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>)}
  </fieldset>
}
