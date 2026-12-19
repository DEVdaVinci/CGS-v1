from hashlib import sha256
import json

from django.contrib.auth import get_user_model
from django.db import transaction

from cgs.api import CgsError, resource_unavailable, sign_in_required

from .models import DraftPolicy, DraftRevision, MutationReceipt, World, WorldAccess, WorldDraft


OWNER_CAPABILITIES = (
    "edit_world", "delegate_draft", "manage_guardrails", "publish_world", "manage_run", "read_source",
)


def digest_json(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def visible_worlds(account_id):
    return WorldAccess.objects.filter(account_id=account_id, enabled=True).select_related("world")


def get_membership(account_id, world_id, *, include_draft=False):
    # Generic scoped readers can reopen retained records on the older schema.
    # The title and queued publication writers select their own current fields.
    memberships = visible_worlds(account_id).defer("wiki_write_epoch", "world__title_revision")
    if include_draft:
        memberships = memberships.select_related("world__draft")
    try:
        return memberships.get(world_id=world_id)
    except WorldAccess.DoesNotExist as exc:
        raise resource_unavailable() from exc


def summarize_world(membership):
    return {
        "id": str(membership.world_id),
        "name": membership.world.title,
        "title_revision": membership.world.title_revision,
        "role": membership.role,
        "capabilities": (
            list(OWNER_CAPABILITIES)
            if membership.role == WorldAccess.Role.OWNER
            else membership.capabilities
        ),
    }


def create_world(account_id, request_key, name):
    input_digest = digest_json({"name": name})
    receipt_key = {
        "principal_id": account_id,
        "operation": "create_world",
        "scope_key": f"account:{account_id}",
        "request_key": request_key,
    }
    account_model = get_user_model()
    with transaction.atomic():
        # The account is the lock target because the world does not exist on a fresh request.
        try:
            account_model.objects.select_for_update().only("id").get(pk=account_id, is_active=True)
        except account_model.DoesNotExist as exc:
            raise sign_in_required() from exc
        receipt = MutationReceipt.objects.filter(**receipt_key).first()
        if receipt is None:
            world = World.objects.create(owner_id=account_id, title=name)
            WorldAccess.objects.create(
                world=world, account_id=account_id, role=WorldAccess.Role.OWNER,
                capabilities=list(OWNER_CAPABILITIES), enabled=True,
            )
            draft = WorldDraft.objects.create(world=world, head_revision=0, active_policy_version=1)
            document = {
                "schema_version": 1, "entities": {}, "facts": {}, "links": {}, "layout": None,
                "rules": {}, "start": None,
            }
            DraftRevision.objects.create(
                draft=draft, world_id=world.id, revision=0, author_id=account_id, document=document,
                digest=digest_json(document),
                provenance={"mode": "initial", "proposal_id": None, "source_refs": [], "edits": []},
            )
            DraftPolicy.objects.create(
                draft=draft, world_id=world.id, version=1, updated_by_id=account_id,
                policy={"rules": [], "read_sources": [], "locked": [], "reserved": [], "preferences": []},
            )
            receipt = MutationReceipt.objects.create(
                **receipt_key, input_digest=input_digest, response_status=201, world=world,
                result={"kind": "world", "resource_id": str(world.id), "revision": 0, "alias_assignments": []},
            )

    membership = get_membership(account_id, receipt.world_id, include_draft=True)
    if receipt.input_digest != input_digest:
        raise CgsError(409, "KEY_REUSED", "This idempotency key was used for a different request.")
    return receipt.response_status, {
        "world": summarize_world(membership),
        "draft_id": str(membership.world.draft.id),
        "head_revision": receipt.result["revision"],
        "receipt_id": str(receipt.id),
    }


def rename_world(account_id, world_id, request_key, *, name, expected_title_revision):
    if get_membership(account_id, world_id).role != WorldAccess.Role.OWNER:
        raise CgsError(403, "ACTION_UNAVAILABLE", "Only the world owner can rename this world.")
    input_digest = digest_json({"name": name, "expected_title_revision": expected_title_revision})
    receipt_key = {"principal_id": account_id, "operation": "rename_world",
        "scope_key": f"world:{world_id}", "request_key": request_key}
    with transaction.atomic():
        world = World.objects.select_for_update().filter(pk=world_id).first()
        if world is None:
            raise resource_unavailable()
        if not get_user_model().objects.select_for_update().filter(pk=account_id, is_active=True).exists():
            raise sign_in_required()
        membership = WorldAccess.objects.select_for_update().filter(
            world_id=world_id, account_id=account_id, enabled=True,
        ).first()
        if membership is None:
            raise resource_unavailable()
        if membership.role != WorldAccess.Role.OWNER or world.owner_id != account_id:
            raise CgsError(403, "ACTION_UNAVAILABLE", "Only the world owner can rename this world.")

        receipt = MutationReceipt.objects.filter(**receipt_key).first()
        if receipt is not None:
            if receipt.input_digest != input_digest:
                raise CgsError(409, "KEY_REUSED", "This idempotency key was used for a different request.")
        else:
            if world.title_revision != expected_title_revision:
                raise CgsError(409, "STALE_WORLD_TITLE", "Review the current world name before saving.",
                    conflict_revision=world.title_revision)
            previous_name = world.title
            if name != previous_name:
                world.title = name
                world.title_revision += 1
                world.save(update_fields=["title", "title_revision"])
            receipt = MutationReceipt.objects.create(**receipt_key, input_digest=input_digest, world=world,
                response_status=200, result={"previous_name": previous_name, "name": name,
                    "title_revision": world.title_revision})
        membership.world = world
        return {"world": summarize_world(membership), "receipt_id": str(receipt.pk),
            "saved_title_revision": receipt.result["title_revision"]}
