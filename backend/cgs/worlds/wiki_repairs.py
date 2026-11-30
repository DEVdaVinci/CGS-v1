"""Read-only repair options for a saved acquisition finding and its planned uses."""

from uuid import uuid4

from django.db import transaction
from django.db.models import OuterRef, Q, Subquery

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiEntry, WikiGrantEvaluation, WikiLearnedAbility, WikiRuleRevision, WikiWorld
from .wiki import wiki_access
from .wiki_rule_eligibility import check_ratings, compile_rating_requirements
from .wiki_rule_reads import read_effective_ratings, read_quest_evidence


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
        self.data = {
            "kind": "repair_tree", "version": 1, "base_evaluation": str(evaluation.pk), "base_edit": base_edit,
            "root_issue_ids": [], "issues": [], "options": [], "reasons": [],
        }

    def issue(self, code, title, *evidence):
        reason = {
            "id": str(uuid4()), "code": code, "actual": {"kind": "text", "value": title},
            "clause": None, "expected": None, "evidence": list(evidence), "parents": [],
        }
        issue = {"id": str(uuid4()), "reason_ids": [reason["id"]], "options": []}
        self.data["reasons"].append(reason)
        self.data["issues"].append(issue)
        return issue

    def option(self, issue, description, edits, *, fixed=(), children=(), assumptions=(), requirements=()):
        option = {
            "id": str(uuid4()), "description": description, "edits": edits, "requirements": list(requirements),
            "fixed_issue_ids": [item["id"] for item in fixed],
            "downstream_issue_ids": [item["id"] for item in children],
            "cost": {"distinct_edits": len(edits), "minimum": "incomplete", "assumptions": list(assumptions)},
            "unexamined": [],
        }
        self.data["options"].append(option)
        issue["options"].append(option["id"])
        return option


def _rating_repairs(tree, root, evaluation):
    pinned = {item["revision_id"] for item in evaluation.rules}
    revisions = WikiRuleRevision.objects.filter(pk__in=pinned, family__entry=evaluation.grant.ability)
    plans = [
        (plan, read_quest_evidence(plan, evaluation.grant.ability_id, evaluation.grant.character, evaluation.learned_at))
        for plan in (compile_rating_requirements(revision.definition["expression"]) for revision in revisions)
    ]
    traits = {condition.trait_id for plan, _ in plans for condition in plan.conditions}
    ratings, evidence = read_effective_ratings(evaluation.grant.character, evaluation.learned_at, traits)
    holder = _ref(evaluation.grant.character_id, "character")
    names = dict(WikiEntry.objects.filter(
        wiki_id=evaluation.grant.character.wiki_id, pk__in=traits,
    ).values_list("pk", "name"))
    names = {str(key): value for key, value in names.items()}
    proposed = set()
    for plan, award in plans:
        result = check_ratings(plan, ratings.get, award)
        if result.status == "passed":
            continue
        unmet = [check.requirement for check in result.checks if check.status != "passed"]
        routes = [[item] for item in unmet] if plan.mode == "any" else [unmet]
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
            overlay = ratings | changes
            resolved = all(check_ratings(other, overlay.get, other_award).status == "passed" for other, other_award in plans)
            edits, conditions, labels = [], [], []
            for trait, threshold in key:
                value = {"kind": "quantity", "unit": "rating_level", "decimal": format(threshold, "f")}
                qualifier = _ref(trait, "trait")
                item = next(item for item in route if item.trait_id == trait and item.minimum == threshold)
                edits.append(_edit(holder, "actual_rating", "set", value, _time(evaluation.learned_at), qualifier))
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
            tree.option(
                root, " · ".join(labels), edits, fixed=[root] if resolved else [], requirements=conditions,
                assumptions=["The proposed rating is supported by evidence at the grant date.",
                             "An acquisition check still fails after these edits." if not resolved
                             else "All recorded acquisition rules pass with these proposed values."],
            )


def _replacement_grants(grant, tick):
    latest = WikiGrantEvaluation.objects.filter(grant_id=OuterRef("pk")).order_by("-source_edit")
    return list(WikiLearnedAbility.objects.filter(
        ability=grant.ability, character__wiki=grant.character.wiki, learned_at__lte=tick,
    ).filter(Q(ended_at__isnull=True) | Q(ended_at__gt=tick)).exclude(pk=grant.pk).annotate(
        checked_status=Subquery(latest.values("status")[:1]),
    ).filter(checked_status="passed").select_related("character").order_by("character__name", "id")[:9])


def _end_access(tree, root, evaluation, start):
    grant = evaluation.grant
    start = grant.ended_at if grant.ended_at is not None else start
    prefix = [] if grant.ended_at is not None else [
        _edit(_ref(grant.pk, "grant"), "ability_access", "end", None, _time(start, "lower"))]
    children = []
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
            tree.option(child, f"Reassign to {replacement.character.name}", prefix + [edit], fixed=[root, child],
                        assumptions=["This keeps practice scheduled. The replacement has a passing saved acquisition check. Check availability before applying."])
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
                tree.option(commitment[0], f"Keep the assignment and reassign to {replacement.character.name}",
                            prefix + [replacement_edit], fixed=[root, child, commitment[0]],
                            assumptions=["This replaces the proposed cancellation. Check replacement availability."])
    description = f"End access from time {start}" if prefix else f"Review assignments after access ended at time {start}"
    option = tree.option(root, description, prefix, fixed=[root], children=children,
                         assumptions=["The original acquisition evaluation remains in History."])
    if len(assignments) > 16:
        option["unexamined"].append("More assignments may depend on this grant after the first sixteen.")


def explore_grant_repairs(world_id, account_id, evaluation_id, expected_edit, start, keep_access):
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
        _rating_repairs(tree, root, evaluation)
        if not keep_access:
            _end_access(tree, root, evaluation, max(start, evaluation.grant.learned_at))
        return tree.data
