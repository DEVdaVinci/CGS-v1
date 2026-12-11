export type WikiSaveReceipt = { receipt_id: string; edit_counter: number; record_id: string }
export type WikiSaveEnding = 'failed' | 'stale' | 'expired' | 'unavailable' | 'published'
export type WikiSaveStop = {
  state: WikiSaveEnding
  message: string
  receiptPending?: boolean
  related?: { id: string; entry_id: string }
  requirementFailed?: boolean
}

type RejectedReceipt = {
  kind: 'rejected'
  status: number
  error: {
    code: string
    message: string
    field_errors?: {
      code?: string
      message: string
      related_record?: { kind: string; id: string; entry_id: string }
    }[]
  }
}

export type WikiSaveWork = {
  state: 'queued' | 'leased' | 'expired' | 'published' | 'failed' | 'stale'
  receipt: string | null
  continuation_available: boolean
  receipt_pending?: boolean
  outstanding: string[]
  save_outcome?: { kind: 'published'; status: 200; result: WikiSaveReceipt } | RejectedReceipt
}

type WorkDecision =
  | { kind: 'active'; canContinue: boolean; notice?: string }
  | { kind: 'committed'; receipt: WikiSaveReceipt }
  | { kind: 'stopped'; stop: WikiSaveStop }

export const unavailableSaveStatus: WikiSaveStop = {
  state: 'unavailable',
  message: 'CGS could not open the save status. The submitted draft is still available here.',
}

export function interpretSaveWork(work: WikiSaveWork, options: { expectedReceipt?: string; usesBatchReceipts?: boolean } = {}): WorkDecision {
  const hasDifferentReceipt = Boolean(options.expectedReceipt && work.receipt !== options.expectedReceipt)
  // Index setup shares a work item across batches, each with its own receipt.
  if (hasDifferentReceipt && !options.usesBatchReceipts) return { kind: 'stopped', stop: unavailableSaveStatus }

  if (work.state === 'queued' || work.state === 'leased') return { kind: 'active', canContinue: work.continuation_available }
  if (work.state === 'expired' && work.continuation_available) return {
    kind: 'active',
    canContinue: true,
    notice: 'The worker lease expired. Continue validation to resume this save.',
  }

  if (work.state === 'published') {
    if (!hasDifferentReceipt && work.save_outcome?.kind === 'published' && work.save_outcome.result.receipt_id === work.receipt) {
      return { kind: 'committed', receipt: work.save_outcome.result }
    }
    return { kind: 'stopped', stop: {
      state: 'published',
      message: 'Validation finished. Check the save receipt to reopen the saved result.',
    } }
  }

  const error = !hasDifferentReceipt && work.save_outcome?.kind === 'rejected' ? work.save_outcome.error : undefined
  const fields = error?.field_errors ?? []
  const related = fields.find(field => field.related_record?.kind === 'history_boundary')?.related_record
  const reason = fields.map(field => field.message).join(' ') || error?.message
  if (work.state === 'failed') return { kind: 'stopped', stop: {
    state: 'failed',
    message: reason || 'Validation rejected this save. Review the submitted draft and the current findings before trying again.',
    related,
    requirementFailed: fields.some(field => field.code === 'RULE_REQUIREMENT_FAILED'),
  } }
  if (work.state === 'stale') return { kind: 'stopped', stop: {
    state: 'stale',
    message: reason || 'The Wiki changed during validation. Refresh the current records and review your draft before submitting again.',
    receiptPending: work.receipt_pending === true,
  } }
  if (work.state === 'expired') return { kind: 'stopped', stop: {
    state: 'expired',
    message: reason || 'This save expired and cannot be continued. Review the submitted draft before submitting again.',
  } }
  return { kind: 'stopped', stop: unavailableSaveStatus }
}
