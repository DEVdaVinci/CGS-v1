import { useEffect, useRef, useState } from 'react'
import { request, type SignedInSession } from './api'
import { trackedAuthoringPost } from './authoring-recovery'

type LegacySource = { world_id: string; draft_id: string; revision: number; digest: string }
type LegacyIssue = { pointer: string; code: string; message: string; blocking: boolean }
type LegacyItem = {
  id: string; kind: string; status: 'new' | 'already_imported'; current_revision?: number
  payload: { title: string; description: string; links: { relation: string; target: string; role: string; qualifier: string }[] }
  current_payload?: { title: string; description: string }
  legacy_origin: { collection: 'entities' | 'links'; record_id: string; pointer: string }
}
type LegacyGroup = { id: string; eligible: boolean; items: LegacyItem[]; issues: LegacyIssue[] }
type LegacyPreview = { source: LegacySource; groups: LegacyGroup[]; issues: LegacyIssue[]; digest: string }
type LegacyImportResult = { workspace_revision: number; effects: { id: string; revision: number; status: 'created' | 'already_imported' }[] }

function originalDraftUrl(source: LegacySource, entry?: string) {
  const query = new URLSearchParams({ draft: source.draft_id, revision: String(source.revision) })
  if (entry) query.set('entry', entry)
  return `/worlds/${source.world_id}/draft/?${query}`
}

function LegacyIssues({ issues }: { issues: LegacyIssue[] }) {
  return <ul>{issues.map((issue, index) => <li key={`${issue.pointer}-${issue.code}-${index}`}>
    <strong>{issue.blocking ? 'Held · ' : 'Retained in original · '}</strong>{issue.message}
    <div className="muted">{issue.pointer}</div>
  </li>)}</ul>
}

export function LegacyImportPanel({ account, workspaceId, report, refreshed }: {
  account: SignedInSession; workspaceId: string
  report: (error: unknown) => void; refreshed: () => Promise<void>
}) {
  const [preview, setPreview] = useState<LegacyPreview>()
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const scope = `${account.account_id}:${workspaceId}`
  const activeScope = useRef(scope)
  activeScope.current = scope
  const path = `/workspaces/${workspaceId}/legacy-import`
  const itemsById = new Map((preview?.groups || []).flatMap(group => group.items.map(item => [item.id, item] as const)))

  useEffect(() => {
    setPreview(undefined)
    setSelected([])
    setBusy(false)
    setNotice('')
  }, [scope])

  async function inspect() {
    setBusy(true)
    setPreview(undefined)
    setSelected([])
    setNotice('')
    try {
      const result = await request<LegacyPreview>('/authoring' + path)
      if (activeScope.current === scope) setPreview(result)
    } catch (error) {
      if (activeScope.current === scope) report(error)
    } finally {
      if (activeScope.current === scope) setBusy(false)
    }
  }

  async function confirm() {
    if (!preview) return
    const groups = preview.groups.filter(group => group.eligible && selected.includes(group.id)).map(group => group.id)
    if (!groups.length) return
    setBusy(true)
    setNotice('')
    try {
      const result = await trackedAuthoringPost<LegacyImportResult>(path, account,
        { operation: 'confirm', reviewed_digest: preview.digest, groups }, crypto.randomUUID())
      if (activeScope.current !== scope) return
      const created = result.effects.filter(effect => effect.status === 'created').length
      const existing = result.effects.length - created
      setNotice(`${created} draft records imported; ${existing} already imported.`)
      setPreview(undefined)
      setSelected([])
      await refreshed()
    } catch (error) {
      if (activeScope.current === scope) report(error)
    } finally {
      if (activeScope.current === scope) setBusy(false)
    }
  }

  return <section className="authoring-panel" aria-label="Legacy scenario import">
    <h3>Legacy scenario import</h3>
    <p className="muted">Review supported entries and their linked groups. Confirming imports them into the authoring draft and retains the original scenario and its unsupported fields.</p>
    <div className="authoring-actions">
      <button className="button secondary" type="button" disabled={busy} onClick={() => void inspect()}>Review legacy scenario</button>
    </div>
    {notice && <p role="status" className="notice">{notice}</p>}
    {preview && <>
      <p><a href={originalDraftUrl(preview.source)}>Open original scenario revision {preview.source.revision}</a></p>
      {!!preview.issues.length && <details>
        <summary>Original scenario issues ({preview.issues.length})</summary>
        <LegacyIssues issues={preview.issues} />
      </details>}
      {!preview.groups.length && <p className="muted">No supported groups are available in this scenario.</p>}
      {preview.groups.map(group => {
        const groupName = group.items.map(item => item.payload.title).join(', ') || 'Unmapped group'
        return <article className="authoring-proposal" key={group.id}>
          <h4>{group.eligible ? 'Eligible group' : 'Held group'}</h4>
          {group.eligible && <label className="authoring-check">
            <input type="checkbox" checked={selected.includes(group.id)} disabled={busy}
              onChange={event => setSelected(current => event.target.checked ? [...current, group.id] : current.filter(id => id !== group.id))} />
            Include group containing {groupName}
          </label>}
          {group.items.map(item => <div className="authoring-row" key={item.id}>
            <div>
              <strong>{item.payload.title}</strong> <span className="muted">{item.kind} · {item.status === 'already_imported' ? `Already imported, revision ${item.current_revision}` : 'New draft record'}</span>
              {item.status === 'already_imported' && item.current_payload && <p>Current saved title · {item.current_payload.title}</p>}
              <p>{item.payload.description}</p>
              {!!item.payload.links.length && <ul>{item.payload.links.map((link, index) => <li key={index}>{link.relation} · {link.role} → {itemsById.get(link.target)?.payload.title || link.target}</li>)}</ul>}
              <a href={originalDraftUrl(preview.source, item.legacy_origin.collection === 'entities' ? item.legacy_origin.record_id :
                itemsById.get(item.payload.links[0]?.target)?.legacy_origin.record_id)}>{`Original ${item.legacy_origin.collection === 'entities' ? 'entry' : 'link source'} at revision ${preview.source.revision}`}</a>
            </div>
          </div>)}
          {!!group.issues.length && <LegacyIssues issues={group.issues} />}
        </article>
      })}
      <div className="authoring-actions"><button className="button primary" type="button" disabled={busy || !selected.length}
        onClick={() => void confirm()}>Import selected groups to draft</button></div>
    </>}
  </section>
}
