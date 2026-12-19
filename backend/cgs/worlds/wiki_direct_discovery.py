"""Select direct-entry rule applications inside the candidate write."""

from collections import defaultdict
from dataclasses import dataclass
from uuid import uuid5

from django.db.models import Q

from .models import WikiAssertion, WikiEntry, WikiRuleEvaluation, WikiRuleRevision
from .wiki_discovery import DIRECT_SCOPE_KINDS, scope_metadata
from .wiki_operational_rules import check_status, entry_kinds, operational_result
from .wiki_rule_revisions import _rule_bounds, matches_rule_time
from .wiki_schema import MAX_CLOCK
from .wiki_work_budget import candidate_check


DIRECT_CAPTURE = {"kind": "direct_rule_scope", "version": 1}
APPLYING = {"kind": "boolean", "value": True}
OUTSIDE = {"kind": "boolean", "value": False}


@dataclass(frozen=True)
class DirectContext:
    rule: WikiRuleRevision
    subject: WikiEntry
    tick: int
    scopes: tuple
    previous: WikiRuleEvaluation | None
    has_membership_evidence: bool

    @property
    def key(self):
        return f"{self.rule.family_id}/{self.subject.pk}/{self.tick:020}"


def direct_inventory(wiki):
    definitions = WikiRuleRevision.objects.filter(family__entry__wiki=wiki, definition__purpose="discovery")
    direct = definitions.filter(
        definition__expression__bindings__node_kinds__value__members=[{"kind": "text", "value": "entry"}])
    revisions = definitions.filter(family_id__in=direct.values("family_id")).order_by("family_id", "-revision")
    versions, targets = defaultdict(list), defaultdict(set)
    for revision in revisions:
        family, _, _, kinds = scope_metadata(revision.definition)
        versions[revision.family_id].append(revision)
        if kinds == DIRECT_SCOPE_KINDS:
            targets[family].add(revision.family_id)
    inventory = {family: [versions[scope] for scope in sorted(scope_ids)] for family, scope_ids in targets.items()}
    return inventory


def _read_selectors(expressions):
    """Describe local and external field reads, including inferred endpoints."""
    local, external = set(), set()
    pending = list(expressions)
    while pending:
        node = pending.pop()
        if node["kind"] != "call":
            continue
        operands = node["bindings"]
        if node["operator"] in ("O02", "O07"):
            field = operands["field"]["value"]["value"]
            source = operands["subject"]
            if source == {"kind": "role", "name": "subject"}:
                local.add(field)
            elif source["kind"] == "const":
                external.add((source["value"]["ref"]["id"], field))
            else:
                external.add((None, field))
        pending.extend((*node["args"], *operands.values()))
    return local, external


def _necessary_link(node):
    """Compile one necessary positive relationship, if the expression proves one."""
    if node["kind"] != "call":
        return None
    if node["operator"] == "O04":
        return next((link for arg in node["args"] if (link := _necessary_link(arg)) is not None), None)
    operands = node["bindings"]
    if node["operator"] != "O07" or operands["subject"] != {"kind": "role", "name": "subject"}:
        return None
    # Absence only rules out membership with an unconditional coverage certificate.
    if operands["coverage"] != {"kind": "const", "value": APPLYING}:
        return None
    target = operands["target"]
    if target["kind"] != "const" or target["value"]["kind"] != "ref":
        return None
    return operands["field"]["value"]["value"], target["value"]["ref"]["id"]


def _fact_ticks(query):
    return {tick for interval in query.values_list("from_tick", "until_tick") for tick in interval if tick is not None}


def _revision_ticks(scopes, revisions):
    ticks = set()
    for row in (*scopes, *revisions):
        start, end = _rule_bounds(row.definition["effective"]["terms"])
        ticks.add(start)
        if end < MAX_CLOCK:
            ticks.add(end + 1)
    return ticks


