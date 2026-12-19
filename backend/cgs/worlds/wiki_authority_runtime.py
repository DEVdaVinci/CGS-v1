"""Explicit deployment gate for the scoped-authority writer and executors."""


def authority_command(command):
    from .wiki_authority_definitions import AUTHORITY_REGISTRY
    return command.get("definition", {}).get("registry") == AUTHORITY_REGISTRY


def require_authority_runtime(command=None, *, force=False):
    from django.conf import settings
    from django.db import connection
    from cgs.api import CgsError
    from .wiki_preview_profiles import PREVIEW_RUNTIME_EPOCH
    from .wiki_temporal_runtime import RuntimeFenceUnavailable, verify_runtime_exclusion
    enabled = getattr(settings, "WIKI_SCOPED_AUTHORITY_WRITES", False)
    if not enabled:
        if force or command is not None and authority_command(command):
            raise CgsError(503, "AUTHORITY_AUTHORING_UNAVAILABLE", "Scoped authority tools require their compatible deployment and retired server credentials.")
        return None
    try:
        if getattr(settings, "WIKI_AUTHORITY_RUNTIME_EPOCH", "") != PREVIEW_RUNTIME_EPOCH:
            raise RuntimeFenceUnavailable("Select the scoped-authority runtime epoch explicitly.")
        return verify_runtime_exclusion(connection,
            runtime_role=getattr(settings, "WIKI_COMPATIBLE_RUNTIME_ROLE", ""),
            retired_roles=getattr(settings, "WIKI_RETIRED_RUNTIME_ROLES", ()), database=connection.settings_dict["NAME"])
    except RuntimeFenceUnavailable as error:
        raise CgsError(503, "AUTHORITY_RUNTIME_NOT_FENCED", str(error)) from error
