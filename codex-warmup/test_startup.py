"""Regression cases for the desktop start button. No real account or queues."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import diagnostics
import engine
import runtime
import server
from test_night import weekly
from test_plugin import NOW, snapshot


class Helper:
    def __init__(self, detail='', response='', rc=1):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(response)
        self.stderr = io.StringIO(detail)
        self.returncode = rc

    def wait(self, timeout):
        return self.returncode


class Startup(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent / '.state')
        self.addCleanup(self.work.cleanup)
        self.store = engine.Store(self.work.name)
        self.store.put('enabled', False)
        self.store.put('snapshot', {'before': True})
        for m, value in (('runtime.executable', Path('codex.exe')), ('runtime.environment', {})):
            mock = patch(m, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def enable_with(self, quota):
        with patch('engine.Rpc') as rpc, patch('engine.time.time', return_value=NOW):
            rpc.return_value.__enter__.return_value.snapshot.return_value = quota
            return server.tool(self.store, 'warmup_enable', {'confirm_quota_spend': True, 'resume_only': True})

    def test_original_manager_title_and_single_enable_action(self):
        root = Path(__file__).parent
        native = json.loads((root/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))
        portable = json.loads((root/'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(native['interface']['displayName'], 'Codex 预热')
        self.assertEqual(portable['extensions']['com.openai']['interface'], native['interface'])
        manager = next(tool for tool in server.TOOLS if tool['name'] == 'warmup_manage')
        self.assertEqual(manager['title'], '预热管理')
        ui = server.resource(server.UI_URI)['contents'][0]['text']
        for fragment in ('<title>预热管理</title>', '<h1>预热管理</h1>', '>确认启用</button>'):
            self.assertTrue(fragment in ui, fragment)
        self.assertNotIn('enable-preheat', ui[:ui.index('<footer>')])

    def test_same_confirm_for_week_and_dual(self):
        for quota, only in ((weekly(), True), (snapshot(32), False)):
            with self.subTest(weekly_only=only), patch('engine.Rpc') as rpc, patch('engine.time.time', return_value=NOW), patch('server.launch', return_value={}):
                session = rpc.return_value.__enter__.return_value
                session.snapshot.return_value = quota
                session.model_available.return_value = True
                server.tool(self.store, 'warmup_enable', {'confirm_quota_spend': True})
                self.assertIs(self.store.get('resume_only'), only)
                self.assertEqual(session.model_available.call_count, int(not only))
                session.warmup.assert_not_called()
                server.tool(self.store, 'warmup_pause', {})

    def test_missing_preheat_model_keeps_recovery_without_substitution(self):
        with patch('engine.Rpc') as rpc, patch('engine.time.time', return_value=NOW), patch('server.launch', return_value={}):
            session = rpc.return_value.__enter__.return_value
            session.snapshot.return_value = snapshot(32)
            session.model_available.return_value = False
            server.tool(self.store, 'warmup_enable', {'confirm_quota_spend': True})
            self.assertTrue(self.store.get('resume_only'))
            session.warmup.assert_not_called()
            server.tool(self.store, 'warmup_pause', {})
            with self.assertRaisesRegex(RuntimeError, 'no fallback'):
                server.tool(self.store, 'warmup_enable', {'confirm_quota_spend': True, 'resume_only': False})
            self.assertFalse(self.store.get('enabled'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows job management')
    def test_managed_host_rejects_independent_spawn_only(self):
        denied = PermissionError('private')
        denied.winerror = 5
        child = subprocess.CompletedProcess([], 0)
        child.pid = 1201
        with patch('server.subprocess.Popen', side_effect=[denied, child]) as start:
            self.assertEqual(self.enable_with(weekly()), {'started_pid': 1201, 'enabled': True})
        first, second = start.call_args_list
        self.assertTrue(first.kwargs['creationflags'] & subprocess.CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(second.kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(first.args, second.args)
        self.assertEqual(self.store.get('worker_last_launch')['mode'], 'hosted')
        self.assertTrue(self.store.get('resume_only'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows job management')
    def test_rejected_in_both_modes_undoes_new_enable_and_allows_retry(self):
        denied = PermissionError('private')
        denied.winerror = 5
        with patch('server.subprocess.Popen', side_effect=denied) as start, self.assertRaises(OSError) as err:
            self.enable_with(snapshot(78))
        self.assertEqual(start.call_count, 2)
        self.assertFalse(self.store.get('enabled'))
        self.assertEqual(diagnostics.public_error(err.exception, 'warmup_enable')['code'], 'worker_spawn')
        with patch('server.subprocess.Popen') as start:
            start.return_value.pid = 1201
            self.assertEqual(self.enable_with(snapshot(78))['started_pid'], 1201)
        start.assert_called_once()
        self.assertEqual(self.store.get('worker_last_launch')['mode'], 'independent')

    def test_unrelated_spawn_error_never_retries(self):
        with patch('server.subprocess.Popen', side_effect=FileNotFoundError('private')) as start, self.assertRaises(OSError):
            self.enable_with(weekly())
        start.assert_called_once()
        self.assertFalse(self.store.get('enabled'))

    def test_already_enabled_does_not_lose_consent_if_relaunch_fails(self):
        self.store.put('enabled', True)
        with patch('server.subprocess.Popen', side_effect=OSError()) as start, self.assertRaises(OSError):
            self.enable_with(weekly())
        start.assert_called_once()
        self.assertTrue(self.store.get('enabled'))

    def test_closed_before_initialize_is_not_a_quota_failure(self):
        for detail, code in [
            ('Error: failed to open state DB at private', 'helper_state_db'),
            ('error: unexpected argument --private', 'helper_options'),
            ('Access is denied. (os error 5)', 'helper_access'),
            ('unknown private', 'helper_exit'),
        ]:
            with self.subTest(code=code), patch('runtime.subprocess.Popen',
                return_value=Helper(detail+' user@example.invalid\n')) as start:
                with self.assertRaises(RuntimeError) as caught:
                    engine.enable(self.store, resume_only=True)
                error = diagnostics.public_error(caught.exception, 'warmup_enable')
                self.assertEqual(error['code'], code)
                self.assertEqual(error['method'], 'initialize')
                self.assertEqual(error['exit_code'], 1)
                report = json.dumps([error, diagnostics.failure(caught.exception, 'tool')])
                for secret in ('private', 'example.invalid'):
                    self.assertNotIn(secret, report)
                self.assertFalse(self.store.get('enabled'))
                self.assertEqual(self.store.get('snapshot'), {'before': True})
                self.assertLessEqual(start.call_count, 2)

    def test_explicit_local_stdio_and_no_retry_after_initialization(self):
        init = json.dumps({'id':1, 'result':{}})+'\n'
        with patch('runtime.subprocess.Popen', return_value=Helper(response=init)) as start:
            with self.assertRaises(RuntimeError) as caught:
                engine.enable(self.store)
            self.assertEqual(start.call_count, 1)
            args = start.call_args.args[0]
            self.assertEqual(args[1:4], ['--no-daemon', 'app-server', '--stdio'])
            self.assertNotIn('exec', args)
            self.assertEqual(caught.exception.rpc_method, 'account/read')
            self.assertIs(start.call_args.kwargs['stderr'], subprocess.PIPE)
            self.assertFalse(self.store.get('enabled'))

    def test_missing_window_reports_quota_not_retry_or_opaque_failure(self):
        with patch('engine.Rpc') as mock:
            mock.return_value.__enter__.return_value.snapshot.return_value = {}
            with self.assertRaises(RuntimeError) as caught:
                engine.enable(self.store)
        error = diagnostics.public_error(caught.exception, 'warmup_enable')
        self.assertEqual(error['code'], 'quota_unavailable')
        self.assertFalse(self.store.get('enabled'))

    def test_timeout_reports_timeout_even_when_rpc_method_present(self):
        exc = TimeoutError('private')
        exc.rpc_method = 'initialize'
        error = diagnostics.public_error(exc, 'warmup_chats')
        self.assertEqual(error['code'], 'timeout')
        self.assertNotIn('private', json.dumps(error))
