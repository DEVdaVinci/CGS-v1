import { useEffect, useRef, useState } from 'react'
import type { WikiHistoryPage, WikiHistoryPageInfo } from './wiki-api'
import { ApiError } from './api'

const empty: never[] = []
export function useEvaluationHistory<T extends { id: string }>(identity: string, initial: T[] | undefined,
  page: WikiHistoryPageInfo | undefined, load: (base: number, after: string, signal: AbortSignal, focus?: boolean) => Promise<WikiHistoryPage<T>>,
  anchorPrefix?: string) {
  const [rows, setRows] = useState(initial ?? empty), [more, setMore] = useState(page?.more ?? false)
  const [after, setAfter] = useState(page?.next_after), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [linking, setLinking] = useState(false)
  const active = useRef<AbortController | undefined>(undefined)
  const focused = useRef<AbortController | undefined>(undefined)
  function target() {
    const anchor = window.location.hash.slice(1)
    if (!anchorPrefix || !anchor.startsWith(anchorPrefix)) return
    const id = anchor.slice(anchorPrefix.length)
    return /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id) ? id : undefined
  }
  function reveal() {
    const id = target()
    const node = id && document.getElementById(anchorPrefix! + id)
    if (node instanceof HTMLDetailsElement) { node.open = true; node.scrollIntoView({ block: 'center' }) }
  }
  function merge(extra: T[]) {
    setRows(current => { const ids = new Set(current.map(row => row.id)); return [...current, ...extra.filter(row => !ids.has(row.id))] })
  }
  useEffect(() => {
    active.current?.abort(); active.current = undefined
    setRows(initial ?? empty); setMore(page?.more ?? false); setAfter(page?.next_after); setBusy(false); setLinking(false); setError('')
    function linked() {
      const id = target()
      focused.current?.abort()
      if (!id || !page || initial?.some(row => row.id === id)) { setLinking(false); requestAnimationFrame(reveal); return }
      const controller = new AbortController()
      focused.current = controller
      setLinking(true)
      void load(page.base_edit, id, controller.signal, true).then(found => {
        if (!controller.signal.aborted) merge(found.history)
      }).catch(failure => {
        if (!controller.signal.aborted && !(failure instanceof ApiError && failure.status === 404))
          setError(failure instanceof Error ? failure.message : 'Could not open the linked saved check.')
      }).finally(() => { if (!controller.signal.aborted) setLinking(false) })
    }
    linked(); window.addEventListener('hashchange', linked)
    return () => { active.current?.abort(); active.current = undefined; focused.current?.abort(); window.removeEventListener('hashchange', linked) }
  }, [identity, initial, page])
  useEffect(reveal, [rows, identity])
  async function older() {
    if (!page || !after || active.current) return
    const controller = new AbortController()
    active.current = controller; setBusy(true); setError('')
    try {
      const next = await load(page.base_edit, after, controller.signal)
      if (!controller.signal.aborted) {
        merge(next.history)
        setMore(next.more); setAfter(next.next_after)
      }
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Could not load older checks.') }
    finally { if (!controller.signal.aborted) { active.current = undefined; setBusy(false) } }
  }
  return { rows, more, busy, error, linking, older }
}

export function OlderChecks({ label, history }: { label: string; history: { more: boolean; busy: boolean; error: string; linking?: boolean; older: () => Promise<void> } }) {
  return <>{history.linking && <p role="status">Opening the linked saved check…</p>}{history.more && <button type="button" className="button secondary" disabled={history.busy}
    onClick={() => void history.older()}>{history.busy ? 'Loading older checks…' : label}</button>}
    {history.error && <p role="alert">{history.error}</p>}</>
}
