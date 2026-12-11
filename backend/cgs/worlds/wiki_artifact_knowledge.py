"""Explicit immutable lessons, distinct from knowing an article or possessing a grant."""
from copy import deepcopy
import json

from django.db.models import BooleanField, Case, Exists, F, Func, OuterRef, Q, UUIDField, When
from django.db.models.functions import Cast
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from cgs.api import resource_unavailable
from .models import (WikiArtifactObservation, WikiAssertion, WikiEntry, WikiEvent,
                     WikiQuestAward, WikiRuleFamily, WikiRuleRevision, WikiUnitDeclarationRevision)
from .wiki import entry_for, reject
from .wiki_operational_rules import entry_kinds
from .wiki_schema import ACTORS, ENTITY_KINDS
from .wiki_position_knowledge import POSITION_LESSON, POSITION_LESSON_PROFILE
from .wiki_work_budget import charge_nodes
from .wiki_unit_knowledge import UNIT_RATE_LESSON, UNIT_RATE_PROFILE
from .wiki_ordered_rate_knowledge import ORDERED_RATE_PROFILE


def _walk(value):
    pending = [value]
    while pending:
        current = pending.pop()
        charge_nodes()
        yield current
        if isinstance(current, dict):
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)


def definition_references(wiki, definition, *, author_only=False, authority=False):
    """Validate core references without disclosing provenance or other revision bodies."""
    entry_for(wiki, definition["entry"])
    refs = {definition["entry"]}
    def reference(identity, kind):
        if kind in (*ENTITY_KINDS, "character", "entity"):
            entry = entry_for(wiki, identity)
            if kind != "entity" and entry.kind not in entry_kinds(kind):
                reject("INVALID_KNOWLEDGE_REFERENCE", "A lesson reference has the wrong type.")
            refs.add(str(entry.pk))
        elif kind == "definition_revision":
            row = WikiRuleRevision.objects.filter(pk=identity, family__entry__wiki=wiki).first()
            if row is None:
                raise resource_unavailable()
            refs.add(str(row.family.entry_id))
        elif kind == "rule_family" or authority and kind == "definition_family":
            row = WikiRuleFamily.objects.filter(pk=identity, entry__wiki=wiki).first()
            if row is None:
                raise resource_unavailable()
            refs.add(str(row.entry_id))
        elif kind == "assertion":
            row = WikiAssertion.objects.filter(pk=identity, entry__wiki=wiki).first()
            if row is None:
                raise resource_unavailable()
            if row.author_only and not author_only:
                reject("PRIVATE_KNOWLEDGE_REFERENCE", "This source reference cannot be disclosed as a public lesson.")
            refs.add(str(row.entry_id))
        elif kind == "quest_award":
            row = WikiQuestAward.objects.filter(pk=identity, holder__wiki=wiki).first()
            if row is None:
                raise resource_unavailable()
            refs.update(map(str, (row.holder_id, row.ability_id, row.issuer_id)))
        elif kind in ("event", "occurrence"):
            events = WikiEvent.objects.filter(pk=identity, wiki=wiki)
            if kind == "occurrence":
                events = events.exclude(node_kind="group")
            if not events.exists():
                raise resource_unavailable()
        elif kind != "stage" and not (authority and kind == "clause"):
            reject("UNSUPPORTED_KNOWLEDGE_REFERENCE", "This reference needs a registered captured-knowledge profile.")

    core = {key: value for key, value in definition.items() if key != "source"}
    for value in _walk(core):
        if isinstance(value, dict) and value.get("kind") == "ref":
            reference(value["ref"]["id"], value["ref"]["kind"])
    for stage in definition.get("stages", []):
        reference(stage["mechanism_revision"], "definition_revision")
    for beneficiary in definition.get("enactment", {}).get("bindings", {}).values():
        reference(beneficiary["id"], beneficiary["kind"])
    if len(refs) > 512:
        reject("KNOWLEDGE_REFERENCE_LIMIT", "A lesson has more than 512 referenced identities.")
    return sorted(refs)


