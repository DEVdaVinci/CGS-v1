from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from cgs.authoring.analysis import claim_run, process_run
from cgs.authoring.connection_work import claim_action, process_action


class Command(BaseCommand):
    help = "Process authoring connections and resumable inference jobs."

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            action = claim_action()
            if action:
                process_action(action)
            else:
                run = claim_run()
                if run:
                    process_run(*run)
                elif not options["watch"]:
                    return
                else:
                    sleep(1)
            if not options["watch"]:
                return
