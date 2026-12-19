"""Bounded preparation and atomic activation of a validated Wiki generation."""

import json
from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid5
from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone
from .models import (WikiAnalysisContext, WikiAnalysisDependency, WikiDiscoveryRun, WikiEntry,
    WikiEvent, WikiLearnedAbility, WikiPublicationBatch, WikiRuleFamily, WikiRuleRevision, WikiRuleWork, WikiWorld, World)
from .services import digest_json
from .wiki_candidate_ids import candidate_ids
from .wiki_discovery_work import prepared_discovery
from .wiki_response_work import prepared_responses
from .wiki_temporal_work import prepared_temporal
from .wiki_publication_scope import PARENT_MODELS, active_generation
from .wiki_work_budget import WorkBudget, WorkBudgetExceeded, work_budget


RESULT_MODELS = {"worlds.wikigrantevaluation", "worlds.wikiretentionevaluation", "worlds.wikiruleevaluation",
    "worlds.wikiresponseevaluation", "worlds.wikiresponsetemporalproof", "worlds.wikidiscoveryrun", "worlds.wikirulecandidate", "worlds.wikigranttemporalproof"}
SECTIONS = ("parents", "records", "updates", "contexts")


def capture_publication_header(wiki, command, record_id):
    from .wiki_pending_saves import capture_outputs
    root = {"create_entry": WikiEntry, "create_image_map": WikiEntry, "record_event": WikiEvent, "record_event_group": WikiEvent,
        "record_learned_ability": WikiLearnedAbility, "save_definition_revision": WikiRuleRevision}.get(command["op"])
    parents = []
    if root is not None:
        row = root.objects.get(pk=record_id)
        if root is WikiRuleRevision and command.get("supersedes") is None:
            parents.append(row.family)
        parents.append(row)
    header = capture_outputs(wiki, [set()] * len(RESULT_MODELS))
    # This placeholder is private preparation, never validated evidence.
    if command["op"] == "record_response_evidence":
        header["records"] = [row for row in header["records"] if row["pk"] != str(record_id)]
    if command["op"] == "record_rule_evaluation":
        header["records"] = [row for row in header["records"] if row["pk"] != str(record_id) or row["fields"]["result"]]
    header.update(record_id=str(record_id), parents=serializers.serialize("python", parents))
    return json.loads(json.dumps(header, cls=DjangoJSONEncoder))