def record_artifact_observation(wiki, command, account_id):
    observer = entry_for(wiki, command["observer_id"])
    if observer.kind not in ACTORS:
        reject("INVALID_OBSERVER", "Choose a character or organism who learns this artifact.")
    revision = award = grant = property_value = temporal_evaluation = unit_conversion = None
    format_version = 1
    if command["source_kind"] == "unit_conversion_revision":
        from .wiki_unit_knowledge import prepare_unit_rate_lesson
        unit_conversion, snapshot, refs = prepare_unit_rate_lesson(wiki, observer, command)
        format_version = UNIT_RATE_LESSON
    elif command["source_kind"] == "authority_definition":
        from .wiki_authority_knowledge import prepare_authority_lesson
        revision, snapshot, refs = prepare_authority_lesson(wiki, command)
        format_version = 5
    elif command["source_kind"] == "definition_revision":
        revision = WikiRuleRevision.objects.filter(pk=command["source_id"], family__entry__wiki=wiki).first()
        if revision is None:
            raise resource_unavailable()
        refs = definition_references(wiki, revision.definition, author_only=command["author_only"])
        snapshot = {"kind": "definition_revision", "revision": str(revision.pk), "definition": deepcopy(revision.definition)}
    elif command["source_kind"] == "grant_assessment":
        from .wiki_grant_knowledge import prepare_grant_lesson
        grant, snapshot, refs = prepare_grant_lesson(wiki, observer, command)
        format_version = 2
    elif command["source_kind"] == "property_value":
        from .wiki_property_knowledge import prepare_property_lesson
        property_value, snapshot, refs = prepare_property_lesson(wiki, command)
        format_version = 3
    elif command["source_kind"] == "effective_property_assessment":
        from .wiki_effective_property import prepare_effective_property_lesson
        revision, snapshot, refs = prepare_effective_property_lesson(wiki, command, account_id)
        format_version = 6
    elif command["source_kind"] == "named_position_assessment":
        from .wiki_position_knowledge import prepare_position_lesson
        snapshot, refs = prepare_position_lesson(wiki, observer, command, account_id)
        format_version = POSITION_LESSON
    elif command["source_kind"] == "temporal_assessment":
        from .wiki_temporal_knowledge import prepare_temporal_lesson
        temporal_evaluation, snapshot, refs = prepare_temporal_lesson(wiki, observer, command)
        format_version = 4
    else:
        award = WikiQuestAward.objects.filter(pk=command["source_id"], holder__wiki=wiki, ability__wiki=wiki,
                                             issuer__wiki=wiki, source__wiki=wiki, source__kind="source").first()
        if award is None:
            raise resource_unavailable()
        refs = sorted(map(str, (award.holder_id, award.ability_id, award.issuer_id)))
        snapshot = {"kind": "quest_award", "holder": str(award.holder_id), "ability": str(award.ability_id),
            "issuer": str(award.issuer_id), "effective": {"from_tick": award.from_tick, "until_tick": award.until_tick}}
    if not command["author_only"] and WikiEntry.objects.filter(wiki=wiki, pk__in=refs, author_only=True).exists():
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "Mark the lesson author only to include a protected identity.")
    learning_source = entry_for(wiki, command["learning_source_id"], "source") if command.get("learning_source_id") else None
    observation = WikiArtifactObservation.objects.create(observer=observer, definition_revision=revision, quest_award=award,
        ability_grant=grant, property_value=property_value, temporal_evaluation=temporal_evaluation, unit_conversion_revision=unit_conversion,
        format_version=format_version, snapshot=snapshot, public_refs=refs, source_edit=wiki.edit_counter + 1, learned_at=command["learned_at"],
        learning_source=learning_source, learning_note=command["learning_note"], author_only=command["author_only"])
    return observation.pk, set()


