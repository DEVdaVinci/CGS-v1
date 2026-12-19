# G2 · Specialized calculations, incomplete searches and discovery quality

**Engineering review draft 0.1.** When an author asks whether a destination is reachable, finding one valid route can answer the question immediately. Reporting that there is no route requires enough work and world knowledge to rule out every eligible route. The same distinction matters when searching for applicable rules or suggesting repairs. This pass defines how a registered calculation reports what it established, how the caller handles unfinished work, and how to measure whether discovery missed a rule or attached it to the wrong actor.

**Scope and authority.** This pass develops RA-05/06/14/15/16 and cases V04/09/12. It extends the [evaluation contract](CGS_ED_01_G1_Evaluation_Contract.md), [compiled selectors](CGS_ED_01_G2_Rule_Compilation.md), [repair options](CGS_ED_01_G2_Repair_Analysis.md) and [precedence rules](CGS_ED_01_G2_Rule_Precedence.md). The gameplay default and user override for underdefined inputs are owner decisions. The interfaces, scheduling choices and measurement methods below are proposals.

## Registering a calculation

An authored definition composes existing operators wherever their declared meanings suffice. A new registered operator is justified when it supplies a distinct calculation, such as constrained route search, that existing expressions cannot represent efficiently. Begin with trusted implementations in the application and world-specific declarative definitions referencing them. Store the declaration with the existing rule vocabulary. The design requires no separate execution service for ordinary arithmetic or predicates.

| Interface | Required contract |
| --- | --- |
| register(descriptor, implementation) | Give the operator a stable ID and immutable implementation revision. Declare input roles, cardinalities, units, output type and semantic meaning, valid domain, fidelity, numerical accuracy, supported execution modes, potential reads and resource accounting. Verify signatures and registered fixture expectations before enabling the revision. Restrict executable registration to a trusted software authority. World authors may select enabled operators. |
| compile(call, context) | Type-check roles and units, validate solver mode and parameters, pin operator, unit and fidelity revisions, and emit dependency selectors. Unsupported versions or conversions produce a diagnostic linked to the clause. Importing an unknown operator preserves the authored reference for review. |
| evaluate(inputs, frame, reader, budget) | Return a typed answer or a reason (missing input, conflicting evidence, unsupported domain, exhaustion or error), the actual reads including empty lookups, coverage, work consumed and evidence supporting the answer. The host supplies a scoped reader. The operator cannot mutate world records. Validate output units, ranges and evidence scope before publication. |
| proposeRepairs(goal, editableSlots, frame, budget) | Optional capability. Return exact feasible regions, proven bounds or verified candidates with explicit coverage. Forward-check suggested candidates. A sampled solution supports a witness. An empty sample supplies insufficient evidence for infeasibility. |

Pin seed, generator revision, draw stream and numeric mode for stochastic calculations. Preserve the actual result and provenance for historical reads. A reproducible sample still represents a sample. If a reported error interval crosses a decision threshold, return unresolved unless a stronger calculation establishes the answer. A new solver revision or fidelity choice is an explicit change and rechecks affected contexts. Reopening an archived result displays its original evidence. Replay requiring an unavailable implementation reports that limitation.

**Example registration.** The proposed reachability operator takes two place references in one world and a pinned movement policy. It reads links, endpoints, effective times and traversability through the frame's scoped reader. It returns a Boolean with a route as evidence on success, or a traced complete search on failure. A missing traversal permission record can leave an edge uncertain. A confirmed route through other edges can still establish reachability. If the only possible route uses the uncertain edge, return undetermined. Its initial registration supports forward evaluation only. A repair suggestion to add a passage must come from a separately authorized world edit.

Host-enforced scoped reads record exact dependencies. Potential reads cover paths missed by a successful early exit. A certified route can remain a valid witness when unrelated routes change, but a claim that the route is shortest may depend on newly added edges. A missing declared read triggers a diagnostic and conservative invalidation. Native extensions that require stronger isolation must run under enforceable time/memory limits before enablement. AI can propose an operator reference or binding for deterministic validation. Generated code or an AI assertion alone cannot publish a verified result.

