import concurrent.futures
import unittest

from auto_resume import configure, observe, collect
from resume import dispatch, rules, set_rule_enabled
import test_resume
from test_plugin import NOW, snapshot

TURN = '01a1b120-0000-7000-8000-000000000001'


class AutoResume(unittest.TestCase):
    setUp = test_resume.Resume.setUp
    tearDown = test_resume.Resume.tearDown

    def event(self, **extra):
        return {'hook_event_name':'PostModelRequest','status':'failed','model':'gpt-test',
                'session_id':test_resume.THREAD,'turn_id':TURN,**extra}

    def enable(self):
        self.turn['id'] = TURN
        self.turn['completedAt'] = NOW-70
        self.store.put('snapshot',snapshot(100,at=NOW-80))
        configure(self.store, {'enabled':True,'confirm_send':True}, NOW-100)

    def capture(self, **extra):
        return observe(self.event(**extra), self.store.root, NOW-80)

    def process(self):
        collect(self.store,self.rpc,snapshot(50),NOW)

    def test_disabled_default_and_explicit_consent(self):
        self.store.put('snapshot',snapshot(100))
        self.assertEqual(self.capture(),{})
        self.assertEqual(rules(self.store),[])
        with self.assertRaises(ValueError): configure(self.store,{'enabled':True})

    def test_typed_failure_arms_once_then_uses_existing_dispatch_and_bridge(self):
        self.enable(); self.capture(); self.process(); self.process()
        self.assertEqual(len(rules(self.store)),1)
        self.assertEqual(rules(self.store)[0]['trigger'],'quota_stop')
        self.sender.assert_not_called()
        dispatch(self.store,self.rpc,snapshot(50),NOW,self.sender,lambda:True)
        dispatch(self.store,self.rpc,snapshot(50),NOW,self.sender,lambda:True)
        self.sender.assert_called_once_with(test_resume.THREAD,'继续')

    def test_hook_ignores_error_prose_and_completed_or_cancelled_attempts(self):
        self.enable()
        for status in ('completed','cancelled'):
            self.capture(status=status,error='usageLimitExceeded')
        self.process(); self.assertEqual(rules(self.store),[])
        self.capture(error='usageLimitExceeded')
        self.turn['error']={'codexErrorInfo':'rateLimitExceeded'}
        self.process(); self.assertEqual(rules(self.store),[])

    def test_missing_terminal_event_is_not_forged(self):
        self.enable(); self.capture()
        self.turn.update(status='interrupted',completedAt=None,error=None)
        self.process(); self.assertEqual(rules(self.store),[])
        self.turn.update(status='failed',completedAt=NOW-70,error={'codexErrorInfo':'usageLimitExceeded'})
        self.process(); self.assertEqual(len(rules(self.store)),1)

    def test_does_not_scan_history_or_other_threads(self):
        self.enable(); self.process(); self.assertEqual(rules(self.store),[])
        self.capture(); self.turn['id']='new-manual-turn'; self.process()
        self.assertEqual(rules(self.store),[])

    def test_subagent_and_caller_mismatch_do_not_arm(self):
        self.enable(); self.capture(agent_id='worker')
        observe(self.event(),self.store.root,NOW-80,caller_thread_id='wrong')
        self.process(); self.assertEqual(rules(self.store),[])

    def test_existing_disabled_manual_rule_is_not_enabled_or_overwritten(self):
        self.enable(); test_resume.Resume.save(self,message='custom')
        set_rule_enabled(self.store,{'thread_id':test_resume.THREAD,'enabled':False,'expected_revision':1},self.factory)
        self.capture(); self.process()
        r=rules(self.store)[0]
        self.assertFalse(r['enabled']); self.assertEqual(r['message'],'custom')

    def test_disable_cancels_only_auto_owned_rule(self):
        self.enable(); self.capture(); self.process()
        configure(self.store,{'enabled':False},NOW)
        self.assertFalse(rules(self.store)[0]['enabled'])
        dispatch(self.store,self.rpc,snapshot(50),NOW,self.sender,lambda:True)
        self.sender.assert_not_called()

    def test_manual_edit_is_not_changed_by_global_disable(self):
        self.enable(); self.capture(); self.process()
        test_resume.Resume.save(self,message='manual replacement')
        configure(self.store,{'enabled':False},NOW)
        self.assertTrue(rules(self.store)[0]['enabled'])
        self.assertEqual(rules(self.store)[0]['message'],'manual replacement')

    def test_concurrent_hooks_and_collectors_do_not_create_duplicate_rules(self):
        self.enable()
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _:self.capture(),range(5)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _:self.process(),range(5)))
        self.assertEqual(len(rules(self.store)),1)

    def test_in_progress_or_approval_protection_remains(self):
        self.enable(); self.capture(); self.process()
        for status in ({'type':'active'},{'type':'idle','activeFlags':['waitingOnApproval']}):
            self.thread['status']=status
            dispatch(self.store,self.rpc,snapshot(50),NOW,self.sender,lambda:True)
        self.sender.assert_not_called()

    def test_account_change_and_stale_snapshot_are_not_observed(self):
        self.enable(); self.store.put('snapshot',snapshot(100,account='other'))
        self.capture(); self.process(); self.assertEqual(rules(self.store),[])
        self.store.put('snapshot',snapshot(100,at=NOW-300))
        self.capture(); self.process(); self.assertEqual(rules(self.store),[])


if __name__=='__main__': unittest.main()
