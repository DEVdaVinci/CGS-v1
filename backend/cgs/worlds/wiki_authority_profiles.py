"""Immutable authority capture reader identities, without model imports."""

AUTHORITY_PROFILE = "cgs.scoped-authority-capture.v1"
AUTHORITY_TEMPORAL_PROFILE = "cgs.shared-temporal-authority.v1"
AUTHORITY_INTENT_PROFILE = "cgs.shared-authority-revision-intent.v1"
AUTHORITY_ADOPTION_PROFILE = "cgs.grounded-authority-amendment.v1"
AUTHORITY_ENACTMENT_PROFILE = "cgs.explicit-enactment-authority.v1"
AUTHORITY_SELECTION_PROFILE = "cgs.selected-enactment-authority.v1"
WORLD_LAW_PROFILE = "cgs.class-scoped-world-law.v1"
SELECTION_VERSIONS = (6, 7)
ENACTMENT_VERSIONS = (5, *SELECTION_VERSIONS)
ADOPTION_VERSIONS = (4, *ENACTMENT_VERSIONS)
AUTHORITY_READERS = ((1, AUTHORITY_PROFILE), (2, AUTHORITY_TEMPORAL_PROFILE),
    (3, AUTHORITY_INTENT_PROFILE), (4, AUTHORITY_ADOPTION_PROFILE), (5, AUTHORITY_ENACTMENT_PROFILE),
    (6, AUTHORITY_SELECTION_PROFILE), (7, WORLD_LAW_PROFILE))


def authority_capture_supported(value):
    return (isinstance(value, dict) and value.get("kind") == "canonical_authority_question_snapshot"
        and type(value.get("version")) is int and (value["version"], value.get("profile")) in AUTHORITY_READERS
        and (value["version"] not in ADOPTION_VERSIONS or type(value.get("temporal")) is bool)
        and (value["version"] != 7 or value["temporal"] is True))


def shared_authority_capture(snapshot):
    return snapshot.get("version") in (2, 3) or snapshot.get("version") in ADOPTION_VERSIONS and snapshot.get("temporal") is True
