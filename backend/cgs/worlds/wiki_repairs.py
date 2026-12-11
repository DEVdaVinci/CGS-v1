"""Read-only repair options for a saved acquisition finding and its planned uses."""

from uuid import uuid4
from decimal import Decimal
from itertools import chain
from math import prod

from django.db import transaction
from django.db.models import Q

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiEntry, WikiGrantEvaluation, WikiRuleRevision, WikiWorld
from .wiki_repair_candidates import replacement_grants
from .wiki import wiki_access
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_rule_reads import read_effective_ratings, read_quest_evidence
from .wiki_work_budget import candidate_scope, remaining_checks


def _ref(record_id, kind):
    return {"id": str(record_id), "kind": kind}


def _time(tick, kind="exact"):
    term = {"kind": kind, "tick": tick}
    if kind == "lower":
        term["inclusive"] = True
    return {"kind": "constraints", "terms": [term]}


def _edit(subject, field, action, value, effective, qualifier=None):
    return dict(subject=subject, field=field, qualifier=qualifier, action=action, value=value, effective=effective)


class RepairTree:
    def __init__(self, evaluation, base_edit):
        self.limit_issue = None
        self.data = {
            "kind": "repair_tree", "version": 1, "base_evaluation": str(evaluation.pk), "base_edit": base_edit,
            "root_issue_ids": [], "issues": [], "options": [], "reasons": [],
        }

    def issue(self, code, title, *evidence):
        if self.limit_issue is not None:
            return self.limit_issue
        limited = len(self.data["issues"]) >= 99
        if limited:
            code, title, evidence = ("REPAIR_DIAGNOSTIC_LIMIT",
                "Additional dependent findings exceed this projected page. Their scope remains unexamined.", ())
        reason = {
            "id": str(uuid4()), "code": code, "actual": {"kind": "text", "value": title},
            "clause": None, "expected": None, "evidence": list(evidence), "parents": [],
        }
        issue = {"id": str(uuid4()), "reason_ids": [reason["id"]], "options": []}
        self.data["reasons"].append(reason)
        self.data["issues"].append(issue)
        if limited:
            self.limit_issue = issue
        return issue

    def option(self, issue, description, edits, *, fixed=(), children=(), assumptions=(), requirements=()):
        option = {
            "id": str(uuid4()), "description": description, "edits": edits, "requirements": list(requirements),
            "fixed_issue_ids": [item["id"] for item in fixed],
            "downstream_issue_ids": list(dict.fromkeys(item["id"] for item in children)),
            "cost": {"distinct_edits": len(edits), "minimum": "incomplete", "assumptions": list(assumptions)},
            "unexamined": [],
        }
        if self.limit_issue and self.limit_issue["id"] in option["downstream_issue_ids"]:
            option["unexamined"].append("Additional dependent findings exceeded the 100-diagnostic projection limit.")
        # A scope marker is not a semantic issue that an arbitrary follow-up
        # can repair. Keep it unresolved even when later branches hit the cap.
        if issue is self.limit_issue:
            return option
        self.data["options"].append(option)
        issue["options"].append(option["id"])
        return option


def _joint_routes(groups, start, stop):
    """Index the Cartesian product directly so later pages never scan earlier ones."""
    for ordinal in range(start, stop):
        parts = []
        for group in reversed(groups):
            ordinal, index = divmod(ordinal, len(group))
            parts.append(group[index])
        yield tuple(chain.from_iterable(reversed(parts)))


