"""Authority evaluation from frozen, explicitly taught evidence only."""
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.db.models import Q

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry
from .services import digest_json
from .wiki_artifact_knowledge import public_artifact
from .wiki_authority import (AuthorityContextRequired, AuthorityProfileExceeded, NeedAuthorityRead,
    MAX_AUTHORITY_READS, replay_authority_question)
from .wiki_authority_definitions import AUTHORITY_REGISTRY, literal_ref, nodes
from .wiki_authority_knowledge import (ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE, ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE, ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE, ACTOR_AUTHORITY_PROFILES, DERIVED_LINEAGE_PROFILES, RELATIVE_GAP_PROFILES, JOURNAL_PROFILES,
    LEGACY_ACTOR_AUTHORITY_PROFILE, AUTHORITY_LESSON_PROFILE, SELECTED_QUESTION_PLACEMENT_PROFILES, ACTOR_WORLD_LAW_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE)
from .wiki_actor_authority_lineage import capture_derived_authority, derive_initial_anchors
from .wiki_authority_profiles import AUTHORITY_SELECTION_PROFILE, WORLD_LAW_PROFILE
from .wiki_actor_authority_uncertainty import AuthorityKnowledgeCompletion, missing_waiver_completion
from .wiki_actor_authority_temporal import TaughtAuthorityPositions
from .wiki_expressions import InvalidExpression
from .wiki_rule_wire import actor_validator
from .wiki_work_budget import charge_nodes


def taught_inventory(lessons, selected, *, include_journal_targets=False, include_world_law=False):
    """Follow taught references in SQL before limits; never query canon's graph."""
    eligible = lessons.filter(format_version=5, snapshot__profile=AUTHORITY_LESSON_PROFILE,
        snapshot__kind="definition_revision", snapshot__definition__registry=AUTHORITY_REGISTRY)
    family = selected.snapshot["definition"]["family"]
    families, references, revisions, retained = {family}, {selected.snapshot["revision"]}, set(), {}
    journal_targets = set()
    while True:
        scope = (Q(snapshot__definition__family__in=sorted(families)) | Q(snapshot__revision__in=sorted(references))
            | Q(snapshot__definition__expression__bindings__target__value__ref__id__in=sorted(revisions | journal_targets)))
        rows = list(eligible.exclude(pk__in=retained).filter(scope).order_by("id")[:513 - len(retained)])
        if not rows:
            break
        if len(rows) + len(retained) > 512:
            raise AuthorityProfileExceeded("The connected taught authority inventory exceeds its 512-lesson profile.")
        for lesson in rows:
            charge_nodes()
            retained[lesson.pk] = lesson
            snapshot, definition = lesson.snapshot, lesson.snapshot["definition"]
            families.add(definition["family"])
            revisions.add(snapshot["revision"])
            if include_journal_targets:
                # These are disclosed identities, not captured bodies. They
                # can nevertheless be exact targets of other taught records.
                targets = {identity for identity in (snapshot.get("lineage", {}).get("supersedes"),
                    definition.get("revision_intent", {}).get("corrects")) if isinstance(identity, str)}
                journal_targets.update(targets)
                references.update(targets)
            metadata = definition["expression"].get("bindings", {})
            for key in ("target", "preferred"):
                if key in metadata:
                    references.add(literal_ref(metadata[key])["id"])
            if "authority" in metadata:
                families.add(literal_ref(metadata["authority"])["id"])
            if include_world_law and "adoption_authority" in metadata:
                families.add(literal_ref(metadata["adoption_authority"])["id"])
                references.add(literal_ref(metadata["adoption_target"])["id"])
    return list(retained.values())


