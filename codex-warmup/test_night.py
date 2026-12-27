"""Nightly handoff, using a local database and an in-memory Codex transport."""
import unittest
from unittest.mock import patch
import engine
import resume
import server
import test_resume
from quota_warning import warning
from runtime import Rpc, MetadataError
from test_plugin import NOW, snapshot
from test_resume import THREAD

A='aaaaaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa'
B='bbbbbbbb-bbbb-7bbb-8bbb-bbbbbbbbbbbb'
NEXT='导出已完成。接着核对空行，写完差异表就停，别发邮件。'


def weekly(used=97, end=NOW+4000, at=NOW):
    s=snapshot(at=at)
    s.update(primary=dict(usedPercent=used,windowDurationMins=10080,resetsAt=end),
             secondary=None,ordinary_usage_allowed=True,plan='prolite')
    return s


class Night(unittest.TestCase):
    tearDown=test_resume.Resume.tearDown
    def setUp(self):
        test_resume.Resume.setUp(self)
        self.turn.update(id=A,completedAt=NOW-10)
        self.store.put('snapshot',snapshot(96))
        self.store.put('resume_recovery',None)
        self.store.put('resume_only',True)
        self.data=dict(thread_id=THREAD,message='继续',trigger='night_guard',
                       confirm_send=True,run_limit=1,expected_revision=0)
        self.event=dict(hook_event_name='PostToolUse',session_id=THREAD,turn_id=A,model='gpt-fixture')

    def arm(self):
        with patch('resume.time.time',return_value=NOW-40):
            return resume.save_rule(self.store,self.data,self.factory)['rules'][0]

    def statement(self):
        return warning(self.event,self.store.root,NOW,THREAD)['hookSpecificOutput']['additionalContext']

    def mark(self, guard, **kwargs):
        data={**self.data,'trigger':'after_recovery','checkpoint_for':guard['id'],
              'expected_revision':guard['revision'],'message':NEXT,**kwargs}
        with patch('resume.time.time',return_value=NOW-20):
            return resume.save_rule(self.store,data,self.factory)

    def resume_twice(self, end=None):
        s=end or snapshot(1,reset=NOW+18000)
        self.rpc.snapshot.return_value=s
        self.store.put('resume_recovery',dict(at=NOW-1,account=s['account'],reset=s['primary']['resetsAt']))
        for i in range(2):
            resume.dispatch(self.store,self.rpc,s,NOW+i,self.sender,lambda:True)

    def test_low_hook_provides_exact_rule_and_revision(self):
        g=self.arm()
        hint=self.statement()
        for word in (THREAD,'warmup_rule_save',g['id'],'expected_revision=1','after_recovery'):
            self.assertIn(word,hint)
        self.assertLess(len(hint),500)
        self.assertFalse(warning(self.event,self.store.root,NOW,THREAD))

    def test_one_shot_fallback_no_context_submission(self):
        self.arm()
        self.resume_twice()
        self.sender.assert_called_once_with(THREAD,'继续')

    def test_no_message_on_clean_finish_unless_checkpointed(self):
        self.arm()
        self.turn.update(status='completed',error=None)
        self.resume_twice()
        self.sender.assert_not_called()

    def test_checkpointed_finish(self):
        g=self.arm()
        self.statement()
        self.assertFalse(self.mark(g)['message_sent'])
        self.turn.update(status='completed',error=None)
        self.resume_twice()
        self.sender.assert_called_once_with(THREAD,NEXT)
        self.assertEqual(resume.rules(self.store)[0]['remaining_runs'],0)

    def test_stale_guard_cannot_overwrite_an_edit(self):
        g=self.arm()
        resume.save_rule(self.store,{**self.data,'trigger':'quota_stop','message':'自己留的',
                        'expected_revision':1},self.factory)
        self.assertTrue(self.mark(g)['conflict'])
        self.assertEqual(resume.rules(self.store)[0]['message'],'自己留的')

    def test_wrong_task_cannot_take_checkpoint(self):
        g=self.arm()
        self.turn['id']=B
        self.assertTrue(self.mark(g)['conflict'])
        self.resume_twice()
        self.sender.assert_not_called()

    def test_checkpoint_after_pause_ignored(self):
        g=self.arm()
        self.store.put('enabled',False)
        self.assertTrue(self.mark(g)['conflict'])
        self.resume_twice()
        self.sender.assert_not_called()

    def test_deleted_guard_not_replaced_by_stale_checkpoint(self):
        g=self.arm()
        resume.remove_rule(self.store,g['id'])
        h=self.arm()
        self.assertNotEqual(h['id'],g['id'])
        self.assertTrue(self.mark(g)['conflict'])

    def test_single_use_only(self):
        self.data['run_limit']=None
        with self.assertRaises(ValueError):
            self.arm()

    def test_weekly_only_card_and_hint(self):
        self.store.put('snapshot',weekly(end=1780000000))
        self.assertEqual(set(self.store.status()['readable_quota']),{'secondary'})
        self.assertIn('本周',self.statement())
        self.assertIsNone(engine.choose_cycle(weekly(0),weekly(),None,NOW)[0])

    def test_weekly_only_recovery_once(self):
        self.arm()
        self.store.put('snapshot',weekly(100))
        self.rpc.snapshot.return_value=weekly(2,NOW+600000)
        with patch('resume.desktop_running',return_value=True),patch('resume.queue_message',self.sender):
            engine.tick(self.store,self.factory,NOW)
            engine.tick(self.store,self.factory,NOW+1)
        self.sender.assert_called_once_with(THREAD,'继续')
        self.rpc.warmup.assert_not_called()
        self.rpc.model_available.assert_not_called()

    def test_single_week_enables_without_luna(self):
        self.rpc.snapshot.return_value=weekly()
        with patch('engine.time.time',return_value=NOW),patch('engine.Rpc',self.factory):
            engine.enable(self.store)
        self.assertTrue(self.store.get('resume_only'))
        self.rpc.model_available.assert_not_called()

    def test_only_resume_with_two_windows_does_not_warm(self):
        with patch('engine.Rpc',self.factory),patch('engine.time.time',return_value=NOW),patch('server.launch',return_value={}):
            server.tool(self.store,'warmup_enable',dict(confirm_quota_spend=True,resume_only=True))
        self.rpc.snapshot.return_value=snapshot(0,reset=NOW+18000)
        engine.tick(self.store,self.factory,NOW)
        self.rpc.warmup.assert_not_called()
        self.rpc.model_available.assert_not_called()

    def test_unknown_quota_layout_and_false_permission(self):
        s=weekly()
        s['primary']['windowDurationMins']=123
        self.assertFalse(engine.valid(s,NOW))
        for state in (False,None):
            self.assertFalse(engine.can_use(dict(weekly(),ordinary_usage_allowed=state),NOW))
        self.assertIsNone(resume.observed_recovery(weekly(0),snapshot(98),None,NOW))

    def test_workspace_id_and_backend_permission(self):
        def snap(wid, allow):
            fake=type('Synthetic',(object,),{})()
            fake.call=lambda m,*a:({'account':{'type':'chatgpt','email':'anonymous@example.invalid'}}
                   if m=='account/read' else dict(accountId=wid,ordinaryUsageAllowed=allow,rateLimits={}))
            return Rpc.snapshot(fake)
        self.assertNotEqual(snap('one',True)['account'],snap('two',True)['account'])
        for flag in (False,None):
            self.assertTrue(snap('one',flag)['blocked'])

    def test_subsequent_turn_is_not_a_delivery_receipt(self):
        self.arm()
        self.resume_twice()
        self.turn['id']=B
        resume.observe_followup(self.store,self.rpc,snapshot(1),NOW+70)
        result=resume.rules(self.store)[0]['last_result']
        self.assertTrue(result['followup_observed'])
        self.assertFalse(result['execution_confirmed'])
        self.sender.assert_called_once()

    def test_final_metadata_error_never_counts_as_sending(self):
        self.arm()
        self.store.put('resume_recovery',dict(at=NOW-1,account='test-account'))
        self.rpc.snapshot.side_effect=MetadataError('account/rateLimits/read')
        resume.dispatch(self.store,self.rpc,snapshot(1),NOW,self.sender,lambda:True)
        self.sender.assert_not_called()
        self.assertEqual(resume.rules(self.store)[0]['remaining_runs'],1)
        self.rpc.snapshot.side_effect=None
        self.resume_twice()
        self.sender.assert_called_once()

    def test_ambiguous_timeout_cannot_trigger_replay(self):
        self.arm()
        self.sender.side_effect=TimeoutError()
        self.resume_twice()
        self.sender.assert_called_once()
        self.assertEqual(resume.rules(self.store)[0]['last_result']['state'],'unconfirmed_no_retry')
