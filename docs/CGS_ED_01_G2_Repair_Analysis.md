# G2 · Repair options and their consequences

**Design review draft 0.1.** The owner approved preserving the original record and evaluation when a historical check changes. The owner also requires a visual explanation of each issue, its repair choices and their downstream consequences, including further choices for any issues those repairs introduce. This pass covers that workflow. G2's remaining rule language, discovery and precedence work and all W2 implementation checks remain open. [Evaluation contract](CGS_ED_01_G1_Evaluation_Contract.md) · [Design plan](CGS_ED_01_Engineering_Design.md)

## What the author sees

From **Worlds → world home → Open Wiki → Build → Findings**, or **Character → Learned abilities → Ward Step → finding**, the proposed **Review repairs** view opens on the same finding. The W1 baseline can show learned-ability records and evidence for existing consistency findings. This view adds a repair tree attached to the finding, with the effective date, rule, evidence and checks that already pass.

1. Show the affected subject and time, the failing requirement, why it matters, and the inputs that already satisfy their requirements.
2. Give the author alternative branches. Each branch shows the intended resolution, the conditions that would satisfy it, and any evidence or approval needed to make the change. Conditions can be a minimum, maximum, range, set of acceptable values, or a combination of criteria. Preserve the actual units, inclusivity, dates, and AND/OR grouping.
3. Let the author choose concrete values or evidence and preview the branch. Show which checks pass, which remain valid, which issues are introduced or worsened, which existing issues persist, and which checks remain uncertain or unexamined. Expand an issue to view a further repair, carrying forward the changes already made on that branch.
4. Compare plans for one or several selected findings. Show the edits, affected records and time range, checks covered, and the basis for any minimum claim. Present ties as separate choices. After an authorized save, reopen the prior record and evaluation in History and the new outcome from the affected record or Findings.

The tree expands in levels of **issue → option → consequence → further option**. Use expandable rows with visible status labels, explicit “Choose one” or “All required” groups, and links to source evidence. Use a linked row when several edits reach the same consequence. The author can follow each path back to the proposed change. The same structure reads as nested lists on a narrow screen and supports keyboard expansion.

## Ward Step example

This example uses an authored rule that allows **either A or B to be at least 10**. The original G1 Ward Step fixture still has a different rule, **A ≥ 5 AND B ≥ 10**. Under that fixture, raising A at A = 5 and B = 5 cannot satisfy the rating requirement. The alternatives come from the applicable rule version and the goal of the repair. They follow neither a default preference for B nor a universal substitution rule.

Lena has A = 5 and B = 5. Her active Ward Step access fails the example's retention rule. The practice assignment checks for an active access record, which is still present in the starting revision. Under a hypothetical access removal, the assignment fails that check. An assignment governed by a stricter rule that requires retention eligibility would already have a finding in the starting revision. A past witnessed use remains a historical occurrence. If its authorization depended on access at the affected time, it receives its own recheck. In this example the access removal is prospective.

In the Ward Step browser review, the owner confirmed that the original finding clearly explained why Ward control at 5 failed a required minimum of 10. The owner asked to see how the finding would read when failure belongs to a group and how a proposed repair would lead to further options. For R01, show **Choose one: Focus control ≥ 10 or Ward control ≥ 10** as the failed requirement. Show Focus control at 5 and Ward control at 5 as the two evaluated routes. Once either route passes, the group passes even if the other route remains below 10. Label **Review repairs** on the group so the author can compare both ways of retaining access. If the selected goal allows ending access, preview it as another branch and expand any affected assignments under that branch. Keep the earlier evaluation visible in History. Chrome and PostgreSQL verified the grouped finding for the alternate OR rule in a disposable Wiki build `0f2bebd39454`. At 5/5 the group failed and showed both alternatives. Changing the grant date to a tick with 10/5 passed and preserved the earlier result. The original AND case also passed its regression check. Rule setup used the API. The recursive repair preview in this section remains open.