def evaluate_actor_authority(world_id, account_id, request):
    from .wiki_actor_evidence import known_entries_for
    from .wiki_actor_preview import ActorReader, actor_scope, belief_capture_signature, evidence_fingerprint
    with transaction.atomic():
        _scoped_read()
        actor, lessons, selected = actor_scope(world_id, account_id, request, full=True)
        profile = request.get("_actor_profile")
        world_law = profile == ACTOR_WORLD_LAW_PROFILE
        if (profile not in ACTOR_AUTHORITY_PROFILES or selected.format_version != 5
                or selected.snapshot.get("profile") != AUTHORITY_LESSON_PROFILE or "_authority_source_edit" not in request):
            raise CgsError(422, "COMPATIBLE_READER_REQUIRED", "Choose a reviewed authority lesson with its captured reader.")
        belief_signature = belief_capture_signature(actor, request)
        if belief_signature != request.get("_belief_capture", belief_signature):
            raise CgsError(409, "ACTOR_EVIDENCE_CHANGED", "Permitted beliefs changed after capture. Start a new knowledge check.")
        result = {"kind": "actor_result", "version": 2, "context": {"world": str(world_id), "actor": str(actor.pk),
            "learned_by": request["learned_by"], "tick": request["tick"], "evidence_version": ""},
            "revisions": [], "applicability": "undetermined", "computation": "complete", "outcome": None,
            "reasons": [], "effects": [], "coverage": "complete", "outstanding": [], "visible_dependencies": []}
        captured, artifacts, readers, by_revision, authority = [], set(), {}, {}, None
        positions = derived_lineage = journal = journal_proof = None
        entries = {str(actor.pk)}
        try:
            inventory = taught_inventory(lessons, selected, include_journal_targets=profile in DERIVED_LINEAGE_PROFILES,
                include_world_law=world_law)
            candidates = {str(actor.pk), *(ref["id"] for ref in request["bindings"].values())}
            for lesson in inventory:
                candidates.update(lesson.public_refs)
                candidates.update(source["id"] for source in lesson.snapshot["definition"].get("source", []))
            known = known_entries_for(actor, request["learned_by"], candidates, captured_at=request.get("_captured_at"))
            if any(ref["id"] not in known for ref in request["bindings"].values()):
                raise resource_unavailable()
            from .wiki_operational_rules import entry_kinds
            for reference in request["bindings"].values():
                if not WikiEntry.objects.filter(pk=reference["id"], wiki_id=world_id,
                        author_only=False, kind__in=entry_kinds(reference["kind"])).exists():
                    raise resource_unavailable()
            for lesson in inventory:
                public = public_artifact(lesson, known)
                if public.get("kind") != "definition_revision":
                    raise InvalidExpression("Retain the compatible taught authority reader.")
                lineage = public.get("lineage", {})
                if (type(lineage.get("revision")) is not int or lineage["revision"] < 1
                        or set(lineage) != {"revision", "supersedes"}):
                    raise InvalidExpression("This lesson does not disclose compatible revision ordering.")
                captured.append(public)
                artifacts.add(str(lesson.pk))
                entries.update(lesson.public_refs)
                entries.update(source["id"] for source in public["definition"].get("source", []))
                identity = public["revision"]
                record = {"id": identity, "revision": lineage["revision"], "supersedes": lineage["supersedes"],
                    "definition": public["definition"]}
                if identity in by_revision and by_revision[identity]["record"] != record:
                    raise InvalidExpression("The taught copies of this authority revision conflict.")
                by_revision.setdefault(identity, {"record": record, "lessons": []})["lessons"].append(str(lesson.pk))
            definition = by_revision[selected.snapshot["revision"]]["record"]["definition"]
            if world_law != (definition.get("format_version") == 6):
                raise InvalidExpression("Choose the compatible taught reader for this governing law.")
            if profile != LEGACY_ACTOR_AUTHORITY_PROFILE and definition["purpose"] == "instrument":
                raise InvalidExpression("Choose an authority question; an issuing instrument is supporting evidence.")
            roles, bindings = definition["roles"], request["bindings"]
            if set(roles) != set(bindings) or any(bindings[name]["kind"] != kind for name, kind in roles.items()) or request.get("inputs"):
                raise InvalidExpression("Bind every taught authority role with its declared type.")
            # The selected question is exact. Later canon or a different selected
            # lesson cannot replace its body. Other taught revisions resolve refs.
            records = deepcopy([item["record"] for item in by_revision.values()])
            definition = deepcopy(definition)
            # Ordinary observations establish positive members, not complete
            # search coverage. Match the existing actor-pure evidence policy.
            for core in [definition, *(record["definition"] for record in records)]:
                for node in nodes(core["expression"]):
                    if node.get("operator") == "O07":
                        node["bindings"]["coverage"] = {"kind": "const", "value": {
                            "kind": "unknown", "reason": "Independent permitted collection coverage is required."}}
            # Other taught question revisions support explicit target/clause
            # comparisons. Their effective periods never replace this selected
            # question's period or supply occurrence constraints for it.
            placement_records = [record for record in records if record["id"] == selected.snapshot["revision"]
                or record["definition"]["purpose"] == "instrument"] if profile in SELECTED_QUESTION_PLACEMENT_PROFILES else records
            from .wiki_rule_revisions import matches_rule_time
            selected_numeric = [term for term in definition["effective"]["terms"] if term["kind"] != "relative"]
            if not matches_rule_time(selected_numeric, request["tick"]):
                raise AuthorityKnowledgeCompletion({"applicability": "outside", "revisions": [selected.snapshot["revision"]]},
                    {"kind": "actor_authority_outside", "version": 1, "revision": selected.snapshot["revision"]})
            if profile in DERIVED_LINEAGE_PROFILES:
                derived_lineage = derive_initial_anchors(records, {identity: item["lessons"] for identity, item in by_revision.items()})
            missing = []
            for record in records:
                if (record["definition"]["purpose"] == "instrument" and record["supersedes"] and record["supersedes"] not in by_revision
                        and not (derived_lineage is not None and record["supersedes"] in derived_lineage["initial_anchors"])):
                    missing.append(record)
            if missing and profile in (ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE):
                from .wiki_actor_authority_mixed_waiver import derive_mixed_waiver, capture_mixed_waiver
                mixed = derive_mixed_waiver(records, {identity: item["lessons"] for identity, item in by_revision.items()},
                    joint=profile in (ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE), modifiers=profile == ACTOR_MODIFIER_PROFILE)
                if mixed is not None:
                    reader = readers.setdefault(request["tick"], ActorReader(actor, request, known))
                    positions = TaughtAuthorityPositions(actor, request, lessons, captured, artifacts, entries, known)
                    placement = positions.positions(placement_records)
                    timing_evidence = [{"kind": "event_report", "id": identity} for identity in sorted(positions.reports)] + [
                        {"kind": "artifact_observation", "id": identity} for identity in sorted(positions.packets)]
                    completed, abstract = capture_mixed_waiver(definition, bindings, request["tick"], selected.snapshot["revision"],
                        records, by_revision, reader, derived_lineage, mixed, placement, timing_evidence)
                    raise AuthorityKnowledgeCompletion(completed, abstract)
            if missing and profile in (ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE):
                from .wiki_actor_authority_opaque_journal import derive_opaque_journals
                journal = derive_opaque_journals(records, {identity: item["lessons"] for identity, item in by_revision.items()},
                    positions=profile == ACTOR_MODIFIER_PROFILE)
            if missing and journal is None and profile in JOURNAL_PROFILES and derived_lineage["unresolved_corrections"]:
                from .wiki_actor_authority_journal import derive_taught_journal
                from .wiki_actor_authority_multiple_journal import derive_multiple_journal
                from .wiki_actor_authority_linked_journal import derive_linked_journals
                derive = derive_linked_journals if profile in (ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE, ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE) else (
                    derive_multiple_journal if profile == ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE else derive_taught_journal)
                journal = derive(records, {identity: item["lessons"] for identity, item in by_revision.items()})
            if missing and journal is not None:
                references = journal["reference_families"] if journal["kind"] in ("taught_linked_journal_order", "taught_opaque_authority_order") else {
                    hole["id"]: journal["family"] for hole in journal.get("holes", [journal.get("hole")])}
                if any(references.get(row["supersedes"]) != row["definition"]["family"] for row in missing):
                    raise InvalidExpression("The exact journal reader requires complete supporting power lineage.")
            if missing and journal is None:
                relative_gap = any(term["kind"] == "relative" for record in placement_records
                    for term in record["definition"]["effective"]["terms"])
                if relative_gap and profile not in RELATIVE_GAP_PROFILES:
                    raise InvalidExpression("Incomplete relative lineage requires its joint completion reader.")
                reader = readers.setdefault(request["tick"], ActorReader(actor, request, known))
                if relative_gap:
                    from .wiki_actor_authority_relative_gap import capture_relative_gap
                    positions = TaughtAuthorityPositions(actor, request, lessons, captured, artifacts, entries, known)
                    placement = positions.positions(placement_records)
                    timing_evidence = [{"kind": "event_report", "id": identity} for identity in sorted(positions.reports)] + [
                        {"kind": "artifact_observation", "id": identity} for identity in sorted(positions.packets)]
                    completed, abstract = capture_relative_gap(definition, bindings, request["tick"], selected.snapshot["revision"],
                        records, missing, by_revision, reader, derived_lineage, placement, timing_evidence)
                    raise AuthorityKnowledgeCompletion(completed, abstract)
                completed, abstract = missing_waiver_completion(definition, bindings, records, missing, by_revision, reader,
                    **({"derived_lineage": derived_lineage} if derived_lineage is not None else {}))
                raise AuthorityKnowledgeCompletion(completed, abstract)
            frame = {"world": str(world_id), "branch": str(world_id), "source_edit": request["_authority_source_edit"],
                "perspective": {"kind": "canon"}, "time": {"kind": "constraints", "terms": [{"kind": "exact", "tick": request["tick"]}]}}
            authority = {"kind": "canonical_authority_question_snapshot", "version": 6, "profile": AUTHORITY_SELECTION_PROFILE,
                "temporal": False, "definition": deepcopy(definition), "bindings": deepcopy(bindings), "frame": frame,
                "selected_revisions": [selected.snapshot["revision"]], "revisions": deepcopy(records), "reads": []}
            positions = TaughtAuthorityPositions(actor, request, lessons, captured, artifacts, entries, known)
            if world_law:
                selected_record = by_revision[selected.snapshot["revision"]]["record"]
                question_candidates = [row for row in records if row["definition"]["family"] == definition["family"]
                    and row["revision"] <= selected_record["revision"]]
                authority.update(temporal=True, version=7, profile=WORLD_LAW_PROFILE,
                    source_edit=request["_authority_source_edit"], definition_candidates=question_candidates)
                placement_records = [*question_candidates, *(row for row in records if row["definition"]["purpose"] == "instrument")]
            placement = positions.positions(placement_records, world_law=world_law)
            if placement is not None:
                authority.update(temporal=True, positions=placement, source_edit=request["_authority_source_edit"])
            while True:
                try:
                    if journal is not None:
                        from .wiki_actor_authority_journal_capture import evaluate_taught_journal
                        from .wiki_actor_authority_multiple_capture import evaluate_multiple_journal
                        from .wiki_actor_authority_linked_capture import evaluate_linked_journal
                        from .wiki_actor_authority_opaque_capture import evaluate_opaque_journal
                        evaluate = evaluate_opaque_journal if journal["kind"] == "taught_opaque_authority_order" else (
                            evaluate_linked_journal if journal["kind"] == "taught_linked_journal_order" else (
                                evaluate_multiple_journal if journal["kind"] == "taught_multiple_journal_order" else evaluate_taught_journal))
                        computed, unused, journal_proof = evaluate(authority, derived_lineage, journal)
                    else:
                        computed, unused = replay_authority_question(authority,
                            **({"_initial_anchors": derived_lineage["initial_anchors"]} if derived_lineage is not None else {}))
                    break
                except NeedAuthorityRead as pending:
                    if len(authority["reads"]) >= MAX_AUTHORITY_READS:
                        raise AuthorityProfileExceeded("The taught authority question exceeds its 64-field-read profile.")
                    if type(pending.tick) is int:
                        reader = readers.setdefault(pending.tick, ActorReader(actor, {**request, "tick": pending.tick}, known))
                        values, evidence, dependency = reader.read(pending.subject, pending.field, pending.qualifier,
                            **({"member": pending.member} if world_law else {}))
                    else:
                        values, evidence, dependency = positions.read_occurrence(pending)
                    authority["reads"].append({"key": pending.key, "values": values, "evidence": evidence, "dependency": dependency})
            result.update(applicability=computed["applicability"], computation=computed["computation"], outcome=computed["outcome"],
                revisions=[identity for identity in computed["revisions"] if identity in by_revision])
            for diagnostic in computed["reasons"]:
                diagnostic = deepcopy(diagnostic)
                evidence = []
                for item in diagnostic["evidence"]:
                    if item["kind"] == "definition_revision":
                        evidence.extend({"kind": "artifact_observation", "id": identity}
                            for identity in by_revision.get(item["id"], {}).get("lessons", []))
                    elif item["kind"] in ("temporal_snapshot", "temporal_evidence"):
                        evidence.extend({"kind": "artifact_observation", "id": identity} for identity in sorted(artifacts))
                        evidence.extend({"kind": "event_report", "id": identity} for identity in sorted(positions.reports))
                        evidence.extend({"kind": row["kind"], "id": identity} for reader in readers.values()
                            for identity, row in sorted(reader.evidence.items()))
                    else:
                        evidence.append(item)
                diagnostic["evidence"] = list({(item["kind"], item["id"]): item for item in evidence}.values())
                result["reasons"].append(diagnostic)
        except AuthorityKnowledgeCompletion as completion:
            result.update(completion.result)
            authority = completion.capture
        except AuthorityProfileExceeded as error:
            result.update(computation="exhausted", coverage="partial", outcome=None, outstanding=[str(error)])
        except (InvalidExpression, AuthorityContextRequired, ValueError) as error:
            result.update(computation="unsupported", outcome=None, outstanding=[str(error)])
        values, observations, beliefs = {}, set(), set()
        for reader in readers.values():
            entries.update(reader.entries)
            observations.update(reader.observations)
            beliefs.update(reader.beliefs)
            values.update(reader.evidence)
        reports = positions.reports if positions is not None else {}
        if positions is not None:
            values.update(positions.values)
        result["visible_dependencies"] = [{"kind": "artifact_observation", "id": identity} for identity in sorted(artifacts)] + [
            {"kind": row["kind"], "id": identity} for identity, row in sorted(values.items())] + [
            {"kind": "event_report", "id": identity} for identity in sorted(reports)]
        result["visible_dependencies"] = list({(item["kind"], item["id"]): item for item in result["visible_dependencies"]}.values())
        # Canonical proof IDs may hash a private source counter. Actor IDs derive
        # only from the public diagnostic and its permitted evidence instead.
        identities = {}
        for reason in result["reasons"]:
            public_core = {key: reason[key] for key in ("clause", "code", "actual", "expected", "evidence")}
            identities[reason["id"]] = str(uuid5(NAMESPACE_URL, profile + digest_json(public_core)))
        for reason in result["reasons"]:
            reason["id"], reason["parents"] = identities[reason["id"]], [identities[parent] for parent in reason["parents"] if parent in identities]
        if len(result["reasons"]) > 100 or len(result["visible_dependencies"]) > 512 or len(result["revisions"]) > 512:
            result.update(computation="exhausted", outcome=None, reasons=[], revisions=result["revisions"][:512], coverage="partial",
                visible_dependencies=result["visible_dependencies"][:512], outstanding=["The permitted authority evidence projection limit was reached."])
        captured.sort(key=lambda item: item["id"])
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        result["context"]["evidence_version"] = digest_json({"profile": profile,
            "request": public_request, "artifacts": captured, "values": sorted(values.values(), key=lambda item: item["id"]),
            "reports": [reports[identity] for identity in sorted(reports)]})
        actor_validator("ActorResult").validate(result)
        authorization = {"fingerprint_version": 3, "entries": sorted(entries), "artifacts": sorted(artifacts),
            "observations": sorted(observations), "beliefs": sorted(beliefs), "reports": sorted(reports)}
        authorization["fingerprint"] = evidence_fingerprint(actor, authorization)
        if journal is not None and authority is not None:
            from .wiki_actor_authority_journal_capture import capture_taught_journal
            from .wiki_actor_authority_multiple_capture import capture_multiple_journal
            from .wiki_actor_authority_linked_capture import capture_linked_journal
            from .wiki_actor_authority_opaque_capture import capture_opaque_journal
            capture = capture_opaque_journal if journal["kind"] == "taught_opaque_authority_order" else (
                capture_linked_journal if journal["kind"] == "taught_linked_journal_order" else (
                    capture_multiple_journal if journal["kind"] == "taught_multiple_journal_order" else capture_taught_journal))
            private_authority = capture(authority, derived_lineage, journal, journal_proof)
        else:
            private_authority = capture_derived_authority(authority, derived_lineage) if derived_lineage is not None and authority and (
                authority.get("kind") == "canonical_authority_question_snapshot") else authority
        return {"public": result, "authorization": authorization, "capture": {"profile": profile,
            "artifacts": captured, "values": sorted(values.values(), key=lambda item: item["id"]),
            "authority": private_authority,
            "reports": [reports[identity] for identity in sorted(reports)],
            "_audit": {"source_edit": request["_authority_source_edit"]}}}
