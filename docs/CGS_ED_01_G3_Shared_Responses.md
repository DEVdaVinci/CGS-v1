# G3 · Authoring and resolving a shared response

**Engineering review draft 0.1.** An author creates one response called *Warming*. A fictional fireball and a beam each emit a compatible stimulus. When either reaches a ceramic tile or a patch of living moss, CGS can explain how much exposure reached that subject, which properties it read, which response revision it used, and what change it proposes. Adding another compatible subject should require describing its properties. Adding another compatible ability should require describing its output and distribution.

**Authority.** The owner's Option C decision governs reuse, optional stimuli, configurable world laws and unintended effects. W2-06 requires a browser proof with two abilities, two compatible subjects and one editable response. This pass covers RA-08–10 and V05 at the authoring, evaluation and ED-02 interface boundaries. The numeric units, exposure patterns, compatibility profile and aggregation rule below are proposed fixtures for one fictional world. [ED-01 requirements and V05](CGS_ED_01_Engineering_Design.md) · [W2-06 acceptance](CGS_Milestones_Delivery_Plan.md#w2-actions-powers-and-rule-checking) · [O24 shared invocation](CGS_ED_01_G2_Operator_Inventory.md)

## Definition contracts

| Definition or value | Required information | Invariant |
| --- | --- | --- |
| Property definition and effective value | Stable property and unit IDs, allowed subject kinds or component roles, type/domain, source slot or derivation, qualifier, effective frame, evidence and visibility. State which values may be inherited, how modifiers combine, and who owns proposed writes. | Resolve every input in the pinned frame. A species average supplies an individual value only through an authored policy. Preserve its provenance. A missing coefficient, an evidenced zero and two conflicting coefficients are distinct results. |
| Stimulus definition and emission | Stable stimulus kind, typed ports, quantity semantics, occurrence ID, source, time or interval, distribution definition and source evidence. Record intended targets separately from the exposure query. | Declare whether a number is a total shared budget or an amount per contact. Each distribution must define allocation, termination and any unallocated portion. The same kind may come from multiple sources. |
| Distribution and interception | A registered or composed resolver takes the emission and scoped environment. Return contacts with receiver, path identity, incoming amount, interception terms, final delivered amount, evidence and search coverage. | Same contact reached by duplicate lookup paths is counted once. Distinct physical or fictional contributions retain distinct IDs. Any conservation requirement belongs to the world definition. Missing geometry or occupants leave explicit outstanding scope. |
| Shared response definition | Stable family and immutable revision, accepted ports, required properties, applicability, interaction group, order or combination policy, formula/registered solver, outputs, proposed operations and failure behavior. | Bind by stimulus and receiver capabilities. Pin the revision and field dependencies in every result. A response may yield values, information, further stimuli or transition proposals. Resolve competing or cyclic responders with declared composition and bounded evaluation. |
| Response instance/result | Distinct occurrence and subject IDs, effective frame, accepted contact IDs, resolved property values, response revision, before/after values and dependencies. | Repeating a preview produces the same result with the same pinned inputs. Each executable proposal identifies its occurrence, contribution set, receiver and output slot for ED-02 retry handling. A second legitimate invocation gets its own occurrence. |

Register shared behavior in the world's response definitions. A world author may associate Warming with a stimulus kind and a compatibility profile. An ability links its output port to the stimulus definition and can display the compatible response on its article. This supports independent edits to Warming and automatic reuse by a new emitter. A deliberate O24 call and an automatic match for the same processing step must resolve to one invocation. Additional responses may coexist when their outputs and combination policy are defined. Two incompatible responders claiming the same exclusive output produce a conflict with both source links.

**Optional inputs.** Use the same mechanism interface for a non-stimulus operation. For example, deregistering mana takes a controller and binding as inputs and proposes ending that binding. It requires neither an emission nor a thermal response and can preserve the amount stored. A sensor mechanism may emit an attributed signal. A receiver that later interprets it produces an observation under the existing visibility rules.

## Preview and resolution sequence

1. **Compile and pin.** Check port kind, cardinality and units, response selectors, property domains and write targets. Pin the world revision, selected fidelity, ability, stimulus, distribution and resolver revisions. Keep stable references in definitions so a new current preview can select a newly effective compatible revision. Archived evaluations retain the prior selections.
2. **Emit and find contacts.** Evaluate the ability's conditions and emission with G1/G2. Resolve exposure independently of target selection. The worked low-fidelity fixture uses authored zone membership for the fireball and an authored set of beam contact positions. W2 can preview a declared set or an explicitly hypothetical set of contacts and label which supplied it. A higher-fidelity spatial solver can supply the same contact interface with its own evidence and assumptions.
3. **Resolve interception.** Split, redirect or stop a contribution according to the world rule and intervening properties. Record incoming, delivered, redirected and outstanding amounts. An interceptor may itself receive exposure. Unknown barrier state leaves affected paths uncertain. A proven independent contact can still be reported. A failed search cannot establish that bystanders were absent.
4. **Resolve receiver properties and response.** Find compatible response definitions for each received contact. Apply the response's declared grouping policy. The fixture adds distinct delivered contributions to each receiver within the same emission, then reads its effective sensitivity. Read current warmth from the pinned starting state. An insulating modifier changes the effective coefficient only if its authored operation and precedence support it. Preserve raw and effective values and modifier evidence. Other worlds may require ordered nonlinear responses or persistent process state.
5. **Propose and trace.** Return one explanation per receiver and a bundle of candidate operations. Resolve dependency conflicts before proposing an authoritative bundle. Preview operates on an overlay. An actual run submits versioned proposals, preconditions and occurrence IDs to ED-02 for ordering, atomic writes and retry. When a response emits another signal or stimulus, charge it to the same evaluation budget, retain its causal parent and identify unfinished propagation.

