"""Verify that a queued command still has its original publication authority."""

from django.contrib.auth import get_user_model

from cgs.api import CgsError, resource_unavailable, sign_in_required

from .models import WorldAccess
from .wiki import can_edit


def current_write_authority(world_id, principal_id, *, lock=False):
    accounts = get_user_model().objects.filter(pk=principal_id, is_active=True)
    memberships = WorldAccess.objects.filter(world_id=world_id, account_id=principal_id, enabled=True)
    if lock:
        accounts = accounts.select_for_update()
        memberships = memberships.select_for_update()
    account = accounts.values_list("wiki_write_epoch", flat=True).first()
    if account is None:
        raise sign_in_required()
    membership = memberships.only("role", "capabilities", "wiki_write_epoch").first()
    if membership is None or membership.role not in (WorldAccess.Role.OWNER, WorldAccess.Role.EDITOR):
        raise resource_unavailable()
    if not can_edit(membership):
        raise CgsError(403, "ACTION_UNAVAILABLE", "You can read this Wiki but cannot edit it.")
    return {"account": str(account), "membership": str(membership.wiki_write_epoch)}


def verify_save_authority(work, *, lock=False):
    original = work.payload.get("publication_authority")
    if original is None:
        raise CgsError(409, "PUBLICATION_AUTHORIZATION_UNVERIFIED",
            "The original publication authorization could not be verified. Review the saved proposal and submit it again.")
    try:
        current = current_write_authority(work.wiki_id, work.principal_id, lock=lock)
    except CgsError as error:
        if error.status_code not in (401, 403, 404):
            raise
        current = None
    if current != original:
        raise CgsError(409, "PUBLICATION_AUTHORIZATION_CHANGED",
            "Publication authorization changed. When access is restored, review the saved proposal and submit it again.")
