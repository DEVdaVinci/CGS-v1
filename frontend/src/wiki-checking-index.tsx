import type { WikiAnalysisIndexes, WikiCommand } from './wiki-api'

export function WikiCheckingIndex({ status, disabled, onSave }: { status: WikiAnalysisIndexes; disabled: boolean; onSave: (command: WikiCommand) => void }) {
  const work = status.work
  return <section className="wiki-block" aria-label="Rule checking setup"><h2>Rule checking</h2>
    <p>{status.ready ? 'Ready for targeted rechecks' : 'Using conservative rechecks until setup finishes'} · {status.contexts} check contexts indexed</p>
    {status.fallbacks > 0 && <p>{status.fallbacks} contexts need conservative rechecks because their potential reads are broader than the selective profile.</p>}
    {work && <p role="status">Setup {work.state} · {work.processed} contexts processed · {work.phase}</p>}
    <p>Rebuilding preserves authored records, findings and history. Each step saves progress. An edit during setup requires a new rebuild.</p>
    {work && ['pending', 'running'].includes(work.state) && <button type="button" className="button secondary" disabled={disabled}
      onClick={() => onSave({ op: 'rebuild_analysis_indexes', work_id: work.id, lease_generation: work.lease_generation })}>Continue index rebuild</button>}
    <button type="button" className="button secondary" disabled={disabled}
      onClick={() => onSave({ op: 'rebuild_analysis_indexes' })}>{work?.state === 'stale' ? 'Restart index rebuild' : 'Rebuild checking index'}</button>
  </section>
}