def ensure_publication_header(work_id, generation):
    """Upgrade a pre-generation checkpoint without repeating its checked scopes."""
    from .wiki_writes import apply_candidate
    from .wiki_pending_saves import _guard
    with transaction.atomic():
        work = WikiRuleWork.objects.select_related("wiki").get(pk=work_id)
        _guard(work, work.wiki, generation)
        if "publication_header" in work.payload:
            return
        from .wiki_temporal_source import proposed_temporal_source
        with work_budget(WorkBudget(work.payload["profile"])), candidate_ids(work.payload["seed"]), prepared_discovery(), prepared_responses("candidate"), prepared_temporal("candidate"), proposed_temporal_source(work.wiki_id, work.source_edit):
            record_id, _ = apply_candidate(work.wiki, work.payload["request"]["command"], work.principal_id)
        header = capture_publication_header(work.wiki, work.payload["request"]["command"], record_id)
        transaction.set_rollback(True)
    with transaction.atomic():
        initial = WikiRuleWork.objects.get(pk=work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        _guard(work, WikiWorld.objects.get(pk=work.wiki_id), generation)
        work.payload.update(publication_header=header, publication_header_digest=digest_json(header),
            validation_chunks=work.chunks.count())
        work.save(update_fields=["payload"])


def _model(label, allowed):
    if label not in allowed:
        raise ValueError("Unexpected model in the validated publication generation.")
    return apps.get_model(label)


def _stage_record(work, record, parents=False):
    model = _model(record["model"], PARENT_MODELS if parents else RESULT_MODELS)
    retention = record.get("_retention")
    if retention:
        decision = work.chunks.filter(outputs__retention_decisions__has_key=retention).values_list(
            "outputs__retention_decisions__" + retention, flat=True).first()
        if not decision or not decision["complete"]:
            raise ValueError("The retention generation is unfinished.")
        if not decision["changed"]:
            return
    existing = model.all_objects.filter(pk=record["pk"]).first()
    if existing is not None:
        if existing.publication_id != work.pk:
            raise ValueError("A validated publication identity belongs to another generation.")
        return
    clean = {key: value for key, value in record.items() if key != "_retention"}
    instance = next(serializers.deserialize("python", [clean])).object
    instance.publication_id = work.pk
    instance.save_base(raw=True, force_insert=True)


def _stage_update(work, update):
    if update["model"] != WikiDiscoveryRun._meta.label_lower or set(update["fields"]) != {"cursor", "checked", "complete", "last_edit"}:
        raise ValueError("Unexpected mutable discovery checkpoint.")
    row = WikiDiscoveryRun.all_objects.filter(pk=update["pk"], event__wiki_id=work.wiki_id).first()
    if row is None:
        raise ValueError("The discovery checkpoint identity is unavailable.")
    if row.publication_id == work.pk:
        WikiDiscoveryRun.all_objects.filter(pk=row.pk).update(**update["fields"])
    else:
        command = work.payload["request"]["command"]
        if command["op"] != "continue_rule_discovery" or str(row.pk) != str(command["run_id"]):
            raise ValueError("Only the original continued run may receive a canonical cursor update.")
        previous = work.payload.get("publication_run_update")
        if previous is not None and previous["pk"] != update["pk"]:
            raise ValueError("A publication cannot update multiple canonical discovery runs.")
        work.payload["publication_run_update"] = update


def _context(work, item):
    identity = uuid5(UUID(str(work.payload["seed"])), "context:" + item["consumer"] + ":" + item["identity"])
    context, _ = WikiAnalysisContext.all_objects.update_or_create(pk=identity, publication=work,
        defaults={"wiki_id": work.wiki_id, "consumer": item["consumer"], "identity": item["identity"],
            "source_edit": work.source_edit + 1, "evaluation_id": item["evaluation_id"], "fallback_reason": item["fallback_reason"]})
    WikiAnalysisDependency.all_objects.filter(context=context).delete()
    return context


def prepare_publication_batch(work_id, generation, hold_if_complete=False):
    from .wiki_pending_saves import _guard
    maximum = min(256, max(1, getattr(settings, "WIKI_PUBLICATION_BATCH", 256)))
    with transaction.atomic():
        initial = WikiRuleWork.objects.get(pk=work_id)
        World.objects.select_for_update().get(pk=initial.wiki_id)
        work = WikiRuleWork.objects.select_for_update().get(pk=work_id)
        wiki = WikiWorld.objects.get(pk=work.wiki_id)
        _guard(work, wiki, generation)
        if work.cursor.get("phase") != 4 or work.cursor.get("inner") or work.cursor.get("direct_pending"):
            raise ValueError("Candidate validation is unfinished.")
        header = work.payload["publication_header"]
        if digest_json(header) != work.payload["publication_header_digest"]:
            raise ValueError("The validated publication header changed.")
        expected = work.payload["validation_chunks"]
        cursor = deepcopy(work.cursor.get("publication") or {"frame": -1, "section": 0, "offset": 0,
            "dependency": None, "prepared": 0, "digest": "", "complete": False})
        budget = WorkBudget(work.payload["profile"])
        consumed, outstanding = 0, None
        frame_number, frame = None, None
        with work_budget(budget):
            while not cursor["complete"] and consumed < maximum:
                try:
                    if frame_number != cursor["frame"]:
                        frame_number = cursor["frame"]
                        if frame_number == -1:
                            frame = header
                        elif frame_number < expected:
                            with transaction.atomic():
                                chunk = work.chunks.filter(position=frame_number).first()
                            if chunk is None:
                                raise ValueError("A validated publication chunk is missing.")
                            frame = dict(chunk.outputs)
                            checksum = frame.pop("_checksum", None)
                            if checksum is not None and checksum != digest_json(frame):
                                raise ValueError("The validated output checksum changed.")
                        else:
                            with transaction.atomic():
                                actual_count = work.chunks.count()
                            if actual_count != expected:
                                raise ValueError("The validated publication chunk count changed.")
                            if work.payload.get("validation_digest", cursor["digest"]) != cursor["digest"]:
                                raise ValueError("The validated publication manifest changed.")
                            cursor["complete"] = True
                            break
                    section = SECTIONS[cursor["section"]]
                    items = frame.get(section, [])
                    if cursor["offset"] >= len(items):
                        cursor["section"] += 1; cursor["offset"] = 0; cursor["dependency"] = None
                        if cursor["section"] == len(SECTIONS):
                            if frame_number >= work.payload.get("validation_digest_start", 0):
                                cursor["digest"] = digest_json([cursor["digest"], digest_json(frame)])
                            cursor["frame"] += 1; cursor["section"] = 0
                        continue
                    item = items[cursor["offset"]]
                    with transaction.atomic():
                        budget.charge("nodes")
                        if section in ("parents", "records"):
                            budget.retain(item)
                            _stage_record(work, item, section == "parents")
                        elif section == "updates":
                            budget.retain(item)
                            _stage_update(work, item)
                        elif cursor["dependency"] is None:
                            budget.retain({key: value for key, value in item.items() if key != "dependencies"})
                            _context(work, item)
                        else:
                            dependency = item["dependencies"][cursor["dependency"]]
                            budget.retain(dependency)
                            context_id = uuid5(UUID(str(work.payload["seed"])), "context:" + item["consumer"] + ":" + item["identity"])
                            WikiAnalysisDependency.all_objects.create(context_id=context_id, wiki_id=work.wiki_id, **dependency)
                    if section == "contexts":
                        cursor["dependency"] = 0 if cursor["dependency"] is None else cursor["dependency"] + 1
                        if cursor["dependency"] >= len(item["dependencies"]):
                            cursor["offset"] += 1; cursor["dependency"] = None
                    else:
                        cursor["offset"] += 1
                    consumed += 1; cursor["prepared"] += 1
                except WorkBudgetExceeded as error:
                    outstanding = str(error)
                    break
        _guard(work, wiki, generation)
        WikiPublicationBatch.objects.create(work=work, position=work.publication_batches.count(),
            cursor=cursor, budget=budget.evidence())
        work.cursor = {**work.cursor, "publication": cursor}
        work.result = {"publication_budget": budget.evidence(), "outstanding": outstanding or (
            None if cursor["complete"] else "Preparing the saved results remains unfinished.")}
        if not (hold_if_complete and cursor["complete"]):
            work.state = "pending"; work.lease_until = None
            work.available_at = timezone.now() + timedelta(seconds=1)
        work.save(update_fields=["cursor", "payload", "result", "state", "lease_until", "available_at"])
        return cursor["complete"]


def prepared_root_command(wiki, command, work):
    """These roots are already durable; replay only their remaining canonical work."""
    record_id = work.payload["publication_header"]["record_id"]
    if command["op"] == "save_definition_revision":
        revision = WikiRuleRevision.all_objects.select_related("family").get(pk=record_id, publication=work)
        state = active_generation()
        state.reveal(WikiRuleRevision, revision.pk)
        if revision.family.publication_id == work.pk:
            state.reveal(WikiRuleFamily, revision.family_id)
        if revision.definition["purpose"] == "discovery":
            from .wiki_discovery import compile_event_plan
            compile_event_plan(wiki, revision)
        return revision.pk, set()
    if command["op"] in ("record_rule_evaluation", "restart_rule_discovery"):
        model = apps.get_model("worlds.WikiRuleEvaluation") if command["op"] == "record_rule_evaluation" else WikiDiscoveryRun
        return model.all_objects.get(pk=record_id, publication=work).pk, set()
    return None


def activate_generation_parents(work):
    for record in work.payload["publication_header"]["parents"]:
        model = _model(record["model"], PARENT_MODELS)
        if model.all_objects.filter(pk=record["pk"], publication=work).update(publication=None) != 1:
            raise ValueError("A validated generation parent is unavailable.")
