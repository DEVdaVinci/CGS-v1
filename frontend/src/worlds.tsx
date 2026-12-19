import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react'
import {
  ApiError,
  createWorld,
  getWorld,
  listWorlds,
  normalizedSearch,
  readPendingCreation,
  renameWorld,
  savePendingCreation,
  worldDisplayName,
  worldNameHasVisibleBase,
  type PendingCreation,
  type PendingWorldRename,
  type SignedInSession,
  type World,
} from './api'
import { HomeMasthead } from './home-masthead'
import { getWikiHome, wikiHref, type WikiWorldHome } from './wiki-api'
import { WikiHome } from './wiki-workspace'

type AuthErrorHandler = (error: unknown) => boolean

const roleLabel: Record<World['role'], string> = {
  owner: 'Owner',
  editor: 'Editor',
  reader: 'Reader',
  player: 'Player',
}

function readWorldSearch(accountId: string): { query?: string; focus?: string } {
  try {
    const value = JSON.parse(sessionStorage.getItem('cgs.world-search.' + accountId) ?? '{}')
    return { query: typeof value?.query === 'string' ? value.query.slice(0, 100) : undefined,
      focus: typeof value?.focus === 'string' ? value.focus : undefined }
  } catch {
    return {}
  }
}

function rememberWorldSearch(accountId: string, query: string, focus?: string) {
  try {
    sessionStorage.setItem('cgs.world-search.' + accountId, JSON.stringify({ query, focus }))
  } catch { /* Search remains usable when browser storage is unavailable. */ }
}

