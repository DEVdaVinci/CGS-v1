"""Small work projections for callers outside the bounded analysis child."""

from django.contrib.postgres.fields import ArrayField
from django.db.models import CharField, F, Func, JSONField, TextField, Value
from .models import WikiRuleWork
from .services import digest_json

PREVIEW_KINDS = ("preview_rule", "preview_response", "preview_repairs", "preview_actor", "preview_actor_use", "preview_actor_response", "preview_repair_ranges")


class JsonbFingerprint(Func):
    # PostgreSQL's built-in SHA-256; no extension or Python JSON transfer.
    template = "encode(sha256(convert_to(%(expressions)s::text, 'UTF8')), 'hex')"
    arity = 1
    output_field = CharField(max_length=64)


def work_summaries(query=None, *, claim=False):
    query = WikiRuleWork.objects.all() if query is None else query
    fields = {
        "control_phase": F("cursor__phase"), "control_checks": F("cursor__checks"),
        "control_publication": F("cursor__publication"),
        "control_request_key": F("payload__request_key"),
        "control_outstanding": F("result__outstanding"), "control_source_edit": F("wiki__edit_counter"),
        "control_actor_scope": F("payload__actor_scope"), "control_actor_digest": F("payload__actor_digest"),
        "control_actor_authorization": F("result__actor_authorization"),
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
