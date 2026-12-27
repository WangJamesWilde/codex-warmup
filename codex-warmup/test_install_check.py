"""Windows upgrade gate and isolation between account bindings. No real CLI."""
import tempfile
from pathlib import Path
import time
import unittest

import engine
from install_check import readiness
import resume


class UpgradeGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_empty_install_does_not_create_data(self):
        self.assertEqual('ready', readiness(self.root))
        self.assertEqual([], list(self.root.iterdir()))

    def test_legacy_account_never_reused_even_without_workspace_id(self):
        import hashlib
        from runtime import Rpc
        class Fixture:
            def call(self, method, *args):
                if method == 'account/read':
                    return {'account': {'type':'chatgpt', 'email':'demo@example.invalid'}}
                return {'ordinaryUsageAllowed':True, 'accountId':None}
        old = hashlib.sha256(b"chatgpt|demo@example.invalid||").hexdigest()
        self.assertNotEqual(old, Rpc.snapshot(Fixture())['account'])

    def test_pause_does_not_mean_exited(self):
        store = engine.Store(self.root)
        store.put('enabled', True)
        self.assertEqual('enabled', readiness(self.root))
        store.put('enabled', False)
        store.put('worker', {'pid': 54})
        self.assertEqual('draining', readiness(self.root, lambda _: True))
        self.assertEqual('draining', readiness(self.root, lambda _: None))
        self.assertEqual('ready', readiness(self.root, lambda _: False))

    def test_pause_during_startup(self):
        store = engine.Store(self.root)
        store.put('worker_last_launch', {'worker_pid': 17})
        self.assertEqual('draining', readiness(self.root, lambda n: n == 17))
        with store.db() as db:
            db.execute("INSERT INTO leases VALUES ('worker_launch','fixture',?)", (int(time.time())+10,))
        self.assertEqual('pending', readiness(self.root, lambda _: False))

    def test_legacy_pause_hides_titles_and_messages_until_rebind(self):
        store = engine.Store(self.root)
        store.put('bound_account', 'legacy')
        store.event('resume_rule_saved', 'old-title')
        with store.db() as db:
            resume.setup(db)
            db.execute("INSERT INTO resume_rules VALUES ('r','legacy','x','old-title','old-message',0,1,10,1,NULL,1,1)")
        status = store.status()
        self.assertEqual(1, status['inactive_binding_count'])
        self.assertNotIn('old-title', str(status))
        self.assertNotIn('old-message', str(status))
        store.put('binding_version', 2)
        self.assertEqual(1, len(store.status()['selected_chats']))

    def test_different_binding_not_an_active_rule(self):
        store = engine.Store(self.root)
        store.put('bound_account','new')
        store.put('binding_version', 2)
        store.put('auto_quota_resume', {'enabled': True, 'account':'old'})
        with store.db() as db:
            resume.setup(db)
            db.execute("INSERT INTO resume_rules VALUES ('r','old','x','title','private',0,1,10,1,NULL,1,1)")
        status = store.status()
        self.assertEqual([], status['selected_chats'])
        self.assertEqual(1, status['inactive_binding_count'])
        self.assertFalse(status['auto_quota_resume']['enabled'])
        self.assertEqual('private', resume.rules(store)[0]['message'])
