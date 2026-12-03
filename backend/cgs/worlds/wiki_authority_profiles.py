"""Immutable authority capture reader identities, without model imports."""

AUTHORITY_PROFILE = "cgs.scoped-authority-capture.v1"
AUTHORITY_TEMPORAL_PROFILE = "cgs.shared-temporal-authority.v1"
AUTHORITY_INTENT_PROFILE = "cgs.shared-authority-revision-intent.v1"
AUTHORITY_ADOPTION_PROFILE = "cgs.grounded-authority-amendment.v1"
AUTHORITY_READERS = ((1, AUTHORITY_PROFILE), (2, AUTHORITY_TEMPORAL_PROFILE),
    (3, AUTHORITY_INTENT_PROFILE), (4, AUTHORITY_ADOPTION_PROFILE))


def authority_capture_supported(value):
    return (isinstance(value, dict) and value.get("kind") == "canonical_authority_question_snapshot"
        and type(value.get("version")) is int and (value["version"], value.get("profile")) in AUTHORITY_READERS
        and (value["version"] != 4 or type(value.get("temporal")) is bool))


def shared_authority_capture(snapshot):
    return snapshot.get("version") in (2, 3) or snapshot.get("version") == 4 and snapshot.get("temporal") is True
