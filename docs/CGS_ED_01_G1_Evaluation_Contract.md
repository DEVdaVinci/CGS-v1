# G1 · What a rule check may conclude

**Engineering review draft 0.1 · 28 November 2026.** This pass specifies the information crossing the evaluator boundary and the meaning of its response. A single change can produce several checks with different answers. For example, a traveler can complete a physically feasible crossing, violate a permit rule and leave the evidence of detection unresolved. The author can inspect each answer separately.

**Authority and scope.** Owner decisions D01–05 and §7 govern. The interfaces, identifiers and storage mappings below are proposals. Cases V01–03 and V09 are the review targets. W2-01–07 remain open. G2 owns the full expression language, discovery ranking, precedence and repair search. ED-02 owns executing and replaying a turn. [Decision register and source inventory](CGS_ED_01_Engineering_Design.md) · [W2 acceptance](CGS_Milestones_Delivery_Plan.md#w2-actions-powers-and-rule-checking)

## 1. Input, output and authority

A check answers one authored question in one frame. A change analysis groups checks and reports the scope it covered. Logical types below are independent of transport and database table names.

```text
SubjectRef<K> = (worldId, kind: K, stableId)
Slot<T>       = (subject, fieldDefinition, qualifier?, expectedType: T, unit?)
Position      = Exact(tick) | Bounds(lower?, upper?) | Relative(event, before|after) | Undefined
Frame         = (worldId, branchOrRun, sourceRevision, position, perspective)
Perspective   = Canon | Actor(actorId, knowledgeAsOf) | Attributed(sourceId)
Change        = (changeId, baseRevision, candidateRevision, edits[oldRef?, newRef?, fields])
Check         = (ruleFamily, purpose, subject, roleBindings, frame)
Resolution<T> = Known(T, evidence) | Undetermined(reason, evidence) | Conflict(evidence)
Evaluation    = (check, selectedRevisions, applicability, computation, outcome?,
                 reasons[], dependencies[], proposedOperations[])
Reason        = (code, clause, actual?, expected?, unit?, evidence[], parentReasons[])
Analysis      = (change, candidatesWithReasons[], evaluations[], coveredScope, outstandingWork)
```

Require a bound on at least one side of Bounds. Record inclusivity with each bound and normalize to the world calendar for comparisons. Exact tick zero is a valid value. Branch identity distinguishes alternative histories from independent events whose order is unknown within one history. A missing old reference means creation. A missing new reference means removal. Neither case implies an undefined value in a saved field.

The caller's authenticated principal and permitted perspective come from the service. A caller may request a narrower perspective. Validate all supplied IDs and world scope before returning any binding, candidate count, evidence link or diagnostic. Resolve an actor query through permitted knowledge at its learning time. A private canonical fact may support an author's check while an actor's own check is indeterminate. A direct inaccessible reference and a nonexistent reference produce the same external unavailable-resource response. Re-evaluate for the permitted perspective when the conclusion itself would disclose privileged evidence.

| Result dimension | Values and contract |
| --- | --- |
| Applicability | Applies, outside scope, or undetermined. Evaluate scope against the event, subject, phase, jurisdiction and frame. A discovery candidate can yield any of the three. Outside scope ends this check. Uncertain scope returns its reasons. |
| Computation | Complete, pending, unsupported, exhausted, or error. Complete includes a successful determination that evidence is insufficient. Pending or failed computation supplies no definitive semantic judgment. |
| Outcome when applicable | Typed quantity/value, membership/classification, eligibility, normative compliance, feasibility, decision or proposed transition, according to the rule. Atypical is a classification. Violation is a normative result. Impossibility requires a governing constraint. Unresolved and conflicting inputs carry their reasons. |
| Evidence and dependencies | Record matched clause and revision, source values, units and frame. Subscribe to reads that found nothing as well as positive matches. A known empty collection requires an authoritative, complete lookup in the declared scope. Unknown coverage yields undetermined for absence-sensitive checks. |
| Write disposition | Evaluation is read-only. The authoring writer may persist an authorized definition, authored event, evaluation or review decision. A run commit belongs to ED-02. The gameplay override records the user's choice and uncertainty on dependent results. It grants no authority over another world or inaccessible data. |

**G1 decision proposals.** Keep applicability, calculation status and domain outcome as independent fields. Select the effective rule as of the world position within the pinned source revision. Give each evaluation an immutable identity and link successive evaluations to a stable check identity. Together these choices let the reader reopen an earlier result, inspect a correction and tell whether a different answer came from changed evidence, a rule revision or a different perspective. Exact table layout and index selection follow measured workloads.

## 2. Resolution and impact

1. **Compile the question.** Resolve the purpose (e.g. acquisition), rule family, typed roles and output type. Wrong role type, invalid unit conversion or incompatible source branch is a diagnostic. Preserve all independently failing clauses. Limit downstream reasoning on a clause whose input failed.
2. **Select revisions.** Read definitions active in the pinned authorship revision. Match their effective ranges to the query position. Exact state intervals include their start and exclude their end. A prospective change splits effective validity. A correction supersedes the earlier authored representation in the new snapshot. Reopening an old evaluation uses its recorded inputs or an available pinned snapshot. An edit counter alone cannot reconstruct previous values.
3. **Resolve evidence.** Read typed slots and relationships in the selected frame. Record declared interval, unit, attribution and dependency. For uncertain placement, evaluate the possible answers permitted by evidenced order and bounds. Return a definite conclusion if all admissible placements yield it. Preserve ambiguity in its provenance. If placements yield different answers, report undetermined. If the constraints admit no placement, report conflict. An implementation can establish an invariant answer by interval reasoning without enumerating all times. Report incomplete computation if the solver exceeds its budget.
4. **Apply the rule.** Test scope, then eligible routes. For the Ward Step example a valid posted quest award is an alternative to the rating route. True on either route establishes acquisition eligibility. With one failed route and one unresolved route the result is undetermined. An exhaustive search finding no qualifying award closes that route. Evaluate additional contradictory evidence explicitly. Send unresolved precedence to G2 with the conflicting clause IDs.
5. **Propagate impact.** From both sides of each edit, use rule selectors and recorded dependencies to find existing and newly eligible checks. For example, a correction to rating B selects checks dependent on that actor, rating and overlapping frame. A newly added exception must also find checks that previously found no exception. Queue a downstream check if an upstream value, applicability, interval or supporting evidence it consumes changes. Consolidate identical work per input version, retain multiple reason paths, and revisit when an input changes again. Unknown overlap requires conservative inclusion. Surface nonconvergent cycles and unfinished work with affected scope. A stale job cannot publish results against a later source revision.
6. **Return reviewable alternatives.** Evaluate each suggested repair against its own overlay. Show edits, original reasons cleared, new findings, dependent records and scope still unchecked. For a 5/5 actor against 5/10, raising A alone leaves B unresolved as a discrepancy. Correcting B requires evidence. Attaching a valid award requires an authorized and effective award. The preferred repair depends on which recorded fact the author can substantiate. Accepting an edit revalidates against the current world revision via the existing writer.

```mermaid
sequenceDiagram
    participant A as Author / Wiki builder
    participant W as Wiki service
    participant R as Scoped input resolver
    participant E as Rule evaluator
    A->>W: Preview a change against an expected revision
    W->>R: Bind permitted frame and candidate overlay
    W->>E: Evaluate selected check in frame
    E->>R: Read typed slots and effective rule
    R-->>E: Values, evidence and dependency selectors
    E-->>W: Typed outcome, reasons and proposed operations
    W-->>A: Show projected result and evidence
    A->>W: Save authorized edit with revision and retry key
    W->>W: Revalidate, apply save policy, persist atomically
    W-->>A: Receipt or rejection with scoped diagnosis
```

## 3. W1 ownership and compatibility

```mermaid
erDiagram
    WikiEntry ||--o{ WikiLearnedAbility : identifies_capability
    WikiEntry ||--o{ WikiAssertion : owns_field_history
    WikiEvent o|--o{ WikiClaim : anchors
    RuleFamily ||--|{ RuleRevision : versions
    RuleRevision ||--o{ Evaluation : governs
    CheckIdentity ||--o{ Evaluation : groups_rechecks
    Evaluation ||--o{ EvidenceRead : records
```

The first three edges describe existing relationships. The remaining edges describe proposed logical records. CheckIdentity names a question about a subject, rule family, purpose, bindings and evaluation context. An evaluation captures a particular answer, frame and source revision. EvidenceRead stores the typed input seen, its source and the selector needed for rechecking. Proposed revision IDs distinguish a definition from each effective version of it.

| Existing record | Mapping and saved-data/readback check |
| --- | --- |
| WikiEntry, WikiLearnedAbility | Reuse article and grant UUIDs. Reopen the same character/ability pair and learned_at. W1 stores one acquisition per pair. Additional episodes need their own occurrence identity and backward mapping to the original grant. A legacy ability article without executable rules remains readable. |
| WikiEvent and role links | Reuse recorded occurrence, performer, target and ability IDs. A target link establishes involvement. Read effects through authored transitions. Group order and display position alone supply insufficient evidence of temporal precedence. |
| WikiAssertion | Preserve field, qualifier, value, recorded unit and source, [start,end) and event links. Existing writes reject ambiguous same-slot transitions at one tick. Where only relative placement is known, propose a separately anchored canonical effect with declared persistence. Readback must preserve that anchor. Synthesizing an exact tick changes its meaning. |
| WikiClaim, WikiObservation, WikiProposition | Keep the speaker/source and optional event anchor on a claim, the observer, captured value and learned_at on an observation, and the actor's stance on a proposition. Reopen a historical observer view before and after learning. Relative effects require independent canonical authority. |
| WikiFinding and WikiWorld | Preserve existing dated consistency findings. Project rule check results alongside them, with their own time basis and revision history. Reopen both kinds of finding from their subject. WikiWorld's edit counter supports optimistic concurrency. Retain a snapshot of cited values and rule revisions for replay of historical evaluations. |

Source seams are the [W1 models](../backend/cgs/worlds/models.py), [scoped Wiki reader](../backend/cgs/worlds/wiki_reads.py), [effective-value and observation reads](../backend/cgs/worlds/wiki_records.py), [transactional writer](../backend/cgs/worlds/wiki_writes.py) and [W1 regression cases](../backend/cgs/worlds/test_wiki.py). These are migration and readback obligations for implementation.

## 4. Review examples

Each row is a logical request/result pair. Names stand for world-scoped IDs. All rows use author perspective unless indicated. Checks produce explanations and zero world-state writes. The test world has complete coverage only where explicitly specified.

| ID | Frame, purpose and inputs | Expected result and reason |
| --- | --- | --- |
| G1-01 · V02 | Ward Step acquisition at tick 10. A=5, B=5. Old thresholds 5/5. Revision effective from 20 changes B to 10. | Applies, complete, eligible at 10. New attempt at 20 fails B with actual 5, minimum 10, when the award lookup is complete and empty. Preserve grant identity. |
| G1-02 · V02 | Same grant and ratings. Correct the original acquisition revision to 5/10. Inspect with and without an effective, sourced quest award that grants this actor Ward Step. | Without award, ineligible by rating B. With award, eligible via award route, B still measures 5. A later award outside the grant's effective frame cannot validate this grant. |
| G1-03 · V02 | New retention condition at tick 20. B first reaches 10 at tick 30. A stays 5 and retains its threshold. No exceptions. | Fails retention in [20,30), satisfies it at 30. Revisit uses in that window that require retention. A historical record of use persists. Authorization and a separately witnessed arrival are different conclusions. |
| G1-04 · V01 | Crossing at North Gate, tick 12. Jurisdiction requires a permit. Complete issuing register has none for traveler. Route is physically passable. Observation coverage unknown. | Normative rule yields violation. Feasibility rule yields possible. Observation check yields undetermined. A report of the crossing and a claim that it was authorized receive separate judgments. A citation requires its own enforcement decision and occurrence. |
| G1-05 · V01/V09 | Same crossing. A camera recorded the traveler and a sealed report identifies them. Author may inspect it. Traveler has learned neither report nor detection result. | Author can verify the recorded observation. Traveler's perspective cannot establish detection. Its response contains no hidden report ID, title, reason count or evidence-derived hint. A camera's presence alone establishes opportunity. |
| G1-06 · V03 | Event O establishes a standing open-door effect. Departure D is provably after O on every admissible history. Intervening door changes are fully accounted for and none closed it. Dates are unknown. | Door open at D. Cite O, ordering evidence and persistence. Elapsed ticks undetermined. A witness saying the door was closed remains an attributed claim. If O itself is only testimony, canonical opening is unresolved. |
| G1-07 · V03 | Same O. A second departure has incomparable ordering, with a previously closed door. Or a closing event could lie between O and D. | Admissible histories yield different door states. Return undetermined, identify missing ordering evidence. A cycle that requires O before and after D is a conflict. |
| G1-08 · V02/V03 | Required rating or exact date explicitly undefined. Try preview, ordinary game commit and commit with the user's risk setting. | Preview exposes dependent unknowns. Ordinary commit directs the user to preview or resolve. Authorized override permits a committed underdefined turn and traces affected outputs. A missing input remains unresolved. |
| G1-09 · FR-01 | Adult human, verified height 30 ft. Compare a typical range, a hard limit with a known effective enlargement exception, and the same hard limit with complete evidence that no exception applies. | Atypical under the descriptive rule, permitted by the exception under the second, contradicted under the third. A rare measurement alone supplies no evidence of a spell. |
| G1-10 · V01 | Capacity is twice strength in a fictional scale, strength 5, output in load units. Rank threshold is capacity ≥ 10. A credential must be issued separately. | Return quantity 10, then membership in the qualifying class. Issuance requires its own evidence. Missing strength yields an unresolved quantity. |

**Worked builder view.** From Worlds → world home → Open Wiki → Build → Definitions, open Ward Step. The linked ability article reaches the same definition. Select a recorded grant from a character's learned abilities. Proposed layout for an author previewing a correction follows.

```text
Ward Step / Acquisition                        Preview correction
Grant       Mira · tick 10                     Open grant
Rule        Acquisition, corrected revision    View earlier result
Rating A    Actual 5    Required ≥ 5            Source: training record A
Rating B    Actual 5    Required ≥ 10           Source: training record B
Quest award None found in issuing register      Inspect checked scope
Result      Acquisition requirements unmet
            Preview alternative route           Review proposed edit
```

In the alternative preview, an effective award displays its issuer and source next to the eligible result. Each rating still displays its actual value. Saving an authorized correction makes the evaluation accessible from the grant and Findings. A restricted view omits privileged evidence and recalculates what that perspective can establish.

## 5. Design verification and review status

Two finite checks exercised parts of the reasoning independently of the application. For Ward Step, interval-based revision selection plus the rating and award predicates agreed with a separately expressed Boolean expectation on 360 combinations (A in 4/5/6, B in 4/5/9/10/11, ticks 0/9/10/19/20/21, correction on/off, effective award present/absent). For relative time, endpoint reasoning agreed with enumeration of every possible opening tick across 147 combinations of inclusive opening windows within ticks 0–5 and departure ticks 0–6. The predicate was *strictly after opening*. At equal ticks that predicate is false. Determining state at that tick uses the authored boundary and W1 transition rules. Neither experiment establishes general solver correctness.

The contract was also walked through against the ten paper cases. In G2, subscribe to an absent exception so later evidence can trigger a recheck, carry uncertainty about ordering even when a state is determinate, and scope diagnostic conclusions as well as their source links to the reader. The owner approved preserving and archiving the original record and evaluation when historical checks change. The repair tree and downstream analysis are specified in the [G2 repair design](CGS_ED_01_G2_Repair_Analysis.md). Broader contract acceptance and independent review remain open. Browser, migration, persistence, concurrency and runtime measurements belong to implementation verification.