def direct_contexts(wiki, command, affected, before, after=None, *, source_edit=None, record_id=None):
    created = command["op"] in ("create_entry", "create_image_map")
    if not affected and not created and command["op"] not in ("save_definition_revision", "correct_event_date"):
        return
    changed_entries = {str(entry) for entry, _ in affected}
    if created:
        # Candidate identity is stable across validation batches, even without a fact slot.
        changed_entries.add(str(record_id))
    changed_entries.update(before.get("entries", ()))
    definition = command.get("definition") if command["op"] == "save_definition_revision" else None
    families = direct_inventory(wiki)
    for family_id, versions in sorted(families.items()):
        if after and family_id < after.split("/", 1)[0]:
            continue
        if definition:
            targets = {definition["family"]}
            for candidate in (definition, before.get("previous_definition")):
                if candidate and candidate["purpose"] == "discovery":
                    targets.add(scope_metadata(candidate)[0])
            if family_id not in targets:
                continue
        revisions = list(WikiRuleRevision.objects.filter(family_id=family_id, family__entry__wiki=wiki).order_by("-revision"))
        if not revisions:
            continue
        scopes = tuple(revision for lineage in versions for revision in lineage)
        direct = {scope.pk for scope in scopes
            if (metadata := scope_metadata(scope.definition))[0] == family_id and metadata[3] == DIRECT_SCOPE_KINDS}
        predicates = [scope.definition["expression"]["args"][0] for scope in scopes if scope.pk in direct]
        kinds = {kind for scope in scopes if scope.pk in direct for kind in entry_kinds(scope.definition["roles"]["subject"])}
        entries = WikiEntry.objects.filter(wiki=wiki, kind__in=kinds)
        history = WikiRuleEvaluation.objects.filter(revision__family_id=family_id, subject__wiki=wiki,
            snapshots__contains=[DIRECT_CAPTURE])
        if source_edit is not None:
            history = history.filter(source_edit__lte=source_edit)
        local, external = _read_selectors([*predicates, *(row.definition["expression"] for row in revisions)])
        facts = WikiAssertion.objects.filter(entry__wiki=wiki)
        external_query = Q(pk__in=[])
        for entry, field in external:
            external_query |= Q(entry_id=entry, field=field) if entry else Q(field=field)
        external_facts = facts.filter(external_query)
        changed_external_read = any((str(entry), field) in external or (None, field) in external for entry, field in affected)
        if not definition and not changed_external_read:
            entries = entries.filter(pk__in=changed_entries)
        links = [_necessary_link(node) for node in predicates]
        if all(links):
            selectors = Q(pk__in=history.values("subject_id"))
            for field, target in set(links):
                selectors |= Q(pk__in=facts.filter(field=field, value=target).values("entry_id"))
            entries = entries.filter(selectors)
        if after and family_id == after.split("/", 1)[0]:
            entries = entries.filter(pk__gte=after.split("/")[1])
        shared_ticks = _revision_ticks(scopes, revisions) | _fact_ticks(external_facts)
        old_ticks = {tick for tick in before.get("fact") or () if tick is not None}
        for subject in entries.order_by("pk").iterator():
            previous = {row.tick: row for row in history.filter(subject=subject).order_by(
                "tick", "-source_edit").distinct("tick")}
            ticks = shared_ticks | _fact_ticks(facts.filter(entry=subject, field__in=local)) | set(previous)
            if str(subject.pk) in changed_entries or changed_external_read:
                ticks |= old_ticks
            for tick in sorted(ticks):
                candidates = [next((row for row in lineage if matches_rule_time(row.definition["effective"]["terms"], tick)), None)
                    for lineage in versions]
                eligible = tuple(row for row in candidates if row and row.pk in direct
                    and subject.kind in entry_kinds(row.definition["roles"]["subject"]))
                if not eligible and tick not in previous:
                    continue
                rule = next((row for row in revisions if matches_rule_time(row.definition["effective"]["terms"], tick)), revisions[0])
                context = DirectContext(rule, subject, tick, eligible, previous.get(tick), bool(previous) or all(links))
                if not after or context.key > after:
                    yield context


