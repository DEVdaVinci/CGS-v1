"""Explicit frozen authority lessons; canon is read only for author disclosure."""
from copy import deepcopy

from django.conf import settings
from django.db import transaction

from cgs.api import CgsError, resource_unavailable
from .drafts import _scoped_read
from .models import WikiEntry, WikiRuleRevision, WikiWorld
from .services import digest_json
from .wiki import reject, wiki_access


AUTHORITY_LESSON_PROFILE = "cgs.captured-authority-definition-lesson.v1"
LEGACY_ACTOR_AUTHORITY_PROFILE = "actor-authority-v2.1"
ACTOR_AUTHORITY_INPUT_PROFILE = "actor-authority-v2.2"
ACTOR_AUTHORITY_PLACEMENT_PROFILE = "actor-authority-v2.3"
ACTOR_AUTHORITY_DERIVED_PROFILE = "actor-authority-v2.4"
ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE = "actor-authority-v2.5"
ACTOR_AUTHORITY_JOURNAL_PROFILE = "actor-authority-v2.6"
ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE = "actor-authority-v2.7"
ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE = "actor-authority-v2.8"
ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE = "actor-authority-v2.9"
ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE = "actor-authority-v2.10"
ACTOR_WORLD_LAW_PROFILE = "actor-authority-v2.11"
ACTOR_JOINT_WAIVER_PROFILE = "actor-authority-v2.12"
ACTOR_MODIFIER_PROFILE = "actor-authority-v2.13"
ACTOR_AUTHORITY_PROFILE = ACTOR_MODIFIER_PROFILE
ACTOR_AUTHORITY_PROFILES = (LEGACY_ACTOR_AUTHORITY_PROFILE, ACTOR_AUTHORITY_INPUT_PROFILE,
    ACTOR_AUTHORITY_PLACEMENT_PROFILE, ACTOR_AUTHORITY_DERIVED_PROFILE, ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE,
    ACTOR_AUTHORITY_JOURNAL_PROFILE, ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE, ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE,
    ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_WORLD_LAW_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE)
DERIVED_LINEAGE_PROFILES = (ACTOR_AUTHORITY_DERIVED_PROFILE, ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE, ACTOR_AUTHORITY_JOURNAL_PROFILE, ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE, ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE, ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE)
RELATIVE_GAP_PROFILES = (ACTOR_AUTHORITY_RELATIVE_GAP_PROFILE, ACTOR_AUTHORITY_JOURNAL_PROFILE, ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE, ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE, ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE)
JOURNAL_PROFILES = (ACTOR_AUTHORITY_JOURNAL_PROFILE, ACTOR_AUTHORITY_MULTIPLE_JOURNAL_PROFILE, ACTOR_AUTHORITY_LINKED_JOURNAL_PROFILE, ACTOR_AUTHORITY_OPAQUE_ISSUING_PROFILE)
DERIVED_LINEAGE_PROFILES = (*DERIVED_LINEAGE_PROFILES, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE)
RELATIVE_GAP_PROFILES = (*RELATIVE_GAP_PROFILES, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE)
JOURNAL_PROFILES = (*JOURNAL_PROFILES, ACTOR_AUTHORITY_MIXED_WAIVER_PROFILE, ACTOR_JOINT_WAIVER_PROFILE, ACTOR_MODIFIER_PROFILE)
SELECTED_QUESTION_PLACEMENT_PROFILES = (ACTOR_AUTHORITY_PLACEMENT_PROFILE, *DERIVED_LINEAGE_PROFILES)


def require_authority_knowledge():
    if not getattr(settings, "WIKI_AUTHORITY_KNOWLEDGE_WRITES", False):
        raise CgsError(503, "AUTHORITY_KNOWLEDGE_UNAVAILABLE", "Authority lessons require their compatible deployment and reader.")
    from .wiki_authority_runtime import require_authority_runtime
    require_authority_runtime(force=True)


def capture_authority_lesson(wiki, revision_id):
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    revision = WikiRuleRevision.objects.filter(pk=revision_id, family__entry__wiki=wiki).first()
    if revision is None:
        raise resource_unavailable()
    if revision.definition.get("registry") != AUTHORITY_REGISTRY:
        reject("INVALID_AUTHORITY_LESSON", "Choose a saved authority definition for this lesson.")
    return revision, {"kind": "definition_revision", "profile": AUTHORITY_LESSON_PROFILE,
        "revision": str(revision.pk), "definition": deepcopy(revision.definition),
        "lineage": {"revision": revision.revision, "supersedes": str(revision.supersedes_id) if revision.supersedes_id else None}}


def preview_authority_disclosure(world_id, account_id, revision_id):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        wiki = WikiWorld.objects.get(pk=world_id)
        unused, snapshot = capture_authority_lesson(wiki, revision_id)
        result = {"kind": "authority_definition_disclosure", "version": 1, "source_edit": wiki.edit_counter,
            "disclosure": snapshot, "digest": digest_json(snapshot)}
        from .wiki_rule_wire import actor_validator
        actor_validator("AuthorityDefinitionDisclosure").validate(result)
        return result


def prepare_authority_lesson(wiki, command):
    require_authority_knowledge()
    revision, snapshot = capture_authority_lesson(wiki, command["source_id"])
    if digest_json(snapshot) != command["disclosure_digest"]:
        raise CgsError(409, "DISCLOSURE_CHANGED", "Review the exact authority definition and disclosed lineage again before saving.")
    from .wiki_artifact_knowledge import definition_references
    refs = definition_references(wiki, revision.definition, author_only=command["author_only"], authority=True)
    if not command["author_only"] and WikiEntry.objects.filter(pk__in=refs, author_only=True).exists():
        reject("PRIVATE_KNOWLEDGE_REFERENCE", "A public authority lesson cannot expose a protected referenced article.")
    snapshot["_audit"] = {"source_edit": wiki.edit_counter}
    return revision, snapshot, refs
