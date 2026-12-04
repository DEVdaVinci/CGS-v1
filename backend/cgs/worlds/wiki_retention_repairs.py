"""Read-only proposals addressed to an actual continuing-assessment interval."""
from types import SimpleNamespace
from copy import deepcopy
from django.db import transaction
from cgs.api import CgsError
from .drafts import _scoped_read
from .models import WikiRuleRevision, WikiWorld
from .wiki import wiki_access
from .wiki_repair_interval_writes import interval_time, interval_rating_inventory
from .wiki_repairs import RepairTree, _rating_repairs, _ref, _end_access
from .wiki_retention_repair_writes import current_retention
from .wiki_rule_eligibility import RATING_REGISTRY_V1
from .wiki_temporal_grants import grant_needs_history


def explore_retention_repairs(world_id, account_id, evaluation_id, expected_edit, start, keep_access, *, fixed_constraints=True, proposed_ratings=None, goal="continuing_eligibility", repair_version=1, source_provider=None, route_page=None):
    with transaction.atomic():
        _scoped_read()
        wiki_access(world_id, account_id)
        from .wiki_retention_repair_history import require_repair_schema
        require_repair_schema()
        wiki = WikiWorld.objects.get(pk=world_id)
        if wiki.edit_counter != expected_edit:
            raise CgsError(409, "STALE_WIKI", "Reopen the continuing finding before reviewing repairs.", conflict_revision=wiki.edit_counter)
        evaluation = current_retention(wiki, evaluation_id, goal)
        tree = RepairTree(evaluation, wiki.edit_counter)
        tree.data.update(kind="retention_repair_tree", version=repair_version, goal=goal, interval=interval_time(evaluation.from_tick, evaluation.until_tick))
        end = "onward" if evaluation.until_tick is None else f"until time {evaluation.until_tick} exclusive"
        root = tree.issue("RETENTION_REQUIREMENT_UNMET" if goal == "continuing_eligibility" else "ACCESS_DEPENDENTS_UNRESOLVED",
            (f"{evaluation.grant.ability.name} continuing eligibility is {evaluation.status} from time {evaluation.from_tick} {end}." if goal == "continuing_eligibility"
                else f"{evaluation.grant.ability.name} access ended at time {evaluation.grant.ended_at}; planned assignments or required commitments remain unresolved."),
            _ref(evaluation.pk, "retention_evaluation"), _ref(evaluation.grant_id, "grant"))
        tree.data["root_issue_ids"].append(root["id"])
        pinned = {row["revision_id"] for row in evaluation.rules}
        revisions = list(WikiRuleRevision.objects.filter(pk__in=pinned))
        supported = (not evaluation.temporal_proof_id and not grant_needs_history(evaluation.grant, "retention")
            and len(revisions) == len(pinned) and all(row.definition["registry"] == RATING_REGISTRY_V1 for row in revisions))
        adapter = SimpleNamespace(grant=evaluation.grant, learned_at=evaluation.from_tick, rules=evaluation.rules)
        from .wiki_preview_profiles import LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE, PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE, RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3
        if source_provider == LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE:
            from .wiki_retention_source_options import add_source_options
        elif source_provider == PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE:
            from .wiki_retention_source_options_v2 import add_source_options
        elif source_provider == RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3:
            from .wiki_retention_source_options_v3 import add_source_options
        else:
            from .wiki_retention_source_options_v4 import add_source_options
        if (route_page or 1) > 1 and (not supported or goal != "continuing_eligibility"):
            raise CgsError(422, "REPAIR_PAGE_EXHAUSTED", "There are no further joint rating routes.")
        if supported and goal == "continuing_eligibility":
            # Numeric retention publication coalesces only identical complete
            # rule/evidence records. These legacy predicates read all declared
            # ratings; fixed interval values cover this saved segment.
            _rating_repairs(tree, root, adapter, fixed_constraints, account_id, proposed_ratings, purpose="retention", route_page=route_page)
            templates = deepcopy(tree.data["options"])
            inventories = {}
            for option in tree.data["options"]:
                unavailable = False
                for edit in option["edits"]:
                    if edit["field"] == "actual_rating":
                        edit["effective"] = interval_time(evaluation.from_tick, evaluation.until_tick)
                        trait = edit["qualifier"]["id"]
                        if trait not in inventories:
                            try:
                                interval_rating_inventory(wiki, evaluation.grant.character, trait, evaluation.from_tick, evaluation.until_tick)
                                inventories[trait] = None
                            except CgsError:
                                inventories[trait] = tree.issue("RETENTION_REPAIR_INTERVAL_UNEXAMINED",
                                    "This rating interval needs linked-history review or further bounded inventory before a correction can be applied.")
                        if inventories[trait] is not None:
                            unavailable = True
                            option["fixed_issue_ids"] = [identity for identity in option["fixed_issue_ids"] if identity != root["id"]]
                            issue = inventories[trait]["id"]
                            if issue not in option["downstream_issue_ids"]:
                                option["downstream_issue_ids"].append(issue)
                if unavailable:
                    option["edits"] = []
                    option["cost"]["distinct_edits"] = 0
                    option["description"] = "Interval change unavailable · " + option["description"]
                    option["unexamined"].append("Review the linked history or inventory limit before choosing an applicable interval correction.")
                option["unexamined"].append("Dependent conditions at other times and any existing unresolved intervals remain to be checked by the save policy.")
            if repair_version == 2 and any(value is not None for value in inventories.values()):
                add_source_options(tree, root, wiki, evaluation, account_id, fixed_constraints, proposed_ratings, templates=templates)
        elif repair_version == 2 and goal == "continuing_eligibility" and revisions and all(row.definition["registry"] == RATING_REGISTRY_V1 for row in revisions):
            add_source_options(tree, root, wiki, evaluation, account_id, fixed_constraints, proposed_ratings)
        elif goal == "continuing_eligibility":
            issue = tree.issue("RETENTION_REPAIR_HISTORY_UNEXAMINED",
                "This history-linked or non-rating interval needs its compatible repair analysis; no sampled rating is presented as a whole-interval fix.")
            tree.option(root, "Further interval analysis required", [], children=[issue])
        if not keep_access or goal == "access_dependents":
            first = len(tree.data["options"])
            _end_access(tree, root, adapter, max(start, evaluation.grant.learned_at))
            ending = evaluation.grant.ended_at if evaluation.grant.ended_at is not None else max(start, evaluation.grant.learned_at)
            if goal == "continuing_eligibility" and ending > evaluation.from_tick:
                for option in tree.data["options"][first:]:
                    option["fixed_issue_ids"] = [identity for identity in option["fixed_issue_ids"] if identity != root["id"]]
                    option["unexamined"].append("Ending access later does not repair earlier eligibility within the reviewed interval.")
        return tree.data