def _mark_rating_minima(tree, root, evaluation, groups, total):
    """Every passing overlay must cover one route in each unmet rule."""
    from .wiki_temporal_grants import grant_needs_history
    options = tree.data["options"]
    if (not total or total > 32 or not options or tree.limit_issue or any(row["unexamined"] for row in options)
            or grant_needs_history(evaluation.grant, "acquisition", evaluation.learned_at)):
        return
    lower = min(len({item.trait_id for item in route}) for route in _joint_routes(groups, 0, total))
    if not lower:
        return
    for option in options:
        if (root["id"] in option["fixed_issue_ids"] and not option["downstream_issue_ids"]
                and len(option["edits"]) == lower):
            option["cost"]["minimum"] = "proved"
            option["cost"]["assumptions"].append(
                f"Every passing route needs at least {lower} distinct exact-time rating "
                f"{'change' if lower == 1 else 'changes'} for this holder. Compared {total} acquisition "
                f"{'combination' if total == 1 else 'combinations'} with access, rules and awards fixed. "
                "This minimum covers the displayed checks only. Evidence and save validation are still required.")


def _rating_repairs(tree, root, evaluation, fixed_constraints=False, account_id=None, proposed_ratings=None, *, purpose="acquisition", rating_readings=None, known_passed_clauses=None, route_page=None, operational_goals=None, allowed_ratings=None, compare_cost=False):
    pinned = {item["revision_id"] for item in evaluation.rules}
    revisions = WikiRuleRevision.objects.filter(pk__in=pinned, family__entry=evaluation.grant.ability)
    if route_page is not None:
        revisions = revisions.order_by("family_id", "pk")
    plans = [
        (plan, read_quest_evidence(plan, evaluation.grant.ability_id, evaluation.grant.character, evaluation.learned_at))
        for plan in (compile_rating_requirements(revision.definition["expression"]) for revision in revisions)
    ]
    traits = {condition.trait_id for plan, _ in plans for condition in plan.conditions}
    from .wiki_repair_conditions import FixedRatingConstraints
    fixed = FixedRatingConstraints(evaluation, traits, tree.data["base_edit"], operational_goals or ()) if fixed_constraints else None
    rating_scope = fixed.connected_traits if fixed and purpose == "acquisition" else traits
    if allowed_ratings is not None and not set(allowed_ratings) <= rating_scope:
        raise CgsError(422, "INVALID_REPAIR_RATINGS", "Choose eligible ratings from this repair's recorded scope.")
    ratings, evidence = (read_effective_ratings(evaluation.grant.character, evaluation.learned_at, rating_scope)
        if rating_readings is None else rating_readings)
    holder = _ref(evaluation.grant.character_id, "character")
    names = dict(WikiEntry.objects.filter(
        wiki_id=evaluation.grant.character.wiki_id, pk__in=rating_scope,
    ).values_list("pk", "name"))
    names = {str(key): value for key, value in names.items()}
    if fixed and purpose == "acquisition":
        tree.data["rating_scope"] = (sorted(traits) + sorted(rating_scope - traits))[:32]
    if fixed and purpose == "acquisition" and operational_goals is not None:
        from .wiki_operational_rules import check_status
        for identity, row in fixed.available.items():
            tree.data["reasons"].append({"id": str(uuid4()), "code": "SELECTED_COMPLIANCE_GOAL" if identity in fixed.selected else "AVAILABLE_COMPLIANCE_GOAL",
                "actual": {"kind": "text", "value": f"{row.revision.family.entry.name} · {check_status(row.result)} at time {row.tick}"},
                "clause": None, "expected": None, "parents": [], "evidence": [_ref(identity, "operational_evaluation"),
                    _ref(row.revision_id, "definition_revision")]})
    groups = []
    for plan, award in plans:
        result = check_ratings(plan, ratings.get, award)
        if result.status != "passed":
            unmet = [check.requirement for check in result.checks if check.status != "passed"
                and (known_passed_clauses is None or check.requirement.clause not in known_passed_clauses)]
            if known_passed_clauses is not None and not unmet:
                continue
            groups.append([[item] for item in unmet] if plan.mode == "any" else [unmet])
    def passes_requested_rules(overlay):
        return all(check_ratings(plan, overlay.get, award).status == "passed" for plan, award in plans)

    needed = {item.trait_id for group in groups for route in group for item in route}
    proposal_scope = needed | (rating_scope - traits)
    if fixed and purpose == "acquisition":
        proposal_scope |= {trait for _, reads in fixed.rows for trait in reads}
    if proposed_ratings and (not set(proposed_ratings) <= proposal_scope or not fixed_constraints
            or allowed_ratings is not None and not set(proposed_ratings) <= set(allowed_ratings)):
        raise CgsError(422, "INVALID_REPAIR_RATINGS", "Provide proposed values only for editable ratings in this review.")
    proposed_ratings = {key: Decimal(value) for key, value in (proposed_ratings or {}).items()}
    proposed = set()
    start = ((route_page or 1) - 1) * 32
    if fixed_constraints and groups:
        total = prod(map(len, groups))
        if start and start >= total:
            raise CgsError(422, "REPAIR_PAGE_EXHAUSTED", "There are no further joint rating routes.")
        stop = min(total, start + 32)
        if route_page is not None and total > 32:
            tree.data["reasons"].append({"id": str(uuid4()), "code": "MORE_RATING_ROUTES" if stop < total else "LAST_RATING_ROUTES",
                "actual": {"kind": "text", "value": f"Joint rating combinations {start + 1}–{stop} of {total}. Equivalent proposals may coincide."},
                "clause": None, "expected": None, "evidence": [], "parents": []})
        batches = [(_joint_routes(groups, start, stop), bool(start) or total > stop)]
    elif start:
        raise CgsError(422, "REPAIR_PAGE_EXHAUSTED", "There are no further joint rating routes.")
    else:
        batches = [(group, False) for group in groups]
    for routes, truncated in batches:
        first_option = len(tree.data["options"])
        for route in routes:
            changes = {}
            for item in route:
                changes[item.trait_id] = max(item.minimum, changes.get(item.trait_id, item.minimum))
            key = tuple(sorted(changes.items()))
            if key in proposed:
                continue
            if len(proposed) >= 32:
                tree.data["options"][-1]["unexamined"].append("Additional rating alternatives were outside the preview limit.")
                return
            proposed.add(key)
            minima, regions, exact, blocked = changes, {}, True, None
            joint, search_limits = False, set()
            if allowed_ratings is not None and not changes.keys() <= set(allowed_ratings):
                changes, blocked = {}, "protected"
            elif fixed:
                changes, regions, exact, blocked = fixed.constrain(changes, ratings, proposed_ratings)
                proposed_companions = (proposed_ratings.keys() - minima.keys()) & rating_scope
                if purpose == "acquisition" and rating_readings is None and (blocked or not exact or proposed_companions):
                    def confirm_candidate(frame):
                        if not remaining_checks():
                            return False
                        with candidate_scope():
                            return passes_requested_rules(frame)

                    combined, search_limits = fixed.joint_example(minima, ratings, proposed_ratings, confirm_candidate,
                        allowed_ratings)
                    if combined:
                        changes, regions, exact, blocked, joint = combined, {}, True, None, True
                    elif proposed_companions:
                        # The explicit companion values must survive any route
                        # that requires changing them.
                        if any(ratings.get(trait) != proposed_ratings[trait] for trait in proposed_companions):
                            changes, blocked = {}, "protected"
            fixed_conditions = fixed.requirements(minima.keys() | changes.keys()) if fixed else []
            overlay = ratings | changes
            if joint:
                resolved = True
            elif fixed and changes:
                if not remaining_checks():
                    unfinished = tree.issue("REPAIR_CHECK_SCOPE_UNFINISHED", "Additional rating alternatives remain unchecked in this bounded preview.")
                    option = tree.option(root, "Additional rating alternatives remain unexamined", [], children=[unfinished])
                    option["unexamined"].append("The shared candidate-check budget was reached.")
                    return
                with candidate_scope():
                    resolved = passes_requested_rules(overlay)
            else:
                resolved = bool(changes) and passes_requested_rules(overlay)
            edits = [
                _edit(holder, "actual_rating", "set", {"kind": "quantity", "unit": "rating_level", "decimal": format(value, "f")},
                    _time(evaluation.learned_at), _ref(trait, "trait"))
                for trait, value in sorted(changes.items())
            ]
            conditions, labels = [], []
            for trait, threshold in sorted(minima.items()):
                value = {"kind": "quantity", "unit": "rating_level", "decimal": format(threshold, "f")}
                qualifier = _ref(trait, "trait")
                item = next(item for item in route if item.trait_id == trait and item.minimum == threshold)
                conditions.append({
                    "clause": item.clause, "subject": holder,
                    "condition": {"kind": "call", "operator": "O03.GE", "clause": item.clause, "args": [
                        {"kind": "call", "operator": "O02", "clause": str(uuid4()), "args": [], "bindings": {
                            "subject": {"kind": "const", "value": {"kind": "ref", "ref": holder}},
                            "field": {"kind": "const", "value": {"kind": "text", "value": "actual_rating"}},
                            "qualifier": {"kind": "const", "value": {"kind": "ref", "ref": qualifier}},
                        }},
                        {"kind": "const", "value": value},
                    ], "bindings": {}},
                    "evidence": [_ref(fact.id, "assertion") for fact in evidence.get(trait, ())][:512],
                })
                labels.append(f"{names.get(trait, 'Rating')} ≥ {value['decimal']}")
            children = []
            if fixed and not fixed.complete:
                children.append(tree.issue("FIXED_CONSTRAINT_SCOPE_UNFINISHED", "Additional recorded rating feasibility checks remain unexamined."))
            if fixed and changes:
                from .wiki_operational_rules import evaluate_operational
                for check, reads in fixed.dependents:
                    if not reads & changes.keys() and str(check.pk) not in fixed.selected:
                        continue
                    if not remaining_checks():
                        children.append(tree.issue("REPAIR_CHECK_SCOPE_UNFINISHED", "Dependent rating checks remain unexamined in this bounded preview."))
                        break
                    with candidate_scope():
                        result, _, _, applicability = evaluate_operational(evaluation.grant.character.wiki_id, account_id,
                            check.revision.definition, {"subject": {"id": str(evaluation.grant.character_id),
                                "kind": check.revision.definition["roles"]["subject"]}}, evaluation.learned_at,
                            tree.data["base_edit"], rating_overlay=overlay)
                    if (applicability == "applies" and result != {"kind": "boolean", "value": True}
                            or applicability != "applies" and str(check.pk) in fixed.selected):
                        feasibility = check.revision.definition["purpose"] == "feasibility"
                        children.append(tree.issue("FIXED_FEASIBILITY_UNRESOLVED" if feasibility else "DEPENDENT_COMPLIANCE_UNRESOLVED",
                            "A fixed feasibility condition would fail or remain unresolved." if feasibility
                            else "A dependent compliance finding would fail or remain unresolved.",
                            _ref(check.pk, "operational_evaluation"), _ref(check.revision_id, "definition_revision"),
                            *(_ref(trait, "trait") for trait in sorted(reads & changes.keys()))))
            description = " · ".join(labels)
            if fixed_constraints and len(minima) > 1:
                description = "All required · " + description
            if joint:
                description = "Combined rating repair · " + description
            if regions:
                description += " · " + ("numeric range " if exact else "necessary numeric region ") + "; ".join(
                    names.get(trait, "Rating") + " " + region for trait, region in regions.items())
            if blocked == "empty":
                if search_limits & {"incomplete", "scope", "unsupported"}:
                    description = "No joint example found within this search · " + description
                else:
                    description = "No admissible value · " + description
            elif blocked == "outside":
                description = "Proposed value outside admissible region · " + description
            elif blocked == "protected":
                description = "Protected rating prevents this route · " + description
            assumptions = ["Provide evidence supporting the proposed rating at the grant date." if purpose == "acquisition"
                             else "Provide evidence supporting each proposed rating throughout the reviewed continuing-eligibility interval.",
                             ("An acquisition check still fails after these edits." if purpose == "acquisition"
                              else "A continuing-eligibility check still fails after these edits.") if not resolved
                             else ("All recorded acquisition rules pass with these proposed values." if purpose == "acquisition"
                                   else "The recorded continuing-eligibility rules pass with these interval values.")]
            if fixed_conditions:
                assumptions.append("The listed checks are fixed at the grant date. The numeric region depends on the other proposed ratings." if purpose == "acquisition"
                    else "The listed feasibility conditions and numeric regions are checked at the interval start; their other dates still need review.")
            if fixed:
                assumptions.append("Saved ratings permit at most 15 digits before the decimal point and 9 after it. Proposed values still require evidence.")
            if joint:
                assumptions.append(
                    "The bounded search followed affected rating conditions and kept the supplied values. "
                    "It ordered tested examples by number of changed facts, then by total movement in rating levels.")
            option = tree.option(root, description, edits, fixed=[root] if resolved else [], children=children,
                requirements=conditions + fixed_conditions, assumptions=assumptions)
            if joint:
                option["unexamined"].append("The conditional search tested concrete values and did not prove a global minimum.")
            if "incomplete" in search_limits:
                option["unexamined"].append("The bounded search found no verified joint example. Other combinations may remain possible.")
            if "cycle" in search_limits:
                option["unexamined"].append("A dependent correction returned to an earlier rating combination. That cycle was stopped.")
            if "scope" in search_limits:
                option["unexamined"].append("Additional linked ratings or candidate combinations exceeded the bounded search.")
            if "unsupported" in search_limits:
                option["unexamined"].append("Some linked conditions could not be solved for a rating using the recorded evidence.")
            if fixed and not fixed.complete:
                option["unexamined"].append("Additional recorded rating constraints remain outside the first 64 checked conditions.")
            if not exact:
                option["unexamined"].append("Some predicates cannot be reduced to a proven independent interval; inspect their concrete overlay checks.")
            if not changes and not blocked:
                option["unexamined"].append("No exact supported example was selected. Supply a concrete admissible value before applying a correction.")
        if truncated:
            for option in tree.data["options"][first_option:]:
                option["unexamined"].append("Other joint combinations are outside this page." if start else
                    "Additional joint rating combinations remain outside the first 32 explored combinations.")
    if compare_cost and fixed and fixed.complete and groups:
        _mark_rating_minima(tree, root, evaluation, groups, total)


