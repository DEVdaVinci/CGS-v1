"""Independent, reviewed event associations over authored typed scopes."""

from collections import Counter
from copy import deepcopy
from contextlib import closing
from math import prod
from uuid import uuid5
from django.db import transaction
from django.db.models import Q
from cgs.api import CgsError, resource_unavailable
from .models import (WikiDiscoveryRun, WikiEvent, WikiEventLink, WikiEventRuleAssociation, WikiEventRulePlan,
    WikiEventRuleSelector, WikiRuleAssociationReview, WikiRuleCandidate, WikiRuleFamily, WikiRuleRevision)
from .services import digest_json
from .drafts import _scoped_read
from .wiki import entry_for, reject, wiki_access
from .wiki_expressions import InvalidExpression, signature, validate_expression
from .wiki_action_composition import WorkingFrame, slot_type
from .wiki_mechanisms import domain_type
from .wiki_operational_rules import entry_kinds, field_type, operational_result
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_rule_revisions import _rule_bounds, describe_rule_revision, matches_rule_time
from .wiki_schema import ACTORS, ENTITY_KINDS, EVENT_LINKS


EVENT_ROLES = (*WikiEventLink.Role.values, "used_ability", "ability_actor")
ROLE_KINDS = {role: set(kinds) for _, role, kinds in EVENT_LINKS} | {"used_ability": {"ability"}, "ability_actor": set(ACTORS)}
BATCH = 256
DISCOVERY_PHASES = ("compliance", "feasibility", "acquisition", "retention", "use")
DIRECT_SCOPE_KINDS = ["entry"]


def primary_input(definition):
    return "holder" if definition["purpose"] in ("acquisition", "retention", "use") else "subject"


def input_expressions(definition):
    return {key[6:]: value for key, value in definition["expression"]["bindings"].items() if key.startswith("input_")}


def atom(node, kind):
    if node.get("kind") != "const" or node["value"]["kind"] != kind:
        raise InvalidExpression(f"Choose a literal {kind} scope input.")
    return node["value"]


def scope_metadata(definition):
    bindings = definition["expression"]["bindings"]
    family = atom(bindings["rule_family"], "ref")["ref"]
    if family["kind"] != "rule_family":
        raise InvalidExpression("Choose a rule family.")
    roles = {name: atom(bindings["role_" + name], "text")["value"] for name in definition["roles"]}
    matches = {key[6:]: atom(value, "collection")["members"] for key, value in bindings.items() if key.startswith("match_")}
    members = atom(bindings["node_kinds"], "collection")["members"]
    if any(item["kind"] != "text" for item in members):
        raise InvalidExpression("Choose typed text values for event kinds.")
    kinds = [item["value"] for item in members]
    return family["id"], roles, matches, kinds


def validate_discovery_definition(wiki, definition):
    try:
        expression = definition["expression"]
        if (definition["registry"] != RATING_REGISTRY_V1 or definition.get("stages")
            or definition.get("result_domain") != "applicability" or expression["kind"] != "call"
            or expression["operator"] != "O24" or len(expression["args"]) != 1):
            raise InvalidExpression("Declare one typed event scope for an operational rule.")
        family_id, roles, matches, kinds = scope_metadata(definition)
        family = WikiRuleFamily.objects.filter(pk=family_id, entry__wiki=wiki).first()
        rule = family.revisions.order_by("-revision").first() if family else None
        if rule is None or rule.definition["purpose"] not in DISCOVERY_PHASES:
            raise InvalidExpression("Choose an operational or lifecycle rule in this world.")
        primary = primary_input(rule.definition)
        target_types = {name: domain_type(kind) for name, kind in rule.definition["roles"].items()}
        expressions = input_expressions(definition)
        direct = kinds == DIRECT_SCOPE_KINDS
        allowed_roles = {"subject": set(ENTITY_KINDS) | {"character"}} if direct else ROLE_KINDS
        if direct and (roles != {"subject": "subject"} or matches or
                set(target_types) != {"subject"} or target_types["subject"][0] != "ref" or
                rule.definition["purpose"] not in ("compliance", "feasibility") or rule.definition["registry"] != RATING_REGISTRY_V1):
            raise InvalidExpression("A direct-entry scope needs one typed subject and a compatible operational rule.")
        if (not roles or len(roles) > 8 or ("ref", definition["roles"].get(primary)) != target_types[primary]
            or any(role not in allowed_roles for role in roles.values())
            or any(kind not in (*ENTITY_KINDS, "character") for kind in definition["roles"].values())):
            raise InvalidExpression("Map the rule's primary input and context inputs to supported roles.")
        reference_types = {name: kind[1] for name, kind in target_types.items() if kind[0] == "ref"}
        if (any(definition["roles"].get(name) != kind for name, kind in reference_types.items())
                or set(expressions) != target_types.keys() - reference_types.keys()):
            raise InvalidExpression("Map every reference input to an event role and author every typed value input.")
        if any(not set(entry_kinds(definition["roles"][name])) & allowed_roles[role] for name, role in roles.items()):
            raise InvalidExpression("Input types must be compatible with their event roles.")
        expected = {"rule_family", "node_kinds", *("role_" + name for name in roles), *("match_" + role for role in matches),
            *("input_" + name for name in expressions)}
        if set(expression["bindings"]) != expected or not kinds or (not direct and set(kinds) - {"action", "occurrence"}):
            raise InvalidExpression("Choose occurrence/action kinds and supported event selectors.")
        if sum(map(len, matches.values())) > 32:
            raise InvalidExpression("Use at most 32 explicit scope facets.")
        for role, members in matches.items():
            if role not in EVENT_ROLES:
                raise InvalidExpression("Choose a supported event role for each facet.")
            for member in members:
                if member["kind"] != "ref":
                    raise InvalidExpression("Choose typed entries for scope facets.")
                ref = member["ref"]
                actual = entry_for(wiki, ref["id"])
                if actual.kind not in entry_kinds(ref["kind"]) or actual.kind not in ROLE_KINDS[role]:
                    raise InvalidExpression("Scope facet types must match their entries.")
        if definition["effective"]["kind"] != "constraints" or any(term["kind"] not in ("exact", "lower", "upper") for term in definition["effective"]["terms"]):
            raise InvalidExpression("Choose supported effective time bounds.")
        start, end = _rule_bounds(definition["effective"]["terms"])
        if start > end:
            raise InvalidExpression("The effective scope interval is empty.")
        for source in definition["source"]:
            entry_for(wiki, source["id"], "source")
            if source["kind"] != "source":
                raise InvalidExpression("Use Source records for scope provenance.")
        pending = [expression["args"][0], *expressions.values()]
        while pending:
            node = pending.pop()
            if node["kind"] == "const":
                atoms = [node["value"]]
                while atoms:
                    value = atoms.pop()
                    if value["kind"] == "collection":
                        atoms.extend(value["members"])
                    elif value["kind"] == "ref":
                        ref = value["ref"]
                        if entry_for(wiki, ref["id"]).kind not in entry_kinds(ref["kind"]):
                            raise InvalidExpression("Scope references must match this world's entries.")
            if node["kind"] == "call":
                pending.extend(node["args"]); pending.extend(node["bindings"].values())
        if validate_expression(expression["args"][0], field_type, definition["roles"], typed_read=None if direct else slot_type) != ("boolean", None):
            raise InvalidExpression("The scope must return a Boolean predicate.")
        for name, value in expressions.items():
            actual = validate_expression(value, field_type, definition["roles"], typed_read=slot_type)
            if actual != target_types[name] and not (actual == ("collection", None) and target_types[name][0] == "collection"):
                raise InvalidExpression(f"Input {name} must match the rule's declared type, unit and cardinality.")
    except (InvalidExpression, KeyError, TypeError, ValueError) as error:
        reject("INVALID_EVENT_RULE_SCOPE", str(error))


