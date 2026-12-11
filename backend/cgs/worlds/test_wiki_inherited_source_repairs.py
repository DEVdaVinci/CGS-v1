from copy import deepcopy
import json
from django.db import connection
from django.test import TransactionTestCase, override_settings
from . import test_wiki_temporal_grants as fixtures
from .models import WikiAssertion, WikiLearnedAbility
from .wiki_retention_source_questions import source_hypothesis, source_hypothesis_intervals
from .wiki_temporal_grants import capture_grant_question, grant_answer_intervals
from .wiki_temporal_runtime import retire_runtime_logins
from .test_wiki import repair_preview_post

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class InheritedSourceRepairTests(TransactionTestCase):
    setUp = fixtures.TemporalGrantTests.setUp
    sign_in = fixtures.TemporalGrantTests.sign_in
    post = fixtures.TemporalGrantTests.post
    apply = fixtures.TemporalGrantTests.apply
    entry = fixtures.TemporalGrantTests.entry
    fact = fixtures.TemporalGrantTests.fact
    runtime = fixtures.TemporalGrantTests.runtime
    definition = fixtures.TemporalGrantTests.definition
    grant = fixtures.TemporalGrantTests.grant
    corpus = fixtures.TemporalGrantTests.corpus

    def source_case(self):
        training,fact,grants,other=self.class_case(own_override=False)
        command=self.command(grants[0],fact)
        base=grants[0].retention_evaluations.get(pk=command['base_evaluation'])
        return grants[0],base,WikiAssertion.objects.get(pk=fact),command

    def test_class_application_and_pending_save_restore_under_the_original_role_contract(self):
        from .test_wiki_retention_source_repairs import RetentionSourceRepairTests
        RetentionSourceRepairTests.test_populated_source_application_and_pending_save_restore_under_intended_roles(self)

    def test_nested_source_preview_restores_its_captured_goals_and_resumes_in_a_real_child(self):
        from unittest.mock import patch
        from django.db.migrations.executor import MigrationExecutor
        from psycopg import sql
        from .models import WikiRuleWork,WikiWorld,MutationReceipt
        from .wiki_temporal_work import TemporalContinuation
        from .wiki_work_budget import WorkBudgetExceeded
        administrator=dict(connection.settings_dict)
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            command=self.command(grants[0],fact)
            head=WikiWorld.objects.get(pk=self.world).edit_counter
            receipts=MutationReceipt.objects.filter(world_id=self.world).count()
            original,interrupted=TemporalContinuation.store,[]
            def checkpoint(cache,key,value):
                original(cache,key,value)
                regions=value.get('regions',{}) if key=='active_source' else {}
                captured=cache.state.get('inventory',{}).get('grant',{}).get('id')
                if captured==str(grants[1].pk) and regions.get('complete') and regions.get('pending') and not interrupted:
                    interrupted.append(True)
                    raise WorkBudgetExceeded('test restart while checking another captured continuing goal')
            with patch.object(TemporalContinuation,'store',new=checkpoint):
                reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+command['base_evaluation']+'/repairs',
                    {'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2})
            self.assertEqual(reply.status_code,202,reply.json())
            self.assertTrue(interrupted)
            work=WikiRuleWork.objects.get(pk=reply.json()['id'])
            self.assertEqual(len(work.cursor['temporal']['goals']),2)
            stored=deepcopy((work.payload,work.result,work.cursor))
            runtime=dict(connection.settings_dict)
            try:
                connection.close();connection.settings_dict.update(administrator)
                MigrationExecutor(connection).migrate([('worlds','0067_authority_target_index')])
                connection.close();connection.settings_dict.update(runtime)
                work.refresh_from_db()
                self.assertEqual((work.kind,work.state),('retention_archived_v1','rejected'))
                self.assertEqual(work.result['error']['code'],'COMPATIBLE_READER_REQUIRED')
                self.assertEqual(work.cursor,stored[2])
                self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter,head)
                self.assertEqual(WikiAssertion.objects.get(pk=fact).value,'5')
            finally:
                connection.close();connection.settings_dict.update(administrator)
                executor=MigrationExecutor(connection)
                executor.migrate(executor.loader.graph.leaf_nodes('worlds'))
                admin.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}').format(sql.Identifier(runtime['USER'])))
                admin.execute(sql.SQL('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(sql.Identifier(runtime['USER'])))
                connection.close();connection.settings_dict.update(runtime)
            work.refresh_from_db()
            self.assertEqual((work.payload,work.result,work.cursor),stored)
            self.assertEqual((work.kind,work.state),('preview_repair_ranges','pending'))
            self.inline_preview_adapter.stop()
            reply=self.browser.post(self.path+'/rule-work/'+str(work.pk)+'/preview',{},content_type='application/json',
                headers={'X-CSRFToken':self.token,'X-CGS-Retention-Repair-Version':'2'})
            self.assertEqual(reply.status_code,200,reply.json())
            self.assertTrue(any(row['subject']['kind']=='class' for option in reply.json()['options'] for row in option['edits']))
            self.assertTrue(work.process_attempts.filter(pid__isnull=False,return_code=0,receipt__isnull=True).exists())
            self.assertEqual(WikiWorld.objects.get(pk=self.world).edit_counter,head)
            self.assertEqual(MutationReceipt.objects.filter(world_id=self.world).count(),receipts)
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_user')
            self.assertEqual(cursor.fetchone()[0],administrator['USER'])

    def test_class_preview_exposes_the_other_holder_and_combines_explicit_record_choices(self):
        self.assert_class_preview()

    def test_explicit_parent_rating_is_checked_against_each_affected_holder(self):
        self.assert_class_preview(proposed='12')

    def assert_class_preview(self, *, proposed=None):
        from .models import WikiRetentionRepairApplication
        from .wiki_rule_wire import retention_repair_validator
        from .wiki_retention import retention_assessment
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            command=self.command(grants[0],fact)
            reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+command['base_evaluation']+'/repairs',
                {'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2,
                    **({'proposed_ratings':json.dumps({self.trait:proposed})} if proposed else {})})
            self.assertEqual(reply.status_code,200,reply.json())
            tree=reply.json()
            retention_repair_validator('RetentionRepairTreeV2',2).validate(tree)
            root=tree['root_issue_ids'][0]
            option=next(row for row in tree['options'] if root in row['fixed_issue_ids'])
            self.assertEqual(option['edits'][0]['subject'],{'kind':'class','id':training})
            reasons={row['id']:row for row in tree['reasons']}
            child=next(row for row in tree['issues'] if row['id'] in option['downstream_issue_ids']
                and any('Sora' in reasons[key]['actual']['value'] for key in row['reason_ids']))
            continuation=next(row for row in tree['options'] if child['id'] in row['fixed_issue_ids'])
            self.assertEqual(continuation['edits'][0]['subject'],{'kind':'character','id':other})
            self.assertTrue(all(edit['value']['decimal']==(proposed or '10') for edit in option['edits']+continuation['edits']))
            identity=self.apply({**command,'edits':option['edits']+continuation['edits']})
            self.assertEqual(len(WikiRetentionRepairApplication.objects.get(pk=identity).edits),2)
            for grant in grants:
                for tick in (0,2,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')

    def test_delivered_source_provider_retains_its_checkpoint_reader_and_actual_child_executor(self):
        from unittest.mock import patch
        from .models import WikiRuleWork,WikiWorld,MutationReceipt
        from .test_wiki_retention_source_repairs import RetentionSourceRepairTests
        from .wiki_preview_profiles import LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE
        from .wiki_temporal_work import TemporalContinuation
        from .wiki_work_budget import WorkBudgetExceeded
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            grant,base,fact,command=RetentionSourceRepairTests.source_case(self)
            before=(WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count())
            original,interrupted=TemporalContinuation.store,[]
            def checkpoint(cache,key,value):
                original(cache,key,value)
                regions=value.get('regions',{}) if key=='active_source' else {}
                if regions.get('complete') and regions.get('pending') and not interrupted:
                    interrupted.append(True)
                    raise WorkBudgetExceeded('test retained delivered source-provider progress')
            with patch('cgs.worlds.wiki_preview_work.author_preview_provider',return_value=LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE),patch.object(TemporalContinuation,'store',new=checkpoint):
                reply=repair_preview_post(self.browser, self.path+'/retention-evaluations/'+str(base.pk)+'/repairs',
                    {'base_edit':self.edit,'from_tick':0,'keep_access':True,'repair_version':2})
            self.assertEqual(reply.status_code,202,reply.json())
            self.assertTrue(interrupted)
            work=WikiRuleWork.objects.get(pk=reply.json()['id'])
            saved=deepcopy(work.cursor)
            self.assertNotIn('goals',saved['temporal'])
            path=self.path+'/rule-work/'+str(work.pk)+'/preview'
            attempts=work.process_attempts.count()
            future={**work.payload,'provider_profile':'cgs.retention-source-repair.future'}
            WikiRuleWork.objects.filter(pk=work.pk).update(payload=future)
            denied=self.browser.post(path,{},content_type='application/json',headers={'X-CSRFToken':self.token,'X-CGS-Retention-Repair-Version':'2'})
            self.assertEqual(denied.status_code,409,denied.json())
            work.refresh_from_db()
            self.assertEqual(work.cursor,saved)
            self.assertEqual(work.process_attempts.count(),attempts)
            WikiRuleWork.objects.filter(pk=work.pk).update(payload={**work.payload,'provider_profile':LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE})
            self.inline_preview_adapter.stop()
            reply=self.browser.post(path,{},content_type='application/json',headers={'X-CSRFToken':self.token,'X-CGS-Retention-Repair-Version':'2'})
            self.assertEqual(reply.status_code,200,reply.json())
            work.refresh_from_db()
            self.assertEqual(work.payload['provider_profile'],LEGACY_AUTHOR_RETENTION_SOURCE_PROFILE)
            self.assertNotIn('goals',work.cursor['temporal'])
            self.assertTrue(work.process_attempts.filter(pid__isnull=False,return_code=0,receipt__isnull=True).exists())
            self.assertEqual(self.browser.get(path,headers={'X-CGS-Retention-Repair-Version':'2'}).json(),reply.json())
            self.assertEqual((WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count()),before)

    def command(self, grant, fact):
        from .wiki_retention_source_writes import source_record_scope
        fact=WikiAssertion.objects.select_related('entry').get(pk=fact)
        base=grant.retention_evaluations.filter(from_tick=0).latest('source_edit')
        return {'op':'apply_retention_repair','version':2,'base_evaluation':str(base.pk),
            'goal':'continuing_eligibility','source':{'kind':'source','id':self.source},'policy':'strict',
            'edits':[{'subject':{'kind':'class','id':str(fact.entry_id)},'field':'actual_rating',
                'qualifier':{'kind':'trait','id':self.trait},'action':'correct_source',
                'value':{'kind':'quantity','decimal':'10','unit':'rating_level'},'effective':source_record_scope(fact)}]}

    def test_shared_source_strict_rejection_and_flag_keep_another_holders_own_override(self):
        from .models import MutationReceipt,WikiAssertionEventBoundary,WikiRetentionEvaluation,WikiRetentionRepairApplication,WikiWorld
        from .wiki_retention import retention_assessment
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            command=self.command(grants[0],fact)
            def state():
                return (WikiWorld.objects.get(pk=self.world).edit_counter,MutationReceipt.objects.filter(world_id=self.world).count(),
                    list(WikiAssertion.objects.filter(entry__wiki_id=self.world).order_by('pk').values()),
                    list(WikiRetentionEvaluation.objects.filter(grant__in=grants).order_by('pk').values()))
            before=deepcopy(state())
            boundaries=list(WikiAssertionEventBoundary.objects.filter(assertion_id=fact).values())
            self.assertTrue(boundaries)
            reply=self.post(command)
            self.assertEqual(reply.status_code,422,reply.json())
            self.assertEqual(state(),before)
            self.assertFalse(WikiRetentionRepairApplication.objects.exists())
            identity=self.apply({**command,'policy':'flag'})
            self.assertEqual(WikiRetentionRepairApplication.objects.get(pk=identity).successor_evaluation.status,'passed')
            self.assertEqual(retention_assessment(grants[0],2)[1],'passed')
            self.assertEqual(retention_assessment(grants[1],2)[1],'failed')
            self.assertEqual(retention_assessment(grants[1],3)[1],'passed')
            self.assertEqual(WikiAssertion.objects.get(entry_id=other,field='actual_rating').value,'3')
            self.assertEqual(list(WikiAssertionEventBoundary.objects.filter(assertion_id=fact).values()),boundaries)

    def test_combined_class_and_explicit_other_holder_source_corrections_resolve_both_goals(self):
        from .models import WikiRetentionRepairApplication
        from .wiki_retention import retention_assessment
        from .wiki_retention_source_writes import source_record_scope
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict['NAME'])
            training,fact,grants,other=self.class_case()
            command=self.command(grants[0],fact)
            own=WikiAssertion.objects.get(entry_id=other,field='actual_rating')
            command['edits'].append({'subject':{'kind':'character','id':other},'field':'actual_rating',
                'qualifier':{'kind':'trait','id':self.trait},'action':'correct_source',
                'value':{'kind':'quantity','decimal':'10','unit':'rating_level'},'effective':source_record_scope(own)})
            identity=self.apply(command)
            self.assertEqual(len(WikiRetentionRepairApplication.objects.get(pk=identity).edits),2)
            for grant in grants:
                for tick in (0,2,3,4,7,8,10):self.assertEqual(retention_assessment(grant,tick)[1],'passed')
            own.refresh_from_db()
            self.assertEqual((own.from_tick,own.until_tick,own.value),(1,3,'10'))

    def class_case(self, *, own_override=True):
        self.holder = self.entry('Mira', 'person')
        other = self.entry('Sora', 'person')
        training = self.entry('Training class', 'class')
        self.trait = self.entry('Focus', 'trait')
        self.ability = self.entry('Ward Step', 'ability')
        self.source = self.entry('Original training evidence', 'source')
        fact = self.fact(training, 'actual_rating', '5', qualifier_id=self.trait)
        opening = self.apply({'op':'record_event','name':'Class training completion','date_precision':'bounded',
            'tick':None,'start_tick':4,'end_tick':8})
        basis={'basis':'world_authored_canon','source_id':self.source}
        self.apply({**basis,'op':'record_canonical_history','intent':'canonical_history','event_id':opening,
            'entry_id':training,'field':'actual_rating','qualifier_id':self.trait,'value':'10',
            'declaration':'value','persistence':'standing','end_assertion_id':fact})
        self.apply({**basis,'op':'record_history_coverage','entry_id':training,'field':'actual_rating',
            'qualifier_id':self.trait,'selection':'slot','scope':'all_producers','initial_state_complete':False,
            'from':{'kind':'event','event_id':opening},'through':{'kind':'tick','tick':10}})
        for holder in (self.holder, other):
            self.fact(holder,'character_class',training)
            for field,selection in [('actual_rating','slot'),('character_class','slot'),('species','slot'),('extra_class','collection')]:
                self.apply({**basis,'op':'record_history_coverage','entry_id':holder,'field':field,
                    **({'qualifier_id':self.trait} if field=='actual_rating' else {}),
                    'selection':selection,'scope':'all_producers','initial_state_complete':True,
                    'from':{'kind':'tick','tick':0},'through':{'kind':'tick','tick':10}})
        if own_override:
            self.fact(other,'actual_rating','3',start=1,until_tick=3,qualifier_id=self.trait)
        definition=self.definition('retention')
        definition['effective']['terms'].append({'kind':'upper','tick':11,'inclusive':False})
        first=self.grant(definition,0)
        second=self.apply({'op':'record_learned_ability','character_id':other,'ability_id':self.ability,'learned_at':0,'policy':'flag'})
        grants=[first,WikiLearnedAbility.objects.get(pk=second)]
        return training,fact,grants,other

    def test_shared_class_source_preserves_own_override_and_every_uncertain_event_placement(self):
        with self.runtime() as (admin, previous, retired):
            retire_runtime_logins(admin, retired_roles=[retired], database=connection.settings_dict["NAME"])
            training,fact,grants,other=self.class_case()
            snapshots=[capture_grant_question(grant,'retention',self.owner.pk,self.edit) for grant in grants]
            predicted=[source_hypothesis_intervals(source_hypothesis(snapshot,{fact:'10'})) for snapshot in snapshots]
            def answer(rows,tick):
                return next(row['conclusions'] for row in rows if row['from_tick']<=tick and (row['until_tick'] is None or tick<row['until_tick']))
            self.assertEqual(answer(predicted[0],2),['passed'])
            self.assertEqual(answer(predicted[1],2),['failed'])
            self.assertEqual(answer(predicted[1],3),['passed'])
            for rows in predicted:
                for tick in (0,3,4,7,8,10):self.assertEqual(answer(rows,tick),['passed'])
            original=WikiAssertion.objects.filter(pk=fact).values().get()
            self.apply({'op':'correct_fact','assertion_id':fact,'value':'10','citation_id':self.source,'source':'Reviewed class-source correction'})
            corrected=WikiAssertion.objects.filter(pk=fact).values().get()
            for key in ('from_tick','until_tick','opened_by_id','closed_by_id'):self.assertEqual(corrected[key],original[key])
            for grant,snapshot,expected in zip(grants,snapshots,predicted):
                actual=grant_answer_intervals(capture_grant_question(grant,'retention',self.owner.pk,self.edit))[0]
                shape=lambda rows:[(row['from_tick'],row['until_tick'],row['conclusions']) for row in rows]
                self.assertEqual(shape(actual),shape(expected))
                with self.assertNumQueries(0):grant_answer_intervals(json.loads(json.dumps(snapshot)))