def _replacement_grants(grant, tick):
    return list(replacement_grants(grant, tick).order_by("character__name", "id")[:9])


def _end_access(tree, root, evaluation, start):
    from .wiki_repair_context import annotate_replacements
    grant = evaluation.grant
    start = grant.ended_at if grant.ended_at is not None else start
    prefix = [] if grant.ended_at is not None else [
        _edit(_ref(grant.pk, "grant"), "ability_access", "end", None, _time(start, "lower"))]
    children, contexts = [], []
    assignments = list(grant.assignments.filter(tick__gte=start).filter(
        Q(cancelled=False) | Q(cancelled=True, required=True)).order_by("tick", "pk")[:17])
    for assignment in assignments[:16]:
        target = _ref(assignment.pk, "ability_assignment")
        effective = _time(assignment.tick)
        child = tree.issue("REQUIRED_ASSIGNMENT_CANCELLED" if assignment.cancelled else "ASSIGNMENT_LOSES_ACCESS",
                           f"{assignment.name} at time {assignment.tick} needs an active holder", target) if grant.ended_at is not None else tree.issue(
                               "ASSIGNMENT_LOSES_ACCESS", f"{assignment.name} at time {assignment.tick} loses its holder", target)
        children.append(child)
        replacements = _replacement_grants(grant, assignment.tick)
        for replacement in replacements[:8]:
            edit = _edit(target, "assigned_grant", "set", {
                "kind": "ref", "ref": _ref(replacement.pk, "grant"),
            }, effective)
            choice = tree.option(child, f"Reassign to {replacement.character.name}", prefix + [edit], fixed=[root, child],
                        assumptions=["This keeps practice scheduled. The replacement has a passing saved acquisition check. Check availability before applying."])
            contexts.append((choice, assignment, replacement))
        cancel = _edit(target, "assignment", "remove", None, effective)
        commitment = []
        if assignment.required:
            commitment.append(tree.issue(
                "REQUIRED_ASSIGNMENT_CANCELLED", f"The required assignment {assignment.name} would be left unfulfilled", target,
            ))
        cancellation = tree.option(child, "Cancel assignment", prefix + [cancel], fixed=[root, child], children=commitment)
        if len(replacements) > 8:
            cancellation["unexamined"].append("Additional replacements may be available.")
        if commitment:
            for replacement in replacements[:8]:
                replacement_edit = _edit(target, "assigned_grant", "set", {
                    "kind": "ref", "ref": _ref(replacement.pk, "grant"),
                }, effective)
                choice = tree.option(commitment[0], f"Keep the assignment and reassign to {replacement.character.name}",
                            prefix + [replacement_edit], fixed=[root, child, commitment[0]],
                            assumptions=["This replaces the proposed cancellation. Check replacement availability."])
                contexts.append((choice, assignment, replacement))
    description = f"End access from time {start}" if prefix else f"Review assignments after access ended at time {start}"
    option = tree.option(root, description, prefix, fixed=[root], children=children,
                         assumptions=["The original acquisition evaluation remains in History."])
    if len(assignments) > 16:
        option["unexamined"].append("More assignments may depend on this grant after the first sixteen.")
    annotate_replacements(tree, contexts)
    return option