## Bounds, continuation and incomplete data

Give each top-level analysis a shared allowance for node expansions, scoped reads, candidate bindings, solver steps, memory and elapsed time. Charge nested calls against the remaining parent allowance. Deterministic units support repeatable evaluation checks. Deadline, cancellation and memory enforcement bound live service exposure. Record the first limiting resource. Actual numerical defaults must be calibrated separately for interactive authoring, historical audit and gameplay.

At a safe boundary, save an optional continuation containing the pinned source and plan revisions, selector/order position or solver frontier, visited states, retained witnesses and unresolved scope. On resume, reauthorize the request and verify pins before consuming it. A retry uses the same work identity. A changed source can support an explicitly historical read or start a fresh current analysis. Publish completed results and their dependency records atomically using the existing revision check. An interrupted run exposes its outstanding work. A solver without a resumable frontier restarts with recorded inputs and bounded effort.

| Caller or operation | Required behavior |
| --- | --- |
| Author preview or repair search | Display each established result with its coverage. Allow a provisional repair preview, mark unchecked consequences and offer continuation. A valid witness can establish existence even if additional routes or repairs remain unknown. |
| Wiki save and flag | Validate structural, permission and reference requirements before writing. When a semantically incomplete check is permitted by the save policy, atomically save the authored record with its pending or unresolved status and affected scope. Reopening the record shows that status. |
| Wiki block confirmed contradictions | Reject a candidate with a confirmed contradiction in the required scope. Finish required computational checks before reporting a successful strict save. If work is exhausted, retain a reviewable pending candidate or return a retryable incomplete result. A completed check with genuinely missing evidence remains indeterminate under the existing policy unless the field or operation independently requires resolution. |
| Game turn with required world input unresolved | Default to preview. A user who selects the override may commit an underdefined turn and retain the unresolved dependencies. Record any assumed values and their authority separately. If no numeric effect is defined, keep that output explicitly unresolved. ED-02 owns atomic commit and replay. |
| Calculation exhausted, unsupported or failed | Return its computational status and already established scoped findings. Never translate an interrupted solver into a successful action, a fabricated effect or a declaration of impossibility. The underdefined-input preference concerns world data. It supplies no solver result. |
| Story generation and downstream reads | Project permitted facts, candidate assumptions and outstanding dependencies to the consumer. Preview may explore possible narrative consequences. Whether a particular story-generation operation can publish underdefined changes to authoritative history remains a consumer policy to settle before that integration. |

**Proposed browser feedback.** From the rule preview or reopened Findings record show, for example, “Route found · 2 links” with its evidence, or “Route search unfinished · 1 region checked · continue search.” If the map source cannot establish that all passages are known, a finished graph search can report “No route in the recorded map” and leave actual world reachability unresolved. The latter needs a world-specific completeness assumption. Do not leak restricted nodes through counts, routes or reasons.

**Finite solver check.** In a complete fictional three-node directed map, enumerate all 64 subsets of the six non-self edges. Start at node 0, ask for reachability of node 2, and try budgets 0, 1, 2 and 3 node expansions. A queue expands all outgoing edges of one visited node per unit, returns true upon finding 2, false if its frontier is empty, and exhausted otherwise. Compare each definitive answer with an independent predicate: a direct edge 0→2 or both 0→1 and 1→2. Across 256 runs there were 112 positive answers, 64 negative answers and 80 unfinished searches. Every definitive answer agreed and all runs at budget 3 finished. This verifies the stopping distinction on these complete maps only.

## Measuring discovery separately from evaluation

