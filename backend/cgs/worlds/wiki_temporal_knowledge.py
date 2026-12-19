"""Explicit state conclusions from retained temporal inputs, not inferred rules.

Author adapters authorize the saved evaluation and reviewed disclosure before
saving. Actor consumers receive the public packet only, never this canon plan.
"""

from copy import deepcopy
from functools import wraps
import json

from django.db.models import F, Func, JSONField
from django.db.models.functions import JSONObject

from .services import digest_json
from .wiki_schema import MAX_CLOCK
from .wiki_temporal import SOLVER_PROFILE, SharedPlacement, UpperBound
from .wiki_temporal_expressions import EXPRESSION_PROFILE, MAX_READS, _atom
from .wiki_temporal_query import CanonicalReadPlan, TemporalReadKey, _point
from .wiki_temporal_reads import QUERY
from .wiki_work_budget import charge_nodes


TEMPORAL_LESSON_PROFILE = "cgs.captured-temporal-state-lesson.v1"
ACTOR_TEMPORAL_PROFILE = "actor-temporal-v2.5"


def _bounded_review(function):
    @wraps(function)
    def checked(*args, **kwargs):
        from cgs.api import CgsError
        from .wiki_temporal import TemporalProfileExceeded
        from .wiki_temporal_work import profile_error
        from .wiki_work_budget import WorkBudgetExceeded
        try:
            return function(*args, **kwargs)
        except TemporalProfileExceeded as error:
            raise profile_error(error) from error
        except WorkBudgetExceeded as error:
            raise CgsError(503, "TEMPORAL_DISCLOSURE_UNFINISHED",
                           f"The disclosure exceeded its shared {error.boundary} budget; no lesson was supplied.") from error
    return checked


class CapturedTemporalQuestions(Func):
    """Transfer only author selection metadata, never complete private plans."""
    output_field = JSONField()

    def as_sql(self, compiler, connection, **extra_context):
        source, parameters = compiler.compile(self.source_expressions[0])
        return f"""(SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'id', saved->'id', 'kind', saved->'kind', 'version', saved->'version', 'profile', saved->'profile',
            'reads', (SELECT COALESCE(jsonb_agg(jsonb_build_object('key', input->'key', 'type', input->'type',
                'snapshot', jsonb_build_object('slot', input->'snapshot'->'slot',
                    'query', input->'snapshot'->'query', 'captures', '[]'::jsonb))), '[]'::jsonb)
                FROM jsonb_array_elements(saved->'reads') AS input),
            'positions', jsonb_build_array(jsonb_build_object('events', (
                SELECT COALESCE(jsonb_agg(event), '[]'::jsonb) FROM (
                    SELECT DISTINCT jsonb_build_object('id', occurrence->'id', 'name', occurrence->'name') AS event
                    FROM jsonb_path_query(saved, '$.positions[*].events[*]') AS occurrence) AS captured_events))))), '[]'::jsonb)
            FROM jsonb_array_elements({source}) AS saved
            WHERE saved->>'kind' = 'canonical_temporal_expression_snapshot'
              AND saved->>'version' = '1' AND saved->>'profile' = 'cgs.shared-temporal-expression.v1')""", parameters


def _check(snapshot):
    if (snapshot.get("kind") != "canonical_temporal_expression_snapshot" or snapshot.get("version") != 1
            or snapshot.get("profile") != EXPRESSION_PROFILE or not 0 < len(snapshot.get("reads", [])) <= MAX_READS):
        raise ValueError("Select a saved temporal assessment with compatible captured state inputs.")


def question_id(read):
    return digest_json({key: read[key] for key in ("key", "type")})


def _inventories(snapshot):
    for read in snapshot["reads"]:
        yield from read["snapshot"]["captures"]


def _events(snapshot):
    result = {}
    for inventory in [*snapshot["positions"], *_inventories(snapshot)]:
        for event in inventory.get("events", []):
            charge_nodes()
            # Position captures omit private provenance, but share identity and
            # the captured name. A current mutable event is never consulted.
            identity, name = event["id"], event["name"]
            if identity in result and result[identity] != name:
                raise ValueError("Retain one captured occurrence name per source.")
            result[identity] = name
    return result


