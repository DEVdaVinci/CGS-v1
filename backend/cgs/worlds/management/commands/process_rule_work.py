from time import sleep
from django.core.management.base import BaseCommand, CommandError
from cgs.api import CgsError
from cgs.worlds.models import WikiRuleWork
from cgs.worlds import wiki_work_process
from cgs.worlds.wiki_map_storage import drain_map_image_disposal
from cgs.worlds.wiki_work_queue import claim_next_save
from cgs.worlds.wiki_work_control import PREVIEW_KINDS, progress, work_summaries


class Command(BaseCommand):
    help = "Run isolated, source-fenced Wiki analysis by ID or from the durable queue."

    def add_arguments(self, parser):
        parser.add_argument("work_id", nargs="?")
        parser.add_argument("--queue", action="store_true")
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--steps", type=int, default=1)
        parser.add_argument("--until-complete", action="store_true")

    def handle(self, work_id=None, queue=False, watch=False, steps=1, until_complete=False, **options):
        if steps < 1 or (not work_id and not queue) or (watch and not queue) or (until_complete and queue):
            raise CommandError("Choose a work ID or --queue, a positive step count, and --watch only for the queue.")
        if work_id and not WikiRuleWork.objects.filter(pk=work_id, kind__in=["save_validation", "index_rebuild", *PREVIEW_KINDS]).exists():
            raise CommandError("Choose an existing Wiki analysis work ID.")
        count = 0
        while watch or until_complete or count < steps:
            if queue:
                drain_map_image_disposal()
                claim = claim_next_save(work_id)
                if claim is None:
                    if not watch:
                        break
                    sleep(1)
                    continue
                wiki_work_process.execute_claim(claim)
                work = work_summaries(claim=True).get(pk=claim.work_id)
            else:
                work = work_summaries(claim=True).get(pk=work_id)
                if work.original_receipt_id is None and work.kind not in PREVIEW_KINDS:
                    raise CommandError("The original save receipt is unavailable.")
                before = work.control_fingerprint
                try:
                    if work.kind == "index_rebuild" or work.kind in PREVIEW_KINDS:
                        claim = claim_next_save(work.pk, manual=True)
                        if claim is not None:
                            wiki_work_process.execute_claim(claim)
                        if work.kind in PREVIEW_KINDS:
                            from cgs.worlds.wiki_preview_work import preview_result
                            result = preview_result(work.wiki_id, work.principal_id, work.pk)
                        else:
                            result = wiki_work_process.receipt_result(claim.receipt_id if claim else work.original_receipt_id)
                    else:
                        result = wiki_work_process.resume_isolated_save(work.original_receipt_id)
                except CgsError as error:
                    raise CommandError(error.envelope["message"]) from error
                work = work_summaries(claim=True).get(pk=work.pk)
                if work.control_fingerprint == before and work.control_outstanding and work.state == "pending":
                    raise CommandError(work.control_outstanding)
            self.stdout.write(f"{work.pk} {work.state}: {work.processed} contexts; {progress(work)[1]} checking steps; source {work.source_edit}; lease {work.lease_generation}")
            self.stdout.flush()
            count += 1
            if not queue and work.state in ("complete", "stale", "rejected", "running"):
                break
