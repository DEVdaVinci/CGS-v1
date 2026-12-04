"""Original-record plans preserve all bounded active intervals from the root review."""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from itertools import combinations, islice, product
from math import prod
from types import SimpleNamespace

from cgs.api import CgsError
from .models import WikiAssertion, WikiLearnedAbility
from .services import digest_json
from .wiki_analysis_indexes import Impact
from .wiki_preview_profiles import AUTHOR_RETENTION_SOURCE_PROFILE
from .wiki_repairs import RepairTree, _rating_repairs, _ref
from .wiki_retention_source_options import _intervals, _passed
from .wiki_retention_source_writes import source_record_scope
from .wiki_schema import ACTORS
from .wiki_temporal import TemporalProfileExceeded
from .wiki_temporal_grants import capture_grant_question
from .wiki_temporal_work import TemporalContinuation, temporal_continuation
from .wiki_work_budget import candidate_scope, remaining_checks, charge_nodes


MAX_GOALS = 32
MAX_DEPTH = 8


def declarations(snapshot):
    return {row['id']: row for read in snapshot['reads']
        for capture in read['snapshot']['captures'] for row in capture.get('declarations', [])
        if row['field'] == 'actual_rating'}


class SourceGoals:
    def __init__(self, tree, wiki, account_id, fixed_constraints, proposed_ratings):
        self.tree, self.wiki, self.account_id = tree, wiki, account_id
        self.fixed_constraints, self.proposed_ratings = fixed_constraints, proposed_ratings
        self.parent = temporal_continuation()
        self.scopes, self.facts, self.issues = {}, {}, {}

    def unfinished(self, code, message, *evidence):
        return self.tree.issue(code, message, *evidence)

    @contextmanager
    def question(self, grant):
        identity = str(grant.pk)
        state = self.parent.state.get('goals', {}).get(identity) if self.parent else None
        if self.parent and state is None and len(self.parent.state.get('goals', {})) >= MAX_GOALS:
            raise TemporalProfileExceeded('source repair captured goals')
        cache = TemporalContinuation(state, self.parent.budget) if self.parent else None
        if cache:
            cache.bind({'kind': AUTHOR_RETENTION_SOURCE_PROFILE, 'world': str(self.wiki.pk),
                'principal': str(self.account_id), 'source': self.wiki.edit_counter, 'grant': identity})
        try:
            snapshot = cache.inventory() if cache else None
            if snapshot is None:
                snapshot = capture_grant_question(grant, 'retention', self.account_id, self.wiki.edit_counter, _cache=cache)
                if cache:
                    cache.capture_inventory(snapshot)
            yield snapshot, cache
        finally:
            if cache:
                self.parent.store('goals', {**self.parent.state.get('goals', {}), identity: cache.state})

    def templates(self, evaluation, *, child=False):
        if evaluation.status == 'passed':
            return []
        temporary = RepairTree(evaluation, self.wiki.edit_counter)
        root = temporary.issue('SOURCE_CONDITIONS', 'Check the proposed original-record values.')
        adapter = SimpleNamespace(grant=evaluation.grant, learned_at=evaluation.from_tick, rules=evaluation.rules)
        proposed = self.proposed_ratings
        if child and proposed:
            needed = {check['trait_id'] for rule in evaluation.rules for check in rule.get('checks', []) if check['status'] != 'passed'}
            proposed = {key: value for key, value in proposed.items() if key in needed}
        readings, evidence = {}, {}
        checks = {}
        for rule in evaluation.rules:
            for check in rule.get('checks', []):
                checks.setdefault(check['trait_id'], []).append(check)
        for trait, rows in checks.items():
            actuals = {None if row.get('actual') is None else Decimal(row['actual']) for row in rows}
            if len(actuals) == 1 and None not in actuals:
                readings[trait] = next(iter(actuals))
            evidence[trait] = [SimpleNamespace(id=identity) for identity in dict.fromkeys(
                item['id'] for row in rows for item in row.get('evidence', []))]
        known = {check['clause'] for rule in evaluation.rules for check in rule.get('checks', [])
            if rule['status'] == 'passed' or check['status'] == 'passed'}
        _rating_repairs(temporary, root, adapter, self.fixed_constraints, self.account_id, proposed,
            purpose='retention', rating_readings=(readings, evidence), known_passed_clauses=known)
        self.tree.data['issues'].extend(row for row in temporary.data['issues'] if row['id'] != root['id'])
        self.tree.data['reasons'].extend(row for row in temporary.data['reasons'] if row['id'] not in root['reason_ids'])
        if temporary.limit_issue is not None:
            self.tree.limit_issue = temporary.limit_issue
        # These are numeric candidates only. A varying value can satisfy a
        # captured predicate without supplying one point scalar; the complete
        # temporal source question below decides whether a candidate fixes it.
        return [row for row in temporary.data['options'] if row['edits']]

    def other_goals(self, evaluation, overrides, visited):
        affected = {(str(self.facts[identity].entry_id), 'actual_rating') for identity in overrides if identity in self.facts}
        impact = Impact(self.wiki, {'op': 'correct_fact'}, affected, None, {'fact': None, 'locations': set()})
        query = WikiLearnedAbility.objects.filter(character__wiki=self.wiki, ability__wiki=self.wiki).exclude(pk__in=visited)
        selected = impact.identities('retention')
        if selected is not None:
            query = query.filter(pk__in=selected)
        grants = list(query.select_related('character', 'ability').order_by('pk')[:MAX_GOALS + 1])
        children = []
        if len(grants) > MAX_GOALS:
            children.append(self.unfinished('SOURCE_DEPENDENT_SCOPE_UNFINISHED', 'Additional affected continuing goals remain outside this bounded preview.'))
        for grant in grants[:MAX_GOALS]:
            with self.question(grant) as (snapshot, cache):
                if snapshot['version'] != 1:
                    children.append(self.unfinished('SOURCE_DEPENDENT_PROFILE_UNEXAMINED',
                        f'{grant.character.name} needs its compatible continuing-history analysis.', _ref(grant.pk, 'grant')))
                    continue
                relevant = {key: value for key, value in overrides.items() if key in declarations(snapshot)}
                if not relevant:
                    continue
                with candidate_scope():
                    rows = _intervals(snapshot, relevant, cache)
            newest = grant.retention_evaluations.order_by('-source_edit').first()
            if newest is None:
                continue
            findings = list(grant.retention_evaluations.filter(source_edit=newest.source_edit).order_by('from_tick')[:65])
            if len(findings) > 64:
                children.append(self.unfinished('SOURCE_DEPENDENT_INTERVALS_UNFINISHED',
                    f'{grant.character.name} has additional continuing intervals to review.', _ref(grant.pk, 'grant')))
            unresolved = [finding for finding in findings[:64] if finding.status != 'outside'
                and not _passed(rows, finding.from_tick, finding.until_tick)]
            if not unresolved:
                continue
            key = (str(grant.pk), digest_json(overrides))
            if key not in self.issues:
                first = unresolved[0]
                periods = [f"from time {finding.from_tick} " + ('onward' if finding.until_tick is None
                    else f"until time {finding.until_tick} exclusive") for finding in unresolved]
                title = f'{grant.character.name} continuing eligibility {periods[0]} still needs resolution with this source proposal.'
                if len(periods) > 1:
                    title += ' Review the dated conditions together: ' + '; '.join(periods[1:]) + '.'
                issue = self.unfinished('AFFECTED_RETENTION_SOURCE_GOAL', title,
                    *[_ref(finding.pk, 'retention_evaluation') for finding in unresolved])
                self.issues[key] = issue
                if len(visited) < MAX_DEPTH:
                    self.options(issue, first, overrides, visited + (str(grant.pk),), goals=unresolved)
            children.append(self.issues[key])
        return children

    def requirements(self, goals, snapshot):
        revisions = {row['id']: row['definition'] for row in snapshot['revisions']}
        requirements = []
        holder = _ref(goals[0].grant.character_id, 'character')
        for goal in goals:
            for rule in goal.rules:
                definition = revisions[rule['revision_id']]
                expression = deepcopy(definition['expression'])
                pending = [expression]
                while pending:
                    node = pending.pop()
                    charge_nodes()
                    if node in ({'kind': 'role', 'name': 'subject'}, {'kind': 'role', 'name': 'holder'}):
                        node.clear()
                        node.update(kind='const', value={'kind': 'ref', 'ref': holder})
                    elif node['kind'] == 'call':
                        pending.extend(node['args'])
                        pending.extend(node['bindings'].values())
                evidence = [_ref(goal.pk, 'retention_evaluation'), _ref(rule['revision_id'], 'definition_revision')]
                evidence.extend(_ref(row['id'], 'assertion') for check in rule.get('checks', []) for row in check.get('evidence', []))
                if len(requirements) >= 512 or len(evidence) > 512:
                    raise TemporalProfileExceeded('grouped source conditions')
                requirements.append({'clause': expression['clause'], 'subject': holder,
                    'condition': expression, 'evidence': list({(row['kind'], row['id']): row for row in evidence}.values())})
        return requirements

    def options(self, root, evaluation, inherited, visited, templates=None, goals=None):
        goals = goals or [evaluation]
        with self.question(evaluation.grant) as (snapshot, cache):
            if snapshot['version'] != 1:
                child = self.unfinished('RETENTION_SOURCE_PROFILE_UNEXAMINED', 'This source history needs its compatible repair analysis.')
                self.tree.option(root, 'Further source analysis required', [], children=[child])
                return
            captured = declarations(snapshot)
            grouped_fixed = []
            if templates is None:
                groups = [self.templates(goal, child=bool(inherited) or len(goals) > 1) for goal in goals]
                templates = [template for group in groups for template in group]
                grouped_fixed = list({digest_json(item): item for template in templates for item in template['requirements']
                    if any(row['kind'] == 'operational_evaluation' for row in item['evidence'])}.values())
                if len(groups) > 1 and all(groups):
                    joint_truncated = prod(map(len, groups)) > 64
                    for parts in islice(product(*groups), 64):
                        templates.append({'description': 'Review all dated conditions together',
                            'edits': [edit for part in parts for edit in part['edits']],
                            'requirements': [item for part in parts for item in part['requirements']],
                            'downstream_issue_ids': list(dict.fromkeys(identity for part in parts for identity in part['downstream_issue_ids'])),
                            'unexamined': list(dict.fromkeys(item for part in parts for item in part['unexamined']))})
                    if joint_truncated:
                        for template in templates:
                            template['unexamined'] = [*template['unexamined'], 'Additional joint dated-condition alternatives remain outside the first 64 combinations; no minimum is claimed.']
            grouped_fixed = list({digest_json(item): item for template in templates for item in template['requirements']
                if any(row['kind'] == 'operational_evaluation' for row in item['evidence'])}.values())
            relevant = {}
            for goal in goals:
                for rule in goal.rules:
                    for check in rule.get('checks', []):
                        relevant.setdefault(check['trait_id'], set()).update(row['id'] for row in check.get('evidence', []))
            ids = set().union(*relevant.values()) if relevant else set()
            facts = {str(row.pk): row for row in WikiAssertion.objects.filter(pk__in=ids & set(captured),
                entry__wiki=self.wiki, field='actual_rating').select_related('entry', 'opened_by', 'closed_by')}
            self.facts.update(facts)
            first, seen = len(self.tree.data['options']), set()
            for template in templates:
                groups, all_sources = [], []
                for edit in template['edits']:
                    trait, value = edit['qualifier']['id'], edit['value']['decimal']
                    candidates = sorted(identity for identity in relevant.get(trait, ()) if identity in facts and facts[identity].value != value)
                    if not candidates:
                        groups = []
                        break
                    entire = tuple((identity, value) for identity in candidates)
                    all_sources.extend(entire)
                    choices = [tuple((identity, value) for identity in subset) for size in range(1, min(len(candidates), 6) + 1)
                        for subset in islice(combinations(candidates, size), 64)]
                    groups.append(choices[:64])
                if not groups:
                    continue
                plans = [tuple(all_sources)]
                plans.extend(tuple(item for group in parts for item in group) for parts in islice(product(*groups), 64))
                for plan in plans:
                    own = dict(plan)
                    if any(own[identity] != value for identity, value in plan):
                        continue
                    if any(identity in inherited and inherited[identity] != value for identity, value in own.items()):
                        continue
                    overrides = inherited | own
                    key = digest_json(overrides)
                    if key in seen or len(overrides) > 128:
                        continue
                    if len(seen) >= 64 or not remaining_checks():
                        child = self.unfinished('RETENTION_SOURCE_SEARCH_UNFINISHED', 'Additional original-record combinations remain unexamined.')
                        self.tree.option(root, 'Further source combinations need review', [], children=[child])
                        return
                    seen.add(key)
                    edits = []
                    try:
                        for identity, value in sorted(own.items()):
                            if identity in inherited:
                                continue
                            fact = facts[identity]
                            if identity not in self.scopes:
                                self.scopes[identity] = source_record_scope(fact)
                            edits.append({'subject': _ref(fact.entry_id, 'character' if fact.entry.kind in ACTORS else fact.entry.kind),
                                'field': 'actual_rating', 'qualifier': _ref(fact.qualifier_id, 'trait'), 'action': 'correct_source',
                                'value': {'kind': 'quantity', 'decimal': value, 'unit': 'rating_level'}, 'effective': self.scopes[identity]})
                        with candidate_scope():
                            rows = _intervals(snapshot, {identity: value for identity, value in overrides.items() if identity in captured}, cache)
                        children = [next(row for row in self.tree.data['issues'] if row['id'] == identity) for identity in template['downstream_issue_ids']]
                        children.extend(self.other_goals(evaluation, overrides, visited))
                        requirements = self.requirements(goals, snapshot) + deepcopy(grouped_fixed)
                        if len(requirements) > 512:
                            raise TemporalProfileExceeded('grouped source conditions')
                    except (CgsError, TemporalProfileExceeded):
                        child = self.unfinished('RETENTION_SOURCE_SCOPE_UNEXAMINED', 'This source proposal needs additional compatible history or dependent analysis.')
                        self.tree.option(root, 'Source scope needs further review', [], children=[child])
                        continue
                    for row in rows:
                        if row['conclusions'] in (['passed'], ['outside']) and not row['conflict']:
                            continue
                        if any((goal.until_tick is None or row['from_tick'] < goal.until_tick) and (row['until_tick'] is None or row['until_tick'] > goal.from_tick) for goal in goals):
                            continue
                        end = 'onward' if row['until_tick'] is None else f"until time {row['until_tick']} exclusive"
                        children.append(self.unfinished('RETENTION_SOURCE_OTHER_INTERVAL',
                            f"With this proposal, {evaluation.grant.character.name} continuing eligibility from time {row['from_tick']} {end} still needs resolution before strict saving.",
                            _ref(evaluation.grant_id, 'grant')))
                    option = self.tree.option(root, 'Correct original records · ' + template['description'], edits,
                        fixed=[root] if all(_passed(rows, goal.from_tick, goal.until_tick) for goal in goals) else [], children=children,
                        requirements=requirements, assumptions=['Review evidence for each actual record owner throughout its full existing scope.',
                            'Complete captured continuing histories, including uncertain occurrence placements, were checked for the reported source proposals.'])
                    if len(goals) > 1:
                        option['cost']['assumptions'].extend(
                            f"Also preserve continuing eligibility from time {goal.from_tick} "
                            + ('onward.' if goal.until_tick is None else f"until time {goal.until_tick} exclusive.")
                            for goal in goals if goal.pk != evaluation.pk)
                    option['unexamined'].extend(template['unexamined'])
                    option['unexamined'].append('Other affected operational rules, acquisition, availability and authorization remain for the save policy to check; no minimum is claimed.')
            if len(self.tree.data['options']) == first:
                child = self.unfinished('RETENTION_SOURCE_EVIDENCE_REQUIRED', 'Review this original producer, earlier source choices or missing history evidence before selecting a correction.')
                self.tree.option(root, 'Source history needs further review', [], children=[child])


