"""Database-role exclusion required before enabling symbolic history writes.

A feature flag cannot stop an older server that never reads it. Deployment
must retire its database login and terminate its existing sessions, while the
compatible reader and workers use a separate, unprivileged runtime login.
Authoring stays disabled until a configured compatible deployment passes the
live exclusion check. Deployment role selection remains explicit.
"""

from psycopg import sql


RUNTIME_FENCE_PROFILE = "cgs.retired-runtime-logins.v1"
HISTORY_OPERATIONS = frozenset(("record_canonical_history", "record_event_step", "record_event_order",
                                "record_history_coverage", "correct_event_boundary"))


class RuntimeFenceUnavailable(RuntimeError):
    pass


def require_history_runtime(command):
    """Check candidates and publication with the real application connection.

    Once enabled, ordinary writes need the same exclusion: an older writer
    could otherwise alter a slot containing occurrence-backed declarations.
    A prepared publication must check again after any deployment change.
    """
    from django.conf import settings
    from django.db import connection
    from cgs.api import CgsError
    from .wiki_authority_runtime import require_authority_runtime
    authority_fence = require_authority_runtime(command)
    enabled = getattr(settings, "WIKI_SYMBOLIC_HISTORY_WRITES", False)
    if not enabled:
        if command["op"] in HISTORY_OPERATIONS or (
                command["op"] == "record_artifact_observation" and command.get("source_kind") == "named_position_assessment"):
            raise CgsError(503, "HISTORY_AUTHORING_UNAVAILABLE", "Canonical history authoring requires the compatible deployment and retired server credentials.")
        return
    try:
        if authority_fence is not None:
            return authority_fence
        return verify_runtime_exclusion(connection,
            runtime_role=getattr(settings, "WIKI_COMPATIBLE_RUNTIME_ROLE", ""),
            retired_roles=getattr(settings, "WIKI_RETIRED_RUNTIME_ROLES", ()),
            database=connection.settings_dict["NAME"])
    except RuntimeFenceUnavailable as error:
        raise CgsError(503, "HISTORY_RUNTIME_NOT_FENCED", str(error)) from error


def _roles(values):
    if isinstance(values, (str, bytes)):
        raise RuntimeFenceUnavailable("Name the exact retired runtime logins.")
    roles = set()
    for role in values:
        if not isinstance(role, str) or not role or len(role.encode("utf-8")) > 63:
            raise RuntimeFenceUnavailable("Name the exact retired runtime logins.")
        roles.add(role)
        if len(roles) > 32:
            raise RuntimeFenceUnavailable("The retired runtime role inventory exceeds this deployment profile.")
    if not roles:
        raise RuntimeFenceUnavailable("Name the exact retired runtime logins.")
    return tuple(sorted(roles))


def verify_runtime_exclusion(connection, *, runtime_role, retired_roles, database):
    retired = _roles(retired_roles)
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user, session_user")
        actual_database, actual_role, login_role = cursor.fetchone()
        if actual_database != database or actual_role != runtime_role or login_role != runtime_role or actual_role in retired:
            raise RuntimeFenceUnavailable("Use the named compatible runtime login on the intended database.")
        cursor.execute("SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = ANY(%s)",
                       [[runtime_role, *retired]])
        rows = {row[0]: row[1:] for row in cursor.fetchall()}
        if set(rows) != {runtime_role, *retired}:
            raise RuntimeFenceUnavailable("Every declared runtime role must exist.")
        if rows[runtime_role] != (True, False, False, False, False, False):
            raise RuntimeFenceUnavailable("The compatible application needs a separate unprivileged login.")
        cursor.execute("SELECT EXISTS(SELECT 1 FROM pg_auth_members WHERE member = current_user::regrole), "
                       "has_database_privilege(current_user,current_database(),'CREATE'), "
                       "has_schema_privilege(current_user,'public','CREATE'), "
                       "EXISTS(SELECT 1 FROM pg_class WHERE relowner=current_user::regrole AND relnamespace='public'::regnamespace)")
        if any(cursor.fetchone()):
            raise RuntimeFenceUnavailable("The compatible runtime must not inherit other roles or own/create application schema objects.")
        if any(rows[role][0] for role in retired):
            raise RuntimeFenceUnavailable("A retired server login still accepts new connections.")
        # An unprivileged runtime cannot inspect another role's backend_type.
        # Count every visible session on this database rather than excluding
        # clients whose detailed activity is deliberately hidden by PostgreSQL.
        cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND usename = ANY(%s)",
                       [list(retired)])
        if cursor.fetchone()[0]:
            raise RuntimeFenceUnavailable("A retired server still has a database session.")
    return {"profile": RUNTIME_FENCE_PROFILE, "database": database, "runtime_role": runtime_role,
            "retired_roles": list(retired), "retired_sessions": 0}


def retire_runtime_logins(administrative_connection, *, retired_roles, database):
    """Explicit deployment mutation; never called from a world authoring save.

    The operator supplies a separate administrative connection. Do not retire
    its own login or terminate sessions in another database. A durable rollout
    must retain the role names, compatible image and credential configuration.
    """
    retired = _roles(retired_roles)
    autocommit = (administrative_connection.get_autocommit() if hasattr(administrative_connection, "get_autocommit")
                  else administrative_connection.autocommit)
    if not autocommit:
        raise RuntimeFenceUnavailable("Retire logins durably before terminating their sessions; use a separate autocommit administrator.")
    with administrative_connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), session_user")
        actual_database, administrative_role = cursor.fetchone()
        if actual_database != database or administrative_role in retired:
            raise RuntimeFenceUnavailable("Keep a separate administrator on the exact deployment database.")
        cursor.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", [list(retired)])
        if {row[0] for row in cursor.fetchall()} != set(retired):
            raise RuntimeFenceUnavailable("Every retired runtime role must exist before changing any login.")
        # Engine processes (for example the bootstrap role's replication
        # launcher) do not authenticate application connections. Preserve them.
        cursor.execute("SELECT usename FROM pg_stat_activity WHERE (backend_type IS NULL OR backend_type = 'client backend') AND usename = ANY(%s) AND datname IS DISTINCT FROM current_database()",
                       [list(retired)])
        if cursor.fetchone() is not None:
            raise RuntimeFenceUnavailable("A retired login has sessions outside this database; review its shared use first.")
        for role in retired:
            cursor.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(role)))
        cursor.execute("SELECT pid FROM pg_stat_activity WHERE (backend_type IS NULL OR backend_type = 'client backend') AND datname = current_database() AND usename = ANY(%s)", [list(retired)])
        identities = [row[0] for row in cursor.fetchall()]
        for identity in identities:
            cursor.execute("SELECT pg_terminate_backend(%s)", [identity])
            if not cursor.fetchone()[0]:
                raise RuntimeFenceUnavailable("A retired session could not be terminated.")
    return {"profile": RUNTIME_FENCE_PROFILE, "database": database, "retired_roles": list(retired),
            "terminated_sessions": len(identities)}
