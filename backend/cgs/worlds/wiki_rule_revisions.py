"""Save and reopen immutable W2 rule definitions."""

from django.db import IntegrityError, connection, transaction

from cgs.api import CgsError, resource_unavailable

from .drafts import _scoped_read
from .models import WikiEntry, WikiRuleFamily, WikiRuleRevision
from .wiki_activation import validate_activation
from .wiki import entry_for, reject, wiki_access
from .wiki_rule_eligibility import RATING_REGISTRY_V1, UnsupportedEligibilityExpression, compile_rating_requirements
from .wiki_rule_wire import has_duplicate_rule_clause
from .wiki_schema import MAX_CLOCK


def _rule_bounds(terms):
    start, end = 0, MAX_CLOCK
    for term in terms:
        tick = term["tick"]
        if term["kind"] == "exact":
            start, end = max(start, tick), min(end, tick)
        elif term["kind"] == "lower":
            start = max(start, tick + (not term["inclusive"]))
        else:
            end = min(end, tick - (not term["inclusive"]))
    return start, end


def matches_rule_time(terms, at):
    start, end = _rule_bounds(terms)
    return start <= at <= end


def _validate_rating_definition(wiki, definition):
    effective = definition["effective"]
    terms = effective.get("terms", [])
    if (
        definition["registry"] != RATING_REGISTRY_V1
        or definition["purpose"] not in ("acquisition", "retention", "use")
        or effective["kind"] != "constraints"
        or any(term["kind"] not in ("exact", "lower", "upper") for term in terms)
    ):
        reject("UNSUPPORTED_RULE_DEFINITION", "Use a supported acquisition, retention or use definition with dates.")

    start, end = _rule_bounds(terms)
    if start > end:
        reject("EMPTY_EFFECTIVE_TIME", "Choose effective dates that share at least one tick.")

    for source in definition["source"]:
        if source["kind"] != "source":
            reject("INVALID_RULE_SOURCE", "Choose a Source record for rule provenance.")
        entry_for(wiki, source["id"], "source")
    if definition["purpose"] == "use":
        validate_activation(wiki, definition)
        return
    if (
        definition["roles"] != {"holder": "character"} or definition.get("stages")
        or definition.get("result_domain", "eligibility") != "eligibility"
    ):
        reject("UNSUPPORTED_RULE_DEFINITION", "Choose supported rating conditions.")
    try:
        requirements = compile_rating_requirements(definition["expression"], require_closed_operands=True)
    except UnsupportedEligibilityExpression as error:
        reject("UNSUPPORTED_RATING_EXPRESSION", str(error))
    trait_ids = {requirement.trait_id for requirement in requirements.conditions}
    traits = WikiEntry.objects.filter(wiki=wiki, kind="trait", pk__in=trait_ids).values_list("pk", flat=True)
    if set(map(str, traits)) != trait_ids:
        reject("INVALID_TRAIT", "Choose a Trait in this Wiki for each rating condition.")
    if requirements.quest_issuer is not None:
        issuer_id, issuer_kind = requirements.quest_issuer
        entry_for(wiki, issuer_id, issuer_kind)