def compile_event_plan(wiki, revision):
    family, _, matches, kinds = scope_metadata(revision.definition)
    if kinds == DIRECT_SCOPE_KINDS:
        return
    plan = WikiEventRulePlan.objects.create(revision=revision, wiki=wiki, rule_family_id=family)
    WikiEventRuleSelector.objects.bulk_create([WikiEventRuleSelector(plan=plan, role=role, entry_id=item["ref"]["id"])
        for role, members in matches.items() for item in members])


def _association(row):
    return ({"id": str(row.pk), "family_id": str(row.family_id), "revision_id": str(row.revision_id),
        "bindings": row.bindings, "active": row.active,
        **({"inputs_version": 1, "inputs": row.inputs} if row.inputs else {})} if row else {})


def _application(event, family, bindings):
    # Preserve singular corrections. Never choose between multiple saved actors by row order.
    rows = event.rule_associations.filter(family=family, active=True)
    exact = rows.filter(bindings=bindings).first()
    if exact:
        return exact
    alternatives = list(rows[:2])
    return alternatives[0] if len(alternatives) == 1 else None


def manual_associations(wiki, event, values, account_id):
    # The original subject-only form cannot express richer accepted rows.
    legacy = [row for row in event.rule_associations.filter(active=True)
        if row.bindings.keys() == {"subject"} and not row.inputs]
    seen = set()
    retained = set()
    requested = Counter(str(item["family_id"]) for item in values)
    for value in values:
        family_id = value["family_id"]
        key = (str(family_id), str(value["subject_id"]))
        if key in seen:
            reject("DUPLICATE_EVENT_RULE", "Choose each rule and subject pair once.")
        seen.add(key)
        family = WikiRuleFamily.objects.filter(pk=family_id, entry__wiki=wiki).first()
        rule = _applicable(family, event.tick) if family else None
        if rule is None or rule.definition["purpose"] not in ("compliance", "feasibility") or rule.definition["roles"].keys() != {"subject"}:
            raise resource_unavailable()
        subject = entry_for(wiki, value["subject_id"])
        kind = rule.definition["roles"]["subject"]
        if subject.kind not in entry_kinds(kind):
            reject("INVALID_RULE_BINDING", "Choose the rule's declared subject type.")
        bindings = {"subject": {"id": str(subject.pk), "kind": kind}}
        alternatives = [row for row in legacy if row.family_id == family.pk]
        previous = next((row for row in alternatives if row.bindings == bindings), None)
        if not previous and len(alternatives) == requested[str(family_id)] == 1:
            previous = alternatives[0]
        before = _association(previous)
        row = previous or WikiEventRuleAssociation(event=event, family=family)
        if not previous or previous.bindings != bindings:
            row.revision, row.bindings, row.inputs = rule, bindings, {}
            row.source_edit = wiki.edit_counter + 1
            row.save()
        retained.add(row.pk)
        if before != _association(row):
            WikiRuleAssociationReview.objects.create(event=event, author_id=account_id, decision="manual",
                source_edit=wiki.edit_counter + 1, before=before, after=_association(row))
    # Omitted rows on an explicit full-list save end the association, retaining history.
    for row in legacy:
        if row.pk in retained:
            continue
        before = _association(row)
        row.active = False; row.source_edit = wiki.edit_counter + 1; row.save(update_fields=["active", "source_edit"])
        WikiRuleAssociationReview.objects.create(event=event, author_id=account_id, decision="manual",
            source_edit=wiki.edit_counter + 1, before=before, after=_association(row))


