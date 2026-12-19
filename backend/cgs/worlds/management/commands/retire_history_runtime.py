import json

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from cgs.worlds.wiki_temporal_runtime import RuntimeFenceUnavailable, retire_runtime_logins


class Command(BaseCommand):
    help = "Retire explicitly named old logins and drain their sessions using a separate administrator."

    def add_arguments(self, parser):
        parser.add_argument("--database", required=True)
        parser.add_argument("--retired", action="append", required=True)

    def handle(self, database, retired, **options):
        try:
            proof = retire_runtime_logins(connection, retired_roles=retired, database=database)
        except RuntimeFenceUnavailable as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps(proof, sort_keys=True))