def captured_questions(snapshot):
    _check(snapshot)
    events = _events(snapshot)
    questions = []
    for read in snapshot["reads"]:
        charge_nodes()
        captured = read["snapshot"]
        query, slot = captured["query"], captured["slot"]
        if query["kind"] != "occurrence" or query.get("step_id"):
            continue
        if query["id"] not in events:
            raise ValueError("Retain the assessed occurrence identity and name.")
        subject = json.loads(read["key"])[0]
        questions.append({"id": question_id(read), "subject": deepcopy(subject),
            "field": slot["field"], "qualifier_id": slot["qualifier_id"], "member_value": deepcopy(slot["member_value"]),
            "query": {**query, "name": events[query["id"]]}})
    return questions


def _plan(snapshot):
    plan = CanonicalReadPlan(read["snapshot"] for read in snapshot["reads"])
    if (plan.world, plan.source_edit) != (snapshot["frame"]["world"], snapshot["source_edit"]):
        raise ValueError("Retain the saved assessment's exact canonical source.")
    points, terms = set(plan.graph.points), {}
    def merge(term):
        refs = terms.setdefault((term.left, term.right, term.upper), set())
        refs.update(term.evidence)
    for term in plan.graph.constraints:
        merge(term)
    for position in snapshot["positions"]:
        data = position["graph"]
        if data["solver"] != SOLVER_PROFILE or data["clock"] != {"minimum": 0, "maximum": MAX_CLOCK}:
            raise ValueError("Retain the compatible captured clock and placement provider.")
        point = _point(position["query"])
        alias = lambda identity: point if identity == QUERY else identity
        points.update(alias(identity) for identity in data["points"])
        for term in data["constraints"]:
            merge(UpperBound(alias(term["left"]), alias(term["right"]), term["upper"], tuple(term["evidence"])))
    plan.graph = SharedPlacement(points, [UpperBound(*key, tuple(sorted(refs))) for key, refs in sorted(terms.items())])
    return plan


def assessed_input(snapshot, selection):
    """Pure replay of one actually captured question across the whole graph."""
    questions = {row["id"]: row for row in captured_questions(snapshot)}
    if selection not in questions:
        raise ValueError("Choose an occurrence state question actually captured by this saved assessment.")
    read = next(row for row in snapshot["reads"] if question_id(row) == selection)
    if len(read["type"]) != 2 or read["type"][0] not in ("quantity", "ref", "boolean", "text"):
        raise ValueError("This assessed value needs its compatible typed disclosure provider.")
    plan = _plan(snapshot)
    result = plan.evaluate(lambda view: view.read(TemporalReadKey.from_snapshot(read["snapshot"])))
    state = ("conditional_conflict" if result.state == "undetermined" and
             any(row.value.state == "conflict" for row in result.alternatives) else result.state)
    return {**questions[selection], "state": state,
            "value": _atom(json.loads(result.value_json), read["type"]) if state == "value" else None}


def captured_support(snapshot):
    """Author review catalog; no support is selected by default."""
    _check(snapshot)
    orders, coverages = {}, {}
    for inventory in _inventories(snapshot):
        for key, rows in (("orders", orders), ("coverages", coverages)):
            for row in inventory.get(key, []):
                charge_nodes()
                if row.get("active", False) and not (row.get("from_step_id") or row.get("through_step_id")):
                    if row["id"] in rows and rows[row["id"]] != row:
                        raise ValueError("Retain one captured supporting record per source.")
                    rows[row["id"]] = deepcopy(row)
    return {"orders": orders, "coverages": coverages, "events": _events(snapshot)}


def temporal_disclosure(snapshot, selection, *, order_ids=(), coverage_ids=()):
    """The returned packet contains exactly the reviewed conclusion/support."""
    selections = {}
    for name, values in (("orders", order_ids), ("coverages", coverage_ids)):
        if not isinstance(values, (tuple, list)) or len(values) > 32 or len(set(values)) != len(values):
            raise ValueError("Choose at most 32 distinct explicitly disclosed supporting records of each kind.")
        selections[name] = set(values)
    support = captured_support(snapshot)
    if any(not values <= support[name].keys() for name, values in selections.items()):
        raise ValueError("Disclose only supporting records retained by the saved assessment.")
    public = {"kind": "temporal_assessment", "profile": TEMPORAL_LESSON_PROFILE,
              "assessment": assessed_input(snapshot, selection), "orders": [], "coverages": [], "occurrences": []}
    public["assessment"].pop("id")
    identities = {public["assessment"]["query"]["id"]}
    for name, selected in selections.items():
        for identity in sorted(selected):
            row = support[name][identity]
            public[name].append({key: deepcopy(value) for key, value in row.items()
                                 if key not in ("source_edit", "supersedes_id", "order_id", "coverage_id")})
            identities.update(value for key, value in row.items() if key in
                ("before_id", "after_id", "from_event_id", "through_event_id") and value)
    public["occurrences"] = [{"id": identity, "name": support["events"][identity]} for identity in sorted(identities)]
    return public