def edit_associations(wiki, event, values, account_id):
    current = {str(row.pk): row for row in event.rule_associations.filter(active=True)}
    planned = []
    touched = set()
    for value in values:
        mode = value["mode"]
        identity = value.get("association_id")
        row = current.get(identity)
        if identity and (row is None or identity in touched):
            reject("INVALID_RULE_APPLICATION", "Choose each active application on this event once.")
        if identity:
            touched.add(identity)
        if mode == "remove":
            planned.append((row, None, None, None))
            continue
        revision = WikiRuleRevision.objects.filter(pk=value["revision_id"], family__entry__wiki=wiki).first()
        if revision is None or revision.definition["purpose"] not in DISCOVERY_PHASES:
            raise resource_unavailable()
        if row and row.family_id != revision.family_id:
            reject("INVALID_RULE_APPLICATION", "Remove this application and add the other rule separately.")
        inputs = row.inputs if row else {}
        roles = revision.definition["roles"]
        if value["bindings"].keys() | inputs.keys() != roles.keys() or value["bindings"].keys() & inputs.keys():
            reject("INVALID_RULE_BINDING", "Keep every declared role and typed input.")
        bindings = {}
        for name, bound_id in value["bindings"].items():
            domain = roles[name]
            if domain == "occurrence":
                if not WikiEvent.objects.filter(wiki=wiki, pk=bound_id).exclude(node_kind="group").exists():
                    raise resource_unavailable()
                kind = domain
            else:
                try:
                    category, kind = domain_type(domain)
                except InvalidExpression as error:
                    reject("INVALID_RULE_BINDING", str(error))
                if category != "ref" or entry_for(wiki, bound_id).kind not in entry_kinds(kind):
                    reject("INVALID_RULE_BINDING", "Choose the declared entry type for each role.")
            bindings[name] = {"id": bound_id, "kind": kind}
        if inputs and revision.pk != row.revision_id and not _call_matches(revision.definition, bindings, inputs):
            reject("INVALID_RULE_BINDING", "The saved typed inputs must remain compatible with the selected revision.")
        if not row or row.bindings != bindings or row.revision_id != revision.pk:
            planned.append((row, revision, bindings, inputs))

    changed = {row.pk for row, _, _, _ in planned if row}
    tuples = {(row.family_id, digest_json(row.bindings)) for row in current.values() if row.pk not in changed}
    for _, revision, bindings, _ in planned:
        if revision is None:
            continue
        key = (revision.family_id, digest_json(bindings))
        if key in tuples:
            reject("DUPLICATE_EVENT_RULE", "Choose each complete rule assignment once.")
        tuples.add(key)
    # The whole proposal has been checked. Release previous tuples together
    # so an explicit swap can retain both application identities.
    if changed:
        event.rule_associations.filter(pk__in=changed).update(active=False)
    for row, revision, bindings, inputs in planned:
        before = _association(row)
        if revision:
            row = row or WikiEventRuleAssociation(event=event, family_id=revision.family_id)
            row.revision, row.bindings, row.inputs = revision, bindings, inputs
        row.active = revision is not None
        row.source_edit = wiki.edit_counter + 1
        row.save()
        WikiRuleAssociationReview.objects.create(event=event, author_id=account_id, decision="manual",
            source_edit=wiki.edit_counter + 1, before=before, after=_association(row))


def _applicable(family, tick):
    revisions = family.revisions.order_by("-revision")
    return next((row for row in revisions if tick is None or matches_rule_time(row.definition["effective"]["terms"], tick)), None) or revisions.first()


def _event_roles(event):
    roles = {}
    for link in event.links.select_related("entry").order_by("role", "entry_id"):
        roles.setdefault(link.role, []).append(link.entry)
    if event.ability_id:
        roles["used_ability"] = [event.ability]
        roles["ability_actor"] = [event.performed_by]
    return roles


def _plans(event, roles):
    match = Q(selectors__isnull=True) | Q(rule_family_id__in=event.rule_associations.filter(active=True).values("family_id"))
    for role, entries in roles.items():
        match |= Q(selectors__role=role, selectors__entry_id__in=[entry.pk for entry in entries])
    return WikiEventRulePlan.objects.filter(match, wiki=event.wiki).select_related("revision__family", "rule_family").distinct().order_by("pk")


