import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from './api'
import { continueWikiPreview, getWikiPreview, type PreviewReply, type WikiPreviewWork } from './wiki-api'

function isWork<T>(value: PreviewReply<T>): value is WikiPreviewWork {
  return typeof value === 'object' && value !== null && 'kind' in value && (value.kind === 'work_status' || value.kind === 'actor_work')
}
function message(error: unknown) {
  if (error instanceof ApiError && error.fieldErrors.length) return error.fieldErrors.map(item => item.message).join(' ')
  if (error instanceof ApiError && error.code === 'PREVIEW_PROVIDER_CHANGED') return 'The preview checker changed. Your earlier result is preserved; start a new preview for the current checker.'
  if (error instanceof ApiError && error.code === 'PREVIEW_PROVIDER_UNAVAILABLE') return 'This unfinished preview needs its earlier checker. Its progress is preserved; start a new preview to use the current checker.'
  if (error instanceof ApiError && error.code === 'REPAIR_PREVIEW_RATE_LIMIT') return 'Wait a minute before starting another repair preview. You can still reopen a saved preview.'
  if (error instanceof ApiError && error.code === 'REPAIR_PREVIEW_EXPIRED') return 'This repair preview expired. Start a new preview to check the current facts.'
  return error instanceof ApiError && error.code === 'STALE_WIKI'
    ? 'The Wiki changed. Reopen the article before previewing again.'
    : error instanceof Error ? error.message : 'The preview could not be completed.'
}

export function usePreviewWork<T>(worldId: string, initialWork?: WikiPreviewWork, historical = false, onStale?: () => void) {
  const [result, setResult] = useState<T>()
  const [work, setWork] = useState(initialWork)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const fail = useCallback((failure: unknown) => {
    if (onStale && failure instanceof ApiError && failure.code === 'STALE_WIKI') {
      onStale()
      setError('The Wiki changed. Refresh and keep draft, then run this preview again.')
    } else setError(message(failure))
  }, [onStale])
  const generation = useRef(0), requestKey = useRef<string | undefined>(undefined), active = useRef<AbortController | undefined>(undefined)
  const reset = useCallback(() => {
    generation.current++; active.current?.abort(); requestKey.current = undefined
    setResult(undefined); setWork(undefined); setError(''); setBusy(false)
  }, [])
  const accept = useCallback((reply: PreviewReply<T>, expected: number) => {
    if (generation.current !== expected) return
    if (isWork(reply)) {
      if (['stale', 'historical', 'failed', 'cancelled'].includes(reply.state)) {
        if (onStale && ['stale', 'historical'].includes(reply.state)) {
          onStale()
          setError('The Wiki changed. Refresh and keep draft, then run this preview again.')
        } else setError('This preview is no longer current. Reopen the article or start a new preview.')
        setWork(undefined)
      } else setWork(reply)
    } else {
      setResult(reply); setWork(undefined); requestKey.current = undefined
    }
  }, [onStale])
  const run = useCallback(async (action: (key: string, signal: AbortSignal) => Promise<PreviewReply<T>>, key?: string) => {
    const expected = ++generation.current
    active.current?.abort()
    const controller = new AbortController(); active.current = controller
    requestKey.current = key ?? requestKey.current ?? crypto.randomUUID()
    setBusy(true); setError(''); setResult(undefined); setWork(undefined)
    try { accept(await action(requestKey.current, controller.signal), expected) }
    catch (failure) { if (!controller.signal.aborted && expected === generation.current) fail(failure) }
    finally { if (expected === generation.current) setBusy(false) }
  }, [accept, fail])
  const resume = useCallback((token: string) => {
    if (work) void run((_key, signal) => continueWikiPreview<T>(worldId, work.id, token, signal))
  }, [run, worldId, work])
  useEffect(() => {
    if (!work) return
    const controller = new AbortController(), expected = generation.current
    let timer: number | undefined
    async function poll() {
      try {
        const reply = await getWikiPreview<T>(worldId, work!.id, controller.signal, historical)
        if (controller.signal.aborted || generation.current !== expected) return
        accept(reply, expected)
        if (!isWork(reply)) return
      } catch (failure) {
        if (controller.signal.aborted || generation.current !== expected) return
        fail(failure); setWork(undefined); return
      }
      timer = window.setTimeout(() => void poll(), 2000)
    }
    timer = window.setTimeout(() => void poll(), 2000)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [work?.id, worldId, accept, fail, historical])
  useEffect(() => () => { generation.current++; active.current?.abort() }, [])
  return { result, work, busy, error, reset, run, resume }
}

export function PreviewProgress({ work, busy, onContinue, onRestart }: {
  work?: WikiPreviewWork; busy: boolean; onContinue: () => void; onRestart: () => void
}) {
  return <>
    {busy && <p role="status">Checking the preview… No resources spent or authored state changed.</p>}
    {work && <div aria-label="Pending preview">
      <p role="status">{work.outstanding.join(' ') || 'Preview pending. No resources spent or authored state changed.'}</p>
      <button type="button" className="button primary" disabled={busy || !work.continuation_available} onClick={onContinue}>Continue preview</button>
      <button type="button" className="button secondary" disabled={busy} onClick={onRestart}>Start new preview</button>
    </div>}
  </>
}