@candidate_check
def evaluate_direct(wiki, command, context, account_id):
    from .wiki import reject
    from .wiki_analysis_indexes import publish_context

    rule, subject, tick = context.rule, context.subject, context.tick
    prior = context.previous
    frame = {"world": str(wiki.pk), "branch": str(wiki.pk), "source_edit": wiki.edit_counter,
        "perspective": {"kind": "canon"}, "time": {"kind": "constraints",
            "terms": [{"kind": "exact", "tick": tick}]}}
    checks, snapshots, dependencies, reasons, exposed = [], [], [], [], {}
    for scope in context.scopes:
        binding = {"subject": {"id": str(subject.pk), "kind": scope.definition["roles"]["subject"]}}
        probe = {**rule.definition, "roles": scope.definition["roles"], "expression": scope.definition["expression"]["args"][0],
            "source": scope.definition["source"], "effective": scope.definition["effective"]}
        result, evidence, reads = operational_result(wiki.pk, account_id, probe, binding, frame, [str(scope.pk)])
        checks.append(result)
        snapshots.extend(evidence)
        dependencies.extend(reads)
        reasons.extend({**reason, "id": str(uuid5(scope.pk, reason["id"]))} for reason in result["reasons"])
        exposed.update(((ref["kind"], ref["id"]), ref) for ref in result.get("visible_dependencies", ()))
    values = [(row.get("outcome") or {}).get("value") for row in checks]
    if APPLYING in values and subject.kind in entry_kinds(rule.definition["roles"]["subject"]):
        binding = {"subject": {"id": str(subject.pk), "kind": rule.definition["roles"]["subject"]}}
        result, evidence, reads = operational_result(wiki.pk, account_id, rule.definition, binding, frame, [str(rule.pk)])
        snapshots.extend(evidence)
        dependencies.extend(reads)
        exposed.update(((ref["kind"], ref["id"]), ref) for ref in result.get("visible_dependencies", ()))
    else:
        outside = all(value == OUTSIDE for value in values) or subject.kind not in entry_kinds(rule.definition["roles"]["subject"])
        if outside and not context.has_membership_evidence:
            return
        incomplete = next((row for row in checks if row["coverage"] != "complete"), None)
        result = {"kind": "result", "version": 1, "frame": frame, "revisions": [str(rule.pk)],
            "applicability": "outside" if outside else "undetermined",
            "computation": incomplete["computation"] if incomplete else "complete",
            "coverage": "partial" if incomplete else "complete",
            "outcome": None if outside or incomplete else {"type": rule.definition["purpose"],
                "value": {"kind": "unknown", "reason": "Direct scope requires evidence."}},
            "reasons": [], "effects": [], "outstanding": incomplete["outstanding"] if incomplete else []}
    result["revisions"] = list(dict.fromkeys([str(rule.pk), *(str(scope.pk) for scope in context.scopes)]))
    result["reasons"] = [*reasons, *result["reasons"]]
    sources = list(dict.fromkeys(source["id"] for scope in context.scopes for source in scope.definition["source"]))
    snapshots = [{**DIRECT_CAPTURE, "scope_revisions": [str(scope.pk) for scope in context.scopes], "sources": sources},
        *snapshots]
    result["visible_dependencies"] = list(exposed.values())[:512]
    if len(result["reasons"]) > 512 or len(exposed) > 512:
        result.update(computation="exhausted", coverage="partial", outcome=None,
            reasons=result["reasons"][:512], outstanding=["Direct scope evidence exceeds the result profile."])
    if prior and prior.snapshots == snapshots and prior.dependencies == dependencies and {
            key: value for key, value in prior.result.items() if key != "frame"} == {
            key: value for key, value in result.items() if key != "frame"}:
        return
    policy = command.get("policy", wiki.rule_policy)
    if policy == "strict" and (check_status(result) == "failed" or result["computation"] != "complete"):
        if subject.kind == "map" and command["op"] in ("create_entry", "create_image_map"):
            reject("RULE_REQUIREMENT_FAILED",
                f'The map was blocked by “{rule.family.entry.name}”. Review the requirement or save this map with a flag.')
        reject("RULE_REQUIREMENT_FAILED", "Resolve the scoped rule finding or save with a flag.")
    result["frame"] = {**frame, "source_edit": wiki.edit_counter + 1}
    saved = WikiRuleEvaluation.objects.create(
        check_id=uuid5(wiki.pk, "direct-rule:" + context.key), revision=rule, subject=subject, tick=tick,
        source_edit=wiki.edit_counter + 1, result=result, snapshots=snapshots, dependencies=dependencies)
    publish_context(wiki, "operational", saved)
