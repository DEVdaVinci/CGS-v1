"""Dated sensor evidence. Capturing a reading does not deliver it."""
from django.conf import settings
from django.db.models import F, Q

from .models import WikiAssertion, WikiClaim, WikiEntry, WikiObservation, WikiSignalCapture, WikiSignalDelivery
from .wiki import entry_for, reject, typed_assertion
from .wiki_schema import FIELDS
from .wiki_temporal_validity import assertion_validity_at
from .wiki_unit_declarations import public_unit_declaration


def _enabled():
    if not settings.WIKI_SIGNAL_WRITES:
        reject("SIGNAL_UNAVAILABLE", "Signal capture needs a compatible reader.")


def _id(value):
    return str(value) if value else None


def capture_signal(wiki, command):
    from .wiki_writes import _compatible_claim_time, _in_world
    _enabled()
    tick, kind = command["about_tick"], command["source_kind"]
    sensor = entry_for(wiki, command["sensor_id"])
    assertion = claim = citation = None
    if kind == "sample":
        sample = command["sample"]
        citation = entry_for(wiki, command["source_id"], "source")
        subject = entry_for(wiki, sample["entry_id"])
        field = sample["field"]
        typed = typed_assertion(subject, field, sample["value"], sample.get("qualifier_id"), tick=tick)
        value, unit = typed["value"], typed["recorded_unit"]
        unit_source, unit_version = typed["unit_source_id"], typed["unit_version_id"]
        intrinsic = typed["unit_is_intrinsic"]
        qualifier = typed["qualifier"]
        restricted = sample["author_only"]
    else:
        model = WikiAssertion if kind == "assertion" else WikiClaim
        source = _in_world(model.objects.filter(entry__wiki=wiki), command["source_id"])
        if kind == "assertion":
            assertion = source
            valid = assertion_validity_at(wiki, source, tick) == "proven"
        else:
            claim = source
            valid = _compatible_claim_time(claim, tick, tick)
        if not valid:
            reject("SIGNAL_SOURCE_TIME", "The selected source does not establish a reading at this time.")
        subject, field, qualifier = source.entry, source.field, source.qualifier
        value, unit = source.value, source.recorded_unit
        unit_source, unit_version = source.unit_source_id, source.unit_version_id
        intrinsic = source.unit_is_intrinsic
        restricted = source.author_only
    refs = [subject]
    if qualifier:
        refs.append(qualifier)
    if claim and claim.speaker_id:
        refs.append(claim.speaker)
    if FIELDS[field].target_kinds:
        refs.append(entry_for(wiki, value))
    snapshot = {"version": 1, "source_kind": kind, "source_id": command["source_id"],
        "field": field, "qualifier_id": _id(qualifier.pk if qualifier else None), "value": value, "unit": unit,
        "author_only": restricted or any(row.author_only for row in refs), "refs": sorted({str(row.pk) for row in refs})}
    row = WikiSignalCapture.objects.create(subject=subject, sensor=sensor, assertion=assertion, claim=claim,
        citation=citation, unit_source_id=unit_source, unit_version_id=unit_version, unit_is_intrinsic=intrinsic,
        about_tick=tick, source_edit=wiki.edit_counter + 1, snapshot=snapshot)
    return row.pk, set()