def add_source_options(tree, root, wiki, evaluation, account_id, fixed_constraints, proposed_ratings, *, templates=None):
    parent = temporal_continuation()
    if parent:
        parent.bind({'kind': AUTHOR_RETENTION_SOURCE_PROFILE, 'world': str(wiki.pk), 'principal': str(account_id),
            'source': wiki.edit_counter, 'base_evaluation': str(evaluation.pk)})
    findings = list(evaluation.grant.retention_evaluations.filter(source_edit=evaluation.source_edit)
        .exclude(status='outside').exclude(pk=evaluation.pk).order_by('from_tick')[:64])
    goals = [evaluation, *findings[:63]]
    if proposed_ratings:
        needed = {check['trait_id'] for goal in goals for rule in goal.rules
            for check in rule.get('checks', []) if check['status'] != 'passed'}
        if not set(proposed_ratings) <= needed:
            raise CgsError(422, 'INVALID_REPAIR_RATINGS', 'Provide proposed values only for the unmet rating conditions in this review.')
    builder = SourceGoals(tree, wiki, account_id, fixed_constraints, proposed_ratings)
    first = len(tree.data['options'])
    builder.options(root, evaluation, {}, (str(evaluation.grant_id),),
        templates if len(goals) == 1 else None, goals=goals)
    if len(findings) > 63:
        marker = builder.unfinished('ROOT_SOURCE_INTERVALS_UNFINISHED',
            'Additional continuing intervals remain outside this bounded source review.')
        for option in tree.data['options'][first:]:
            if option['id'] in root['options']:
                option['downstream_issue_ids'].append(marker['id'])
    # Prefer verified root scopes with fewer discovered record changes. This
    # orders the bounded candidates and does not establish a global minimum.
    identities = {option['id'] for option in tree.data['options'][first:] if option['id'] in root['options']}
    ranked = sorted((option for option in tree.data['options'] if option['id'] in identities),
        key=lambda option: (root['id'] not in option['fixed_issue_ids'], len(option['edits'])))
    order = iter(ranked)
    tree.data['options'] = [next(order) if option['id'] in identities else option for option in tree.data['options']]
    order = iter(option['id'] for option in ranked)
    root['options'] = [next(order) if identity in identities else identity for identity in root['options']]
