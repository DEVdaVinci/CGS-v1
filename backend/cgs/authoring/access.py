"""Current principal, delegation, source and publication authority."""
from django.contrib.auth import get_user_model
from cgs.api import CgsError, resource_unavailable, sign_in_required
from cgs.worlds.models import World, WorldAccess, WikiWorld
from .models import AuthoringGrantEpoch, AuthoringWorkspace, AuthoringSession


def authority(owner_id, world_id, *, capability=None, lock=False):
    # Lock world first, then account and membership in the Wiki writer order.
    if world_id and lock and not World.objects.select_for_update().filter(id=world_id).exists():
        raise resource_unavailable()
    account = get_user_model().objects.filter(pk=owner_id, is_active=True)
    if lock:
        account = account.select_for_update()
    epoch = account.values_list("wiki_write_epoch", flat=True).first()
    if epoch is None:
        raise sign_in_required()
    result = {"account": str(epoch)}
    if world_id:
        grants = WorldAccess.objects.filter(account_id=owner_id, world_id=world_id, enabled=True)
        if lock:
            grants = grants.select_for_update()
        grant = grants.first()
        if not grant or grant.role not in ("owner", "editor"):
            raise resource_unavailable()
        if grant.role != "owner":
            needed = {"edit_world"}
            if capability:
                needed.update(capability)
            if not needed.issubset(grant.capabilities):
                raise CgsError(403, "AUTHORING_PERMISSION_REQUIRED", "The required world authoring permissions are unavailable.")
        grant_epoch = AuthoringGrantEpoch.objects.filter(world_id=world_id, principal_id=owner_id).values_list("epoch", flat=True).first()
        result.update({"membership": str(grant.wiki_write_epoch), "authoring": str(grant_epoch),
                       "role": grant.role, "capabilities": sorted(grant.capabilities)})
    return result


def wiki_revision(world_id):
    if not world_id:
        return None
    return WikiWorld.objects.filter(pk=world_id).values_list("edit_counter", flat=True).first() or 0


def workspace_for(owner, workspace_id, *, capability=None, lock=False):
    query = AuthoringWorkspace.objects.filter(pk=workspace_id, owner_id=owner.pk)
    workspace = query.first()
    if not workspace:
        raise resource_unavailable()
    authority(owner.pk, workspace.world_id, capability=capability, lock=lock)
    if lock:
        workspace = query.select_for_update().get()
    return workspace


def session_for(owner, session_id, *, capability=None, lock=False):
    query = AuthoringSession.objects.filter(pk=session_id, workspace__owner_id=owner.pk)
    session = query.first()
    if not session:
        raise resource_unavailable()
    workspace_for(owner, session.workspace_id, capability=capability, lock=lock)
    if lock:
        current = query.select_for_update().get()
        if current.workspace_id != session.workspace_id:
            raise CgsError(409, "AUTHORING_CHANGED", "The session was reassigned. Reopen it in its current project.")
        return current
    return session
