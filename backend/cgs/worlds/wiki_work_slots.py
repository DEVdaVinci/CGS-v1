"""Shared admission for analysis children of API and queue supervisors."""

from contextlib import contextmanager
from hashlib import sha256
from django.conf import settings
from django.db import connection


@contextmanager
def process_slot():
    namespace = int.from_bytes(sha256(("cgs:rule-work:" + connection.settings_dict["NAME"]).encode()).digest()[:4], signed=True)
    maximum = min(64, max(1, int(getattr(settings, "WIKI_RULE_WORK_CONCURRENCY", 2))))
    selected = None
    with connection.cursor() as cursor:
        for slot in range(maximum):
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [namespace, slot])
            if cursor.fetchone()[0]:
                selected = slot
                break
    try:
        yield selected
    finally:
        if selected is not None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [namespace, selected])