function recentWorld(accountId: string, worldId?: string) {
  try {
    const key = 'cgs.recent-world.' + accountId
    if (worldId) localStorage.setItem(key, worldId)
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export function WorldLibrary({
  account,
  onAuthError,
}: {
  account: SignedInSession
  onAuthError: AuthErrorHandler
}) {
  const [worlds, setWorlds] = useState<World[]>([])
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [listLoading, setListLoading] = useState(true)
  const [listFailed, setListFailed] = useState(false)
  const [listRevision, setListRevision] = useState(0)
  const listRequest = useRef<AbortController | null>(null)
  const [attempt, setAttempt] = useState(() => readPendingCreation(account.account_id))
  const [formOpen, setFormOpen] = useState(Boolean(attempt))
  const [name, setName] = useState(attempt?.name ?? '')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [createdWorld, setCreatedWorld] = useState<World>()
  const [query, setQuery] = useState(() => readWorldSearch(account.account_id).query ?? '')
  const [search, setSearch] = useState(query)
  const reconnectFocus = useRef(readWorldSearch(account.account_id).focus)
  const searchInput = useRef<HTMLInputElement>(null)
  const [resume, setResume] = useState<World>()
  const nameInput = useRef<HTMLInputElement>(null)
  const createButton = useRef<HTMLButtonElement>(null)

  const loadPage = useCallback(async (cursor?: string) => {
    listRequest.current?.abort()
    const request = new AbortController()
    listRequest.current = request
    setListLoading(true)
    setListFailed(false)
    try {
      const page = await listWorlds(cursor, request.signal, query)
      if (request.signal.aborted) return
      setWorlds((previous) => cursor
        ? [...new Map([...previous, ...page.items].map((world) => [world.id, world])).values()]
        : page.items)
      setNextCursor(page.next_cursor)
    } catch (error) {
      if (!request.signal.aborted && !onAuthError(error)) setListFailed(true)
    } finally {
      if (!request.signal.aborted) setListLoading(false)
    }
  }, [onAuthError, query])

  useEffect(() => {
    void loadPage()
    return () => listRequest.current?.abort()
  }, [loadPage, listRevision])

  useEffect(() => {
    const identity = reconnectFocus.current
    if (listLoading || !identity) return
    reconnectFocus.current = undefined
    const target = document.getElementById('world-card-' + identity) ?? searchInput.current
    target?.focus()
    rememberWorldSearch(account.account_id, query)
  }, [account.account_id, listLoading, query, worlds])

  useEffect(() => {
    const id = recentWorld(account.account_id)
    if (!id) return
    const controller = new AbortController()
    void getWorld(id, controller.signal).then((world) => {
      if (!controller.signal.aborted) setResume(world)
    }, () => undefined)
    return () => controller.abort()
  }, [account.account_id])

  useEffect(() => {
    if (formOpen && !attempt) nameInput.current?.focus()
  }, [formOpen, attempt])

  function rememberCreation(value: PendingCreation | null) {
    setAttempt(value)
    savePendingCreation(account.account_id, value)
  }

  function closeForm() {
    setFormOpen(false)
    setName('')
    setSaveError('')
    createButton.current?.focus()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const title = name.trim().normalize('NFC')
    if (!attempt && (!worldNameHasVisibleBase(title) || Array.from(title).length > 100)) {
      setSaveError('Enter a world name with at least one visible character and at most 100 characters.')
      nameInput.current?.focus()
      return
    }
    const request = attempt ?? { name: title, key: crypto.randomUUID() }
    rememberCreation(request)
    setName(request.name)
    setSaving(true)
    setSaveError('')
    setCreatedWorld(undefined)
    try {
      const { world } = await createWorld(request.name, request.key, account.csrf_token)
      // Earlier pages describe the library before this creation committed.
      listRequest.current?.abort()
      setListRevision((revision) => revision + 1)
      rememberCreation(null)
      setCreatedWorld(world)
      closeForm()
    } catch (error) {
      if (onAuthError(error)) return
      if (error instanceof ApiError && [400, 404, 409, 422].includes(error.status)) {
        rememberCreation(null)
        setSaveError(
          error.code === 'KEY_REUSED'
            ? 'This save could not be retried. Check your world list before creating it again.'
            : 'CGS couldn’t save this world. Check the name and try again.',
        )
      } else {
        setSaveError('CGS couldn’t confirm the save. Retry to recover the result without creating a second world.')
      }
    } finally {
      setSaving(false)
    }
  }

  const matchesCreatedWorld = createdWorld && (!query
    || normalizedSearch(createdWorld.name).toLowerCase().includes(query.toLowerCase())
    || createdWorld.id.startsWith(query))
  // The first refreshed page may omit the new identity. Keep its card in a
  // stable position until the user starts another creation or leaves Worlds.
  const visibleWorlds = createdWorld && matchesCreatedWorld
    ? [worlds.find(world => world.id === createdWorld.id) ?? createdWorld,
        ...worlds.filter(world => world.id !== createdWorld.id)]
    : worlds
  const knownNames = new Map<string, number>()
  for (const world of visibleWorlds) {
    const key = normalizedSearch(world.name)
    knownNames.set(key, (knownNames.get(key) ?? 0) + 1)
  }

  return (
    <div className="world-library">
      <HomeMasthead title="Worlds">
        <button
          className="button primary"
          type="button"
          ref={createButton}
          aria-expanded={formOpen}
          onClick={() => {
            setCreatedWorld(undefined)
            setFormOpen(true)
            nameInput.current?.focus()
          }}
        >
          Create world
        </button>
        <a className="button secondary" href="/authoring/">Capture ideas</a>
        {resume && <a className="button secondary" href={'/worlds/' + resume.id + '/'} aria-label={'Continue ' + worldDisplayName(resume.name, resume.id)}>
          Continue working <span aria-hidden="true">↗</span>
        </a>}
      </HomeMasthead>

      {formOpen && (
        <section className="creation-panel" aria-labelledby="creation-title">
          <h2 id="creation-title">New world</h2>
          <form onSubmit={submit}>
            <div className="field">
              <label htmlFor="world-name">World name</label>
              <input
                id="world-name"
                name="world-name"
                ref={nameInput}
                value={name}
                onChange={(event) => setName(event.target.value)}
                readOnly={Boolean(attempt)}
                required
              />
            </div>
            {saveError && <p className="error-message" role="alert">{saveError}</p>}
            {!saveError && attempt && !saving && (
              <p className="notice" role="status">A previous save is unconfirmed. Retry to recover it.</p>
            )}
            <div className="form-actions">
              <button className="button primary" type="submit" disabled={saving}>
                {saving ? 'Saving…' : attempt ? 'Retry save' : 'Save world'}
              </button>
              {!attempt && <button className="button secondary" type="button" onClick={closeForm}>Cancel</button>}
            </div>
          </form>
        </section>
      )}
      {createdWorld && <p className="notice success" role="status">Created {createdWorld.name}.
        {!matchesCreatedWorld && <> <a href={'/worlds/' + createdWorld.id + '/'}>Open {createdWorld.name}</a></>}
      </p>}

      <section className="world-library-list" aria-labelledby="world-library-title">
      <div className="home-index-heading">
        <h2 id="world-library-title">Your worlds</h2>
        <form className="world-filter" role="search" onSubmit={(event) => {
          event.preventDefault()
          const value = normalizedSearch(search)
          rememberWorldSearch(account.account_id, value)
          if (value === query) return
          setWorlds([])
          setNextCursor(null)
          setQuery(value)
        }}>
          <label className="field"><span className="visually-hidden">Find a world</span>
            <input ref={searchInput} type="search" value={search} maxLength={100} placeholder="Find a world"
              onChange={(event) => setSearch(event.target.value)} />
          </label>
          <button className="button secondary" type="submit">Search</button>
        </form>
      </div>
      {listFailed && (
        <div className="list-error">
          <p className="error-message" role="alert">CGS couldn’t load your worlds.</p>
          <button className="button secondary" onClick={() => void loadPage(nextCursor ?? undefined)}>Try again</button>
        </div>
      )}
      {visibleWorlds.length > 0 && (
        <ul className="world-grid" aria-label="Your worlds">
          {visibleWorlds.map((world) => (
            <li key={world.id}>
              <a className="world-card" id={'world-card-' + world.id} href={'/worlds/' + world.id + '/'}
                aria-labelledby={'world-' + world.id} aria-describedby={'role-' + world.id}
                onClick={() => rememberWorldSearch(account.account_id, query, world.id)}>
                <span className="world-card-art" aria-hidden="true" />
                <span className="world-card-caption">
                  <span className="world-card-name" id={'world-' + world.id}>{worldDisplayName(world.name, world.id)}</span>
                  <span className="world-card-role" id={'role-' + world.id}>
                    {roleLabel[world.role]}{(world.title_collision || (knownNames.get(normalizedSearch(world.name)) ?? 0) > 1) && worldNameHasVisibleBase(world.name)
                      && ' · World ID ' + world.id.slice(0, 8)}
                  </span>
                  <span className="world-card-arrow" aria-hidden="true">↗</span>
                </span>
              </a>
            </li>
          ))}
        </ul>
      )}
      {listLoading && <p className="muted" role="status">Loading worlds…</p>}
      {!listLoading && !listFailed && visibleWorlds.length === 0 && (
        <p className="empty-state" role="status">{query ? 'No worlds match your search. Try part of the title or the world ID.' : 'No worlds yet. Create one to get started.'}</p>
      )}
      {!listLoading && !listFailed && nextCursor && (
        <button className="button secondary load-more" onClick={() => void loadPage(nextCursor)}>Load more</button>
      )}
      </section>
    </div>
  )
}

function pendingNameKey(accountId: string, worldId: string) {
  return 'cgs.world-rename.' + accountId + '.' + worldId
}

function readPendingRename(key: string): PendingWorldRename | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(key) ?? 'null') as PendingWorldRename | null
    if (value && typeof value.name === 'string' && typeof value.key === 'string'
        && Number.isSafeInteger(value.expected_title_revision) && value.expected_title_revision >= 0) return value
  } catch { /* In-page recovery is available when browser storage is unavailable. */ }
  return null
}

