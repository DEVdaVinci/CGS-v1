"""Small work projections for callers outside the bounded analysis child."""

import json

from django.contrib.postgres.fields import ArrayField
from django.db.models import BooleanField, Case, CharField, F, Func, JSONField, Q, TextField, Value, When
from .models import WikiRuleWork
from .services import digest_json
from .wiki_preview_profiles import LEGACY_AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_FRAME_PROFILE, LEGACY_AUTHOR_RESPONSE_PROFILE
from .wiki_authority_profiles import AUTHORITY_READERS

PREVIEW_KINDS = ("preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response", "preview_repair_ranges")


class JsonbFingerprint(Func):
    # PostgreSQL's built-in SHA-256; no extension or Python JSON transfer.
    template = "encode(sha256(convert_to(%(expressions)s::text, 'UTF8')), 'hex')"
    arity = 1
    output_field = CharField(max_length=64)


class LegacyRatingCursorSupported(Func):
    template = "((%(expressions)s - 'checks' - 'temporal') = '{}'::jsonb AND (NOT (%(expressions)s ? 'temporal') OR (%(expressions)s->'temporal') IN ('{}'::jsonb,'{\"version\":1}'::jsonb)))"
    arity = 1
    output_field = BooleanField()


class AuthorityCursorSupported(Func):
    template = "(jsonb_typeof(%(expressions)s)='object' AND (%(expressions)s - 'checks' - 'temporal')='{}'::jsonb AND (NOT (%(expressions)s ? 'temporal') OR (%(expressions)s->'temporal')='{}'::jsonb OR (jsonb_typeof(%(expressions)s->'temporal')='object' AND (%(expressions)s->'temporal'->'version')='1'::jsonb AND ((%(expressions)s->'temporal') - 'version' - 'input' - 'inventory' - 'regions' - 'capture')='{}'::jsonb)))"
    arity = 1
    output_field = BooleanField()


# Read only the nested artifact headers in PostgreSQL. A future artifact must
# be preserved before a parent claims/decodes the potentially large cursor.
for _authority_part in ("inventory", "capture"):
    _authority_value = "(%(expressions)s->'temporal'->'" + _authority_part + "')"
    _authority_pairs = ",".join("'" + json.dumps([version, profile]) + "'::jsonb" for version, profile in AUTHORITY_READERS)
    AuthorityCursorSupported.template = "(" + AuthorityCursorSupported.template + " AND (NOT (%(expressions)s ? 'temporal') OR NOT (%(expressions)s->'temporal' ? '" + _authority_part + "') OR COALESCE((" + _authority_value + "->>'kind')='canonical_authority_question_snapshot' AND jsonb_build_array(" + _authority_value + "->'version'," + _authority_value + "->'profile') IN (" + _authority_pairs + ") AND (" + _authority_value + "->'version' NOT IN ('4'::jsonb,'5'::jsonb,'6'::jsonb) OR jsonb_typeof(" + _authority_value + "->'temporal')='boolean'),FALSE)))"


class LegacyResponseCursorSupported(Func):
    template = "((%(expressions)s - 'checks' - 'cache') = '{}'::jsonb AND (NOT (%(expressions)s ? 'cache') OR (%(expressions)s->'cache') IN ('{}'::jsonb,'null'::jsonb) OR (jsonb_typeof(%(expressions)s->'cache')='object' AND ((%(expressions)s->'cache') - 'pieces' - 'retained_bytes')='{}'::jsonb AND jsonb_typeof(%(expressions)s->'cache'->'pieces')='object' AND ((%(expressions)s->'cache'->'pieces') - 'contacts' - 'profiles' - 'invocations' - 'unsupported')='{}'::jsonb AND jsonb_typeof(%(expressions)s->'cache'->'retained_bytes')='number' AND (%(expressions)s->'cache'->>'retained_bytes') ~ '^[0-9]+$')))"
    arity = 1
    output_field = BooleanField()


def work_summaries(query=None, *, claim=False):
    query = WikiRuleWork.objects.all() if query is None else query
    fields = {
        "control_phase": F("cursor__phase"), "control_checks": F("cursor__checks"),
        "control_direct_pending": F("cursor__direct_pending"),
        "control_publication": F("cursor__publication"),
        "control_request_key": F("payload__request_key"),
        "control_outstanding": F("result__outstanding"), "control_source_edit": F("wiki__edit_counter"),
        "control_actor_scope": F("payload__actor_scope"), "control_actor_digest": F("payload__actor_digest"),
        "control_actor_authorization": F("result__actor_authorization"),
        "control_provider_profile": F("payload__provider_profile"),
        "control_repair_expires_at": F("payload__repair_expires_at"),
        "control_authority_scope": F("payload__authority_scope"),
        "control_authority_cursor": Case(When(payload__authority_scope=True,
            then=AuthorityCursorSupported("cursor")), default=Value(True), output_field=BooleanField()),
        "control_preview_purpose": F("payload__request__purpose"),
        "control_legacy_rating_cursor": Case(When(
            Q(kind="preview_rule", payload__request__purpose__in=("acquisition", "retention", "use", "mechanism")) &
            (Q(payload__provider_profile__isnull=True) | Q(payload__provider_profile__in=(LEGACY_AUTHOR_RATING_PROFILE, LEGACY_AUTHOR_FRAME_PROFILE))),
            then=LegacyRatingCursorSupported("cursor")), default=Value(True), output_field=BooleanField()),
        "control_legacy_response_cursor": Case(When(Q(kind="preview_response") &
            (Q(payload__provider_profile__isnull=True) | Q(payload__provider_profile=LEGACY_AUTHOR_RESPONSE_PROFILE)),
            then=LegacyResponseCursorSupported("cursor")), default=Value(True), output_field=BooleanField()),
    }
    if claim:
        fields.update(control_profile=F("payload__process_profile"), control_request=F("payload__request"),
            control_active_receipt=F("payload__active_receipt"), control_preview_digest=F("payload__preview_digest"),
            control_fingerprint=JsonbFingerprint("cursor"))
    return query.defer("cursor", "payload", "result").annotate(**fields)


def progress(work):
    if hasattr(work, "control_phase"):
        return (work.control_phase, work.control_checks if work.control_checks is not None else work.processed,
            work.control_publication, work.control_outstanding)
    return (work.cursor.get("phase"), work.cursor.get("checks", work.processed),
        work.cursor.get("publication"), work.result.get("outstanding"))


def claim_profile(work, default):
    if "payload" not in work.get_deferred_fields():
        return work.payload.setdefault("process_profile", default), True
    profile = work.control_profile
    if profile is None:
        profile = default
        WikiRuleWork.objects.filter(pk=work.pk).update(payload=Func(F("payload"),
            Value(["process_profile"], output_field=ArrayField(TextField())),
            Value(profile, output_field=JSONField()), Value(True), function="jsonb_set", output_field=JSONField()))
    return profile, False


def fingerprint(work):
    value = getattr(work, "control_fingerprint", None)
    if value is not None:
        return value
    return WikiRuleWork.objects.filter(pk=work.pk).annotate(value=JsonbFingerprint("cursor")).values_list("value", flat=True).get()


def attempt_progressed(work, attempt):
    if attempt.cursor_digest_version == 1:
        # Preserve the meaning of pre-upgrade attempt evidence.
        return digest_json(work.cursor) != attempt.cursor_digest
    if attempt.cursor_digest_version != 2:
        raise ValueError("Unsupported work cursor digest version.")
    return fingerprint(work) != attempt.cursor_digest
