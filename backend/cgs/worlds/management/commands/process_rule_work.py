from django.core.management.base import BaseCommand, CommandError
from cgs.api import CgsError
from cgs.worlds.models import MutationReceipt, WikiRuleWork
from cgs.worlds.wiki_pending_saves import resume_pending_save


class Command(BaseCommand):
    help = "Resume a source-fenced pending Wiki save without changing its request identity."

    def add_arguments(self, parser):
        parser.add_argument("work_id")
        parser.add_argument("--steps", type=int, default=1)
        parser.add_argument("--until-complete", action="store_true")

    def handle(self, work_id, steps=1, until_complete=False, **options):
        work = WikiRuleWork.objects.filter(pk=work_id, kind="save_validation").first()
        if work is None or steps < 1:
            raise CommandError("Choose a pending save work ID and a positive step count.")
        receipts = MutationReceipt.objects.filter(world_id=work.wiki_id, principal_id=work.principal_id, operation="wiki_change",
            scope_key=f"wiki:{work.wiki_id}")
        receipt = receipts.filter(request_key=work.payload["request_key"]).first() if work.payload.get("request_key") else receipts.filter(result__record_id=str(work.pk)).first()
        if receipt is None:
            raise CommandError("The original save receipt is unavailable.")
        for _ in range(steps) if not until_complete else iter(int, 1):
            before = dict(work.cursor)
            try:
                result = resume_pending_save(receipt.pk)
            except CgsError as error:
                raise CommandError(error.envelope["message"]) from error
            work.refresh_from_db()
            self.stdout.write(f"{work.pk} {work.state}: {work.processed} contexts; {work.cursor.get('checks', work.processed)} checking steps; source {work.source_edit}; lease {work.lease_generation}")
            if "pending" not in result or work.state == "running":
                break
            if work.cursor == before and work.result.get("outstanding"):
                raise CommandError(work.result["outstanding"])