export function WorldOverview({ account, worldId, onAuthError }: {
  account: SignedInSession; worldId: string; onAuthError: AuthErrorHandler
}) {
  const accountId = account.account_id
  const storageKey = pendingNameKey(accountId, worldId)
  const [world, setWorld] = useState<World | null>(null)
  const [home, setHome] = useState<WikiWorldHome>()
  const [homeError, setHomeError] = useState(false)
  const [failure, setFailure] = useState<'unavailable' | 'connection' | null>(null)
  const [requestNumber, setRequestNumber] = useState(0)
  const [renameAttempt, setRenameAttempt] = useState(() => readPendingRename(storageKey))
  const [renameOpen, setRenameOpen] = useState(Boolean(renameAttempt))
  const [renameValue, setRenameValue] = useState(renameAttempt?.name ?? '')
  const [renameRevision, setRenameRevision] = useState(renameAttempt?.expected_title_revision ?? 0)
  const [renameBusy, setRenameBusy] = useState(false)
  const [needsCurrentName, setNeedsCurrentName] = useState(false)
  const [renameError, setRenameError] = useState('')
  const [renameNotice, setRenameNotice] = useState('')
  const renameButton = useRef<HTMLButtonElement>(null)
  const renameInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const request = new AbortController()
    void getWorld(worldId, request.signal).then(
      async (result) => {
        if (request.signal.aborted) return
        setWorld(result)
        recentWorld(accountId, result.id)
        if (result.role !== 'owner' && result.role !== 'editor') return
        try {
          const presentation = await getWikiHome(result.id, request.signal)
          if (!request.signal.aborted) setHome(presentation)
        } catch (error) {
          if (!request.signal.aborted && !onAuthError(error)) setHomeError(true)
        }
      },
      (error: unknown) => {
        if (request.signal.aborted || onAuthError(error)) return
        setFailure(error instanceof ApiError && error.status === 404 ? 'unavailable' : 'connection')
      },
    )
    return () => request.abort()
  }, [accountId, worldId, requestNumber, onAuthError])

  const wikiAccess = world?.role === 'owner' || world?.role === 'editor'
  const canEdit = world?.role === 'owner' || world?.capabilities.includes('edit_world')
  const canRename = world?.role === 'owner' && Number.isSafeInteger(world.title_revision)

  useEffect(() => {
    if (renameOpen && canRename && !renameAttempt) renameInput.current?.focus()
  }, [renameOpen, canRename, renameAttempt])

  function rememberRename(attempt: PendingWorldRename | null) {
    setRenameAttempt(attempt)
    try {
      if (attempt) sessionStorage.setItem(storageKey, JSON.stringify(attempt))
      else sessionStorage.removeItem(storageKey)
    } catch { /* Keeping the attempt in this view still permits a retry. */ }
  }

  function closeRename() {
    setRenameOpen(false)
    setRenameError('')
    setNeedsCurrentName(false)
    renameButton.current?.focus()
  }

  async function readCurrentName() {
    if (renameBusy) return
    setRenameBusy(true)
    try {
      const current = await getWorld(worldId)
      setWorld(current)
      setRenameRevision(current.title_revision)
      setNeedsCurrentName(false)
      setRenameError('')
      setRenameNotice('Current name loaded. Review your proposed name before saving.')
      renameInput.current?.focus()
    } catch (error) {
      if (!onAuthError(error)) setRenameError('CGS couldn’t load the current name. Your proposed name is still here.')
    } finally {
      setRenameBusy(false)
    }
  }

  async function submitRename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canRename || renameBusy || needsCurrentName) return
    const name = renameValue.trim().normalize('NFC')
    if (!renameAttempt && (!worldNameHasVisibleBase(name) || Array.from(name).length > 100)) {
      setRenameError('Enter a world name with at least one visible character and at most 100 characters.')
      renameInput.current?.focus()
      return
    }
    const attempt = renameAttempt ?? { name, expected_title_revision: renameRevision, key: crypto.randomUUID() }
    rememberRename(attempt)
    setRenameValue(attempt.name)
    setRenameBusy(true)
    setRenameError('')
    setRenameNotice('')
    try {
      const reply = await renameWorld(worldId, attempt, account.csrf_token)
      setWorld(reply.world)
      rememberRename(null)
      closeRename()
      setRenameNotice(reply.saved_title_revision === reply.world.title_revision
        ? 'World name saved.' : 'Earlier rename confirmed. The current world name is displayed.')
    } catch (error) {
      if (onAuthError(error)) return
      if (error instanceof ApiError && [400, 403, 404, 409, 422].includes(error.status)) {
        rememberRename(null)
        if ([403, 404, 409].includes(error.status)) {
          setNeedsCurrentName(true)
          setRenameError('Review the current world name and access before saving again.')
        } else setRenameError(error.fieldErrors[0]?.message ?? 'Check the world name and try again.')
      } else {
        setRenameError('CGS couldn’t confirm the rename. Retry to recover the same request.')
      }
    } finally {
      setRenameBusy(false)
    }
  }

  const renameArea = <>
    {canRename && world && !worldNameHasVisibleBase(world.name) &&
      <p className="muted">Give this world a readable name. Its links will stay the same.</p>}
    {renameNotice && <p className="notice" role="status">{renameNotice}</p>}
    {canRename && renameOpen && world && (
      <section className="creation-panel" aria-labelledby="rename-world-title">
        <h2 id="rename-world-title">Rename world</h2>
        <p>Current name: {worldDisplayName(world.name, world.id)}</p>
        <form onSubmit={submitRename}>
          <label className="field">New world name
            <input ref={renameInput} value={renameValue} readOnly={Boolean(renameAttempt)}
              onChange={(event) => setRenameValue(event.target.value)} required />
          </label>
          {renameError && <p className="error-message" role="alert">{renameError}</p>}
          {!renameError && renameAttempt && !renameBusy &&
            <p className="notice" role="status">An earlier rename is unconfirmed. Retry to recover it.</p>}
          <div className="form-actions">
            {needsCurrentName
              ? <button className="button primary" type="button" disabled={renameBusy} onClick={() => void readCurrentName()}>Review current name</button>
              : <button className="button primary" type="submit" disabled={renameBusy}>
                {renameBusy ? 'Saving…' : renameAttempt ? 'Retry rename' : 'Save name'}
              </button>}
            {!renameAttempt && <button className="button secondary" type="button" disabled={renameBusy} onClick={closeRename}>Cancel</button>}
          </div>
        </form>
      </section>
    )}
  </>

  return (
    <>
      <div className="world-home-context">
        <a className="back-link" href="/">← All worlds</a>
        {world && <span className="world-card-role">{roleLabel[world.role]}</span>}
      </div>
      {world && (
        <>
          {wikiAccess ? <WikiHome worldId={world.id} worldName={world.name} home={home} canCreate={canEdit} nameEditor={renameArea} actions={<>
            <a className="button primary" href={wikiHref(world.id)}>Open Wiki</a>
            {canEdit && <a className="button secondary" href={'/authoring/?world=' + world.id}>Authoring</a>}
            {canEdit && <a className="button secondary" href={wikiHref(world.id) + '?edit_home=1'}>Edit world home</a>}
            <a className="button secondary" href={'/worlds/' + world.id + '/draft/'}>{canEdit ? 'Edit draft' : 'View draft'}</a>
            {canRename && <button ref={renameButton} className="button secondary" type="button" aria-expanded={renameOpen}
              onClick={() => {
                if (renameOpen) {
                  renameInput.current?.focus()
                  return
                }
                setRenameNotice('')
                setRenameValue(world.name)
                setRenameRevision(world.title_revision)
                setRenameOpen(true)
              }}>Rename world</button>}
          </>} /> : <HomeMasthead title={worldDisplayName(world.name, world.id)} />}
          {homeError && <p className="error-message" role="alert">The world introduction and featured articles couldn’t be loaded.</p>}
        </>
      )}
      {!world && !failure && <p className="muted" role="status">Loading world…</p>}
      {failure === 'unavailable' && (
        <section className="error-state">
          <h1>World unavailable</h1>
          <p className="muted">Choose a world from your list.</p>
        </section>
      )}
      {failure === 'connection' && (
        <section className="error-state">
          <h1>Couldn’t load this world</h1>
          <button className="button secondary" onClick={() => {
            setFailure(null)
            setRequestNumber((previous) => previous + 1)
          }}>Try again</button>
        </section>
      )}
    </>
  )
}