def explore_grant_repairs(world_id, account_id, evaluation_id, expected_edit, start, keep_access, *, fixed_constraints=False, proposed_ratings=None, route_page=None, operational_goals=None, allowed_ratings=None):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        edit = WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first() or 0
        if edit != expected_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the grant before reviewing repairs.", conflict_revision=edit)
        evaluation = WikiGrantEvaluation.objects.select_related("grant__character__wiki", "grant__ability").filter(
            pk=evaluation_id, grant__character__wiki_id=world_id, grant__ability__wiki_id=world_id,
        ).first()
        if evaluation is None:
            raise resource_unavailable()
        if (
            evaluation.status not in ("failed", "unresolved")
            or evaluation.grant.evaluations.filter(source_edit__gt=evaluation.source_edit).exists()
        ):
            raise CgsError(409, "STALE_GRANT_FINDING", "Open the current unresolved grant finding.")
        tree = RepairTree(evaluation, edit)
        root = tree.issue(
            "GRANT_REQUIREMENT_UNMET",
            f"{evaluation.grant.ability.name} access has no passing acquisition check at time {evaluation.learned_at}.",
            _ref(evaluation.grant_id, "grant"),
        )
        tree.data["root_issue_ids"].append(root["id"])
        _rating_repairs(tree, root, evaluation, fixed_constraints, account_id, proposed_ratings,
            route_page=route_page, operational_goals=operational_goals, allowed_ratings=allowed_ratings,
            compare_cost=keep_access and operational_goals is not None)
        if not keep_access:
            ending = _end_access(tree, root, evaluation, max(start, evaluation.grant.learned_at))
            if operational_goals:
                from .wiki_operational_rules import check_status
                from .models import WikiRuleEvaluation
                for check in WikiRuleEvaluation.objects.filter(pk__in=operational_goals):
                    if check_status(check.result) != "passed":
                        child = tree.issue("SELECTED_COMPLIANCE_UNRESOLVED",
                            "Ending access does not correct this selected rating check.", _ref(check.pk, "operational_evaluation"))
                        ending["downstream_issue_ids"].append(child["id"])
        return tree.data