def support_options(snapshot):
    """Author-only catalog, kept separate from the digested public disclosure."""
    support = captured_support(snapshot)
    result = {name: [{key: deepcopy(value) for key, value in rows[identity].items()
                if key not in ("source_edit", "supersedes_id", "order_id", "coverage_id")}
            for identity in sorted(rows)] for name, rows in (("orders", support["orders"]), ("coverages", support["coverages"]))}
    result["occurrences"] = [{"id": identity, "name": name} for identity, name in sorted(support["events"].items())]
    return result


def _saved_capture(wiki, evaluation_id, snapshot_id):
    from cgs.api import resource_unavailable
    from .models import WikiRuleEvaluation
    evaluation = WikiRuleEvaluation.objects.filter(pk=evaluation_id, subject__wiki=wiki,
        occurrence__wiki=wiki, tick__isnull=True).first()
    if evaluation is None:
        raise resource_unavailable()
    if evaluation.result.get("computation") != "complete":
        raise ValueError("An unfinished computation cannot supply a captured state conclusion.")
    selected = [row for row in evaluation.snapshots if row.get("id") == str(snapshot_id)]
    if len(selected) != 1:
        raise resource_unavailable()
    snapshot = selected[0]
    _check(snapshot)
    if (snapshot["frame"]["world"] != str(wiki.pk) or snapshot["source_edit"] != evaluation.source_edit
            or snapshot["frame"]["perspective"] != {"kind": "canon"}):
        raise ValueError("Retain the saved check's complete canonical capture.")
    return evaluation, snapshot


def _disclosure_refs(public):
    from .wiki_schema import FIELDS
    assessment = public["assessment"]
    refs = {assessment["subject"]["id"]}
    if assessment["qualifier_id"]:
        refs.add(assessment["qualifier_id"])
    if assessment["value"] and assessment["value"]["kind"] == "ref":
        refs.add(assessment["value"]["ref"]["id"])
    if assessment["member_value"] is not None and FIELDS[assessment["field"]].value_kind == "reference":
        refs.add(assessment["member_value"])
    for row in [*public["orders"], *public["coverages"]]:
        refs.add(row["source_id"])
        if "entry_id" in row:
            refs.add(row["entry_id"])
            if row["qualifier_id"]:
                refs.add(row["qualifier_id"])
            if row["member_value"] is not None and FIELDS[row["field"]].value_kind == "reference":
                refs.add(row["member_value"])
    return sorted(refs)


def capture_saved_disclosure(wiki, evaluation_id, snapshot_id, selection, *, order_ids=(), coverage_ids=()):
    from cgs.api import resource_unavailable
    from .models import WikiEntry
    evaluation, snapshot = _saved_capture(wiki, evaluation_id, snapshot_id)
    public = temporal_disclosure(snapshot, selection, order_ids=order_ids, coverage_ids=coverage_ids)
    refs = _disclosure_refs(public)
    if WikiEntry.objects.filter(wiki=wiki, pk__in=refs).count() != len(refs):
        raise resource_unavailable()
    protected = WikiEntry.objects.filter(wiki=wiki, pk__in=refs, author_only=True).exists()
    audit = {"evaluation": str(evaluation.pk), "snapshot": snapshot["id"], "question": selection,
             "source_edit": snapshot["source_edit"]}
    return evaluation, public, refs, audit, protected, snapshot


