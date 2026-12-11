from django.core.files.storage import default_storage
from django.http import FileResponse
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from cgs.api import CgsError, CgsView, parse_id, resource_unavailable
from cgs.performance import record, stage

from .wiki_maps import read_map_image, stage_map_image
from .wiki_reads import read_wiki, read_wiki_home, search_wiki
from .wiki import wiki_access
from .wiki_read_contract import (POSITION_KNOWLEDGE_HEADER, project_artifact_knowledge,
                                project_wiki_read, require_compatible_reader)
from .wiki_rule_revisions import read_rule_revision
from .wiki_schema import (PreviewResultQuery, ResponsePreviewInput, SelectedGrantRepairInput, SelectedGrantRepairQuery,
    WikiAuthorQuery, WikiLocationQuery, WikiRetentionRepairInput, WikiRetentionRepairQuery, WikiSearchQuery, WikiWriteInput)
from .wiki_discovery import read_event_discovery, read_rule_review
from .wiki_schema import DiscoveryPageQuery
from .wiki_writes import save_wiki_change
from .wiki_preview_work import cancel_repair_preview, preview_result, read_repair_preview_by_request, resume_preview, start_preview


def _preview_reply(result):
    return Response(result, status=202 if result.get("kind") in ("work_status", "actor_work") else 200)


def _author_query(request):
    query = WikiAuthorQuery(data=request.query_params.dict())
    query.is_valid(raise_exception=True)


def _preview_key(request):
    value = request.headers.get("Idempotency-Key")
    return parse_id(value, "Idempotency-Key") if value is not None else None


class WikiView(CgsView):
    def get(self, request, world_id, entry_id=None, timeline=False):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        query = WikiLocationQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(project_wiki_read(read_wiki(
            world_id, request.user.pk, query.validated_data["at"],
            observer_id=query.validated_data.get("view_as"),
            entry_id=parse_id(entry_id, "entry_id") if entry_id is not None else None,
            timeline=timeline,
        ), supports_positions=request.headers.get(POSITION_KNOWLEDGE_HEADER) == "1"))


