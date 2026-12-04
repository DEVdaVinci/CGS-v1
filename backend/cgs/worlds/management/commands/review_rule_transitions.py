"""Report candidates for author review. Never infer intent or write corrections."""

import json

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from cgs.worlds.models import WikiRuleRevision


def review_reasons(previous, current):
    def ends(definition):
        return any(term["kind"] in ("upper", "exact") for term in definition["effective"]["terms"])

    reasons = []
    if ends(previous) and not ends(current):
        reasons.append("end_removed")
    if len(previous["source"]) > 1 and len(current["source"]) <= 1:
        reasons.append("citations_reduced")
    return reasons


class Command(BaseCommand):
    help = "List potentially lossy rule edits for review on a disposable copy. No automatic repair."

    def add_arguments(self, parser):
        parser.add_argument("--world", type=str, help="Limit the review to a world UUID.")

    @transaction.atomic
    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        revisions = WikiRuleRevision.objects.filter(supersedes__isnull=False)
        if options["world"]:
            revisions = revisions.filter(family__entry__wiki_id=options["world"])
        revisions = revisions.select_related("supersedes", "family__entry").order_by("family_id", "revision")
        reviewed = flagged = 0
        for row in revisions.iterator(chunk_size=200):
            reviewed += 1
            reasons = review_reasons(row.supersedes.definition, row.definition)
            if not reasons:
                continue
            flagged += 1
            self.stdout.write(json.dumps({
                "world": str(row.family.entry.wiki_id), "entry": str(row.family.entry_id),
                "family": str(row.family_id), "previous": str(row.supersedes_id),
                "revision": str(row.pk), "edit": row.source_edit, "reasons": reasons,
                "intent": "unknown",
            }))
        self.stdout.write(json.dumps({"reviewed": reviewed, "flagged": flagged}))
