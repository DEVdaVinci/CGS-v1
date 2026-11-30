from django.core.files.storage import default_storage
from django.http import FileResponse
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from cgs.api import CgsError, CgsView, parse_id, resource_unavailable

from .wiki_maps import read_map_image, stage_map_image
from .wiki_reads import read_wiki, read_wiki_home, search_wiki
from .wiki_repairs import explore_grant_repairs
from .wiki_rule_preview import preview_rating_candidate
from .wiki_rule_revisions import read_rule_revision
from .wiki_schema import ResponsePreviewInput, WikiGrantRepairQuery, WikiLocationQuery, WikiSearchQuery, WikiWriteInput
from .wiki_responses import preview_shared_response
from .wiki_discovery import read_event_discovery
from .wiki_schema import DiscoveryPageQuery
from .wiki_writes import save_wiki_change


class WikiView(CgsView):
    def get(self, request, world_id, entry_id=None, timeline=False):
        query = WikiLocationQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_wiki(
            parse_id(world_id, "world_id"), request.user.pk, query.validated_data["at"],
            observer_id=query.validated_data.get("view_as"),
            entry_id=parse_id(entry_id, "entry_id") if entry_id is not None else None,
            timeline=timeline,
        ))


class WikiSearchView(CgsView):
    def get(self, request, world_id):
        query = WikiSearchQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(search_wiki(
            parse_id(world_id, "world_id"), request.user.pk, query.validated_data["q"],
        ))


class WikiHomeView(CgsView):
    def get(self, request, world_id):
        return Response(read_wiki_home(parse_id(world_id, "world_id"), request.user.pk))


class WikiChangeView(CgsView):
    def post(self, request, world_id):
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
        form = WikiWriteInput(data=payload)
        form.is_valid(raise_exception=True)
        result = save_wiki_change(
            parse_id(world_id, "world_id"), request.user.pk, request_key, form.validated_data,
        )
        return Response(result, status=202 if "pending" in result else 200)


class WikiRuleWorkView(CgsView):
    def get(self, request, world_id, work_id):
        from .wiki_pending_saves import read_rule_work
        return Response(read_rule_work(parse_id(world_id, "world_id"), request.user.pk, parse_id(work_id, "work_id")))


class WikiRulePreviewView(CgsView):
    parser_classes = [JSONParser]

    def post(self, request, world_id):
        if len(request._request.body) > 256 * 1024:
            raise CgsError(413, "PREVIEW_TOO_LARGE", "The preview exceeds 256 KiB.")
        try:
            payload = request.data
        except RecursionError as exc:
            raise CgsError(422, "VALIDATION_FAILED", "The preview is nested too deeply.") from exc
        return Response(preview_rating_candidate(
            parse_id(world_id, "world_id"), request.user.pk, payload,
        ))


class WikiGrantRepairView(CgsView):
    def get(self, request, world_id, evaluation_id):
        query = WikiGrantRepairQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        options = query.validated_data
        return Response(explore_grant_repairs(
            parse_id(world_id, "world_id"), request.user.pk, parse_id(evaluation_id, "evaluation_id"),
            options["base_edit"], options["from_tick"], options["keep_access"],
        ))


class WikiResponsePreviewView(CgsView):
    def post(self, request, world_id):
        if request.META.get("CONTENT_LENGTH") and int(request.META["CONTENT_LENGTH"]) > 256 * 1024:
            raise CgsError(413, "REQUEST_TOO_LARGE", "Use a smaller response preview.")
        values = ResponsePreviewInput(data=request.data)
        values.is_valid(raise_exception=True)
        try:
            return Response(preview_shared_response(parse_id(world_id, "world_id"), request.user.pk,
                                                    **{ "emission_id" if key == "emission_revision" else key: value
                                                        for key, value in values.validated_data.items() }))
        except ValueError as error:
            raise CgsError(422, "UNSUPPORTED_RESPONSE_PROFILE", str(error)) from error


class WikiEventDiscoveryView(CgsView):
    def get(self, request, world_id, event_id):
        query = DiscoveryPageQuery(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        return Response(read_event_discovery(parse_id(world_id, "world_id"), request.user.pk,
            parse_id(event_id, "event_id"), **query.validated_data))


class WikiRuleRevisionView(CgsView):
    def get(self, request, world_id, revision_id):
        return Response(read_rule_revision(
            parse_id(world_id, "world_id"), request.user.pk, parse_id(revision_id, "revision_id"),
        ))


class WikiMapUploadView(CgsView):
    parser_classes = [MultiPartParser]

    def post(self, request, world_id):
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
