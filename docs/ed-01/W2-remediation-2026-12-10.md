# W2 corrective delivery and qualification

## Current disposition

Opened on 10 December 2026 under the owner's approved six-phase assignment. W2
qualification in the disposable environment is complete at the evidenced
scope. The [final qualification checkpoint](#final-qualification-checkpoint)
governs the earlier in-progress entries. Installed verification of the
corrected build, release, and W3 each require the owner's separate decision. The baseline audit in
`Audits/W2-Lab-20261210` remains the evidence of record for the original
findings. Early synthetic evidence is in `Audits/W2-Remediation-20261210`.
On 10 December the owner directed that subsequent evidence and installed
preservation records stay in local protected storage. The handoff links
that local evidence directly.

The approved goal supersedes the proposal-only authorization language in
`Plan.html`. It also supersedes the release conclusion in the older
[W2 register](W2-remediation.md). Keep the original passing cases as controls
and recheck their affected behavior on the corrected candidate. The owner's
advance decisions govern pending-work authorization, temporal boundaries,
historical corrections, units, uncertainty, identity, and repair semantics.
Current installed data stays outside implementation and qualification fixtures.

## Baseline and preservation

- The audited source and actual GitHub `codex-w2-world-library` both resolve to
  `359ce2f4e5b9966ae5cafbf1bc48b6fcc1fea7e0`. The owner's local
  `codex/world-library` tracks `codex-w1-workspace` at `2b04c903`.
  A separate `codex/w2-remediation` worktree starts at `359ce2f`. The six
  modified and fifteen untracked files stay in the original worktree.
- The archived runnable product is `d1db169df0ee1e0890895c8e9f467b87ee898452`.
  Its delta to `359ce2f` is in the old remediation register and the discovery
  browser spec. Record the product image independently from the source ref.
- Fresh disposable lab `cgs-w2-lab-d1db169-b9fe9272d682` uses image
  `sha256:7cdf234bd3c08cd3a83392a16159136e0af0174847022d0aebb6cc4a383e0a1d`
  for API and worker and pinned PostgreSQL 17.10, with schema
  `0075_operational_repair_application`. The lab has a private Docker network,
  fresh database and media volumes, and separate runtime, migration, fixture,
  and test-administration identities. Django check and the runtime fence
  passed. Internal application root returned 200. Docker Desktop did not expose
  the loopback port from this internal network, so browser transport remains
  a separate test setup check.
- Read-only Docker metadata observed installed API and DB stopped and the
  installed worker restarting. Both installed volumes were present. This is
  infrastructure evidence. Installed contents and recovery remain open.

### Installed preservation update

With the owner's explicit authorization, the restarting installed worker
was stopped before taking the paired encrypted database and media snapshot.
The API and database were already stopped. A protected local restore replayed
database recovery, reopened the referenced media byte for byte, and
retained the sampled record, receipt and job histories. Read-only checks
covered the initial data-bearing findings and all 62 retained draft
revisions. The same original volume content hashes before and after
support the read-only capture. Two older acquisitions have no surviving
applicable rule or lesson in the restored evidence. Their original basis
requires review before proposing any correction. The installed worker
remains off. The detailed report, archive and separately protected recovery
material are local under the owner's later storage direction.


## Findings and qualification gates

| Phase | Open items | Required recipient evidence |
| --- | --- | --- |
| 0 | E16, X04, all data-bearing findings | Pin source, image, DB, grants and served assets. Establish failing and positive controls, reversible recovery and an exposure register with explicitly bounded counts. |
| 1 | E04 media, E05 receipts, E06 candidate identity, E07 publication authority, E14 browser state, E19 terminal save | Start from ordinary map, article and rule authoring. Compare failed or queued response, durable command and receipt, actual file bytes and fresh read. Exercise retries, interruptions and retained drafts. |
| 2 | E08 boundaries, E09 types and units, E10 invalidation, E12 correlated reasoning, E13 references, E17 proofs, E18 repairs | Compare independent temporal, typed and Boolean oracles with service results, current and historical articles, actor knowledge, repair and fresh dependent reads. |
| 3 | E01 role binding, E02 declarations, E03 map admission, E11 current discovery, E15 names and history | First design the Wiki workflow from owner and Lucidchart sources, then verify creates, revisions, cancellation, bulk paging and alternate entry paths on phone and desktop. |
| 4 | R01 usability, R02 diagnostics, R03 boundaries, R04 preview effects, R05 persistent identity, E20 memory attribution, E16 and X01–04 | Verify keyboard and narrow layouts, distinct logging/attribution/visual results, scoped preview side effects and retained identities. Record independent resource measurements and deterministic fixtures. |
| 5 | All E, R, F, G, X, FR and NFR clauses | Freeze and independently challenge the candidate. Rehearse clean install, upgrade and coordinated recovery. Author the two examples from blank content, test unrelated domains and verify the synthetic relief transfer. |

O1 will be assessed against the usefulness of the required diagnostics reader.
O2 is owner-deferred until core usability is established. O3 requires measured
justification and separate approval before extraction. O4 includes the required
bounded W2 reasoning and leaves substantial solver expansion to a separate
decision.

## Sprint evidence

### Phase 0 — Disposable lab

Evidence is disposable only. The first launcher iteration reached a PowerShell
parse error before Docker provisioning. The corrected iteration booted a fresh
lab. A second fresh lab verified the added actual-image and mount checks and
separate fixture and test-administration logins. The initial E04–06 test run
used the elevated test login with production runtime flags. The authority
fence rejected its fixture setup. Under the audit profile, E04 reproduced
new-file loss and the clean sibling reopened matching bytes. E05 reached a
real PostgreSQL lock wait and returned 200 with the work still pending
at 202. The late request returned 202. E06's first audit-profile harness
stopped on a missing readback import. The retained corrected harness
showed four process errors and unchanged frame on a new waypoint, followed
by a successful existing-waypoint edit and exact frame readback.

The external evidence folder contains both failed fixture attempts and the
independent `Exposure-Phase-0.md` and `Recovery-Phase-0.md`. The isolated
recovery covered encrypted DB and media, tamper and truncation rejection,
DB restart before media restore, exact historical and media readback,
unchanged saved queue generation, a fresh write, and duplicate receipt.
Installed counts and dry-run corrections await an attested protected copy.

Continue save integrity integration and reverify the affected browser,
worker, storage, and permission paths. The evidence above leaves the full
Phase 0 gate open.

### Phase 1 — Map storage, E04

The author starts in Maps, uploads the image, saves the new map, and
reopens its image. MAP-01 and MAP-04 require the stored file to survive
reload and failed writes to leave unrelated files and linked articles
intact. Staging cleanup now records an independent retryable intent when
removing an expired stage. The worker drains that intent and preserves
referenced bytes. Idempotent upload replay and attachment verify the
stored content digest before proceeding. Schema 0076 refuses downgrade
while pending disposal rows would be lost.

Four focused tests passed on PostgreSQL under the administrative test
profile, using a local corrected code overlay on the baseline image.
The cleanup fault left the old object recoverable and the new map
reopened with exact bytes. Missing and altered staging bytes refused
both replay and attachment. The clean and expired-upload controls
passed. The migration parity check reported no model changes. See
`Phase-1-E04-corrected.txt` and `Phase-1-E04-schema.txt` in the
external evidence folder. Browser entry points, normal worker
restart with pending cleanup, and representative upgrades remain open.

### Phase 1 — Save receipts, queued identities and terminal recovery

W2-05 and RULE-04 govern the workflow from an editable article through
validation and fresh readback. A duplicate arriving while the first
lookup waits on the world lock now returns the stored pending status or
stored rejection. A queued waypoint uses the same saved identity during
validation and real child publication. The author sees a terminal
reason and can reopen the submitted draft. An expired worker lease
still offers continuation of the original request.

- E05–E06. The same five PostgreSQL cases had three expected failures
  and two passing controls against the original product image. All five
  passed on the corrected overlay. The child created one waypoint,
  advanced the source head once and returned the same receipt on replay.
- E19. The baseline browser failed to announce a rejected save and the
  expired lease control passed. Corrected Chrome passed all three
  assertions using deterministic queue replies and a real isolated API for
  article creation and reopening. The PostgreSQL test on a separate fresh
  database returned the exact stored 200 and 422 outcomes and preserved
  the prior value after rejection.

See the E05–E06 and E19 logs and the reopened E19 screenshot in the
external evidence folder. Full concurrency, browser restart, unified
image verification, and the complete Phase 1 gate remain open.

The index rebuild alternate entry can receive a different receipt on each
batch. Four corrected Chrome and contract checks covered that continuation
as well as the normal save, terminal rejection and expired lease. Native
worker runs on a separate frozen service preserved 10 kg on a persisted
422 and published 20 kg once on a persisted 200. Consecutive status reads
returned the same receipt without starting work.

### Phase 1 — Browser state, E14

The workspace checks its session on browser return and when another tab
reports a change. JSON requests from the workspace include the expected
account. The API checks that expectation against its authenticated account,
and the client discards in-flight responses that outlive their scope.
Pending work stays under its originating account. These defensive changes
support F01a and X01a. Installed and paired session verification remain open.

The Worlds list aborts its pre-save page request and refreshes after a
confirmed creation. The state assessment form retains selections and
announces that they are unsent when browser storage fails. It continues
only after an explicit retry. The baseline race removed a confirmed card
and the storage fault produced no alert. Both corrected Chrome cases passed
in the integrated frontend overlay, using the synthetic baseline API.
Chrome reopened the new world and the saved assessment. TypeScript and
Vite passed. The asset-size warning remains in the output.

The canonical save path also checks that it can store its retry key before
sending the command. A storage fault preserves the exact in-page draft and
requires explicit retry. The baseline had no unsent announcement. The
corrected check held canon at 20 kg until the author retried and reopened
the single accepted 200 kg edit. It ran with the six other browser and
status controls in `Phase-1-E14-save-storage-corrected.txt`.

### Phase 1 — Publication authorization, E07

Owner advance decision 1 supersedes three old queue assertions that allowed
resuming the original command after a grant was restored. The previous
results are preserved as historical evidence. Save reservation now pins
separate account and relevant world-edit epochs, and final publication
checks them while holding the current rows. PostgreSQL advances the
appropriate epoch when the authorization is lost, including changes
through account administration. A lost epoch closes the original receipt
and preserves its proposal and prepared evidence. The author can review
and explicitly submit a fresh command after restoration. Pre-upgrade
pending proposals without a verifiable epoch remain readable and require
explicit review and resubmission. This avoids inferring uninterrupted
authorization from current access alone.

Seven corrected PostgreSQL tests passed under the audit's disposable
test profile. They cover granted submission, account suspension, grant
loss, explicit resubmission, private prepared records, one real queued
waypoint, and persisted terminal outcomes. The first run reached the
intended 409 but its helper incorrectly required a 200. The rerun used
the underlying HTTP operation with the 409 and unchanged-canon assertions
intact. The migration parity check found no outstanding model changes.
Installed queued-record counts and the versioned upgrade rehearsal remain
open.

Three later role-separated rollback controls passed. The generic scoped
grant lookup now defers newer writer fields so older readers can reopen
retained preview and repair evidence. The queued save preserved its
request, refused the original authorization after rollback replaced its
stamp, and published through the native worker only after explicit
resubmission. The earlier test expected automatic reuse and is
superseded by owner decision 1.

### Phase 2 — Unit pins, dependent findings, joins and rule inputs

Measurements at an exact time or named occurrence now pin a proven unit
declaration. Ambiguous measurements retain the entered value and carry no
new pin. Later date corrections retain the saved unit unless the author
explicitly requests a supported rebind. Both test failures reproduced in the
audit build and seven corrected PostgreSQL tests passed. Immutable declaration
versions, contextual conversion and browser verification remain open for E09.

Corrections now recheck current findings about deliveries that followed the
changed source link. Earlier signal captures remain intact. A saved physical
position keeps its geometry and history when the occurrence supporting it
moves. Current activation explains why that position needs a new review.
The E10 baseline reproduced three failures and the corrected tests covered
the changed selectors, independent geometry, claims and raw signals.

E12 now proves an impossible threshold join when bounded Boolean conditions
on its branches cannot hold together. Independent runtime reads retain their
own scopes. Unknown completion stays unresolved. E13 checks distinct clause
identities, closed referenced operands and surplus supplied roles on new
definitions and previews. A valid rule can reuse an underlying trait in
distinct clauses. Legacy wire history remains readable. The combined 29-case
disposable mechanism and eligibility suite passed. Broader typed alternatives
and browser checks remain open.

The bounded join checker now reports when every binding of explicitly
Boolean inputs satisfies the branch entry threshold. For a predicate and
its negation, exactly one branch can enter. Independent unknown inputs give
no such conclusion. Entry coverage does not establish past completion or
permit a debit. The amended 23-case disposable mechanism suite passed.

### Phase 2 — Combined repair choices, E18

W2-05, G03d and the owner's repair priorities require an author to preview
the changes and consequences before applying them. For a bounded two-rating
case, the planner holds the primary proposal fixed and derives the permitted
companion interval from verified hard predicates. It checks candidate
acquisition and selected dependent goals before offering a combined plan.
An explicitly entered value stays protected. The result describes the
bounded conditional calculation without claiming a global optimum.

The frozen baseline omitted both independently derived minimum-movement
pairs. The corrected PostgreSQL repair-range module passed 26 tests.
Both pairs appeared in preview, a tampered single edit was refused without
a canonical change, and the accepted pair reopened through a fresh
reader with both findings passing. Earlier evaluations and neighboring
ratings were preserved. Normal browser authoring, native queued preview,
and the wider recursive repair and author-controlled edit set remain open.

### Integrated save and recovery candidate

Built exact pushed source `eb9cd3ada2d1d7cb7c04694a957eb69dea504d88` as image
`sha256:5806b99bde007773bf4eda5797ca67a425704f6472dd1fc6908ddcf5e83a67f7`.
A fresh restricted lab applied through 0077. Django and the runtime fence
passed, and Chrome loaded the served `index-CYoOMPyb.js`. The competing
correction, image upload, pin, and legacy map attachment journeys passed.
The first map run lacked the second synthetic reader. The integrated
state assessment eventually returned HTTP 200, but twice missed the
heading's five-second fixture timeout. Using its existing result wait
for the heading retained the exact content assertions and passed in 20.9 s.
The failed runs remain in the evidence folder.

The large queue browser scenario stopped at its assumption that the first
manual retry must already report positive progress. Worker records reached
all 257 checks and one final publication. The unchanged browser scenario
still requires a run with the worker schedule controlled as a fixture.
The first browser test-result trace export was rejected by automatic
approval review. The retry ran in the isolated lab without trace
recording.

### Phase 2 — Shared scope and typed evidence, E08 and E09

G05a and the owner's temporal and uncertainty decisions distinguish
possible overlap from a proven contradiction. The audited editor raised
a type error comparing numeric and occurrence-backed lifespan scopes.
All three cross-field finding families now use the same compiled
half-open interval evidence as canonical history. The product preserves
possible overlap as a reviewable finding, rejects a new proven conflict
in strict mode, and permits a flagged save. The previous strict retraction
test treated possible overlap as a blocking contradiction. The updated case
keeps the finding and then verifies atomic refusal when new evidence
proves the overlap. Creation and correction both reject a standing
interval using the same boundary. The graph keeps occurrence evidence
and the exact scopes without inventing ticks.

Numeric and occurrence-backed formulas preserve the same quantity domain.
Classification rechecks capture citation changes even when the selected
value and check identity remain the same. Archived wire results and prior
assessments retain their original bytes. The E09 baseline had two failing
assertions, and seven corrected service cases passed. The integrated
overlay passed 17 E08/E09 tests, including strict and flag, both lifespan
entry orders, exact half-open bounds and established numeric and typed
controls. Explicit intra-event points and instantaneous authoring,
versioned units and conversions, and browser qualification remain open.

### Phase 2 — Current acquisition and retention evidence, E17

Owner decisions 5 and 8 and X01b separate stored actor knowledge from
live proof. Current disclosure, new teaching, numeric activation and
retention share a stored-evidence check. It distinguishes a rule-free
grant, a verified outside-effective result, and a current generation
with missing or unsupported evidence. Existing lessons reopen as the
captured assessment. Later world corrections cannot rewrite them.

Nine corrected-only disposable PostgreSQL tests passed, covering exact
scoped teaching, rule-free and outside-effective controls, generation
and proof absence, unsupported retention proof, immutable earlier
lessons, and current activation. Article summaries, broad exposure of
historical lessons, query cost, and integrated browser verification remain
open.

The later author article read now resolves the same acquisition and
retention generation and proof scope as disclosure. It keeps archived
checks visible and old captured lessons intact. The current status can
show unavailable evidence even when History still contains a positive
evaluation. Seventeen disposable cases passed, including a missing
acquisition generation, unsupported retention proof, verified outside
and rule-free controls, and immutable actor captures. Broader cost and
author browser qualification remain open.

### Phase 3 — Event applications, declaration terms and map admission

E01 reproduces on the audit build when a subject-only client saves an event
with an accepted role tuple it cannot represent. The explicit event editor
now retains each application's identity, pinned rule revision and original
typed inputs. It sends only deliberate additions, changed bindings or
removals. The service rejects a duplicate complete assignment atomically
and preserves both identities when the editor explicitly swaps placements.
The older subject-only writer preserves accepted multi-role applications.
Service verification covered accepted review, unchanged rich tuples, the
duplicate, the swap, idempotent readback and explicit removal.

E02 uses the existing rule-date and source form for shared declarations.
It presents each saved term in its original order, retains inclusivity,
preserves the original sources and presents proposed differences before
save. The original audit recorded the incorrect [0,0] and [8,8] saves.
The independent Chrome fixture compares both orders and a single-term
control with predecessor and successor revisions.

E03 reproduced strict rejection only for the blank map on the audit build.
Blank and uploaded maps now share rule admission. A blocked upload stays
staged. A deliberate flagged retry uses the same upload and leaves the
world's policy intact. The first corrected queue check exposed a missing
hidden Map parent during result preparation. With that parent staged, the
combined six-case PostgreSQL run passed, including invisible pending
geometry, duplicate resume and exact media readback. The map now precedes
its rule findings in the reopened article.

Chrome verified the three workflows from exact product commit
`c9433eef8ab4734ae0b753da28da0e88bd20c61a`, image
`sha256:c14ce43f7f80ab000217605150cfd90389be82cffef53803542efac8ac8b2dff`.
The served bundle `index-DxzK3v0Z.js` matched SHA-256
`EAE4CFBD6EB2A1726D44AFDD8C90FE84E215AFBA27B425F6B589556BAFF55FF8`.
On desktop and at 390 px, Timeline cancel and an unrelated edit preserved
both exact application tuples. A later edit changed one venue by stable
association ID and retained the other tuple. The declaration editor kept
both [0,8] and [8,0], the one-term control, source order and expression IDs
through independent reopen. The map journey used the ordinary Map reference
and Maps upload entry points, reopened identical image bytes, and kept
strict world policy after an explicit flagged save of each individual map.
The first runs used incorrect test selectors. The corrected selectors match
the observed accessible controls and retain the submitted and saved record
assertions. The final build also passed the participant-article route and
the 289-pair paged discovery case.

### Phase 3 — Visible world names and missing history, E15

Six eligible scoped history routes returned HTTP 500 on the fresh audit
world and ordinary HTTP 404 after initialization. Both states now return
the same scoped unavailable result without creating Wiki state. Existing
initialized histories retain their normal read behavior.

Worlds preserves every legacy ID and provides a readable fallback for a
title with no visible base. The owner can rename that world at the same
address. The controlled change uses a separate title revision, keeps raw
predecessors in the mutation receipt, and preserves valid language-specific
joiners. Twenty-six PostgreSQL cases and four real Chrome journeys passed,
including concurrent renames, rename after a missed response, and stale
draft review. The synthetic 0078 rollback and re-upgrade preserved titles
and reconstructed the revision from durable receipts. The broader
catalog search and collision report and the integrated build remain open.

### Phase 3 — Current property modifiers and archived revisions, E11

The pinned audit article lost a current modifier at 102 entries while the
evaluator still applied it. The live article and effective evaluator now
read the same independently indexed current rows. Earlier revisions keep
their own source-pinned cursor, including ties at a page boundary. The old
array remains readable for compatible readers. Derived migration 0079
rebuilds the current marker from proven successor links and preserves
authored bytes. Its database trigger also supports earlier writers.

Five isolated PostgreSQL regressions and a restricted-role control passed.
The unforced 1,025-row plans used the partial index for the live queries.
An old writer, terminal removal, transaction rollback and migration
rollback/re-upgrade preserved the expected heads. Chrome authored 102
revisions, loaded the older page at 390 px, corrected the current value
from ×7 to ×9 and reopened the predecessor as historical. This causal
fixture does not establish archive-wide performance.

### Phase 4 — Isolated worker memory, E20

The cold, retained and released supervisor controls separated worker
post-exec resident memory from supervisor and pre-exec-inclusive wait4
accounting. The pinned audit build and the matched baseline both assigned
the warmed supervisor peak to the child and failed the existing assertion.
The corrected children measured 83.05–84.20 MB. The warmed readings for
the supervisor and wait4 were 641.29 MB. The address-space ceiling stayed
512 MiB. When an exit prevents the child from reporting, the reader can
distinguish a sampled lower bound from an unavailable measurement.

Forty-two isolated worker tests passed, including real 16 MiB rejection,
fresh submission recovery, missing telemetry, timeout and lease fences.
The differential controls produced 27 successful child exits and nine
publications. These were disposable environments. Integrated diagnostics
and the reader qualification are tracked separately under R02.

### Phase 4 — Request, worker and publication attribution, R02 and X03

The old diagnostic reader failed on a malformed stage. The real baseline
also lost every tracked child span when tracing was enabled by the
supervisor. The corrected producer linked all three child attempts. The
reader distinguishes acknowledgement, validation, publication, browser
response and reopened availability, and identifies partial capture or
unusable timing. A deliberately removed final child withheld publication
timing. A 20-second wall-clock shift did not change that timing when the
shared monotonic source was established. Two synthetic sink interruptions
preserved the writes and were counted on the next capture.

The offline reader passed Chrome at 1280 and 375 px, including keyboard
activation, build filtering and accessible diagnostics. One native isolated
request took 22.91 s through browser response parsing and 1.51 s to reopen.
The independently recorded server publication was 22.81 s. The timing
includes the local relay. SQL count for that particular reopen was
unavailable, and this case does not establish a general latency threshold.
The broader multi-size and concurrent-author measurements remain open.

### Phase 4 — Repair preview lifecycle, R04

Grant and retention review reserve work with an authenticated CSRF-protected
POST. Proposed values and selected goals are in the body. Reservation checks
the source record before creating work and applies a per-account meter.
Confirmation and status use the opaque work ID. The legacy GET can replay an
existing matching request without creating or continuing work. For older
clients that still send options in the URL, the Django development-server
access formatter removes their query values. The application has no control
over access logs produced by an external proxy.

New previews default to 60 reservations per account per minute and a
30-minute active lifetime. Same-key replay does not consume another
reservation. An expired completed capture is still available as an explicit
historical read. Cancelling a pending preview invalidates its active lease
without deleting the request or changing the authored world.

Four focused PostgreSQL cases passed. They covered the cold read, replay,
changed inputs, rate limit, expiry, explicit historical reopen, cancellation,
combined repairs and a native worker. Four formatter controls and a
production frontend build passed. Broader retention suites, integrated
browser and an access-log readback remain open.

### Phase 4 — Version-pinned draft consumers, R05

The audit baseline stored a new meaning under a reused local fact ID. A
second corrected baseline test showed the ordinary Rules editor saving a
stale staged rule against the replaced meaning after a refresh. The new
draft reference pins the world, draft, revision, collection and record ID.
If the draft changes while the author edits, the form retains the original
selection and requires review before a superseding draft can receive it.
Historical diagnostic detail uses the selected snapshot even when its entry
was absent from the bounded initial response. Old draft routes and receipt
replay retain compatibility.

Twenty disposable PostgreSQL and seven Chrome cases passed. The original
reused revision and old meaning remained readable, the stale edit did not
publish, and deliberate review produced an independently verified new draft.
Owner decision 9 additionally requires permanent logical identity for new
fact and rule writes, distinct replacement IDs and deliberate restoration.
Existing reuse remains readable through the exact resolver. A reuse inventory,
identity reservation and restoration path are recorded below.

For the lifetime workflow, open Draft → Rules → Restore removed facts or
rules. Review an earlier saved revision, select removed records, and save
those originals. Add gives a replacement a fresh ID. Edit keeps the
current identity. Restoration preserves the exact source revision and
requires valid references in the receiving draft. Prior ID reuse without
recorded restoration stays readable and requires review. The protected
clone inventory covered 62 drafts and 62 revisions with no draft facts,
rules or missing revision boundaries. A seeded positive reuse case is
required alongside that aggregate result.

Migration 0080 reserves draft facts and rules across revisions. It preserves
document digests and marks earlier unqualified reuse for review. The API
records a deliberately restored snapshot separately from a new record. The
22 draft cases passed, including a seeded legacy reuse, exact earlier
reads, concurrent saves, distinct replacement, receipt replay and two
rollback/re-upgrade controls. On published `32a2545`, six Chrome cases
passed, including the Rules restore journey, the historical diagnostic and
all, any, quest and missing-evidence Ward Step grant cases.

On exact published `e7ff0a5`, five Chrome cases passed across ordinary
event review, indexed modifier history, and Ward Step rating, reassignment
and cancellation repairs through the new preview POST. A fictional legacy
query verified redaction in the running Django access log. The earlier
`f925a72` exact build exposed a patch staging error around the cancellation
export. `e7ff0a5` corrected it and the clean archive built successfully.

### Phase 4 — Comparable search and retained context, R01

From Worlds, search can use part of the title or the world ID. Comparable
titles show role and short stable ID across pages. A keyboard user can
return from the world home to the selected result. In Wiki, a result can
be found by title, alias or ID, opens within the selected date, and links
recorded sources from the article facts. The return action restores the
query and keyboard focus. The design trace uses the existing application
homes and Wiki reference decisions.

The eleven PostgreSQL checks passed on a frozen overlay, covering raw
titles, normalized identity, equivalent spacing, scoped aliases and
private membership. The first exact Chrome run on 9cdbaaa reached both
search routes, revealed the stable IDs and reopened the linked source. It
found that the article loading transition discarded the previous query.
52b0721 lifts the return query to the account-and-world workspace. The
older world-library browser cases also require their two named fixture
accounts. With those accounts provisioned, all four Chrome cases passed
on 52b0721, including the 375-pixel Wiki and keyboard return. The final
checkpoint records the completed moderated task and the separate native
Chrome accessibility verification.

### Phase 4 — Relevant work and shared architecture, R03

On a frozen f925a72 backend matching e7ff0a5, with the R02 producer
overlay, two SQL observers agreed for all 21 synthetic HTTP corrections and
reopens. At 1, 5, 12 and 24 relevant checks there were 70, 170, 345 and 645
request SQL calls. Affected-context discovery stayed at eight calls. With
120 unrelated entries and 24 unrelated evaluations it still selected one
pertinent check. At 24 checks the two real PostgreSQL selections took
7.55 and 11.66 ms. Operational validation accounted for most of the
additional work. Keep the existing indexes and worker boundary for this
measured case.

Separate worlds completed two overlapping writes. An overlapping same-head
pair produced one publication and one stale response. Four forced queue
cases preserved the original receipt, used a native child and reopened
the new value. The 5-check saves finished in 7.90–8.32 seconds through
the response body. The 24-check saves finished in 15.45–15.91 seconds.
These are bounded synthetic measurements. The separate local report
retains the seven unforced query-plan pairs, attribution records, both
fixture setup errors and the measurement limits.

#### R03 contract ownership and reader impact

The [W2 plan](W2-remediation.md) tracks the original finding. Keep ownership
inside the current API, worker and PostgreSQL application. Each row gives
the current implementation owner and the callers and checks affected by a
future reader change. API view modules own the transport and scope.
Domain modules own what the result means and when it becomes available.

| Reader or contract | Owner and affected paths | Transition, dependency and compatibility controls |
| --- | --- | --- |
| Worlds list, detail and search | `views.py` and `search_text.py` own author-scoped pagination, stable names and identity. `worlds.tsx` and the Wiki navigation share the visible query and account lifecycle. | Search cursors bind account and term. Check duplicate and invisible names, normalized text, pagination after create, a lost save reply, late account responses and sign-out or expiry. |
| Wiki home, global search and historical evidence selector | `wiki_reads.py` owns scoped article/catalog readers. `wiki_history_authoring.py` owns bounded picker results. `wiki-workspace.tsx` carries return context into article history, linked identities and Timeline. | Read at an explicit date and keep identical labels separately linkable. Check protected subjects, empty and duplicate paths, invalid ranges, independent Timeline dates, back navigation and retained focus. |
| Current modifier and paged operational evidence | `wiki_property_modifier_history.py` and `wiki_rule_history.py` own current selection, immutable history and stable continuation. Consumers include conditional stage/property reads, linked article data, and history cards. | A newer edit invalidates a stale page head. Older evidence retains stable IDs. Check the 102-record modifier page, missing object, fresh versus initialized world, same filter or cursor, and read-only disclosure scope. |
| Unit registration, rates and ordered occurrence points | `wiki_unit_views.py`, `wiki_unit_conversions.py` and the temporal evidence modules own immutable versions, directed rates and definite versus unresolved selection. Consumers include author history, property and rule proof, and optional taught knowledge. | Compare correction and earlier replay, reverse direction, missing and competing scopes, ordered steps and legacy tick/event controls. A compatible reader is required when a downgrade cannot retain rate or knowledge evidence. |
| Knowledge and saved actor responses | `wiki_artifact_knowledge.py`, `wiki_actor_preview.py`, `wiki_actor_mechanisms.py` and `wiki_unit_knowledge.py` own permitted capture and versioned result evidence. Consumers include Character History, response review, actor lessons and reopened saved reasoning. | Check receiver, visibility and learned date independently of canon. Exercise private corrections, explicitly taught revisions, multiple valid arms, protected inputs, old result readers and pessimistic handling of incomplete captures. |
| Durable save, status and continuation | `wiki_pending_saves.py`, `wiki_work_queue.py` and `wiki_work_control.py` own receipt and publication transitions. `process_rule_work.py` owns orchestration. Wiki article/Timeline, maps and analysis-index publication share those consistency rules. | Test exact receipt replay, process restart, authorization epoch change, stale head and rejected publication. Keep durable validation and publication separate and preserve the raw submitted command where a new deliberate action is needed. |
| Repair preview, result and application history | `wiki_preview_work.py` owns result reservation, pages and cancellation. `wiki_retention_repair_history.py` owns retained-page compatibility. Repair modules own the proposed changes and strict save postconditions. Callers are grant, continuing and operational audit cards. | Check expired, cancelled, stale and access-lost outputs, a retained typed result for a compatible reader, archived history and unchanged canon until explicit authorized application. |
| Draft and rule record history | `draft_views.py` and the draft identity service own world, revision, collection and record keys. Existing fact/rule consumers and cross-revision readers use these pins. | Prove edit, removal, replacement and restoration separately, including cross-world denial, a populated migration and reopening the originally referenced version. |
| Diagnostics and offline dashboard | `cgs/performance.py` owns event correlation fields. The API, supervisor and child separately emit their stages. `tools/render_performance_dashboard.py` and its bundled HTML own the offline projection. | Stage durations overlap. Interrupted or malformed producers stay visible as incomplete. Check unavailable memory, valid independently measured worker peak, duplicate attempt, a missing child, and dashboard sampling without live data. |

The separate evidence records distinguish failed fixture setup (runtime
login and relay), product rework (the created world disappearing), and
reruns (thermal reopen and rollback reader). Stopping the installed
worker and keeping sensitive evidence local were owner decisions.
Continuation prompts did not add new product requirements. The records
report test and recovery times by run. Different package scope and
concurrent execution prevent a like-for-like productivity comparison.

### Phase 5 — Interim case rehearsal

The exact 9cdbaaa browser lab authored the shared Thermal and Warming
declarations, two emitters, multiple recipients, interception, a rule
correction and a typed alternate formula. Fireball and Beam reopened the
same Warming identity at both historical revisions. The canonical property
readback stayed at its original value. The private-knowledge sibling
reached its older dedicated-lab guard before any fixture write. The
final candidate still needs both author scenarios, unrelated typed
controls, the relief transfer, retained upgrades and recovery, plus
independent review.

### Ordered history and structural correction follow-up, E08

Start in an article's History, create a named position within a known or
undated event, and record an instantaneous fact at that position. A
state assessment can select the named position. A query that spans
several possible positions retains the unresolved ordering. Canonical
ending corrections and later changes to date or order refuse a newly
proven reversed interval, including in a flag-default world. Earlier
reports and actor observations retain their captured testimony.

The original build refused the instant wire form and accepted a proven
reversed flag interval. The corrected ordered-history suite passed 28
PostgreSQL cases. The separate correction run passed 31 controls and
then the date-route case with its supported command fields. The matched
Chrome pass verified the ordinary article path, the named undated point
and exact historical readback. Migration 0081 preserves prior records.
The final checkpoint records the integrated migration and the
position-aware teaching and recovery checks.

### Phase 5 — Relief transfer rehearsal

Chrome passed the synthetic relief transfer on exact build 52b0721.
The reviewed occurrence used a cited delegation and named waiver. Its
counterpart was recorded as an occurrence despite a failed permit check.
The capacity oracle used independently recorded proving loads of 500 kg
and 450 kg against a 480 kg van. Correcting the later reading to 490 kg
recomputed the affected finding while the prior failed version and
delegation packet remained readable. Recording the opening changed
neither location nor inventory until the explicit occurrence. Moving the
occurrence from time 7 to 8 carried both linked effects, and the witness
retained their earlier observed location.

The browser began in Worlds and followed Wiki search, Timeline, a map pin
and the dated map backlinks. The uploaded synthetic survey image reopened
byte for byte. The authenticated account without world membership received
404 on the exact saved authority evidence. The first test adjustments
distinguished the article heading from its authority card and used the
History time selector for the dated map relation. Repeat this journey on
the final integrated candidate when the remaining patches are complete.

### Historical denominations, conversions and rollback, E09

Open a Resource or Trait article to review the saved Unit declarations and
author a sourced, directed conversion for an explicit context. The rule
editor offers an explicit O08 conversion. A recorded amount keeps its
denomination version when the current declaration changes. Named event
positions use the evidence applicable at that position, without inserting
a clock reading. Intrinsic legacy amounts remain distinguishable from
unresolved denomination evidence. Actor views retain captured readings.

The normal Chrome workflow reopened 6 tokens in the original version,
authored a 2-to-1 sourced rate and saved 12 marks. An independent
PostgreSQL readback linked the original value, declaration, rate and
result. After a rate correction the affected calculation reopened as
18 while the exact earlier result remained 12. Three date and occurrence
unit-pin checks included the named-step case that originally selected
the enclosing event's earlier unit. Five rollback and re-upgrade checks
covered intrinsic evidence, the hold for versioned evidence, and retained
position, signal and actor grant history. Authoring rates at internal
event positions and explicitly teaching a rate remain unqualified.

### Recursive rating repairs and mandatory postconditions, E18

The follow-up search carries explicit rating values and protected ratings
through connected feasibility conditions and selected compliance goals.
It tests finite conditional examples, stops a repeated candidate path
and reports incomplete coverage. It compares the concrete examples by
number of changes and total comparable magnitude. One verification case
required three changes, including a dependent condition on a third
rating. A separate supported Boolean branch needed two companion changes
before it could pass. Existing tied alternatives (10,4) and (4,10)
remained available.

Independent review identified an explicit value omitted from an advisory
branch and a strict publication path that accepted unresolved feasibility.
Both have focused controls. Strict save revalidates recorded mandatory
feasibility, and flag mode can retain an unresolved successor with its
prior evidence in repair history. The second PostgreSQL suite passed
31 of 31 after correcting the repeated-state graph and separating editable
rating controls from the binding diagnostics limit. The two selection
checks verified shared paths and stopped cycles. The wider first run
passed 59 of 61, with those two failures retained. The final checkpoint
records the completed browser review and the populated reader rehearsals.

### Independent queue assurance follow-up, E05, E07 and E19

Two authenticated clients overlapped under an observed PostgreSQL lock
wait. Both received the original 202 receipt. A native worker published
once, and the fresh article and head agreed. The alternate analysis
index rebuild now carries the same uninterrupted write authority, stops
interrupted work and preserves accepted batch receipts. Eight focused
native checks passed.

Chrome reproduced the stale-source result while the durable receipt was
still 202, then verified the new explicit recovery. The author can
confirm the original 409, review the retained command and deliberately
submit a new request against the current head. The final focused browser
run passed both stale recovery and index continuation. Unclassified
native failure backoff and the complete integrated save matrix remain
open.

### Unresolved typed conditional results, E12

The saved author mechanism preview now lists the true and false value
arms when the condition remains unresolved. A literal arm retains its
typed value and unit. A dynamic arm keeps an unevaluated expression
description. Choosing a known condition evaluates only its selected arm.
The preview preserves the original definition and authored edit, including
when the arms give different values.

Independent PostgreSQL verified that the published baseline dropped both
alternatives while its known branches evaluated correctly. The corrected
candidate's Chrome author preview showed 1 kg and 0.5 kg together, and
a separate dynamic calculation remained unevaluated next to its 2 kg
alternate. Known branches returned their corresponding values, and the
fresh article retained the exact rule and revision. Mixed-unit inference
and the actor-facing alternative projection remain separate qualification
checks. Independent E10 controls also matched the expected movement of
event-relative mass, retention of independent height and the original
actor observation after a date correction.

### Integrated verification at 5ed08cb

A fresh isolated install ran the same API and worker image from the exact
Git revision. PostgreSQL applied schemas through 0082 under separate
migration and runtime roles. The browser served the candidate bundle
byte for byte. The history service run passed 25 cases. All 13 Chrome
grant and queue cases passed, including deliberate stale resubmission,
the protected rating, the grant paths and the retained drafts.

The relief transfer, author denomination conversion and ordered
instantaneous fact passed on this image. The first integrated thermal
run timed out during the final custom-formula reopen while the article
was loading. The earlier shared-history readbacks passed in that run.
Keep the isolated repeat and its measured outcome separate from the
first result.

A synthetic schema-0005 fixture was authored with the baseline image,
upgraded through 0082 and reopened in Chrome. The legacy Draft, both
vehicle catalogue routes, dated ambiguity, grouped Timeline event and
restricted read succeeded. The first local relay attached before the
server was ready. A fresh relay reconnected to the same migrated data.

The historical conflict browser check used the native Chrome setting at
200% in a temporary profile, reduced motion, keyboard activation and the
browser's accessibility tree. It saved and reopened the correction and
returned through the world home to Worlds. The initial scripted back
locator omitted the arrow in its accessible name. An assistive
technology session with a moderated participant remains open.

### Recovery and map worker qualification

A fresh paired copy of the protected restore completed 0075 through
0082, back to 0075, then through 0082 again with exact 5ed08cb. The
four aggregate probes agreed on 62 Wiki and 62 article reads, one
attached image, preserved queue generations and all sampled record
populations. The role fence ran on each restore in its matching image.
The installed services stayed stopped while the clone rehearsals ran.

A separate synthetic backup and recovery rehearsal on 5ed08cb rejected
altered encrypted archives and a truncated database dump. It restarted
the target database before media restoration, then recovered the original
historical results, exact media, pending generation and restricted role
read. A new save published once and replayed the same receipt.

An independent exact 5f8de84 map browser run induced a real filesystem
deletion fault and retained a pending intent. Restarting the ordinary
worker removed the expired unreferenced bytes and kept two saved maps,
which reopened with their original exact bytes. The fixture advanced the
retry due time, so this does not measure the natural retry delay.

### Closed-loop integrated checks after the first combined run

The standalone repeat of the full thermal author journey passed in 2.1
minutes on 5ed08cb with the original timeout and assertions. It reopened
the same Warming definition for both emitters, verified the custom
revision and exercised both formula arms. The timed-out batch remains in
the local evidence. The integrated PostgreSQL history and authority
groups finished 25 and 57 cases respectively. The latter added current
and retired authorization controls, rollback of a published signal,
exact draft identity replay, and a recheck against 2,000 unrelated
contexts without increasing the affected-context query count.

### Clause follow-through

Use the owner-approved audit Clause-status identifiers and its intent
crosswalk below. The tests establish the named workflows and their
controls. They leave the unexercised input profiles in the original
audit visible. The detailed independent challenge gives the condition
of each E and R finding at 5ed08cb. Later bounded results appear above.

| Audit clauses | Representative evidence in this delivery |
| --- | --- |
| F01a, F01b, F01d, X01a | Worlds and Wiki search retain focus, identity and date. Actual 200% Chrome zoom and browser accessibility roles were checked in the conflict workflow. The participant's independently reopened result and the study limits are in the final checkpoint. |
| F01c, F02a, F03c, G03a | Named/undated instantaneous points, structural date reversal, both insertion orders and cautious coarse bounds. Broad actor teaching and the compatible unknown-order cases require their own evidence. |
| F02b, G01c, G04a, G06c | Typed author quantities, separate exact denominations, contextual rational conversions, proof and correction replay. The actor lesson and rate scope require the separate integrated checks. |
| F02c, G01b, X02a, X02b | Exact draft references, permanent fact IDs, ordered term source identity, consumed operands, historic compatibility and explicit replacement/restoration. |
| F03a, F03b, F04a, G02c, X01c | Corrections following source relations for geography, inventory, measured mass, signal and position, plus independent height and immutable captured observations. |
| F04b, G01e, G02a, G02b, X01b | Missing proof is kept distinct from rule-free and outside scope. Owner and restricted actor histories reopened, including saved teaching and historical correction controls. |
| G01a, G01d, G01f, G06b, X02c | Correlated Boolean obligations, impossible and guaranteed stages, typed author alternatives and unselected branch behavior. Full actor and mixed-unit projections remain separately verifiable. |
| G03b, G04b, G05a, G07a, G07b | Explicit event tuple changes, independent role bindings, source-ordered retained declarations, and strict and flagged map admission. Browser and native tests include ordinary alternate paths. |
| G03c | Canonical ordering, scoped proofs and earlier actor observations retained through recovery and subsequent independent reads. |
| G03d, X04a | Bounded joint rating alternatives, protected inputs, recursive conflicts, real publication postconditions and read-only cancellable previews. Flagged results retain the evidence chain. |
| G05b, G05c | Durable media cleanup and reopened bytes after an independent worker restart, same-key HTTP and storage receipt agreement, authorization continuity and fresh deliberate resubmission. |
| G06a | Ordered authored conditions and citations survive a no-op and later revisions with exact IDs. |
| X03a, X03b | Separate diagnostic emission, request/worker/publication attribution and offline browser inspection. Resource and latency limits come from the recorded environments. |
| X04b | Exact source, built image and runtime logins, protected and synthetic restore, an old fixture path and a repeated upgrade. Dependency freeze belongs to the final build verification. |
| X05a, X05b | Verified W2 dependencies and the delegated relief transfer at the audited W3 boundary. W3 remains a separate owner decision. |

Use the original [FR and NFR requirement ledger](W2-remediation.md#candidate-coverage-map)
for the finer clauses, source paragraphs and initial evidence. This
qualification crosswalk records bounded December follow-through.
Every original F/G/X clause ID is represented in the table above.

| Design requirements | December disposition |
| --- | --- |
| FR01, FR04 | Typed position and conversion controls, repeated separately identified terms, exact operand admission and distinct physical, belief and authority outcomes. Wider multi-law selectors remain limited to the named cases. |
| FR02, FR08 | The relief transfer preserved the unapproved occurrence, witnesses and the authorized sibling. The preview and response controls preserve existing balances and require a separate canonical application. Live settlement remains outside W2. |
| FR03 | Multiple participant tuples, retained historical links, deliberate scope correction, confirmed association, loss of support and discovery continuation passed named controls. Corpus totals remain in the original ledger. |
| FR05–FR07 | Thermal reused one Warming response across independently reopened revisions, exercised both customized formula arms, reception and interception. Date, resource and exposure comparisons cover the authored scenarios. A live scheduling gate belongs to the later design. |
| FR09, FR10 | Source-governed corrections, independent values, old reader and actor evidence, and stable IDs have bounded matches. Unsupported identity and temporal alternatives stay explicit. |
| FR11 | Retained alternatives, protected values, explicit ratings, strict recheck and cancellable preview have separate controls. W2 repair proofs are bounded by the recorded request and search coverage. |
| FR12 | Provenance, private projection, supported version checks and map/location/history readback have named controls. The synthetic relief scenario exercises the dependency without beginning downstream execution work. |
| NFR01–NFR03 | Original and independent typed, Boolean and temporal expected outcomes, persisted results and unusual valid repeats are linked per finding. The original operator inventory governs unsupported shapes. |
| NFR04, NFR07 | Current and historical pinning, source and identity history, held downgrade, exact receipts, alternatives and scoped compatible readers have separate checks. |
| NFR05, NFR06 | Relevant-work accounting, bounded continuation, explicit authorization epochs, separate account and actor results, and same-head concurrency have named synthetic controls. |
| NFR08 | The protected-copy and synthetic restore exercises serve different evidence needs. Fresh install, old fixture and typed populated upgrade or rollback evidence identify their individual tested build and supported reader. |

### Frozen build inputs, X04

The Docker build now uses the same verified Node and Python base
manifests by digest. It installs the exact previously resolved Python
packages using the Docker lock and checks the artifact hashes. The
native development requirements entry point remains available. A
cache-free linux/amd64 build matched all distribution versions and all
four generated frontend file hashes, and the package consistency check
passed. Independent verification used the published artifact metadata
and retained the original and pinned image attestations locally.

The offline diagnostics reader already covers the demonstrated O1 task,
so no in-app view was needed for this correction. O2 remains under the
owner's stated sequence. The R03 work measurement did not justify a
separate worker service for O3. O4 covers bounded W2 repair and rule
reasoning in this sprint. Wider optimization remains a separate owner
decision.

### Reviewed actor alternatives

A reviewed actor lesson now supports the same named choice summaries
within its captured evidence. Dynamic or unlearned inputs stay
unresolved. A direct output can retain individually valid quantities in
different units and stays unresolved until a shared result type is
established. That choice-type output cannot feed typed arithmetic.
Older saved previews retain their pinned projection.

An independent run passed 24 PostgreSQL controls and the Chrome
author-and-actor journey. It exercised a missing condition, a later
learned result, a private canonical correction, unevaluated alternative
reads and separate mixed units. The grant and thermal regressions must
still be repeated on the combined candidate with contextual rate
teaching and the final build inputs.

### Worlds refresh and account transition controls

The large-save browser run exposed a created world disappearing when its
confirmed card was replaced by a first-page response that omitted that
identity. The focused browser baseline reproduced the removal using the
ordinary save and an authorized bounded page. Worlds now holds the
confirmed card at the same position through that refresh. If an active
search excludes it, the success notice opens it directly. Verify both
paths on the exact combined candidate.

The dedicated same-tab browser case signed in as two different accounts
and held an ordinary first-account response until after the switch.
The second account retained its own query, saw no first-account card,
received the scoped unavailable page on the earlier world route, and
reopened its own library after an offline search. The native-zoom
correction also passed in that browser batch.

### Large save, Worlds refresh and populated rollback closure

Exact 4c80ce5 used served Chrome bundle `index-Lbc0b3k3.js`. Six Worlds
checks passed after the fresh lab provided the two accounts the older
fixtures request. The new two-path card and direct confirmation check
also passed with its own in-test control world.

The Chrome large-save journey passed in 4.7 minutes with the fixture
setup timed separately from the original interactive budget. A real
257-context correction received a lost 202, continued with the original
key, receipt and record after reload, and stayed outside canon through
publication preparation. One 200 later, a fresh response opened the
changed value and paged exactly 257 preserved original evaluations and
257 successors. The controlled lab paused its own worker during manual
continuation and restored it afterward. The distinct native restart
checks retain the automatic-worker proof.

Under the intended PostgreSQL roles, the populated retention repair
and typed preview round trip passed in 46.566 seconds. Schema 0067
returned the explicit compatible-reader history state through the
scoped endpoint. The test compared retained archive fields, queue state
and chunk bytes and restored the original typed result without an
attempt. The first combined run had 37 successful cases and one error
because the full article read touched columns introduced in 0082.

### Author rates at named positions, E09

In Resource History, the author can choose a named occurrence position
as the inclusive rate start or exclusive end. The same position graph
used for canonical history establishes applicability. The stored rate
preserves exact declaration, position, direction, ratio, scope and
citation identities. Ordinary arrivals keep their established meaning.

The independent browser authored a rate at Market bell in Exchange
session and reopened both labels. It corrected 2/1 to 3/1, added the
named expiry, and reopened the unchanged superseded rate. A compatible
reader returned the exact stored positions. An older reader requesting
the same page received 426. Four matching native cases covered selected
and uncertain positions, the held downgrade after creation of a named
rate, reversible ordinary rates and the previously taught numeric
rate. The reviewed actor position and rate paths passed the later native,
browser and populated recovery checks.

The fresh cec1e4c build also passed the intact Thermal and Warming
browser journey in 2.3 minutes. It authored the shared response, used it
from both emitters, and reopened revisions and interception while
retaining the original typed history.

### Populated recovery on the ordered-rate candidate

The exact cec1e4c build reopened the same ordered author rate and
the numeric rate lesson through the ordinary browser. Without a
lesson, the actor could establish no conversion. With the permitted
2/1 lesson and its source window, the actor proposed 25 to 13 marks
while the canonical balance remained 25.

A separate paired recovery captured a populated undated fact, both
endpoints of a named rate, the numeric rate, a captured actor lesson,
an attached image and a pending work generation under the intended
roles. Altered encrypted archives were rejected. A truncated dump
left zero application tables. After the target database restarted,
historical reads succeeded with media still absent. Restored media
matched the original bytes, and ordered history, both rate histories
and the learned-rate read matched their captured projections.
Nonmember reads stayed scoped. The original task stayed pending at
the same generation, and a new write published once and replayed
the same receipt.

The first fixture put an undated instant in a slot already occupied
by dated facts, which correctly made the control uncertain. The
repaired fixture keeps those as separate controls. A second attempt
stopped before restore provisioning because Docker's default
address pool was full. The rerun reused capacity from a completed
private lab. The installed environment was outside all three runs.

### Reviewed actor evidence at a named position

From History, the author assesses a field at a named occurrence
position, reviews the captured outcome and selected supporting
records, and teaches it to a character at a separate learning time.
Character History reopens the exact taught position and its preserved
conclusion. The lesson persists independently of preview retention.
Later visibility tightening prevents disclosure. Migration 0085 holds
rollback when it would strand one of these captures.

The agent's frozen implementation passed 23 PostgreSQL cases and a
matched historical and corrected browser workflow. The earlier build
opened the named position without a teaching control. The corrected
flow saved a reviewed disclosure, withheld it before its learning time,
and reopened it with its exact position and the permitted evidence.
Native controls also exercised two learning cutoffs, the original
preview's removal, and exact owner and world scope.

At a reviewed position the author can now teach an independently
applicable directed rate. The actor checks a hypothetical amount only
from the two permitted captures at the same position and learning
cutoff. Four native cases and ordinary Chrome verified the original
and corrected results, missing or different position evidence, a
competing permitted rate, and the unaffected numeric lesson. The
readback confirmed 6 tokens became 12 marks from the retained 2/1
factor, and later explicitly taught 3/1 gave 18. The actor's reading
stayed outside canonical mutation. A generic undated rule execution
engine remains outside this review path.

### Combined candidate checks

The exact cec1e4c image passed 81 PostgreSQL cases covering typed
expressions, mechanisms, historical positions and unit cases and 67
repair, replacement and retention cases. The protected clone completed
schema 0075 to 0084, back to 0075, then through 0084 again. All four
retained checked media bytes, scoped reads and pending state totals.
An exact old browser asset showed its existing generic error at HTTP
426. A normal reload opened the same rate and both positions with the
compatible browser.

The next exact image, 4455c01, passed the revised stale receipt Chrome
check. The earlier build reproduced a prompt to preview again after a
successful refresh. The updated message matches the available action.
The workflow still checks the original receipt, keeps the submitted
command, and asks for a deliberate new save against the current head.
The named-position and paired-rate evidence lead to the integrated
recovery and moderated usability gates.

### Compatibility for older actor-knowledge readers

The independent d974b02 qualification found that an open older Wiki
bundle could display a named-position lesson as a whole occurrence or
display a taught ordered rate with the earlier numeric-rate wording.
The affected reads include the inline character panel and the separate
lesson page, both in the author's view and in actor viewpoint.

Both paths now use the existing compatible-reader lesson card for the
two new lesson profiles unless the browser requests named-position
metadata. The same authorized rows occupy the same offsets. The current
browser opts in on both paths, and ordinary numeric lessons and the
whole-occurrence selector retain their existing projection.

Qualification compares the old and current readers on the same saved
lesson set and checks the learning cutoff, record order and cursor in
both viewpoints.

### Final qualification checkpoint

The frozen runtime is commit `3eae0727a7513486bcebc332db88503ffba029f8` on
`origin/codex-w2-remediation-20261210`. The API and worker share image
`sha256:0218f02d527cafab9dff992ac8ee431c92e9d456ef1d0bc0aca989ae426ba6f5`.
Chrome served `index-Dua1ZZcx.js` with SHA-256
`53553D623E1C3C56126E7B1A0E678E6793CDD9B7BC35D5B8A97F3424345FCD9B`.

The 18 reader and unit controls and 16 cross-phase PostgreSQL
controls passed on the frozen candidate. The preceding combination
passed all 26 worker and preview cases with the updated test fixture.
The final Chrome runs checked the exact older reader and normal
reload, session expiry and offline return, typed lessons and historical
measurement, real 200% zoom and keyboard use, the participant article,
289 discovery bindings, the Ward Step grant and repair paths, blank
Thermal and Warming authoring and the synthetic relief transfer.
The independent two-account comparison rechecked both pages and read
side effects on the exact final bundle.

A fresh database reached 0085 with distinct application and migration
roles. The protected copy completed baseline, upgrade, rollback and
re-upgrade through 0075 and 0085. Its four checks matched media,
population and scoped reads and preserved the pending work. The
separate paired synthetic restore also retained the learned measurement,
named position, ordered rate, captured result and same receipt after
a database restart and media recovery. Tests rejected an altered
archive and rolled back a truncated restore.

The participant's moderated integrated run used 4455c01. A fresh read
confirmed birth 10, death 12 and zero findings. The two audited-build
readbacks matched the result. The participant reported comparable
navigation. The three repeated timings are descriptive. The live
participant report establishes Narrator feedback in an audited-build
round. The final browser automation separately proves the visible
keyboard, zoom and accessible status path.

Installed operation remains a separate decision. The stopped original
services and original worktree were rechecked after the trial.
The installed exposure review proposed no automatic corrections and
retained two historical grant cases for review. The encrypted archives
and separate profile-protected recovery key remain local. The complete
evidence, exact run scopes and 25-finding disposition are recorded in
the owner's local W2 qualification report.

## Repository consolidation · 18 December 2026

The integration commit `421936f` joins the previous GitHub `codex`
branch (`55e6be0`), the qualified W2 remediation history
(`bb38659`), and the separately delivered Playwright relay
(`1beae16`). All six other development-branch tips are ancestors.
The integration has no application or migration difference against
the previously qualified `3eae072` runtime. The source-only design
assessment and other owner-local material stayed in the original
checkout.

The merged frontend and Docker image built successfully. The
`index-Dua1ZZcx.js` SHA-256 was
`53553D623E1C3C56126E7B1A0E678E6793CDD9B7BC35D5B8A97F3424345FCD9B`,
matching the prior qualification. The isolated PostgreSQL fixture
migrated through 0085, passed Django's system check, and reported
zero retired runtime sessions.

Eight focused Django cases from world names and missing history and
named-position knowledge passed with their test-owned role settings.
The initial invocation inherited production writer flags and was
rejected by the runtime fence. The six Chrome cases from world and
Wiki search and the world library passed across two runs. The first
run passed five and reached second-account navigation before the
remaining case's 30-second timeout. That case passed on retry with
a 90-second limit. The internal Docker network had no published port,
so Playwright owned the localhost relay on 127.0.0.1:8187 (node PIDs
53380 and 47796 for the two runs). These runs used new synthetic
accounts and disposable database and media volumes.

This check establishes the integrated branch and the exercised
workflows. The final W2 qualification remains recorded above.
Installed operation, outstanding milestone checks, and future
automatic authoring implementation retain their existing status.