class VisibleArtifactReferences(Func):
    """Filter protected references in SQL before counting or paging public lessons."""
    output_field = BooleanField()

    def as_sql(self, compiler, connection, **extra_context):
        refs, refs_params = compiler.compile(self.source_expressions[0])
        wiki, wiki_params = compiler.compile(self.source_expressions[1])
        entries = connection.ops.quote_name(WikiEntry._meta.db_table)
        from .models import WikiRuleWork
        work = connection.ops.quote_name(WikiRuleWork._meta.db_table)
        identifier = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
        sql = f"""(jsonb_typeof({refs}) = 'array' AND NOT EXISTS (
            SELECT 1 FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof({refs}) = 'array' THEN {refs} ELSE '[]'::jsonb END) AS ref(id)
            WHERE NOT EXISTS (SELECT 1 FROM {entries} AS known_entry
                LEFT JOIN {work} AS known_generation ON known_generation.id = known_entry.publication_id
                WHERE known_entry.id = CASE WHEN ref.id ~ '{identifier}' THEN ref.id::uuid ELSE NULL END
                AND known_entry.wiki_id = {wiki} AND NOT known_entry.author_only
                AND (known_entry.publication_id IS NULL OR known_generation.state = 'complete'))))"""
        return sql, [*refs_params, *refs_params, *refs_params, *wiki_params]


def permitted_artifact_sources(query):
    position_refs = KeyTransform("visibility_refs", KeyTransform("_audit", "snapshot"))
    unit_version = KeyTextTransform("unit_version", KeyTransform("value", KeyTransform("assessment", "snapshot")))
    visible_unit = WikiUnitDeclarationRevision.objects.filter(pk=OuterRef("_position_unit_id"),
        author_only=False, declaration__author_only=False, declaration__entry__wiki_id=OuterRef("observer__wiki_id"),
        declaration__field="unit")
    uuid_text = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
    query = query.alias(_position_visibility=VisibleArtifactReferences(position_refs, F("observer__wiki_id")),
        _position_unit_version=unit_version).alias(_position_unit_id=Case(
            When(_position_unit_version__regex=uuid_text, then=Cast(F("_position_unit_version"), UUIDField())),
            output_field=UUIDField())).filter(~Q(format_version=POSITION_LESSON) | (Q(_position_visibility=True) &
                (Q(_position_unit_version__isnull=True) | Q(Exists(visible_unit)))))
    return query.filter(Q(property_value__isnull=True) | Q(property_value__author_only=False,
        property_value__subject__author_only=False, property_value__property__author_only=False,
        property_value__subject__wiki_id=F("observer__wiki_id"), property_value__property__wiki_id=F("observer__wiki_id")))


def eligible_artifacts(observer, learned_by, *, captured_at=None):
    query = WikiArtifactObservation.objects.filter(observer=observer, learned_at__lte=learned_by, author_only=False)
    if captured_at is not None:
        query = query.filter(created_at__lte=captured_at)
    return permitted_artifact_sources(query).alias(_visible_refs=VisibleArtifactReferences(F("public_refs"), F("observer__wiki_id"))).filter(
        _visible_refs=True).order_by("learned_at", "id")


def public_references(wiki_id, identities):
    return {str(identity) for identity in WikiEntry.objects.filter(wiki_id=wiki_id, pk__in=identities, author_only=False).values_list("pk", flat=True)}


def artifact_visible(row, available):
    return not row.author_only and set(row.public_refs) <= available