def save_rule_revision(wiki, command):
    """Run under the existing world write lock and mutation receipt transaction."""
    if command.get("branch", str(wiki.pk)) != str(wiki.pk):
        reject("UNSUPPORTED_RULE_BRANCH", "Choose this Wiki's canonical branch.")
    definition = command["definition"]
    entry = entry_for(wiki, definition["entry"])
    if has_duplicate_rule_clause(definition):
        reject("DUPLICATE_EXPRESSION_CLAUSE", "Each clause in a rule expression needs a distinct identity.")
    if definition.get("format_version") in (3, 4, 6):
        from .wiki_authority_definitions import AUTHORITY_REGISTRY
        if definition["registry"] != AUTHORITY_REGISTRY or "outputs" in definition or definition.get("stages"):
            reject("UNSUPPORTED_DEFINITION_FORMAT", "Use the registered explicit revision-intent reader.")
        if definition["format_version"] == 6:
            from django.conf import settings
            if not settings.WIKI_WORLD_LAW_WRITES:
                raise CgsError(503, "WORLD_LAW_AUTHORING_UNAVAILABLE", "World law requires its compatible deployment and reader.")
    elif definition.get("format_version") == 7:
        from django.conf import settings
        if definition["purpose"] != "response" or "outputs" in definition or definition.get("stages"):
            reject("UNSUPPORTED_DEFINITION_FORMAT", "Use model reconciliation only on a shared response.")
        if not getattr(settings, "WIKI_RESPONSE_MODEL_WRITES", False):
            raise CgsError(503, "RESPONSE_MODEL_AUTHORING_UNAVAILABLE", "Model selection requires a compatible runtime.")
    elif definition.get("format_version") == 5:
        from django.conf import settings
        if definition["purpose"] != "property" or "outputs" in definition or definition.get("stages"):
            reject("UNSUPPORTED_DEFINITION_FORMAT", "Use property policy format only on a property declaration.")
        if not getattr(settings, "WIKI_PROPERTY_POLICY_WRITES", False):
            raise CgsError(503, "PROPERTY_POLICY_AUTHORING_UNAVAILABLE", "Property policies require their compatible deployment.")
    elif ("outputs" in definition or "format_version" in definition) and (
            definition.get("format_version") != 2 or definition["purpose"] not in ("use", "mechanism")):
        reject("UNSUPPORTED_DEFINITION_FORMAT", "Named outputs require the registered version 2 mechanism/composition reader.")
    from .wiki_authority_definitions import AUTHORITY_REGISTRY, validate_authority_definition
    if definition["registry"] == AUTHORITY_REGISTRY:
        from .wiki_authority_runtime import require_authority_runtime
        require_authority_runtime(command, force=True)
        validate_authority_definition(wiki, definition)
        if definition["purpose"] == "instrument":
            from django.conf import settings
            from .wiki_authority_definitions import literal_text
            permission = definition["expression"]["bindings"].get("permission")
            if permission is not None and literal_text(permission) == "enact" and not settings.WIKI_WORLD_LAW_WRITES:
                raise CgsError(503, "WORLD_LAW_AUTHORING_UNAVAILABLE", "Lawmaking powers require their compatible deployment.")
        if definition.get("format_version") == 4:
            from django.conf import settings
            if not getattr(settings, "WIKI_AUTHORITY_ENACTMENT_WRITES", False):
                raise CgsError(503, "ENACTMENT_AUTHORING_UNAVAILABLE", "Explicit enactment requires its compatible deployment and reader.")
    elif definition["purpose"] == "mechanism":
        from .wiki_mechanisms import MechanismCompiler
        from .wiki_expressions import InvalidExpression
        try:
            MechanismCompiler(wiki).definition(definition)
        except InvalidExpression as error:
            reject("INVALID_MECHANISM", str(error))
    elif definition["purpose"] == "discovery":
        from .wiki_discovery import validate_discovery_definition
        validate_discovery_definition(wiki, definition)
    elif definition["purpose"] in ("property", "stimulus", "response", "emission", "interception"):
        from .wiki_responses import validate_library_definition
        validate_library_definition(wiki, definition)
    elif definition["purpose"] in ("compliance", "feasibility", "classification", "formula", "decision", "progression"):
        from .wiki_operational_rules import validate_operational_definition
        validate_operational_definition(wiki, definition)
    else:
        if entry.kind != WikiEntry.Kind.ABILITY:
            reject("INVALID_ABILITY", "Choose an Ability for acquisition, retention and use rules.")
        _validate_rating_definition(wiki, definition)

    if definition["purpose"] in ("use", "mechanism"):
        from django.conf import settings
        from .wiki_mechanisms import nodes, roots
        from .models import WikiConnection
        connections = set()
        for root in roots(definition):
            for node in nodes(root):
                if node.get("operator") == "O22" and "combination" in node["bindings"] and not settings.WIKI_MODIFIER_SUPPORT_WRITES:
                    raise CgsError(503, "STATUS_SUPPORT_UNAVAILABLE", "Shared status support needs a compatible runtime.")
                if node.get("operator") == "O21" and "connection" in node["bindings"]:
                    if not settings.WIKI_POSITION_WRITES:
                        raise CgsError(503, "POSITION_UNAVAILABLE", "Waypoint movement needs a compatible runtime.")
                    connections.add(node["bindings"]["connection"]["value"]["value"])
        if connections and WikiConnection.objects.filter(pk__in=connections, from_layout__place__wiki=wiki,
                to_layout__place__wiki=wiki).count() != len(connections):
            reject("INVALID_CONNECTION", "Choose a connection in this world.")

    family_id = definition["family"]
    previous_id = command["supersedes"]
    if previous_id is None:
        if definition["purpose"] in ("property", "stimulus", "response", "emission") and WikiRuleRevision.objects.filter(
            family__entry=entry, definition__purpose=definition["purpose"],
        ).exists():
            reject("LIBRARY_DECLARATION_EXISTS", "Edit this entry's existing declaration to preserve its identity.")
        try:
            with transaction.atomic():
                family = WikiRuleFamily.objects.create(pk=family_id, entry=entry)
        except IntegrityError:
            reject("INVALID_RULE_FAMILY", "Choose a new rule identity or edit the current revision.")
        previous = None
    else:
        family = WikiRuleFamily.objects.filter(pk=family_id, entry=entry).first()
        if family is None:
            raise resource_unavailable()
        previous = family.revisions.order_by("-revision").first()
        if previous is None or str(previous.pk) != previous_id:
            raise CgsError(409, "STALE_RULE_REVISION", "Reopen the current rule revision before saving.")
        if previous.definition["purpose"] != definition["purpose"]:
            reject("RULE_PHASE_CHANGED", "Create a separate rule for the other phase.")
        from .wiki_continuity import REGISTRY as CONTINUITY_REGISTRY
        if CONTINUITY_REGISTRY in (previous.definition["registry"], definition["registry"]):
            reject("PINNED_CONTINUITY_QUESTION", "Revise a governing law through its adoption or correction history. Save changed role assignments as a separate question.")
        if definition["purpose"] == "instrument" and previous.definition.get("result_domain") != definition.get("result_domain"):
            reject("INSTRUMENT_KIND_CHANGED", "Create a separate instrument for a different kind of legal effect.")

    if previous is not None and previous.definition.get("format_version", 1) >= 3 and definition.get("format_version", 1) < previous.definition["format_version"]:
        reject("RETAIN_REVISION_INTENT", "Keep the explicit amendment/correction reader and choose this edit's intent.")
    if definition.get("format_version") in (3, 4, 6):
        if definition.get("format_version") == 4 and previous is None:
            reject("INVALID_ENACTMENT_REISSUE", "Choose the earlier instrument whose scoped force this reissue changes.")
        intent = definition["revision_intent"]
        if (intent["kind"] == "initial") != (previous is None):
            reject("INVALID_REVISION_INTENT", "Choose initial for a new family, otherwise amendment or correction.")
        if intent["kind"] == "correction":
            from .wiki_authority_revision_intent import logical_revisions
            rows = [{"id": str(row.pk), "revision": row.revision, "definition": row.definition}
                for row in family.revisions.order_by("revision")[:513]]
            if len(rows) > 512:
                reject("REVISION_INTENT_LIMIT", "Use a compatible larger explicit revision reader.")
            current = logical_revisions(rows)
            target = next((row for row in current if row["id"] == intent["corrects"]), None)
            if target is None:
                reject("INVALID_CORRECTION_TARGET", "Review the current earlier record in this family before correcting it.")
            if definition["format_version"] == 6:
                has_adoption = "adopted_at" in definition["expression"]["bindings"]
                if has_adoption != (target["logical_intent"] == "amendment"):
                    reject("INVALID_CORRECTION_INTENT", "Keep the corrected law's original adoption or initial record meaning.")

    revision = WikiRuleRevision.objects.create(
        family=family, revision=previous.revision + 1 if previous else 1,
        source_edit=wiki.edit_counter + 1, supersedes=previous, definition=definition,
    )
    if definition["purpose"] == "discovery":
        from .wiki_discovery import compile_event_plan
        compile_event_plan(wiki, revision)
    return revision.pk, set()


def read_rule_revision(world_id, account_id, revision_id, *, source_edit=None, family_id=None):
    nested = connection.in_atomic_block
    with transaction.atomic():
        if not nested:
            _scoped_read()
        wiki_access(world_id, account_id)
        revisions = WikiRuleRevision.objects.filter(
            pk=revision_id, family__entry__wiki_id=world_id,
        )
        if family_id is not None:
            revisions = revisions.filter(family_id=family_id)
        if source_edit is not None:
            revisions = revisions.filter(source_edit__lte=source_edit)
        revision = revisions.first()
        if revision is None:
            raise resource_unavailable()
        return describe_rule_revision(revision, world_id)


def describe_rule_revision(revision, world_id):
    return {
        "kind": "definition_revision", "version": 1, "id": str(revision.pk),
        "revision": revision.revision, "branch": str(world_id), "definition": revision.definition,
        "supersedes": str(revision.supersedes_id) if revision.supersedes_id else None,
    }


def latest_ability_rules(ability, purpose):
    heads = WikiRuleRevision.objects.filter(family__entry=ability, definition__purpose=purpose).order_by(
        "family_id", "-revision",
    ).distinct("family_id")
    return [describe_rule_revision(revision, ability.wiki_id) for revision in heads]