```mermaid
flowchart TD
    I["Lena's Ward Step access fails retention"]
    A["Correct rating A to at least 10 with evidence"]
    B["Correct rating B to at least 10 with evidence"]
    X["End access from the selected date"]
    OK["Preview access and assignment against dependent rules"]
    F["Practice assignment loses its active Ward Step holder"]
    T["Reassign to an eligible holder"]
    C["Cancel the assignment if permitted"]
    I -->|alternative| A
    I -->|alternative| B
    I -->|alternative| X
    A -->|check access and assignment| OK
    B -->|check access and assignment| OK
    X -->|recheck dependent assignment| F
    F -->|additional option| T
    F -->|additional option| C
```

| Plan | What it resolves | What else to verify |
| --- | --- | --- |
| Correct A to an evidenced value ≥ 10 | Satisfies the A route and retains access | Check all constraints on A and its dependents. If the allowable domain is [0,15], the displayed feasible range begins at 10 and ends at 15, subject to those checks. |
| Correct B to an evidenced value ≥ 10 | Satisfies the B route and retains access | Check all constraints on B. A source-backed B maximum of 9 makes this route infeasible under the fixed rule set. Show which constraints conflict. |
| End current access, then reassign practice | Resolves the discrepancy between recorded current access and eligibility and keeps the assignment covered | Recheck authorization and availability of the replacement. The original grant and original evaluation stay available in History. |
| End current access, then cancel practice | Resolves the current access discrepancy and withdraws the assignment | Check whether any commitment requires practice to take place. If fulfillment is a selected goal, cancellation by itself fails that goal. |

Ending access resolves the mismatch by ending the affected status. The original retention result remains failed. This distinction matters when the author selects **Keep access** as part of the repair goal. With that goal, either qualifying rating or another authored route must satisfy eligibility. If A and B corrections are permitted, supported and introduce no issues, each is a one-edit solution under the example's edit-count measure. Access removal alone also takes one edit for the access finding, but resolving the affected assignment can require a second edit.

## Contract for alternatives and follow-up checks

| Record | Required information |
| --- | --- |
| Issue | Stable check identity, evaluation revision, purpose, scope, severity, clause, actual and expected values, reasons and evidence. A selected goal can also require retaining a grant, assignment or other previously satisfied check. |
| Repair option | Affected fields or relations, eligible operation, constraints on proposed values, evidence still needed, interval, and predicted issue dispositions. Constraints may be conditional or disjoint. Keep the condition as a premise when concrete inputs are still needed. |
| Preview | Base world revision, ordered edit set, input evidence, applicable rules, original and resulting findings, changed dependency paths, coverage and outstanding checks. A concrete preview pins exact edits and distinguishes a successful rule check from authorized persistence. |
| Follow-up | Affected check identity and overlay, reason path from the edit, and choices to continue. The same check under distinct overlays can have different outcomes. Reuse a result only when its inputs, authority and evaluated scope match. |

Derive repair conditions from the typed failed clause and authored alternatives wherever their meaning supports it. Comparisons on one ordered field can contribute intervals. Intersect conditions that must all hold and retain the union of alternate routes. Keep relational, temporal and cross-field constraints as predicates when they cannot safely be reduced to independent ranges. Supply an example inside a proven range only when it is an admissible value. A generated or suggested historical value still needs evidence or the applicable author approval.

Start each option from the same pinned base. Recompute affected checks with the candidate edits through G1's dependency analysis, including newly applicable rules and earlier negative lookups. Add a child issue when a result changes materially, and keep existing issues visible even when the branch leaves them untouched. Applying a follow-up means reevaluating the accumulated edit set. A later edit can undo an earlier fix, so recheck the original goals as well as downstream changes. Reuse identical states and record where a branch returns to an already explored state. Stop when the branch meets all selected goals and required downstream checks, when no admissible option remains, or when the search budget is reached. Report any unchecked scope and provide further exploration.