def deliver_signal(wiki, command):
    from .wiki_writes import _actor_for, _in_world
    _enabled()
    capture = _in_world(WikiSignalCapture.objects.filter(subject__wiki=wiki), command["capture_id"])
    viewer = _actor_for(wiki, command["observer_id"])
    learned, policy = command["learned_at"], command["transport"]
    if learned < capture.about_tick:
        reject("INVALID_LEARNING_TIME", "Delivery cannot precede capture.")
    link = _in_world(WikiAssertion.objects.filter(entry_id=capture.sensor_id, entry__wiki=wiki, field="signal_recipient"),
                     command["link_id"])
    if assertion_validity_at(wiki, link, capture.about_tick) != "proven":
        reject("SIGNAL_NO_DISPATCH", "Choose a directed link active at capture.")
    if policy == "through_receipt" and assertion_validity_at(wiki, link, learned) != "proven":
        reject("SIGNAL_INTERRUPTED", "The same link must remain active through receipt.")
    packet = capture.snapshot
    source = capture.assertion or capture.claim
    if (packet["author_only"] or (source and source.author_only) or
            WikiEntry.objects.filter(wiki=wiki, pk__in=packet["refs"], author_only=False).count() != len(packet["refs"])):
        reject("PRIVATE_EVIDENCE", "The viewer cannot receive protected evidence.")
    if WikiSignalDelivery.objects.filter(capture=capture, observer=viewer, link=link, learned_at=learned).exists():
        reject("DUPLICATE_SIGNAL", "This viewer already received this capture over this link at this time.")
    observation = None
    if source:
        observation = WikiObservation.objects.create(observer=viewer, assertion=capture.assertion, claim=capture.claim,
            value=packet["value"], recorded_unit=packet["unit"], unit_source_id=capture.unit_source_id,
            unit_version_id=capture.unit_version_id, unit_is_intrinsic=capture.unit_is_intrinsic,
            about_tick=capture.about_tick, learned_at=learned)
    row = WikiSignalDelivery.objects.create(capture=capture, observer=viewer, learned_at=learned, link=link,
        observation=observation, source_edit=wiki.edit_counter + 1, evidence={"version": 1, "transport": policy,
            "carrier_id": str(link.qualifier_id), "recipient_id": link.value, "from_tick": link.from_tick,
            "until_tick": link.until_tick})
    return row.pk, set()


def delivered_source_slots(wiki, delivery_id):
    return set(WikiSignalDelivery.objects.filter(pk=delivery_id, capture__subject__wiki=wiki,
        observation__isnull=False).values_list("capture__subject_id", "capture__snapshot__field"))


def author_signals(entry):
    captures = WikiSignalCapture.objects.filter(Q(subject=entry) | Q(sensor=entry)).prefetch_related("deliveries").order_by(
        "-about_tick", "-source_edit")
    rows = [{"id": str(row.pk), "subject_id": str(row.subject_id), "sensor_id": str(row.sensor_id),
        "about_tick": row.about_tick, "edit": row.source_edit, **row.snapshot, "deliveries": [
            {"id": str(item.pk), "observation_id": _id(item.observation_id), "observer_id": str(item.observer_id),
             "learned_at": item.learned_at, "link_id": str(item.link_id), **item.evidence}
            for item in sorted(row.deliveries.all(), key=lambda item: item.source_edit)]} for row in captures]
    links = WikiAssertion.objects.filter(entry_id__in={row["sensor_id"] for row in rows}, entry__wiki_id=entry.wiki_id,
        field="signal_recipient").order_by("entry_id", "id")
    return {"captures": rows, "links": [{"id": str(link.pk), "sensor_id": str(link.entry_id),
        "recipient_id": link.value, "carrier_id": str(link.qualifier_id), "from_tick": link.from_tick,
        "until_tick": link.until_tick} for link in links]}


def eligible_samples(observer, tick, *, captured_at=None):
    from .wiki_artifact_knowledge import VisibleArtifactReferences
    rows = WikiSignalDelivery.objects.filter(observer=observer, learned_at__lte=tick, observation__isnull=True,
        capture__subject__wiki_id=observer.wiki_id, capture__citation__isnull=False, capture__snapshot__author_only=False)
    if captured_at is not None:
        rows = rows.filter(created_at__lte=captured_at)
    return rows.alias(_public=VisibleArtifactReferences(F("capture__snapshot__refs"), F("observer__wiki_id"))).filter(_public=True)


def delivered_samples(observer, tick, visible_ids):
    rows = eligible_samples(observer, tick).select_related(
            "capture", "capture__unit_source", "capture__unit_version").order_by("learned_at", "id")
    for row in rows:
        captured = row.capture
        packet = captured.snapshot
        if packet["author_only"] or not set(packet["refs"]).issubset(visible_ids):
            continue
        yield {"id": str(row.pk), "entry_id": str(captured.subject_id), "field": packet["field"],
            "qualifier_id": packet["qualifier_id"], "value": packet["value"], "about_tick": captured.about_tick,
            "learned_at": row.learned_at, "unit": packet["unit"] if public_unit_declaration(captured) else None}