def public_artifact(row, known_ids=()):
    if (row.format_version not in (1, 2, 3, 4, 5, 6, UNIT_RATE_LESSON, POSITION_LESSON) or row.format_version == 2 and row.snapshot.get("kind") != "grant_assessment"
            or row.format_version == 3 and (not row.property_value_id or row.snapshot.get("kind") != "property_reading")
            or row.format_version == 4 and (not row.temporal_evaluation_id or row.snapshot.get("kind") != "temporal_assessment"
                or row.snapshot.get("profile") != "cgs.captured-temporal-state-lesson.v1")
            or row.format_version == 5 and (row.snapshot.get("kind") != "definition_revision"
                or row.snapshot.get("profile") != "cgs.captured-authority-definition-lesson.v1")
            or row.format_version == 6 and (not row.definition_revision_id
                or row.snapshot.get("kind") != "effective_property_assessment"
                or row.snapshot.get("profile") != "cgs.captured-effective-property.v1")
            or row.format_version == POSITION_LESSON and (not row.snapshot.get("_audit", {}).get("work")
                or row.snapshot.get("kind") != "temporal_assessment" or row.snapshot.get("profile") != POSITION_LESSON_PROFILE)
            or row.format_version == UNIT_RATE_LESSON and (not row.unit_conversion_revision_id
                or row.snapshot.get("kind") != "unit_conversion" or row.snapshot.get("profile") not in (UNIT_RATE_PROFILE, ORDERED_RATE_PROFILE))):
        return {"id": str(row.pk), "kind": "unsupported_artifact", "learned_at": row.learned_at}
    snapshot = deepcopy(row.snapshot)
    snapshot.pop("_audit", None)
    if snapshot["kind"] == "definition_revision":
        # Provenance is an independently permitted link, like W1 citations.
        snapshot["definition"]["source"] = [source for source in snapshot["definition"]["source"] if source["id"] in known_ids]
    result = {"id": str(row.pk), "format_version": row.format_version, "learned_at": row.learned_at,
        "learning_note": row.learning_note, **snapshot}
    if row.learning_source_id and str(row.learning_source_id) in known_ids:
        result["learning_source_id"] = str(row.learning_source_id)
    return result


def describe_artifact(row, *, author=False, known_ids=()):
    data = public_artifact(row, known_ids)
    if data["kind"] == "definition_revision":
        definition = data.pop("definition")
        data.update(entry=definition["entry"], purpose=definition["purpose"], roles=definition["roles"])
    if author:
        data.update(source_id=str(row.definition_revision_id or row.quest_award_id or row.ability_grant_id or row.property_value_id or row.temporal_evaluation_id or row.unit_conversion_revision_id or row.snapshot.get("_audit", {}).get("work")), source_edit=row.source_edit,
            learning_source_id=str(row.learning_source_id) if row.learning_source_id else None, author_only=row.author_only)
    return data


