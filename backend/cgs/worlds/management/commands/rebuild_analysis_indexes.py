from uuid import uuid4
from django.core.management.base import BaseCommand, CommandError
from cgs.api import CgsError
from cgs.worlds.models import WikiRuleWork, WikiWorld, World
from cgs.worlds.wiki_rule_work import rebuild_analysis_indexes


class Command(BaseCommand):
    help = "Rebuild a world's analysis dependency index in resumable source-fenced batches."

    def add_arguments(self, parser):
        parser.add_argument("world_id")
        parser.add_argument("--work-id")
        parser.add_argument("--steps", type=int, default=1)
        parser.add_argument("--until-ready", action="store_true")

    def handle(self, world_id, work_id=None, steps=1, until_ready=False, **options):
        world = World.objects.filter(pk=world_id).first()
        if world is None or steps < 1:
            raise CommandError("Choose an existing world and a positive step count.")
        processed = 0
        while until_ready or processed < steps:
            wiki = WikiWorld.objects.get(pk=world_id)
            command = {"op": "rebuild_analysis_indexes", "work_id": work_id, "lease_generation": None}
            if work_id:
                work = WikiRuleWork.objects.filter(pk=work_id, wiki=wiki, principal_id=world.owner_id).first()
                if work is None:
                    raise CommandError("Choose this world's owner-authorized work item.")
                command["lease_generation"] = work.lease_generation
            try:
                result = rebuild_analysis_indexes(world_id, world.owner_id, uuid4(), {"expected_edit": wiki.edit_counter, "command": command})
            except CgsError as error:
                raise CommandError(error.envelope["message"]) from error
            work_id = result["record_id"]
            work = WikiRuleWork.objects.get(pk=work_id)
            self.stdout.write(f"{work.pk} {work.state}: {work.processed} contexts; source {work.source_edit}; lease {work.lease_generation}")
            processed += 1
            if work.state == "complete":
                break
