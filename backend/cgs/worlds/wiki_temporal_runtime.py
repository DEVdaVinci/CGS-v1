"""Database-role exclusion required before enabling symbolic history writes.

A feature flag cannot stop an older server that never reads it. Deployment
must retire its database login and terminate its existing sessions, while the
compatible reader and workers use a separate, unprivileged runtime login.
These primitives do not enable the public writer or select deployment roles.
"""

from psycopg import sql


RUNTIME_FENCE_PROFILE = "cgs.retired-runtime-logins.v1"


class RuntimeFenceUnavailable(RuntimeError):
    pass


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
        if any(rows[role][0] for role in retired):
            raise RuntimeFenceUnavailable("A retired server login still accepts new connections.")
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
        cursor.execute("SELECT usename FROM pg_stat_activity WHERE usename = ANY(%s) AND datname IS DISTINCT FROM current_database()",
                       [list(retired)])
        if cursor.fetchone() is not None:
            raise RuntimeFenceUnavailable("A retired login has sessions outside this database; review its shared use first.")
        for role in retired:
            cursor.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(role)))
        cursor.execute("SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND usename = ANY(%s)", [list(retired)])
        identities = [row[0] for row in cursor.fetchall()]
        for identity in identities:
            cursor.execute("SELECT pg_terminate_backend(%s)", [identity])
            if not cursor.fetchone()[0]:
                raise RuntimeFenceUnavailable("A retired session could not be terminated.")
    return {"profile": RUNTIME_FENCE_PROFILE, "database": database, "retired_roles": list(retired),
            "terminated_sessions": len(identities)}