def artifact_metadata(query, *, author=False, available=(), offset=0, limit=100):
    """Project a bounded metadata page without transferring stored expression trees."""
    fields = ("id", "format_version", "learned_at", "learning_note", "learning_source_id", "author_only",
        "source_edit", "definition_revision_id", "quest_award_id", "ability_grant_id", "property_value_id", "temporal_evaluation_id", "unit_conversion_revision_id", "snapshot___audit__work", "snapshot__kind", "snapshot__revision",
        "snapshot__definition__entry", "snapshot__definition__purpose", "snapshot__definition__roles",
        "snapshot__holder", "snapshot__ability", "snapshot__issuer", "snapshot__effective", "snapshot__grant",
        "snapshot__acquired_at", "snapshot__ended_at", "snapshot__assessment_tick", "snapshot__acquisition",
        "snapshot__retention", "snapshot__status", "snapshot__reason", "snapshot__supersedes",
        "snapshot__subject", "snapshot__property", "snapshot__value", "snapshot__about_tick", "snapshot__state",
        "snapshot__profile", "snapshot__lineage", "snapshot__rate", "snapshot__assessment", "snapshot__orders", "snapshot__coverages", "snapshot__occurrences", "snapshot__positions",
        "snapshot__definition__expression__bindings__stimulus__value__ref__id")
    if not author:
        query = permitted_artifact_sources(query.filter(author_only=False)).alias(_visible_refs=VisibleArtifactReferences(F("public_refs"), F("observer__wiki_id"))).filter(_visible_refs=True)
    result, retained = [], 0
    for row in query.values(*fields)[offset:offset + limit + 1].iterator(chunk_size=16):
        if len(result) == limit:
            return result, True
        data = {"id": str(row["id"]), "format_version": row["format_version"], "learned_at": row["learned_at"],
            "learning_note": row["learning_note"], "kind": row["snapshot__kind"] if row["format_version"] == 1 or (
                row["format_version"] == 2 and row["snapshot__kind"] == "grant_assessment") or (
                row["format_version"] == 3 and row["property_value_id"] and row["snapshot__kind"] == "property_reading") or (
                row["format_version"] == 4 and row["temporal_evaluation_id"] and row["snapshot__kind"] == "temporal_assessment"
                and row["snapshot__profile"] == "cgs.captured-temporal-state-lesson.v1") or (
                row["format_version"] == 5 and row["snapshot__kind"] == "definition_revision"
                and row["snapshot__profile"] == "cgs.captured-authority-definition-lesson.v1") or (
                row["format_version"] == 6 and row["definition_revision_id"] and row["snapshot__kind"] == "effective_property_assessment"
                and row["snapshot__profile"] == "cgs.captured-effective-property.v1") or (
                row["format_version"] == POSITION_LESSON and row["snapshot___audit__work"]
                and row["snapshot__kind"] == "temporal_assessment" and row["snapshot__profile"] == POSITION_LESSON_PROFILE) or (
                row["format_version"] == UNIT_RATE_LESSON and row["unit_conversion_revision_id"]
                and row["snapshot__kind"] == "unit_conversion" and row["snapshot__profile"] in (UNIT_RATE_PROFILE, ORDERED_RATE_PROFILE)) else "unsupported_artifact"}
        if data["kind"] == "definition_revision":
            data.update(revision=row["snapshot__revision"], entry=row["snapshot__definition__entry"],
                purpose=row["snapshot__definition__purpose"], roles=row["snapshot__definition__roles"])
            if row["format_version"] == 5:
                data.update(profile=row["snapshot__profile"], lineage=row["snapshot__lineage"])
            if data["purpose"] == "response":
                data["stimulus"] = row["snapshot__definition__expression__bindings__stimulus__value__ref__id"]
        elif data["kind"] == "quest_award":
            data.update(holder=row["snapshot__holder"], ability=row["snapshot__ability"], issuer=row["snapshot__issuer"], effective=row["snapshot__effective"])
        elif data["kind"] == "grant_assessment":
            data.update({key: row["snapshot__" + key] for key in ("grant", "holder", "ability", "acquired_at", "ended_at",
                "assessment_tick", "acquisition", "retention", "status", "reason", "supersedes")})
        elif data["kind"] == "property_reading":
            data.update({key: row["snapshot__" + key] for key in ("subject", "property", "value", "about_tick")})
        elif data["kind"] == "effective_property_assessment":
            data.update({key: row["snapshot__" + key] for key in ("subject", "property", "value", "about_tick", "profile", "state")})
        elif data["kind"] == "temporal_assessment":
            data.update({key: row["snapshot__" + key] for key in ("profile", "assessment", "orders", "coverages", "occurrences", "supersedes")})
            if row["format_version"] == POSITION_LESSON:
                data["positions"] = row["snapshot__positions"]
        elif data["kind"] == "unit_conversion":
            data.update(profile=row["snapshot__profile"], rate=row["snapshot__rate"])
        source = str(row["learning_source_id"]) if row["learning_source_id"] else None
        if author:
            data.update(source_id=str(row["definition_revision_id"] or row["quest_award_id"] or row["ability_grant_id"] or row["property_value_id"] or row["temporal_evaluation_id"] or row["unit_conversion_revision_id"] or row["snapshot___audit__work"]), source_edit=row["source_edit"],
                learning_source_id=source, author_only=row["author_only"])
        elif source in available:
            data["learning_source_id"] = source
        size = len(json.dumps(data, separators=(",", ":")).encode())
        if size > 256 * 1024:
            data = {"id": data["id"], "kind": "unsupported_artifact", "learned_at": data["learned_at"],
                    "outstanding": "This lesson exceeds the metadata projection profile."}
            size = len(json.dumps(data).encode())
        if result and retained + size > 256 * 1024:
            return result, True
        result.append(data)
        retained += size
    return result, False
