"""Capture a taught rate and resolve it from the actor's permitted knowledge."""
from cgs.api import resource_unavailable

from .models import WikiEntry, WikiUnitConversionRevision
from .wiki import reject
from .wiki_unit_conversions import MAX_CONVERSION_REVISIONS
from .wiki_work_budget import charge_nodes


UNIT_RATE_LESSON = 7
UNIT_RATE_PROFILE = "cgs.captured-unit-conversion.v1"


def load_unit_rate_source(wiki, identity, author_only):
    row = WikiUnitConversionRevision.objects.filter(pk=identity, source__wiki=wiki,
        from_unit__declaration__entry__wiki=wiki, to_unit__declaration__entry__wiki=wiki,
        source_edit__lte=wiki.edit_counter).select_related(
            "source", "from_unit__declaration", "to_unit__declaration").first()
    if row is None:
        raise resource_unavailable()
    if not author_only and (row.from_unit.author_only or row.to_unit.author_only or row.source.author_only):
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "Mark this lesson author only to include a protected unit or source.")
    refs = sorted({str(row.from_unit.declaration.entry_id), str(row.to_unit.declaration.entry_id), *row.context})
    if WikiEntry.objects.filter(wiki=wiki, pk__in=refs).count() != len(refs):
        raise resource_unavailable()
    return row, refs


def rate_record(row):
    return {"conversion_id": str(row.conversion_id), "revision_id": str(row.pk),
        "from_unit_id": str(row.from_unit_id), "from_entry_id": str(row.from_unit.declaration.entry_id), "from_label": row.from_unit.label,
        "to_unit_id": str(row.to_unit_id), "to_entry_id": str(row.to_unit.declaration.entry_id), "to_label": row.to_unit.label,
        "context_ids": row.context, "numerator": format(row.numerator, "f"), "denominator": format(row.denominator, "f")}


def prepare_unit_rate_lesson(wiki, actor, command):
    if command.get("unit_position_lesson_id"):
        from .wiki_ordered_rate_knowledge import prepare_ordered_rate_lesson
        return prepare_ordered_rate_lesson(wiki, actor, command)
    row, refs = load_unit_rate_source(wiki, command["source_id"], command["author_only"])
    start, end = row.effective["from"], row.effective["until"]
    if start["kind"] != "tick" or end is not None and end["kind"] != "tick":
        reject("UNIT_RATE_CHRONOLOGY_UNAVAILABLE", "Review this conversion with an independently taught named position.")
    snapshot = {"kind": "unit_conversion", "profile": UNIT_RATE_PROFILE,
        "rate": {**rate_record(row), "from_tick": start["tick"], "until_tick": end["tick"] if end else None},
        "_audit": {"source_id": str(row.source_id), "rate_edit": row.source_edit}}
    return row, snapshot, refs


class CapturedUnitRates:
    """Only lessons in the caller's capture can contribute a rate or its scope."""
    def __init__(self, lessons, reader, captured, artifacts):
        self.lessons = lessons
        self.reader = reader
        self.captured = captured
        self.artifacts = artifacts

    def _record(self, lessons, state):
        from .wiki_artifact_knowledge import public_artifact

        self.reader.rate_capture = True
        refs = []
        for lesson in lessons:
            identity = str(lesson.pk)
            if identity not in self.artifacts:
                self.artifacts.add(identity)
                self.captured.append(public_artifact(lesson, self.reader.known))
                self.reader.entries.update(lesson.public_refs)
            refs.append({"id": identity, "kind": "artifact_observation"})
        return {"state": state, "evidence_refs": refs}

    def at(self, tick, source, target, context):
        context_ids = sorted(ref["id"] for ref in context)
        rows = list(self.lessons.filter(format_version=UNIT_RATE_LESSON,
            snapshot__kind="unit_conversion", snapshot__profile=UNIT_RATE_PROFILE,
            snapshot__rate__from_unit_id=source["unit_version"], snapshot__rate__from_entry_id=source["unit"],
            snapshot__rate__to_unit_id=target["unit_version"], snapshot__rate__to_entry_id=target["unit"],
            snapshot__rate__context_ids=context_ids)[:MAX_CONVERSION_REVISIONS + 1])
        if not rows:
            return {"state": "missing"}
        if len(rows) > MAX_CONVERSION_REVISIONS:
            return {"state": "undetermined"}
        latest = {}
        for lesson in rows:
            charge_nodes()
            rate, audit = lesson.snapshot["rate"], lesson.snapshot.get("_audit", {})
            source_edit = audit.get("rate_edit")
            if (rate.get("revision_id") != str(lesson.unit_conversion_revision_id)
                    or type(source_edit) is not int):
                return self._record([lesson], "undetermined")
            family = rate["conversion_id"]
            if family not in latest or source_edit > latest[family][0]:
                latest[family] = source_edit, lesson
        candidates = [lesson for _, lesson in latest.values()]
        applicable = [lesson for lesson in candidates if lesson.snapshot["rate"]["from_tick"] <= tick
            and (lesson.snapshot["rate"]["until_tick"] is None or tick < lesson.snapshot["rate"]["until_tick"])]
        if not applicable:
            return self._record(candidates, "outside")
        if len(applicable) > 1:
            return self._record(applicable, "conflict")
        lesson = applicable[0]
        return {**lesson.snapshot["rate"], **self._record([lesson], "value")}
