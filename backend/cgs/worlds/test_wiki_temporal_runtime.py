from secrets import token_hex
from uuid import uuid4

import psycopg
from psycopg import sql
from django.db import connection
from django.test import TransactionTestCase

from .wiki_temporal_runtime import RuntimeFenceUnavailable, retire_runtime_logins, verify_runtime_exclusion


class TemporalRuntimeFenceTests(TransactionTestCase):
    def test_retired_credentials_and_an_existing_session_are_excluded_while_compatible_data_survives(self):
        suffix = uuid4().hex[:16]
        retired, compatible, table = ("w2_retired_" + suffix, "w2_reader_" + suffix, "w2_fence_" + suffix)
        retired_password, compatible_password = token_hex(24), token_hex(24)
        database = connection.settings_dict["NAME"]
        created, previous, current, shared = [], None, None, None
        try:
            with connection.cursor() as cursor:
                for role, password in ((retired, retired_password), (compatible, compatible_password)):
                    cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
                        sql.Identifier(role), sql.Literal(password)))
                    created.append(role)
                cursor.execute(sql.SQL("CREATE TABLE {} (value integer NOT NULL)").format(sql.Identifier(table)))
                cursor.execute(sql.SQL("GRANT SELECT, INSERT ON {} TO {}, {}").format(
                    sql.Identifier(table), sql.Identifier(retired), sql.Identifier(compatible)))
            settings = connection.settings_dict
            def connect(role, password):
                return psycopg.connect(host=settings["HOST"], port=settings["PORT"] or 5432, dbname=database,
                    user=role, password=password, autocommit=True, connect_timeout=5)
            previous, current = connect(retired, retired_password), connect(compatible, compatible_password)
            previous.execute(sql.SQL("INSERT INTO {} VALUES (1)").format(sql.Identifier(table)))
            current.execute(sql.SQL("INSERT INTO {} VALUES (2)").format(sql.Identifier(table)))
            shared = psycopg.connect(host=settings["HOST"], port=settings["PORT"] or 5432, dbname="postgres",
                user=retired, password=retired_password, autocommit=True, connect_timeout=5)
            with self.assertRaisesRegex(RuntimeFenceUnavailable, "outside this database"):
                retire_runtime_logins(connection, retired_roles=[retired], database=database)
            # Hidden connection details are conservatively treated as clients
            # if an operator lacks permission to inspect other roles' activity.
            with self.assertRaisesRegex(RuntimeFenceUnavailable, "outside this database"):
                retire_runtime_logins(current, retired_roles=[retired], database=database)
            self.assertEqual(shared.execute("SELECT 1").fetchone(), (1,))
            with connection.cursor() as cursor:
                cursor.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=%s", [retired])
                self.assertTrue(cursor.fetchone()[0])
            shared.close()
            shared = None
            with self.assertRaises(RuntimeFenceUnavailable):
                verify_runtime_exclusion(current, runtime_role=compatible, retired_roles=[retired], database=database)
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(retired)))
            # Login revocation alone leaves an already-running old server's
            # authenticated connection usable. The write gate must reject it.
            self.assertEqual(previous.execute("SELECT 1").fetchone(), (1,))
            with self.assertRaises(RuntimeFenceUnavailable):
                verify_runtime_exclusion(current, runtime_role=compatible, retired_roles=[retired], database=database)
            outcome = retire_runtime_logins(connection, retired_roles=[retired], database=database)
            self.assertEqual(outcome["terminated_sessions"], 1)
            with self.assertRaises(psycopg.OperationalError):
                previous.execute("SELECT 1")
            with self.assertRaises(psycopg.OperationalError):
                connect(retired, retired_password)
            proof = verify_runtime_exclusion(current, runtime_role=compatible, retired_roles=[retired], database=database)
            self.assertEqual(proof["retired_sessions"], 0)
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(retired), sql.Identifier(compatible)))
            with self.assertRaisesRegex(RuntimeFenceUnavailable, "inherit other roles"):
                verify_runtime_exclusion(current, runtime_role=compatible, retired_roles=[retired], database=database)
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(retired), sql.Identifier(compatible)))
            self.assertEqual(retire_runtime_logins(connection, retired_roles=[retired], database=database)["terminated_sessions"], 0)
            self.assertEqual(current.execute(sql.SQL("SELECT value FROM {} ORDER BY value").format(sql.Identifier(table))).fetchall(), [(1,), (2,)])
        finally:
            if shared:
                shared.close()
            if previous:
                previous.close()
            if current:
                current.close()
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(table)))
                for role in created:
                    cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
