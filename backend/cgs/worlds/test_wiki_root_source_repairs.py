from copy import deepcopy
from itertools import product,islice
import json
from django.db import connection
from django.test import TransactionTestCase,override_settings
from . import test_wiki_retention_source_repairs as source_fixtures
from . import test_wiki_inherited_source_repairs as inherited_fixtures
from .models import WikiAssertion,WikiWorld,MutationReceipt
from .wiki_temporal_runtime import retire_runtime_logins
from .wiki_retention_source_writes import source_record_scope
from .wiki_retention import retention_assessment
from .test_wiki import repair_preview_post

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RootSourceRepairTests(TransactionTestCase):
    setUp=source_fixtures.RetentionSourceRepairTests.setUp
    sign_in=source_fixtures.RetentionSourceRepairTests.sign_in
    post=source_fixtures.RetentionSourceRepairTests.post
    apply=source_fixtures.RetentionSourceRepairTests.apply
    entry=source_fixtures.RetentionSourceRepairTests.entry
    fact=source_fixtures.RetentionSourceRepairTests.fact
    runtime=source_fixtures.RetentionSourceRepairTests.runtime
    corpus=source_fixtures.RetentionSourceRepairTests.corpus
    definition=source_fixtures.RetentionSourceRepairTests.definition
    grant=source_fixtures.RetentionSourceRepairTests.grant
    source_case=source_fixtures.RetentionSourceRepairTests.source_case
    source_tree=source_fixtures.RetentionSourceRepairTests.source_tree
    class_case=inherited_fixtures.InheritedSourceRepairTests.class_case
    command=inherited_fixtures.InheritedSourceRepairTests.command

    def test_root_review_retains_a_closed_plan_for_both_original_producers(self):
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            grant,base,fact,command=self.source_case(later='5')
            before=(WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values()))
            original_findings=list(grant.retention_evaluations.order_by('pk').values())
            original_proofs=list(grant.temporal_proofs.order_by('pk').values())
            tree=self.source_tree(base)
            from .wiki_rule_wire import retention_repair_validator
            retention_repair_validator('RetentionRepairTreeV2',2).validate(tree)
            by_issue={row['id']:[option for option in tree['options'] if option['id'] in row['options']] for row in tree['issues']}
            def close(issue,path=()):
                if issue in path:return []
                answers=[]
                for option in by_issue[issue]:
                    if issue not in option['fixed_issue_ids']:continue
                    children=[close(child,path+(issue,)) for child in option['downstream_issue_ids']]
                    if any(not rows for rows in children):continue
                    for parts in islice(product(*children),64):answers.append(option['edits']+[edit for group in parts for edit in group])
                return answers
            plans=close(tree['root_issue_ids'][0])
            self.assertTrue(plans,'Offer the complete original-record plan from the earliest review.')
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values())),before)
            later=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',qualifier_id=self.trait,opened_by__isnull=False)
            second=deepcopy(command['edits'][0]);second['effective']=source_record_scope(later)
            command['edits'].append(second)
            generated=next(edits for edits in plans if len({edit['effective']['record']['id'] for edit in edits})==2)
            command['edits']=list({edit['effective']['record']['id']:edit for edit in generated}.values())
            denied=self.post({**command,'edits':command['edits'][:1]})
            self.assertEqual(denied.status_code,422,denied.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values())),before)
            identity=self.apply(command)
            current={row['id']:row for row in grant.retention_evaluations.values()}
            self.assertTrue(all(current[row['id']]==row for row in original_findings))
            current={row['id']:row for row in grant.temporal_proofs.values()}
            self.assertTrue(all(current[row['id']]==row for row in original_proofs))
            for tick in (0,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')
            print('SAME_GRANT_ROOT_SOURCE_PLAN='+json.dumps({'root_interval':[base.from_tick,base.until_tick],'preview_closed_plans':len(plans),'valid_strict_application':identity,'distinct_records':2,'source_values':['10','10'],'uncertain_transition':[4,8],'preview_canon_unchanged':True}),flush=True)

    def test_root_plan_preserves_an_already_qualified_later_producer(self):
        self.assert_passed_producer()

    def test_explicit_root_value_preserves_the_later_qualified_producer(self):
        self.assert_passed_producer(proposed='12')

    def assert_passed_producer(self, *, proposed=None):
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            grant,base,fact,command=self.source_case()
            later=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',qualifier_id=self.trait,opened_by__isnull=False)
            preserved=WikiAssertion.objects.filter(pk=later.pk).values().get()
            reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+str(base.pk)+'/repairs',
                {'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2,
                 **({'proposed_ratings':json.dumps({self.trait:proposed})} if proposed else {})})
            self.assertEqual(reply.status_code,200,reply.json())
            tree=reply.json();root=tree['root_issue_ids'][0]
            option=next(row for row in tree['options'] if root in row['fixed_issue_ids'])
            self.assertEqual(len(option['edits']),1)
            self.assertEqual(option['edits'][0]['effective']['record']['id'],str(fact.pk))
            self.assertEqual(option['edits'][0]['value']['decimal'],proposed or '10')
            self.assertTrue(any('from time 8 until time 11 exclusive' in row for row in option['cost']['assumptions']))
            self.apply({**command,'edits':option['edits']})
            self.assertEqual(WikiAssertion.objects.filter(pk=later.pk).values().get(),preserved)
            for tick in (0,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')

    def test_retained_v3_checkpoint_restores_and_resumes_in_its_original_child(self):
        from unittest.mock import patch
        from .wiki_preview_profiles import RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3
        with patch('cgs.worlds.wiki_preview_work.author_preview_provider',return_value=RETAINED_AUTHOR_RETENTION_SOURCE_PROFILE_V3):
            inherited_fixtures.InheritedSourceRepairTests.test_nested_source_preview_restores_its_captured_goals_and_resumes_in_a_real_child(self)

    def test_current_root_checkpoint_restores_and_resumes_in_a_real_child(self):
        inherited_fixtures.InheritedSourceRepairTests.test_nested_source_preview_restores_its_captured_goals_and_resumes_in_a_real_child(self)

    def higher_passed_case(self, *, later_value='3'):
        self.corpus(history=False)
        self.declaration['value']=later_value
        self.apply(self.declaration)
        self.apply(self.coverage)
        earlier=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',from_tick=0)
        self.apply({'op':'correct_fact','assertion_id':str(earlier.pk),'value':'20','citation_id':self.source,'source':'Explicit earlier source20'})
        early=self.definition('retention')
        early['expression']['args'][0]['args'][1]['value']['decimal']='15'
        early['effective']['terms'].append({'kind':'upper','tick':2,'inclusive':False})
        grant=self.grant(early,0)
        later=self.definition('retention')
        later['effective']={'kind':'constraints','terms':[{'kind':'lower','tick':2,'inclusive':True},{'kind':'upper','tick':11,'inclusive':False}]}
        self.apply({'op':'save_definition_revision','version':1,'supersedes':None,'definition':later,'policy':'flag'})
        base=grant.retention_evaluations.filter(from_tick=4).latest('source_edit')
        later_fact=WikiAssertion.objects.get(entry_id=self.holder,field='actual_rating',opened_by__isnull=False)
        return grant,base,earlier,later_fact

    def test_a_known_passed_varying_reading_is_not_invented_to_repair_another_trait(self):
        from uuid import uuid4
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            grant,base,earlier,later=self.higher_passed_case(later_value='10')
            agility=self.entry('Agility','trait')
            fact=self.fact(self.holder,'actual_rating','3',qualifier_id=agility)
            self.apply({**self.basis,'op':'record_history_coverage','entry_id':self.holder,'field':'actual_rating','qualifier_id':agility,
                'selection':'slot','scope':'all_producers','initial_state_complete':True,
                'from':{'kind':'tick','tick':0},'through':{'kind':'tick','tick':10}})
            definition=self.definition('retention')
            additional=deepcopy(definition['expression']['args'][0])
            pending=[additional]
            while pending:
                node=pending.pop()
                if 'clause' in node:node['clause']=str(uuid4())
                if node['kind']=='call':pending.extend(node['args']);pending.extend(node['bindings'].values())
            additional['args'][0]['bindings']['qualifier']['value']['ref']['id']=agility
            definition['expression']['args'].append(additional)
            definition['effective']={'kind':'constraints','terms':[{'kind':'lower','tick':4,'inclusive':True},{'kind':'upper','tick':8,'inclusive':False}]}
            self.apply({'op':'save_definition_revision','version':1,'supersedes':None,'definition':definition,'policy':'flag'})
            base=grant.retention_evaluations.filter(from_tick=4).latest('source_edit')
            self.assertTrue(any(check['trait_id']==self.trait and check['status']=='passed' and check['actual'] is None
                for rule in base.rules for check in rule['checks']))
            preserved=list(WikiAssertion.objects.filter(pk__in=[earlier.pk,later.pk]).order_by('pk').values())
            tree=self.source_tree(base);root=tree['root_issue_ids'][0]
            option=next(row for row in tree['options'] if root in row['fixed_issue_ids'])
            self.assertEqual(len(option['edits']),1)
            self.assertEqual(option['edits'][0]['effective']['record']['id'],fact)
            self.assertEqual(option['edits'][0]['value']['decimal'],'10')
            self.apply({'op':'apply_retention_repair','version':2,'base_evaluation':str(base.pk),'goal':'continuing_eligibility',
                'source':{'kind':'source','id':self.source},'policy':'strict','edits':option['edits']})
            self.assertEqual(list(WikiAssertion.objects.filter(pk__in=[earlier.pk,later.pk]).order_by('pk').values()),preserved)
            for tick in (0,1,2,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')

    def test_a_qualified_higher_earlier_rule_survives_the_later_source_fix(self):
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            grant,base,earlier,later_fact=self.higher_passed_case()
            old=WikiAssertion.objects.filter(pk=earlier.pk).values().get()
            head=WikiWorld.objects.get(pk=self.world).edit_counter;receipts=MutationReceipt.objects.filter(world_id=self.world).count()
            tree=self.source_tree(base);root=tree['root_issue_ids'][0]
            option=next(row for row in tree['options'] if root in row['fixed_issue_ids'])
            self.assertEqual(len(option['edits']),1)
            self.assertNotEqual(option['edits'][0]['effective']['record']['id'],str(earlier.pk))
            self.assertEqual(option['edits'][0]['value']['decimal'],'10')
            self.assertTrue(any(len(row['edits'])==2 and root not in row['fixed_issue_ids'] for row in tree['options']))
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count()),(head,receipts))
            identity=self.apply({'op':'apply_retention_repair','version':2,'base_evaluation':str(base.pk),'goal':'continuing_eligibility',
                'source':{'kind':'source','id':self.source},'policy':'strict','edits':option['edits']})
            self.assertEqual(WikiAssertion.objects.filter(pk=earlier.pk).values().get(),old)
            for tick in (0,1,2,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')
            print('ROOT_HIGHER_PASSED_PERIOD_PRESERVED='+json.dumps({'earlier_value':'20','earlier_required':'15','earlier_interval':[0,2],
                'later_source_fix':['3','10'],'later_required':'10','single_record_application':identity,'unsafe_two_record_lowering_unfixed':True,
                'earlier_record_exact':True,'preview_canon_unchanged':True}),flush=True)
