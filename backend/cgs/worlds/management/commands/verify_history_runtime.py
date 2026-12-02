import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from cgs.worlds.wiki_temporal_runtime import RuntimeFenceUnavailable, verify_runtime_exclusion


class Command(BaseCommand):
    help = "Read and verify the configured compatible runtime and retired database logins."

    def handle(self, **options):
        try:
            proof = verify_runtime_exclusion(connection,
                runtime_role=settings.WIKI_COMPATIBLE_RUNTIME_ROLE,
                retired_roles=settings.WIKI_RETIRED_RUNTIME_ROLES,
                database=connection.settings_dict["NAME"])
        except RuntimeFenceUnavailable as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps(proof, sort_keys=True))