```mermaid
flowchart LR
    A["Fireball · zone distribution"] -->|emits| S["Thermal stimulus"]
    B["Beam · contact positions"] -->|emits| S
    S -->|resolve paths and interception| E["Exposure per receiver"]
    W["World properties and active modifiers"] -->|supply receiver values| R["Warming · one shared revision"]
    E -->|supply delivered amounts| R
    R -->|return proposed changes and evidence| P["Preview"]
    P -->|authorized proposals with preconditions| X["ED-02 commit boundary"]
```

## Worked authoring fixture

Use exact, dimensionless game counters. Fireball supplies 4 exposure marks **per eligible contact** in its zone. Beam supplies 6 marks per eligible beam contact. A tile has sensitivity 1. Moss and the caster each have sensitivity 0.5. All three start at warmth 0. Warming revision 1 proposes an increment equal to delivered marks times sensitivity. Revision 2 doubles the increment. Display the game units and version on the preview so an author can distinguish these world rules from a physical temperature model.

| Same shared Warming definition | Ceramic tile, directly reached | Living moss, directly reached |
| --- | --- | --- |
| Fireball preview by itself | +4 at revision 1, +8 at revision 2 | +2 at revision 1, +4 at revision 2 |
| Beam preview by itself | +6 at revision 1, +12 at revision 2 | +3 at revision 1, +6 at revision 2 |

**One protected preview at revision 1.** Aim the fireball at the tile. The authored zone also contains the moss and the caster. A screen outside the direct zone intercepts 2 of the moss's 4 marks and receives those 2. The contact ledger allocates 12 marks in total. The tile receives 4, moss 2, caster 4 and screen 2. With screen sensitivity 1, the proposed warmth increments are respectively 4, 1, 2 and 2. The exposure ledger balances even though the increments to warmth total 9. If the screen is also directly exposed, add its direct and intercepted contributions exactly once each. The preview names the caster and screen among the affected subjects even though only the tile was selected.

**Property and dispatch edge cases.**

| Input change | Required result and recheck |
| --- | --- |
| Moss sensitivity is explicitly zero | Exposure still appears. Report zero response and link the evidenced coefficient. |
| Moss supports Warming but lacks sensitivity | Report unresolved property, retain the contact and subscribe to the empty property lookup. Supplying it rechecks the affected response. |
| Unknown material has no applicable response in a completely searched library | Report unsupported response for this receiver and stimulus. Preserve the exposure. A new compatible definition triggers discovery and recheck. If library coverage is incomplete, report unresolved coverage instead. |
| Two active modifiers claim exclusive values | Resolve through authored precedence or report conflict with both sources. The default preview shows the conflict at the coefficient and its dependent outcome. |
| Actual exposure set is incomplete | Show verified contacts and the unknown scope. Do not describe a listed target as the only affected subject. A conditional per-contact result may be firm even when other contacts are missing. A fixed total divided among all recipients can make every share uncertain. |
| Author edits Warming or changes the selected fidelity | Discover dependent previews for both emitters and affected subjects. Keep revision 1 results reopenable. Different fidelity models retain separate traces. Selecting a higher-fidelity result requires compatible inputs and a declared reconciliation policy. |

## Browser, service and storage proof

From signed-in **Worlds → world home → Open Wiki → Build → Definitions**, create the Warming response, select its thermal input, bind its sensitivity and warmth properties, then save. Create or open each ability and connect its output to that stimulus. The ability article should show a link to the same response and its selected revision. Open Preview from either ability. Select the tile or moss, inspect exposure, interception, property evidence, shared formula and resulting change. Edit Warming once, reload each ability from its article and repeat the four comparisons above. Reopen a prior evaluation from History to compare revisions. In the protected preview, distinguish intended, exposed, intercepted and unresolved subjects with explicit text labels.

**Proposed persistence boundary.** Reuse WikiEntry identity for the ability and existing typed field/qualifier reads where compatible. W1's material field links an item to a material or component. It cannot by itself establish a coefficient for an organism. Introduce world-defined, typed property definitions and effective values for uncovered slots, and stable definitions/revisions for stimuli and mechanisms. Bind their IDs through typed ports and selectors. Preserve identity and qualified evidence for components and subjects. Keep the default declared response selection distinct from the immutable response revision recorded by the evaluation. Save definitions through the existing transactional writer, with one revision check and receipt. Django readback from both articles and PostgreSQL inspection should show a common response ID, two distinct ability IDs, the version change and the original historical evidence. Transient previews must leave authoritative warmth values untouched. This specifies the W2-06 proof. [Wiki field definitions](../backend/cgs/worlds/wiki_schema.py) · [Writer](../backend/cgs/worlds/wiki_writes.py)

## Design verification and remaining work

For the four possible subjects (tile, moss, caster, screen), enumerated all 16 occupancy subsets, both abilities, interception on/off and both Warming revisions. Fireball could directly reach any present subject. The beam contact list was restricted to the first two. Interception, when enabled and moss directly reached, routes exactly two marks to the screen independent of direct occupancy. Compared a per-contact distribution and accumulation procedure with independently calculated per-subject amounts. All 128 combinations agreed and balanced the fixture's exposure ledger. These checks cover a complete declared contact set, one interceptor and the fixture's additive law. Unknown exposure, conflicting modifiers, projection and revision persistence are design cases awaiting implementation checks.

This pass delivers the shared-response slice of RA-08–10 for review. G3 still owns composition and lifecycle, including sustained control, competing resource costs, interruption and its lasting consequences, plus wider inventory coverage. G1/G2 independent review and the seven W2 acceptance checks remain open.