For this draft, define **fewest changes** as the number of distinct logical edits in a complete plan over the declared set of editable fields, relationships, rules and operations. Count the final effective edit set. Replacing a tentative value for the same field in the same interval does not add another edit. Show collateral impact separately, including new findings, number of affected records and reach into history. A minimum claim requires a complete plan and proof that all lower-cost plans in the stated search space fail. Bounded or heuristic searches report the smallest verified plan found and their coverage. The owner can still prefer a larger plan that matches the available evidence or preserves more of the world.

## Save, reopen and verify

**First browser repair pass.** In Wiki Build mode, start at a character's saved acquisition finding under History → Learned abilities and open Review repairs. The browser builds rating alternatives from the authored rule revision cited in the finding and uses dated evidence from the Wiki edit pinned for the preview. Enabling the option to end access exposes planned assignments from the chosen time. Expand an assignment to compare reassignment with cancellation. Cancelling a required assignment exposes a further issue and can replace the cancellation with reassignment without increasing the number of edits. Replacement eligibility comes from a passing saved acquisition check. Availability remains a follow-up check. Planned assignments use the scoped Wiki writer and a PostgreSQL grant link. Actual event history and the original grant and evaluation are preserved during preview.

The disposable Chrome and PostgreSQL pass exercises R01's two rating choices and R03's grant → planned practice → required commitment path. The browser compares the grant, assignment, and edit counter before and after preview, and reopens the saved assignment. R04 shows accumulated edit counts for the explored paths. A proven minimum, R02's range and hard-bound checks, R05's broader dependency search, and R06's application and restricted-reader checks remain open. The preview is read-only. Application requires validated writes for access and assignment edits. General impact analysis requires dependency coverage beyond planned assignments. The local rollout was outside this verification pass.

Preview evaluates overlays through scoped Django reads. The author chooses the specific plan and submits explicit edits with the expected revision and retry key. Use the existing Wiki writer and applicable save policy. Revalidate against the current revision within the write boundary. PostgreSQL should retain the original record and evaluation and link the superseding or appended revision, effective interval, evidence and resulting evaluation. A failed stale save must leave the earlier history readable. Exact repair storage and indexing remain design work. The [existing evaluation preview rules](CGS_ED_01_G1_Evaluation_Contract.md#2-resolution-and-impact) and [W2-03/W2-05 evidence](CGS_Milestones_Delivery_Plan.md#w2-actions-powers-and-rule-checking) govern the historical and save/reopen cases.

| Case | Expected evidence |
| --- | --- |
| R01 · Alternative ratings | A-or-B profile shows both supported routes. G1's A-and-B profile shows B as the only deficient rating at 5/5. |
| R02 · Range and evidence | With B ≤ 9 fixed, B ≥ 10 is infeasible. With [0,15] and no other value constraints, [10,15] is the numeric result. An unsourced value remains a proposal. Check lower/upper boundary inclusivity. |
| R03 · Consequence and recursion | Access removal surfaces the assignment issue. Reassigning to an eligible holder resolves it. Cancelling surfaces a separate commitment issue if practice is mandatory. Recheck all original goals after each additional edit. |
| R04 · Multiple issues and minimum | When access removal alone leaves a required dependent assignment unresolved, it may be a one-edit repair for access and an incomplete joint plan. If either rating can reach 10 without further issues, show both tied one-edit joint plans. |
| R05 · Shared path, cycle and budget | Two edits reach one downstream check in a preview. Show both reason paths. A branch returning to the same state reuses the prior result. A truncated search reports incomplete coverage and limits any minimum claim. |
| R06 · Persistent history and access | From both entry points, reopen original and corrected results with dates and evidence. Simulate a stale or rejected save and verify stored IDs and values. A restricted reader's tree, counts and summaries contain only evidence and conclusions authorized for that perspective. |

The bounded design check enumerated 128 states across fixed-B and either-rating rules, with and without a dependent assignment, and with and without a hard ceiling on B. Four fixture combinations had tied minimum plans. In the fixed-B case with an incompatible ceiling and a required dependent assignment that could be reassigned, the smallest plan required access removal and a follow-up edit. This demonstrates the difference between a local and a complete repair in those fixtures. The visual workflow, unbounded search behavior, larger workloads and saved records await implementation verification.