@_bounded_review
def preview_temporal_disclosure(world_id, account_id, evaluation_id, snapshot_id, selection, *, order_ids=(), coverage_ids=()):
    from django.db import transaction
    from .drafts import _scoped_read
    from .models import WikiWorld
    from .wiki import wiki_access, reject
    from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.get(pk=world_id)
            try:
                _, public, _, _, protected, snapshot = capture_saved_disclosure(wiki, evaluation_id, snapshot_id, selection,
                    order_ids=order_ids, coverage_ids=coverage_ids)
            except ValueError as error:
                reject("UNSUPPORTED_TEMPORAL_DISCLOSURE", str(error))
            result = {"kind": "temporal_assessment_disclosure", "version": 1, "source_edit": wiki.edit_counter,
                      "disclosure": public, "digest": digest_json(public), "requires_author_only": protected,
                      "support_options": support_options(snapshot)}
            from .wiki_rule_wire import actor_validator
            actor_validator("TemporalAssessmentDisclosure").validate(result)
            retain_output(result)
            return result


@_bounded_review
def list_temporal_disclosures(world_id, account_id, subject_id, offset=0):
    from django.db import transaction
    from .drafts import _scoped_read
    from .models import WikiRuleEvaluation, WikiWorld
    from .wiki import entry_for, wiki_access
    from .wiki_operational_rules import check_status
    from .wiki_work_budget import WorkBudget, profile, retain_output, work_budget
    with transaction.atomic():
        _scoped_read()
        with work_budget(WorkBudget(profile())):
            wiki_access(world_id, account_id)
            wiki = WikiWorld.objects.get(pk=world_id)
            subject = entry_for(wiki, subject_id)
            rows = list(WikiRuleEvaluation.objects.filter(subject=subject, occurrence__wiki=wiki, tick__isnull=True)
                .annotate(_questions=CapturedTemporalQuestions("snapshots"), _summary=JSONObject(
                    computation=F("result__computation"), applicability=F("result__applicability"), outcome=F("result__outcome")))
                .order_by("-source_edit", "id").values("id", "source_edit", "_summary", "_questions")[offset:offset + 21])
            assessments = []
            for row in rows[:20]:
                snapshots = []
                retain_output(row)
                for snapshot in row["_questions"]:
                    charge_nodes()
                    try:
                        questions = captured_questions(snapshot)
                    except ValueError:
                        continue
                    snapshots.append({"id": snapshot["id"], "questions": questions})
                assessments.append({"id": str(row["id"]), "source_edit": row["source_edit"], "status": check_status(row["_summary"]), "snapshots": snapshots})
            result = {"assessments": assessments, "more": len(rows) > 20, "next_offset": offset + min(20, len(rows))}
            retain_output(result)
            return result


def prepare_temporal_lesson(wiki, observer, command):
    from cgs.api import CgsError, resource_unavailable
    from .models import WikiArtifactObservation
    from .wiki import reject
    try:
        evaluation, public, refs, audit, protected, _ = capture_saved_disclosure(wiki, command["source_id"],
            command["temporal_snapshot_id"], command["temporal_question_id"],
            order_ids=command["disclosed_order_ids"], coverage_ids=command["disclosed_coverage_ids"])
    except ValueError as error:
        reject("UNSUPPORTED_TEMPORAL_DISCLOSURE", str(error))
    if digest_json(public) != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "The selected temporal disclosure changed. Review it again before saving.")
    if protected and not command["author_only"]:
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "Mark this lesson author only to include its protected disclosed identities.")
    if command.get("supersedes"):
        previous = WikiArtifactObservation.objects.filter(pk=command["supersedes"], observer=observer,
            format_version=4, snapshot__kind="temporal_assessment", snapshot__assessment__subject__id=public["assessment"]["subject"]["id"],
            snapshot__assessment__field=public["assessment"]["field"], snapshot__assessment__qualifier_id=public["assessment"]["qualifier_id"],
            snapshot__assessment__member_value=public["assessment"]["member_value"],
            snapshot__assessment__query__kind=public["assessment"]["query"]["kind"],
            snapshot__assessment__query__id=public["assessment"]["query"]["id"]).first()
        if previous is None:
            raise resource_unavailable()
        if previous.author_only and not command["author_only"]:
            reject("PRIVATE_KNOWLEDGE_REFERENCE", "A public lesson cannot expose a protected earlier lesson.")
        if previous.learned_at > command["learned_at"]:
            reject("INVALID_KNOWLEDGE_ORDER", "A replacement assessment cannot be learned before its predecessor.")
        public["supersedes"] = str(previous.pk)
    return evaluation, {**public, "_audit": audit}, refs