For each world, pin an event/edit, time, perspective, rule vocabulary and expected bindings. Establish expected applicable rule instances from the fixture facts and authored clauses before running retrieval. Record valid alternate role assignments explicitly. For ambiguous roles the expected review action can be “request disambiguation.” Label genuinely uncertain applicability separately from adjudicated positives and negatives. Include an independently audited sample of unlinked records so the benchmark can expose omissions that the suggestion system would never show the author.

**Small labeled fixture.** P governs regulated-bank deposits at or above the fictional threshold. B governs crossings at a controlled border. N also applies when the crossing is near a restricted site. G checks acquisition and U checks use. All eight records have complete scope and unambiguous participant roles. Where a teller is listed first, the actual depositor is listed second.

| Case | Facts visible to discovery | Applicable rule and correct subject |
| --- | --- | --- |
| D1 | Regulated deposit above threshold, finance tag, teller then A | P(A) |
| D2 | Same deposit conditions, no tag, teller then B | P(B) |
| D3 | Regulated deposit below threshold, finance tag, teller then C | None |
| D4 | Controlled crossing near restricted site, border tag, traveler D | B(D), N(D) |
| D5 | Controlled crossing away from site, no tag, traveler E | B(E) |
| D6 | Visit to finance office, finance tag, visitor F | None |
| D7 | Ward Step grant, no tag, recipient G | G(G) |
| D8 | Ward Step use, power tag, performer H | U(H) |

Compare two deterministic candidate procedures. The baseline maps finance, border and power tags to P, B and U and binds the first participant. The structured procedure retrieves P for all regulated deposits, B for controlled crossings, N for nearby controlled crossings, and G/U by lifecycle phase. It binds the named role. Threshold checking occurs during evaluation, so D3 is a deliberate over-retrieval.

| Candidate-stage measurement | Tag and first participant | Structured selectors and roles |
| --- | --- | --- |
| Candidates proposed / applicable rule instances retrieved / gold instances | 5 / 3 / 7 | 8 / 7 / 7 |
| Rule recall / candidate precision | 3/7 · 3/5 | 7/7 · 7/8 |
| Correct complete bindings among retrieved applicable instances | 2/3 | 7/7 |
| End-to-end recall including correct binding | 2/7 | 7/7 |

Count each (record, rule) once for rule recall and each complete role tuple for bound-instance recall. For cases with several valid tuples per rule, use separate denominators for rule presence and expected instances. In this fixture every applicable record/rule pair has one correct tuple. D1 illustrates why counting a retrieved rule with the wrong actor as a full success would hide a meaningful error.

**Author-visible proof for W2-07.** From Timeline create an untagged controlled crossing near the site with B manually linked to the wrong actor. Independent discovery should propose correcting B's binding and adding N. Compare the review list with the gold labels, accept the changes, reopen the event and inspect its scoped evidence, association IDs and review decision through Django and PostgreSQL. Reject an irrelevant suggestion in a companion case. Verify a subsequent audit can still evaluate objective applicability.

**Quality and cost at later gates.** Log recall, precision, role accuracy, exact bound-instance recall, missing additions, erroneous removals, correct binding repairs, ambiguous cases presented as certain, reviewer actions/time and candidate fan-out. Track mandatory rules separately. Measure by event creation, direct Wiki edit, rule addition and historical audit. Report retrieval, post-evaluation proposals and author acceptance separately. Include stale links, missing facts, hidden records, historically inapplicable revisions, multiple subjects and coordinated changes. Use held-out worlds and reviewed omissions before enabling selective autonomous acceptance. The toy fixture tests the scoring and the intended selector behaviors. It supplies no production accuracy or latency estimate.

## Review status

The G2 drafts now cover evaluation, scoped rule discovery, repair, precedence, extensions and incomplete computation at their shared interfaces. The finite cases provide design evidence. Independent review, a consolidated operator-by-operator vocabulary with valid/invalid/unsupported examples for W2-01, measured release budgets and browser/storage acceptance remain open. No new release deferral is introduced. G3 can use the proposed extension boundary to design reusable properties, stimuli and mechanisms while G2's outstanding checks remain visible.
