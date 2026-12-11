from copy import deepcopy
from itertools import product, islice
import json
from django.db import connection
from django.test import TransactionTestCase, override_settings
from . import test_wiki_inherited_source_repairs as inherited
from . import test_wiki_repair_ranges as ranges
from .models import WikiAssertion, WikiWorld, MutationReceipt
from .wiki_retention import retention_assessment
from .wiki_retention_source_writes import source_record_scope
from .wiki_temporal_runtime import retire_runtime_logins
from .test_wiki_expressions import call, quantity
from .test_wiki import repair_preview_post

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class CoupledSourceRepairTests(TransactionTestCase):
    setUp=inherited.InheritedSourceRepairTests.setUp
    sign_in=inherited.InheritedSourceRepairTests.sign_in
    post=inherited.InheritedSourceRepairTests.post
    entry=inherited.InheritedSourceRepairTests.entry
    fact=inherited.InheritedSourceRepairTests.fact
    runtime=inherited.InheritedSourceRepairTests.runtime
    definition=inherited.InheritedSourceRepairTests.definition
    grant=inherited.InheritedSourceRepairTests.grant
    class_case=inherited.InheritedSourceRepairTests.class_case
    command=inherited.InheritedSourceRepairTests.command

    constraint=ranges.RepairRangeTests.constraint
    rating=ranges.RepairRangeTests.rating

    def apply(self,command,*args,**kwargs):
        if command['op']=='record_learned_ability' and command['character_id']!=self.holder:
            if not getattr(self,'peer_ability',None):
                self.peer_ability=self.entry('Dated credential','ability')
                for start,end,minimum in ((0,2,'10'),(2,3,'20'),(3,11,'10')):
                    definition=self.definition('retention')
                    definition['entry']=self.peer_ability
                    definition['expression']['args'][0]['args'][1]['value']['decimal']=minimum
                    definition['effective']={'kind':'constraints','terms':[{'kind':'lower','tick':start,'inclusive':True},
                        {'kind':'upper','tick':end,'inclusive':False}]}
                    inherited.InheritedSourceRepairTests.apply(self,{'op':'save_definition_revision','version':1,'supersedes':None,'definition':definition,'policy':'flag'})
            command={**command,'ability_id':self.peer_ability}
        return inherited.InheritedSourceRepairTests.apply(self,command,*args,**kwargs)

    def test_same_original_record_can_satisfy_two_dated_goals_without_rewriting_the_class_value(self):
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            self.constraint(self.holder,self.trait,call('O03.LE',self.rating(self.trait),quantity('15','rating_level')),self.source,tick=0)
            command=self.command(grants[0],fact)
            before=(WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values()))
            reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+command['base_evaluation']+'/repairs',
                {'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2})
            self.assertEqual(reply.status_code,200,reply.json())
            tree=reply.json()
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
                    for parts in islice(product(*children),64):
                        edits=option['edits']+[edit for group in parts for edit in group]
                        values={}
                        for edit in edits:
                            if edit['effective']['kind']!='source_record':break
                            identity=edit['effective']['record']['id'];value=edit['value']['decimal']
                            if identity in values and values[identity]!=value:break
                            values[identity]=value
                        else:answers.append(edits)
                return answers
            plans=close(tree['root_issue_ids'][0])
            self.assertTrue(plans,'The grouped dated requirements need a closed original-record plan.')
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values())),before)
            own=WikiAssertion.objects.get(entry_id=other,field='actual_rating')
            command['edits'].append({'subject':{'kind':'character','id':other},'field':'actual_rating',
                'qualifier':{'kind':'trait','id':self.trait},'action':'correct_source',
                'value':{'kind':'quantity','decimal':'20','unit':'rating_level'},'effective':source_record_scope(own)})
            expected={edit['effective']['record']['id']:edit['value']['decimal'] for edit in command['edits']}
            generated=next((edits for edits in plans if {edit['effective']['record']['id']:edit['value']['decimal'] for edit in edits}==expected),None)
            self.assertIsNotNone(generated,'Offer the valid distinct-record values without substituting shared class20.')
            grouped=next(row for row in tree['issues'] if any('dated conditions together' in reason['actual']['value'] for reason in tree['reasons'] if reason['id'] in row['reason_ids']))
            grouped_option=next(option for option in tree['options'] if grouped['id'] in option['fixed_issue_ids'])
            self.assertEqual(len(grouped_option['requirements']),2)
            self.assertEqual({item['condition']['operator'] for item in grouped_option['requirements']},{'O04'})
            self.assertEqual({row['id'] for item in grouped_option['requirements'] for row in item['evidence'] if row['kind']=='retention_evaluation'},
                {str(row.pk) for row in grants[1].retention_evaluations.filter(source_edit=grants[1].retention_evaluations.latest('source_edit').source_edit,from_tick__in=(1,2))})
            command['edits']=list({edit['effective']['record']['id']:edit for edit in generated}.values())
            invalid=deepcopy(command);invalid['edits'][0]['value']['decimal']='20'
            denied=self.post(invalid)
            self.assertEqual(denied.status_code,422,denied.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),
                list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values())),before)
            identity=self.apply(command)
            for grant in grants:
                for tick in (0,1,2,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')
            self.assertEqual(WikiAssertion.objects.get(pk=fact).value,'10')
            own.refresh_from_db();self.assertEqual((own.value,own.from_tick,own.until_tick),('20',1,3))
            print('COUPLED_SOURCE_GENERATED_PLAN='+json.dumps({'preview_closed_plans':len(plans),'valid_strict_application':identity,
                'distinct_records':2,'class_value':'10','own_value':'20','own_scope':[1,3],
                'peer_thresholds':[[0,2,'10'],[2,3,'20'],[3,11,'10']],'root_fixed_ceiling':'15',
                'preview_and_invalid_plan_canonical_state_unchanged':True}),flush=True)

    def test_retained_provider_v2_populated_checkpoint_restores_and_resumes_in_its_original_child(self):
        from unittest.mock import patch
        from .wiki_preview_profiles import PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE
        with patch('cgs.worlds.wiki_preview_work.author_preview_provider',return_value=PREVIOUS_AUTHOR_RETENTION_SOURCE_PROFILE):
            inherited.InheritedSourceRepairTests.test_nested_source_preview_restores_its_captured_goals_and_resumes_in_a_real_child(self)


    def test_grouped_numeric_range_preserves_its_fixed_feasibility_evidence(self):
        with self.runtime() as (admin,previous,retired):
            retire_runtime_logins(admin,retired_roles=[retired],database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            for tick in (1,2):self.constraint(other,self.trait,call('O03.LE',self.rating(self.trait),quantity('25','rating_level')),self.source,tick=tick)
            self.constraint(self.holder,self.trait,call('O03.LE',self.rating(self.trait),quantity('15','rating_level')),self.source,tick=0)
            command=self.command(grants[0],fact)
            reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+command['base_evaluation']+'/repairs',{'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2})
            self.assertEqual(reply.status_code,200,reply.json())
            tree=reply.json()
            option=next(option for option in tree['options'] if any(edit['subject']['id']==other and edit['value']['decimal']=='20' for edit in option['edits']) and option['fixed_issue_ids'])
            fixed=[item for item in option['requirements'] if any(row['kind']=='operational_evaluation' for row in item['evidence'])]
            print('GROUPED_FIXED_CONDITIONS_VERIFIED='+json.dumps({'description':option['description'],'fixed_conditions_shown':len(fixed),'expected_at_least':2,'condition_operators':[item['condition']['operator'] for item in option['requirements']]}),flush=True)
            self.assertEqual(len(fixed),2,'Preserve the fixed feasibility predicates used for both dated numeric regions.')