def _unknown_result(wiki, run, revision, reason, outside=False):
    time = {"kind": "undefined"} if run.event.tick is None else {"kind": "constraints", "terms": [{"kind": "exact", "tick": run.event.tick}]}
    if run.event.date_precision == "bounded":
        time = {"kind": "constraints", "terms": [{"kind": "lower", "tick": run.event.start_tick, "inclusive": True},
            {"kind": "upper", "tick": run.event.end_tick, "inclusive": True}]}
    return {"kind": "result", "version": 1, "frame": {"world": str(wiki.pk), "branch": str(wiki.pk),
        "source_edit": run.source_edit, "perspective": {"kind": "canon"},
        "time": time},
        "revisions": [str(revision.pk)], "applicability": "outside" if outside else "undetermined", "computation": "complete",
        "outcome": {"type": "applicability", "value": {"kind": "boolean", "value": False} if outside else {"kind": "unknown", "reason": reason}},
        "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}


def _snapshots(wiki, dependencies):
    from .models import WikiAssertion
    ids = {identity for read in dependencies for identity in read.get("evidence", [])}
    return [{"id": str(row.pk), "kind": "assertion", "entry_id": str(row.entry_id), "value": row.value,
        "from_tick": row.from_tick, "until_tick": row.until_tick, "source": row.source,
        "citation_id": str(row.citation_id) if row.citation_id else None}
        for row in WikiAssertion.objects.filter(entry__wiki=wiki, pk__in=ids).order_by("pk")]


def _scope_evaluate(wiki, run, revision, bindings, frame):
    from .wiki_rule_preview import project_author_result
    working = WorkingFrame(wiki, bindings, run.event.tick)
    expressions = input_expressions(revision.definition)
    try:
        value = working.value(revision.definition["expression"]["args"][0])
        inputs = {name: working.value(expression) for name, expression in expressions.items()} if value == {"kind": "boolean", "value": True} else {}
        result = project_author_result(frame, revisions=[str(revision.pk)], reasons=working.reasons,
            effects=[], outcome={"type": "applicability", "value": value}, dependencies=working.dependencies)
    except InvalidExpression as error:
        result = _unknown_result(wiki, run, revision, str(error))
        result.update(computation="unsupported", outcome=None, coverage="partial", outstanding=[str(error)])
        inputs = {}
    dependencies = [{**{key: value for key, value in read.items() if key != "absent"}, "empty": read["absent"]}
        for read in working.dependencies]
    return result, inputs, _snapshots(wiki, dependencies), dependencies


def _call_matches(definition, bindings, inputs):
    """A scope saved for an older revision cannot invent newly required inputs."""
    try:
        expected = {name: domain_type(domain) for name, domain in definition["roles"].items()}
        if bindings.keys() & inputs.keys() or bindings.keys() | inputs.keys() != expected.keys():
            return False
        actual = {name: ("ref", ref["kind"]) for name, ref in bindings.items()}
        for name, value in inputs.items():
            actual[name] = expected[name] if value["kind"] == "unknown" else signature(value)
        return all(actual[name] == kind or (actual[name] == ("collection", None) and kind[0] == "collection")
            for name, kind in expected.items())
    except InvalidExpression:
        return False


from .wiki_work_budget import candidate_check, candidate_scope, remaining_checks


@candidate_check
def _inspect(wiki, run, plan, rule, bindings, role_choices, roles, account_id, *,
             departed=None, exclusion=None, successor=None):
    definition = plan.revision.definition
    target_bindings = {name: bindings[name] for name, kind in rule.definition["roles"].items()
        if domain_type(kind)[0] == "ref" and bindings.get(name)}
    _, _, matches, kinds = scope_metadata(definition)
    outside = run.event.node_kind not in kinds or any(any(item["ref"]["id"] not in {str(entry.pk) for entry in roles.get(role, [])} for item in members) for role, members in matches.items())
    outside |= run.event.tick is not None and not matches_rule_time(definition["effective"]["terms"], run.event.tick)
    outside |= run.event.tick is not None and not matches_rule_time(rule.definition["effective"]["terms"], run.event.tick)
    reason = "The event is outside this authored scope." if outside else "The event date or a required typed role is unresolved."
    if departed:
        # A saved tuple absent from the current product is evidence to review,
        # never a hypothetical roster on which to evaluate the rule.
        target_bindings = departed.bindings
        if exclusion and run.event.tick is not None:
            outside = True
            reason = exclusion
    scope = _unknown_result(wiki, run, plan.revision, reason, outside)
    if successor:
        scope["revisions"].append(str(successor.pk))
    result, snapshots, dependencies, typed_inputs, call_ready = None, [], [], {}, False
    ready = not departed and not outside and run.event.tick is not None and all(bindings.values())
    if ready:
        reason = "The authored scope needs evidence or its computation is unfinished."
        frame = {**scope["frame"], "source_edit": wiki.edit_counter}
        scope, typed_inputs, snapshots, dependencies = _scope_evaluate(wiki, run, plan.revision, bindings, frame)
        scope["frame"] = {**scope["frame"], "source_edit": run.source_edit}
        call_ready = _call_matches(rule.definition, target_bindings, typed_inputs)
        if scope["outcome"] and scope["outcome"]["value"] == {"kind": "boolean", "value": True}:
            if call_ready:
                result, inputs, reads = _evaluate(wiki, run, rule, rule.definition,
                    target_bindings, frame, account_id, typed_inputs)
                result["frame"] = {**result["frame"], "source_edit": run.source_edit}
                snapshots += inputs; dependencies += reads
            else:
                reason = "Update this discovery scope to bind the current rule's required inputs and types."
    applicable = not outside and (scope.get("outcome") or {}).get("value") == {"kind": "boolean", "value": True}
    applicable &= call_ready
    if applicable and any(value["kind"] == "unknown" for value in typed_inputs.values()):
        applicable = False
        reason = "A required typed rule input is unresolved."
    old = departed or _application(run.event, rule.family, target_bindings)
    before = _association(old)
    binding = target_bindings
    scope_value = (scope.get("outcome") or {}).get("value", {})
    outside |= scope_value == {"kind": "boolean", "value": False} or scope["applicability"] == "outside"
    action = ("add" if old is None else "correct" if old.bindings != binding or old.inputs != typed_inputs or old.revision_id != rule.pk else "keep") if applicable else (
        "remove" if old and old.bindings == binding and outside else "outside" if outside else "unresolved")
    evidence = {"scope": scope, "result": result, "snapshots": snapshots, "dependencies": dependencies,
        "event_roles": {role: [{"id": str(entry.pk), "kind": entry.kind} for entry in entries] for role, entries in roles.items()},
        "scope_bindings": bindings, "ambiguous": not departed and any(len(role_choices.get(name, [])) > 1 for name in rule.definition["roles"]),
        "explanation": {"add": "An applicable rule is missing from this event.", "correct": (
            "The saved inputs or rule revision differ from the authored scope." if typed_inputs
            else "The saved actor binding or rule revision differs from the authored scope."),
            "keep": "The saved association agrees with this check.", "remove": "This saved association is outside the current authored scope.",
            "outside": "This inspected rule is outside the authored scope.", "unresolved": reason}[action]}
    if departed:
        evidence["explanation"] = reason
    digest_evidence = deepcopy(evidence)
    for key in ("scope", "result"):
        if digest_evidence[key]:
            digest_evidence[key].pop("frame", None)
    fingerprint = digest_json({"scope": str(plan.pk), "rule": str(rule.pk), "action": action,
        "bindings": binding, **({"inputs": typed_inputs} if typed_inputs else {}), "before": before, "evidence": digest_evidence})
    from .wiki_discovery_work import event_continuation
    continuation = event_continuation(run.event)
    identity = uuid5(continuation.seed, str(run.pk) + fingerprint) if continuation is not None else uuid5(run.pk, fingerprint)
    candidate, created = WikiRuleCandidate.objects.get_or_create(run=run, fingerprint=fingerprint, defaults={"id": identity, "scope_revision": plan.revision,
        "rule_revision": rule, "action": action, "bindings": binding, "inputs": typed_inputs, "before": before, "evidence": evidence})
    return candidate if created else None


def _evaluate(wiki, run, revision, definition, bindings, frame, account_id, inputs=None):
    try:
        if definition["purpose"] in ("acquisition", "retention", "use"):
            from .wiki_rule_preview import preview_rating_candidate
            from .models import WikiAssertion
            result = preview_rating_candidate(wiki.pk, account_id, {"kind": "preview", "version": 1,
                "purpose": definition["purpose"], "subject": bindings["holder"], "bindings": bindings,
                "definition": {"kind": "candidate", "definition": definition}, "frame": frame, "overlay": [],
                **({"inputs": inputs} if inputs else {})})
            result["revisions"] = list(dict.fromkeys([str(revision.pk), *result["revisions"]]))
            # Public one-shot previews may allocate diagnostic IDs. Discovery
            # fingerprints must retain an earlier review across an unchanged
            # audit, so scope those IDs to the immutable target and clause.
            ids_by_reason = {reason["id"]: str(uuid5(revision.pk,
                str(index) + "/" + reason["code"] + "/" + str(reason.get("clause"))))
                for index, reason in enumerate(result["reasons"])}
            result["reasons"] = [{**reason, "id": ids_by_reason[reason["id"]],
                "parents": [ids_by_reason.get(parent, parent) for parent in reason["parents"]]} for reason in result["reasons"]]
            ids = {ref["id"] for reason in result["reasons"] for ref in reason["evidence"] if ref["kind"] == "assertion"}
            snapshots = [{"id": str(row.pk), "kind": "assertion", "entry_id": str(row.entry_id), "value": row.value,
                "from_tick": row.from_tick, "until_tick": row.until_tick, "source": row.source,
                "citation_id": str(row.citation_id) if row.citation_id else None}
                for row in WikiAssertion.objects.filter(entry__wiki=wiki, pk__in=ids).order_by("pk")]
            return result, snapshots, []
        return operational_result(wiki.pk, account_id, definition, bindings, frame, [str(revision.pk)])
    except CgsError as error:
        if error.envelope["code"] != "RULE_CALCULATION_FAILED":
            raise
        result = _unknown_result(wiki, run, revision, error.envelope["message"])
        result.update(computation="unsupported", outcome=None, coverage="partial", outstanding=[error.envelope["message"]])
        return result, [], []


def _departures(saved_rows, rule, scope, choices, superseded):
    """Compare complete reference signatures, then the current role product."""
    domains = {name: domain_type(kind) for name, kind in rule.definition["roles"].items()}
    required = {name: kind for name, (category, kind) in domains.items() if category == "ref"}
    eligible = {name: {str(entry.pk) for entry in entries} for name, entries in choices.items()}
    mapped = all(scope["roles"].get(name) == kind for name, kind in required.items())
    for saved in saved_rows:
        signature = {name: value["kind"] for name, value in saved.bindings.items()}
        absent = [name for name, value in saved.bindings.items() if value["id"] not in eligible.get(name, ())]
        if superseded:
            yield saved, "The revised scope no longer targets this event rule."
        elif signature != required:
            # A scope that has not yet supplied a newly required role is
            # incomplete. A fully mapped new signature excludes the old one.
            complete = mapped and all(eligible.get(name) for name in required)
            yield saved, "The rule now requires a different set of typed roles." if complete else None
        elif absent:
            # An empty required role alone is unknown. A populated role
            # that excludes this assignment is a definite mismatch.
            mismatch = any(eligible.get(name) for name in absent)
            yield saved, "The saved assignment no longer matches the participants in this scope's event roles." if mismatch and mapped else None


def discovery_steps(wiki, run, account_id, limit=BATCH):
    """Yield completed native steps; callers decide when their cursor is durable."""
    event = run.event
    roles = _event_roles(event)
    saved_by_family = {}
    for saved in event.rule_associations.filter(active=True).order_by("pk"):
        saved_by_family.setdefault(saved.family_id, []).append(saved)
    consumed = 0
    while consumed < limit:
        cursor = dict(run.cursor)
        plans = _plans(event, roles)
        plan = plans.filter(pk=cursor["plan"]).first() if cursor.get("plan") else plans.filter(pk__gt=cursor["after"]).first() if cursor.get("after") else plans.first()
        if plan is None:
            run.complete = True
            break
        scope_revision = _applicable(plan.revision.family, event.tick)
        superseded = scope_revision.pk != plan.pk
        saved_rows = saved_by_family.get(plan.rule_family_id, ())
        if superseded:
            target, _, _, kinds = scope_metadata(scope_revision.definition)
            if target == str(plan.rule_family_id) and kinds != DIRECT_SCOPE_KINDS:
                # The selected event plan will check this family's saved tuples.
                saved_rows = ()
        if superseded and not saved_rows:
            with candidate_scope():
                run.cursor = {"after": str(plan.pk)}
            consumed += 1
            yield None
            continue
        rule = _applicable(plan.rule_family, event.tick)
        _, mapping, _, _ = scope_metadata(plan.revision.definition)
        names = sorted(mapping)
        choices = {name: [entry for entry in roles.get(mapping[name], []) if entry.kind in entry_kinds(plan.revision.definition["roles"][name])] for name in names}
        widths = [max(1, len(choices[name])) for name in names]
        total = 0 if superseded else prod(widths)
        # Appending the difference to this plan's product keeps the same cursor,
        # private checkpoints and publication boundary as ordinary candidates.
        departed = list(_departures(saved_rows, rule, plan.revision.definition, choices, superseded))
        count = total + len(departed)
        offset = cursor.get("offset", 0)
        while offset < count and consumed < limit:
            if offset >= total:
                saved, exclusion = departed[offset - total]
                candidate = _inspect(wiki, run, plan, rule, {}, choices, roles, account_id,
                    departed=saved, exclusion=exclusion, successor=scope_revision if superseded else None)
            else:
                index, bindings = offset, {}
                for name, width in reversed(list(zip(names, widths))):
                    index, position = divmod(index, width)
                    entries = choices[name]
                    bindings[name] = {"id": str(entries[position].pk), "kind": plan.revision.definition["roles"][name]} if entries else None
                candidate = _inspect(wiki, run, plan, rule, bindings, choices, roles, account_id)
            offset += 1; consumed += 1
            run.checked += 1
            run.cursor = {"after": str(plan.pk)} if offset == count else {"plan": str(plan.pk), "offset": offset}
            yield candidate


def advance_discovery(wiki, run, account_id):
    with closing(discovery_steps(wiki, run, account_id)) as steps:
        while remaining_checks():
            try:
                next(steps)
            except StopIteration:
                break
    run.last_edit = wiki.edit_counter + 1
    run.save(update_fields=["cursor", "checked", "last_edit", "complete"])


def event_recheck_scope(wiki, command, record_id, impact=None):
    op = command["op"]
    if op == "record_artifact_observation":
        return WikiEvent.objects.none()
    if op in ("record_event", "edit_event", "correct_event_date"):
        # Impact includes the edited occurrence and every other event whose
        # evidence depends on this occurrence or the facts it opens or closes.
        events = WikiEvent.objects.filter(wiki=wiki).exclude(node_kind="group")
        if impact is None or not WikiEventRulePlan.objects.filter(wiki=wiki).exists():
            events = events.filter(pk=command.get("event_id", record_id))
    elif op == "review_rule_candidate":
        events = WikiEvent.objects.filter(rule_reviews__pk=record_id)
    elif op in ("continue_rule_discovery", "restart_rule_discovery"):
        from .wiki_discovery_work import preparing_discovery
        if not preparing_discovery():
            return WikiEvent.objects.none()
        return WikiEvent.objects.filter(wiki=wiki, discovery_runs__pk=record_id) if op == "continue_rule_discovery" else WikiEvent.objects.filter(wiki=wiki, pk=command["event_id"])
    else:
        if not WikiEventRulePlan.objects.filter(wiki=wiki).exists():
            return WikiEvent.objects.none()
        events = WikiEvent.objects.filter(wiki=wiki).exclude(node_kind="group")
    if impact is not None:
        events = impact.events(events)
    return events


def refresh_event_discovery(wiki, command, record_id, account_id, impact=None):
    events = event_recheck_scope(wiki, command, record_id, impact)
    from .wiki_analysis_indexes import publish_context
    for event in events:
        from .wiki_discovery_work import event_continuation
        continuation = event_continuation(event)
        if continuation is not None:
            continuation.run(wiki, event, command, record_id, account_id)
            continue
        run = WikiDiscoveryRun.objects.create(event=event, source_edit=wiki.edit_counter + 1, last_edit=wiki.edit_counter + 1)
        advance_discovery(wiki, run, account_id)
        publish_context(wiki, "event", event)


def review_rule_candidate(wiki, command, account_id):
    if "review_branch" in command and command["review_branch"] != str(wiki.pk):
        raise resource_unavailable()
    candidate = WikiRuleCandidate.objects.select_related("run__event", "rule_revision__family").filter(pk=command["candidate_id"], run__event__wiki=wiki).first()
    if candidate is None:
        raise resource_unavailable()
    run, event = candidate.run, candidate.run.event
    head = event.discovery_runs.order_by("-source_edit", "-created_at").first()
    if head.pk != run.pk or candidate.reviews.exists():
        raise CgsError(409, "STALE_RULE_CANDIDATE", "Reopen the event's current rule review.")
    decisions = discovery_decisions(run, revision=candidate.rule_revision_id)
    decision = decisions.get(candidate.pk)
    if decision is None:
        raise CgsError(409, "STALE_RULE_CANDIDATE", "Reopen the event's current rule review.")
    candidate.action, _, _, retained = decision
    row = _application(event, candidate.rule_revision.family, candidate.bindings)
    if _association(row) != candidate.before:
        raise CgsError(409, "STALE_RULE_BINDING", "The saved rule binding changed. Reopen the event.")
    before = _association(row)
    applied = candidate
    if command.get("review_version") == 1:
        if not command["rationale"].strip():
            reject("EMPTY_REVIEW_REASON", "Explain the review decision.")
        requested = command["review_bindings"]
        if command["decision"] == "amend":
            eligible = [pk for pk, resolution in decisions.items() if resolution[0] in ("add", "correct")]
            applied = run.candidates.filter(pk__in=eligible, bindings=requested, before=before).exclude(pk=candidate.pk).first()
            if applied is None or applied.reviews.exists():
                reject("INVALID_REVIEW_AMENDMENT", "Choose a different eligible assignment for this proposal.")
            applied.action = decisions[applied.pk][0]
        elif command["decision"] == "accept" and requested != candidate.bindings:
            reject("INVALID_REVIEW_BINDING", "Accept the stored assignment or submit an explicit amendment.")
        elif command["decision"] == "reject" and requested not in ({}, candidate.bindings):
            reject("INVALID_REVIEW_BINDING", "Reject the stored assignment without changing its binding.")
    if command.get("independent"):
        if (command["decision"] != "accept" or candidate.action != "correct" or not row
                or row.bindings == candidate.bindings or retained is None
                or not command["rationale"].strip()):
            reject("INVALID_INDEPENDENT_RULE", "Choose a different eligible participant and explain why both apply.")
        row = None
        before = {}
    if command["decision"] in ("accept", "amend"):
        if applied.action not in ("add", "correct", "remove"):
            reject("UNRESOLVED_RULE_CANDIDATE", "Resolve the scope and binding before accepting this proposal.")
        row = row or WikiEventRuleAssociation(event=event, family=candidate.rule_revision.family)
        if applied.action != "remove":
            row.revision, row.bindings, row.inputs = applied.rule_revision, applied.bindings, applied.inputs
        row.source_edit = wiki.edit_counter + 1
        row.active = applied.action != "remove"
        row.save()
    after = _association(row)
    if applied.pk != candidate.pk:
        after["amended_proposal_id"] = str(applied.pk)
    review = WikiRuleAssociationReview.objects.create(event=event, candidate=candidate, author_id=account_id,
        decision=command["decision"], rationale=command["rationale"], source_edit=wiki.edit_counter + 1,
        before=before, after=after)
    return review.pk, set()


def continue_rule_discovery(wiki, command, account_id):
    run = WikiDiscoveryRun.objects.select_related("event").filter(pk=command["run_id"], event__wiki=wiki).first()
    if run is None:
        raise resource_unavailable()
    head = run.event.discovery_runs.order_by("-source_edit", "-created_at").first()
    if head.pk != run.pk or run.last_edit != wiki.edit_counter:
        raise CgsError(409, "STALE_DISCOVERY_WORK", "The source changed. Reopen the event's current discovery.")
    if run.complete:
        reject("DISCOVERY_ALREADY_COMPLETE", "This event's discovery has finished.")
    from .wiki_discovery_work import preparing_discovery
    if not preparing_discovery():
        advance_discovery(wiki, run, account_id)
        from .wiki_analysis_indexes import publish_context
        publish_context(wiki, "event", run.event)
    return run.pk, set()


def restart_rule_discovery(wiki, command, account_id):
    event = WikiEvent.objects.filter(wiki=wiki, pk=command["event_id"]).exclude(node_kind="group").first()
    if event is None:
        raise resource_unavailable()
    run = WikiDiscoveryRun.objects.create(event=event, source_edit=wiki.edit_counter + 1, last_edit=wiki.edit_counter + 1)
    from .wiki_discovery_work import preparing_discovery
    if not preparing_discovery():
        advance_discovery(wiki, run, account_id)
        from .wiki_analysis_indexes import publish_context
        publish_context(wiki, "event", event)
    return run.pk, set()


def discovery_decisions(run, *, revision=None):
    """Resolve all checked scopes for each rule and complete reference assignment."""
    groups = {}
    fields = ("pk", "rule_revision_id", "bindings", "action", "inputs", "scope_revision_id", "before")
    candidates = run.candidates.all()
    if revision:
        candidates = candidates.filter(rule_revision_id=revision)
    for pk, rule, bindings, action, inputs, scope, before in candidates.order_by("scope_revision_id", "id").values_list(*fields).iterator():
        group = groups.setdefault((rule, digest_json(bindings)), [])
        group.append((pk, action, inputs, scope, bindings, before))

    decisions = {}
    kept = {}
    replacements = {}
    unknown_bindings = {}
    for (rule, _), group in groups.items():
        unknown_bindings.setdefault(rule, []).extend(row for row in group if row[1] == "unresolved")
    for (rule, _), group in groups.items():
        supported = [row for row in group if row[1] in ("add", "correct", "keep")]
        unknown = [row for row in group if row[1] == "unresolved"]
        removals = [row for row in group if row[1] == "remove"]
        selected = (supported or unknown or removals or group)[0]
        action = selected[1]
        explanation = None
        if len({digest_json(row[2]) for row in supported}) > 1:
            action = "unresolved"
            explanation = "The applicable scopes supply conflicting typed inputs. Review the scopes before saving a binding."
        elif action == "remove" and not run.complete:
            action = "unresolved"
            explanation = "Finish discovery before deciding whether the saved application lost all support."
        contributing = group
        if action == "remove":
            bindings = selected[4]
            incomplete = [row for row in unknown_bindings[rule]
                if all(bindings.get(role) == value for role, value in row[4].items())]
            if incomplete:
                action = "unresolved"
                explanation = "Another scope lacks evidence for this application. Removal requires a definite determination."
                contributing = [*group, *incomplete]
        decisions[selected[0]] = (action, explanation, [str(row[3]) for row in contributing], None)
        before = selected[5]
        if action == "keep":
            kept[before["id"]] = selected[0]
        elif action == "correct" and selected[4] != before.get("bindings"):
            replacements[selected[0]] = before["id"]
    # A reconciled keep proves support for the exact saved revision, tuple and inputs.
    # Resolve across the whole run, including candidates outside the displayed page.
    if run.complete:
        for pk, association in replacements.items():
            decisions[pk] = (*decisions[pk][:3], kept.get(association))
    return decisions


def describe_event_discovery(event, offset=0, review_offset=0):
    run = event.discovery_runs.order_by("-source_edit", "-created_at").first()
    associations = [{**_association(row), "rule_entry_id": str(row.family.entry_id),
        "revision_number": row.revision.revision} for row in event.rule_associations.filter(active=True)
        .select_related("family", "revision").order_by("created_at", "id")]
    if run is None:
        return {"associations": associations, "run": None, "candidates": [], "reviews": []}
    decisions = discovery_decisions(run)
    ordered = sorted(decisions, key=lambda pk: (decisions[pk][0], pk))
    page = ordered[offset:offset + 100]
    retained_ids = [decisions[pk][3] for pk in page if decisions[pk][3] is not None]
    rows = run.candidates.select_related("rule_revision__family", "scope_revision").in_bulk([*page, *retained_ids])
    candidates = []
    for pk in page:
        row = rows[pk]
        action, explanation, scopes, retained = decisions[pk]
        previous = WikiRuleAssociationReview.objects.filter(candidate__fingerprint=row.fingerprint, event=event).order_by("-source_edit").first()
        candidates.append({"id": str(row.pk), "action": action, "rule": describe_rule_revision(row.rule_revision, event.wiki_id),
            **({"independent_support": {"candidate": str(retained), "result": rows[retained].evidence["result"]}}
                if retained is not None else {}),
            "scope_revision": str(row.scope_revision_id), "bindings": row.bindings,
            **({"inputs_version": 1, "inputs": row.inputs} if row.inputs else {}), "before": row.before,
            "evidence": {**row.evidence, **({"explanation": explanation} if explanation else {}),
                **({"scope_revisions": sorted(set(scopes))} if len(scopes) > 1 else {})},
            "previous_decision": previous.decision if previous else None})
    return {"associations": associations, "run": {"id": str(run.pk), "source_edit": run.source_edit, "complete": run.complete,
        "checked": run.checked, "projected": len(candidates), "more_candidates": len(ordered) > offset + 100}, "candidates": candidates,
        "review_offset": review_offset, "more_reviews": event.rule_reviews.count() > review_offset + 100,
        "reviews": [describe_rule_review(row)
            for row in event.rule_reviews.order_by("-source_edit", "id")[review_offset:review_offset + 100]]}


def describe_rule_review(row):
    return {"id": str(row.pk), "candidate_id": str(row.candidate_id) if row.candidate_id else None,
        "decision": row.decision, "rationale": row.rationale, "before": row.before, "after": row.after,
        "source_edit": row.source_edit, "receipt_id": str(row.receipt_id) if row.receipt_id else None}


def read_rule_review(world_id, account_id, review_id):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        row = WikiRuleAssociationReview.objects.select_related("candidate").filter(
            pk=review_id, event__wiki_id=world_id).first()
        if row is None:
            raise resource_unavailable()
        proposal = row.candidate
        return {"kind": "association_review", "version": 1, **describe_rule_review(row),
            "author_id": str(row.author_id), "event_id": str(row.event_id),
            "proposal": None if proposal is None else {"bindings": proposal.bindings, "before": proposal.before,
                "revision_id": str(proposal.rule_revision_id), "scope_revision_id": str(proposal.scope_revision_id)}}


def read_event_discovery(world_id, account_id, event_id, offset=0, review_offset=0):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        event = WikiEvent.objects.filter(pk=event_id, wiki_id=world_id).first()
        if event is None:
            raise resource_unavailable()
        return describe_event_discovery(event, offset, review_offset)