class WikiHistoryEvidenceView(CgsView):
    def get(self, request, world_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        from .wiki_schema import HistoryEvidenceQuery
        from .wiki_history_authoring import read_history_evidence
        form = HistoryEvidenceQuery(data=request.query_params.dict())
        form.is_valid(raise_exception=True)
        return Response(read_history_evidence(world_id, request.user.pk, **form.validated_data))


class WikiStateAssessmentView(CgsView):
    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 4096:
            raise CgsError(413, "ASSESSMENT_TOO_LARGE", "Choose at most eight explicit state questions.")
        from .wiki_schema import StateAssessmentInput
        form = StateAssessmentInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        return _preview_reply(start_preview(parse_id(world_id, "world_id"), request.user.pk,
            "preview_rule", data, data["source_edit"], _preview_key(request)))


class WikiPositionLessonDisclosureView(CgsView):
    def post(self, request, world_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        from .wiki_schema import PositionLessonDisclosureInput
        from .wiki_position_knowledge import review_position_lesson
        form = PositionLessonDisclosureInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(review_position_lesson(world_id, request.user.pk, **form.validated_data))


class WikiActorPositionLessonView(CgsView):
    def get(self, request, world_id, actor_id, lesson_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        from .wiki_schema import ActorPositionLessonQuery
        from .wiki_position_knowledge import check_position_lesson
        form = ActorPositionLessonQuery(data=request.query_params.dict())
        form.is_valid(raise_exception=True)
        return Response(check_position_lesson(world_id, request.user.pk,
            parse_id(actor_id, "actor_id"), parse_id(lesson_id, "lesson_id"), **form.validated_data))


class WikiGrantTemporalProofView(CgsView):
    def get(self, request, world_id, proof_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        from .wiki_temporal_grants import read_grant_proof
        return Response(read_grant_proof(world_id, request.user.pk, parse_id(proof_id, "proof_id")))


class WikiSearchView(CgsView):
    def get(self, request, world_id):
        query = WikiSearchQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(search_wiki(
            parse_id(world_id, "world_id"), request.user.pk, query.validated_data["q"],
        ))


class WikiHomeView(CgsView):
    def get(self, request, world_id):
        _author_query(request)
        return Response(read_wiki_home(parse_id(world_id, "world_id"), request.user.pk))


class WikiChangeView(CgsView):
    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 256 * 1024:
            raise CgsError(413, "CHANGE_TOO_LARGE", "The Wiki change exceeds 256 KiB.")
        request_key = parse_id(request.headers.get("Idempotency-Key"), "Idempotency-Key")
        try:
            payload = request.data
        except RecursionError as error:
            raise CgsError(422, "VALIDATION_FAILED", "The Wiki change is nested too deeply.") from error
        from .wiki_rule_wire import within_rule_shape_limits
        if not within_rule_shape_limits(payload):
            raise CgsError(422, "VALIDATION_FAILED", "The Wiki change exceeds the supported nesting or element limit.")
        with stage("validate_request"):
            form = WikiWriteInput(data=payload)
            form.is_valid(raise_exception=True)
        record(operation=form.validated_data["command"]["op"])
        result = save_wiki_change(
            parse_id(world_id, "world_id"), request.user.pk, request_key, form.validated_data,
        )
        if pending := result.get("pending"):
            record(work_id=pending["id"])
        return Response(result, status=202 if "pending" in result else 200)


class WikiRuleWorkView(CgsView):
    def get(self, request, world_id, work_id):
        _author_query(request)
        from .wiki_pending_saves import read_rule_work
        return Response(read_rule_work(parse_id(world_id, "world_id"), request.user.pk, parse_id(work_id, "work_id")))


class WikiPreviewResultView(CgsView):
    def get(self, request, world_id, work_id):
        query = PreviewResultQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return _preview_reply(preview_result(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(work_id, "work_id"), **query.validated_data,
            repair_reader_version=2 if request.headers.get("X-CGS-Retention-Repair-Version") == "2" else 1))

    def post(self, request, world_id, work_id):
        _author_query(request)
        if len(request._request.body) > 256 * 1024 or request.data not in ({}, None):
            raise CgsError(422, "VALIDATION_FAILED", "Continue the captured preview without new inputs.")
        return _preview_reply(resume_preview(parse_id(world_id, "world_id"), request.user.pk, parse_id(work_id, "work_id"),
            repair_reader_version=2 if request.headers.get("X-CGS-Retention-Repair-Version") == "2" else 1))

    def delete(self, request, world_id, work_id):
        _author_query(request)
        cancel_repair_preview(parse_id(world_id, "world_id"), request.user.pk, parse_id(work_id, "work_id"))
        return Response(status=204)


class WikiWorkingHistoryView(CgsView):
    def get(self, request, world_id, capture_id):
        from .wiki_temporal_frames import read_working_frame_evidence
        from .wiki_schema import WorkingHistoryQuery
        query = WorkingHistoryQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_working_frame_evidence(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(capture_id, "capture_id"), **query.validated_data))


class WikiAuthorityEvidenceView(CgsView):
    def get(self, request, world_id, work_id=None, request_key=None, evaluation_id=None):
        from .wiki_authority_evidence import read_authority_preview_evidence, read_authority_preview_key, read_authority_finding_evidence
        from .wiki_schema import AuthorityEvidenceQuery
        query = AuthorityEvidenceQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        if evaluation_id is not None:
            world_id = parse_id(world_id, "world_id")
            wiki_access(world_id, request.user.pk)
            require_compatible_reader(request)
            return Response(read_authority_finding_evidence(world_id, request.user.pk, parse_id(evaluation_id, "evaluation_id"), **query.validated_data))
        reader = read_authority_preview_key if request_key is not None else read_authority_preview_evidence
        return _preview_reply(reader(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(request_key, "request_key") if request_key is not None else parse_id(work_id, "work_id"), **query.validated_data))


class WikiAuthorityCatalogView(CgsView):
    def get(self, request, world_id, family_id=None):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        from .wiki_authority_catalog import read_authority_catalog, read_authority_revision_history
        from .wiki_schema import AuthorityCatalogQuery, AuthorityRevisionHistoryQuery
        form = (AuthorityRevisionHistoryQuery if family_id is not None else AuthorityCatalogQuery)(data=request.query_params.dict())
        form.is_valid(raise_exception=True)
        if family_id is not None:
            return Response(read_authority_revision_history(world_id, request.user.pk, parse_id(family_id, "family_id"), **form.validated_data))
        return Response(read_authority_catalog(world_id, request.user.pk, **form.validated_data))


class WikiResponseTemporalHistoryView(CgsView):
    def get(self, request, world_id, capture_id, published=False):
        from .wiki_temporal_responses import read_response_history_evidence
        from .wiki_schema import WorkingHistoryQuery
        query = WorkingHistoryQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_response_history_evidence(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(capture_id, "capture_id"), published=published, **query.validated_data))


class WikiResponsePreviewKeyView(CgsView):
    def get(self, request, world_id, request_key):
        _author_query(request)
        from .wiki_preview_work import response_preview_by_key
        return _preview_reply(response_preview_by_key(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(request_key, "request_key")))


class WikiArtifactKnowledgeView(CgsView):
    def get(self, request, world_id, entry_id):
        from .wiki_schema import ArtifactKnowledgeQuery
        from .wiki_reads import read_artifact_knowledge
        query = ArtifactKnowledgeQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        result = read_artifact_knowledge(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(entry_id, "entry_id"), **query.validated_data)
        if "lessons" in result:
            result["lessons"] = project_artifact_knowledge(
                result["lessons"], supports_positions=request.headers.get(POSITION_KNOWLEDGE_HEADER) == "1",
            )
        return Response(result)


class WikiGrantDisclosureView(CgsView):
    parser_classes = [JSONParser]

    def get(self, request, world_id):
        from .wiki_schema import GrantDisclosureQuery
        from .wiki_grant_knowledge import list_grants_for_disclosure
        if "temporal_subject" in request.query_params:
            from .wiki_schema import TemporalDisclosureQuery
            from .wiki_temporal_knowledge import list_temporal_disclosures
            form = TemporalDisclosureQuery(data=request.query_params.dict())
            form.is_valid(raise_exception=True)
            return Response(list_temporal_disclosures(parse_id(world_id, "world_id"), request.user.pk,
                form.validated_data["temporal_subject"], form.validated_data["offset"]))
        if "subject" in request.query_params:
            from .wiki_schema import PropertyDisclosureQuery
            from .wiki_property_knowledge import list_property_readings
            form = PropertyDisclosureQuery(data=request.query_params.dict())
            form.is_valid(raise_exception=True)
            return Response(list_property_readings(parse_id(world_id, "world_id"), request.user.pk,
                form.validated_data["subject"], form.validated_data["offset"]))
        form = GrantDisclosureQuery(data=request.query_params.dict())
        form.is_valid(raise_exception=True)
        return Response(list_grants_for_disclosure(parse_id(world_id, "world_id"), request.user.pk,
            form.validated_data["holder"], form.validated_data["offset"]))

    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 4096:
            raise CgsError(413, "DISCLOSURE_TOO_LARGE", "Choose one bounded artifact disclosure.")
        if request.data.get("kind") == "authority_definition":
            from .wiki_schema import AuthorityDisclosureInput
            from .wiki_authority_knowledge import preview_authority_disclosure
            form = AuthorityDisclosureInput(data=request.data)
            form.is_valid(raise_exception=True)
            return Response(preview_authority_disclosure(parse_id(world_id, "world_id"), request.user.pk,
                form.validated_data["revision"]))
        if request.data.get("kind") == "temporal_assessment":
            from .wiki_schema import TemporalDisclosureInput
            from .wiki_temporal_knowledge import preview_temporal_disclosure
            form = TemporalDisclosureInput(data=request.data)
            form.is_valid(raise_exception=True)
            data = form.validated_data
            return Response(preview_temporal_disclosure(parse_id(world_id, "world_id"), request.user.pk,
                data["evaluation"], data["snapshot"], data["question"], order_ids=data["order_ids"], coverage_ids=data["coverage_ids"]))
        if request.data.get("kind") == "effective_property_assessment":
            from .wiki_schema import EffectivePropertyDisclosureInput
            from .wiki_effective_property import preview_effective_property_disclosure
            form = EffectivePropertyDisclosureInput(data=request.data)
            form.is_valid(raise_exception=True)
            data = form.validated_data
            return Response(preview_effective_property_disclosure(parse_id(world_id, "world_id"), request.user.pk,
                data["subject_id"], data["property_id"], data["tick"], data["expected_edit"]))
        if request.data.get("kind") == "property_reading":
            from .wiki_schema import PropertyDisclosureInput
            from .wiki_property_knowledge import preview_property_reading
            form = PropertyDisclosureInput(data=request.data)
            form.is_valid(raise_exception=True)
            return Response(preview_property_reading(parse_id(world_id, "world_id"), request.user.pk,
                form.validated_data["property_value"], form.validated_data["tick"]))
        from .wiki_schema import GrantDisclosureInput
        from .wiki_grant_knowledge import preview_grant_disclosure
        form = GrantDisclosureInput(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(preview_grant_disclosure(parse_id(world_id, "world_id"), request.user.pk,
            form.validated_data["grant"], form.validated_data["tick"]))


class WikiActorPreviewView(CgsView):
    parser_classes = [JSONParser]

    def get(self, request, world_id):
        from .wiki_preview_work import actor_reason_page
        from .wiki_schema import ActorReasonQuery
        query = ActorReasonQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        result = actor_reason_page(parse_id(world_id, "world_id"), request.user.pk, **query.validated_data)
        return Response(result, headers={"Cache-Control": "private, no-store"})

    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 256 * 1024:
            raise CgsError(413, "PREVIEW_TOO_LARGE", "The preview exceeds 256 KiB.")
        try:
            payload = request.data
        except RecursionError as exc:
            raise CgsError(422, "VALIDATION_FAILED", "The preview is nested too deeply.") from exc
        from .wiki_preview_work import start_actor_preview
        return _preview_reply(start_actor_preview(parse_id(world_id, "world_id"), request.user.pk, payload, _preview_key(request)))


class WikiRulePreviewView(CgsView):
    parser_classes = [JSONParser]

    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 256 * 1024:
            raise CgsError(413, "PREVIEW_TOO_LARGE", "The preview exceeds 256 KiB.")
        try:
            payload = request.data
        except RecursionError as exc:
            raise CgsError(422, "VALIDATION_FAILED", "The preview is nested too deeply.") from exc
        from .wiki_rule_wire import within_rule_shape_limits, rule_validator
        world_id = parse_id(world_id, "world_id")
        if not within_rule_shape_limits(payload) or not rule_validator("Preview").is_valid(payload):
            raise CgsError(422, "VALIDATION_FAILED", "Provide a valid version 1 rule preview.")
        if payload["frame"]["world"] != str(world_id):
            raise CgsError(422, "VALIDATION_FAILED", "The preview must use this Wiki's world.")
        return _preview_reply(start_preview(world_id, request.user.pk, "preview_rule", payload,
            payload["frame"]["source_edit"], _preview_key(request)))


class WikiResponseHistoryView(CgsView):
    def get(self, request, world_id, entry_id):
        from .wiki_schema import WikiHistoryPageQuery
        from .wiki_rule_history import read_response_history
        query = WikiHistoryPageQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_response_history(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(entry_id, "entry_id"), **query.validated_data))


class WikiGrantHistoryView(CgsView):
    def get(self, request, world_id, grant_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        from .wiki_schema import WikiGrantHistoryQuery
        from .wiki_rule_history import read_grant_history
        query = WikiGrantHistoryQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_grant_history(world_id, request.user.pk,
            parse_id(grant_id, "grant_id"), **query.validated_data))


class WikiOperationalHistoryView(CgsView):
    def get(self, request, world_id, entry_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        from .wiki_schema import WikiHistoryPageQuery
        from .wiki_rule_history import read_operational_history
        query = WikiHistoryPageQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_operational_history(world_id, request.user.pk,
            parse_id(entry_id, "entry_id"), **query.validated_data))


class WikiGrantRepairView(CgsView):
    query_form = SelectedGrantRepairQuery
    input_form = SelectedGrantRepairInput

    def _preview_request(self, evaluation_id, options):
        payload = {"evaluation_id": str(parse_id(evaluation_id, "evaluation_id")), "expected_edit": options["base_edit"],
            "start": options["from_tick"], "keep_access": options["keep_access"]}
        payload.update({key: options[key] for key in ("operational_goals", "route_page", "proposed_ratings", "allowed_ratings") if key in options})
        return payload

    def get(self, request, world_id, evaluation_id):
        query = self.query_form(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return _preview_reply(read_repair_preview_by_request(parse_id(world_id, "world_id"), request.user.pk,
            self._preview_request(evaluation_id, query.validated_data), _preview_key(request)))

    def post(self, request, world_id, evaluation_id):
        _author_query(request)
        form = self.input_form(data=request.data)
        form.is_valid(raise_exception=True)
        options = form.validated_data
        return _preview_reply(start_preview(parse_id(world_id, "world_id"), request.user.pk, "preview_repair_ranges",
            self._preview_request(evaluation_id, options), options["base_edit"], _preview_key(request)))


class WikiRetentionRepairHistoryView(CgsView):
    def get(self, request, world_id, grant_id):
        from .wiki_schema import WikiRetentionRepairHistoryQuery
        from .wiki_retention_repair_history import read_repair_history
        query = WikiRetentionRepairHistoryQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_repair_history(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(grant_id, "grant_id"), **query.validated_data))


class WikiRetentionRepairView(WikiGrantRepairView):
    query_form = WikiRetentionRepairQuery
    input_form = WikiRetentionRepairInput

    def _preview_request(self, evaluation_id, options):
        payload = super()._preview_request(evaluation_id, options)
        payload.update(assessment_kind="retention", goal=options["goal"])
        if options["repair_version"] == 2:
            payload["repair_version"] = 2
        return payload


class WikiResponsePreviewView(CgsView):
    def post(self, request, world_id):
        _author_query(request)
        if len(request._request.body) > 256 * 1024:
            raise CgsError(413, "REQUEST_TOO_LARGE", "Use a smaller response preview.")
        from .wiki_rule_wire import within_rule_shape_limits
        try:
            payload = request.data
        except RecursionError as error:
            raise CgsError(422, "VALIDATION_FAILED", "The preview is nested too deeply.") from error
        if not within_rule_shape_limits(payload):
            raise CgsError(422, "VALIDATION_FAILED", "The preview exceeds its supported shape.")
        values = ResponsePreviewInput(data=payload)
        values.is_valid(raise_exception=True)
        return _preview_reply(start_preview(parse_id(world_id, "world_id"), request.user.pk, "preview_response",
            values.validated_data, values.validated_data["expected_edit"], _preview_key(request)))


class WikiEventDiscoveryView(CgsView):
    def get(self, request, world_id, event_id):
        query = DiscoveryPageQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_event_discovery(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(event_id, "event_id"), **query.validated_data))


class WikiOperationalRepairPreviewView(CgsView):
    def post(self, request, world_id, evaluation_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        from .wiki_operational_repairs import preview_operational_repair
        from .wiki_schema import OperationalRepairPreviewInput
        from .wiki_work_budget import WorkBudgetExceeded
        form = OperationalRepairPreviewInput(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            return Response(preview_operational_repair(world_id, request.user.pk,
                parse_id(evaluation_id, "evaluation_id"), **form.validated_data))
        except WorkBudgetExceeded as error:
            raise CgsError(503, "OPERATIONAL_REPAIR_UNFINISHED",
                "The bounded preview did not finish. Review a smaller set of candidate measurements.") from error


class WikiOperationalRepairHistoryView(CgsView):
    def get(self, request, world_id, evaluation_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        from .wiki_operational_repairs import read_operational_repair
        return Response(read_operational_repair(world_id, request.user.pk, parse_id(evaluation_id, "evaluation_id")))


class WikiSavedEvaluationView(CgsView):
    def get(self, request, world_id, evaluation_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        from .wiki_rule_history import read_saved_evaluation
        return Response(read_saved_evaluation(world_id, request.user.pk, parse_id(evaluation_id, "evaluation_id")))


class WikiAssociationReviewView(CgsView):
    def get(self, request, world_id, review_id):
        world_id = parse_id(world_id, "world_id")
        wiki_access(world_id, request.user.pk)
        require_compatible_reader(request)
        _author_query(request)
        return Response(read_rule_review(world_id, request.user.pk, parse_id(review_id, "review_id")))


class WikiRuleRevisionView(CgsView):
    def get(self, request, world_id, revision_id, family_id=None):
        _author_query(request)
        return Response(read_rule_revision(
            parse_id(world_id, "world_id"), request.user.pk, parse_id(revision_id, "revision_id"),
            family_id=parse_id(family_id, "family_id") if family_id is not None else None,
        ))


class WikiMapUploadView(CgsView):
    parser_classes = [MultiPartParser]

    def post(self, request, world_id):
        _author_query(request)
        request_key = parse_id(request.headers.get("Idempotency-Key"), "Idempotency-Key")
        uploads = request.FILES.getlist("image")
        if len(uploads) != 1:
            raise ValidationError({"image": "Choose one map image."})
        image_id = stage_map_image(parse_id(world_id, "world_id"), request.user.pk, request_key, uploads[0])
        return Response({"upload_id": str(image_id)})


class WikiMapImageView(CgsView):
    def get(self, request, world_id, map_id):
        query = WikiLocationQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        base = read_map_image(
            parse_id(world_id, "world_id"), request.user.pk, parse_id(map_id, "map_id"),
            observer_id=query.validated_data.get("view_as"),
        )
        try:
            file = default_storage.open(base.storage_key, "rb")
        except FileNotFoundError as exc:
            raise resource_unavailable() from exc
        return FileResponse(file, content_type=base.content_type)
