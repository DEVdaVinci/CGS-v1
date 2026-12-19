import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { WikiEntry, WikiField, WikiRatingRule } from './wiki-api'
import { ActivationPreview } from './wiki-activation'
import { OperationalPreview } from './wiki-operational-rules'

export function DraftPreview({ worldId, token, edit, entries, fields, at, children, onStale }: {
  onStale: () => void
  worldId: string; token: string; edit: number; entries: WikiEntry[]; fields: WikiField[]; at: number | null
  children: (open: (definition: WikiRatingRule) => void) => ReactNode
}) {
  const [draft, setDraft] = useState<WikiRatingRule>()
  const [open, setOpen] = useState(false)
  const editor = useRef<HTMLDivElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const changed = useRef<HTMLElement | null>(null)
  const review = useRef(false)
  useLayoutEffect(() => {
    if (open) heading.current?.focus()
    else if (draft) {
      const field = changed.current
      if (review.current && field && editor.current?.contains(field) && !field.matches(':disabled')) field.focus()
      else editor.current?.querySelector<HTMLButtonElement>('button[name="preview-draft"]')?.focus()
    }
  }, [open, draft])
  const back = (invalid = false) => { review.current = invalid; setOpen(false) }
  return <>
    <div ref={editor} hidden={open} onChangeCapture={event => { changed.current = event.target as HTMLElement }}>
      {children(definition => { setDraft(definition); setOpen(true) })}
    </div>
    {draft && <div hidden={!open}>
      <h2 tabIndex={-1} ref={heading}>Unsaved draft · Author preview</h2>
      <p>Using Wiki edit {edit}. This check leaves the definition and world unchanged.</p>
      <div key={JSON.stringify([draft.purpose, draft.roles])}>
        {draft.purpose === 'use' || draft.purpose === 'mechanism'
          ? <ActivationPreview revision={{ definition: draft }} {...{ worldId, token, edit, entries, fields, at, onStale }} onCancel={back} />
          : <OperationalPreview revision={{ definition: draft }} {...{ worldId, token, edit, entries, at }}
              canSave={false} busy={false} onSave={() => {}} onStale={onStale} onCancel={back} onReview={() => back(true)} />}
      </div>
    </div>}
  </>
}
