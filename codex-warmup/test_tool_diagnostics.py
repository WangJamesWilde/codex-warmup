import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from diagnostics import public_error
from engine import Store
from runtime import MetadataError
import server


class ToolDiagnostics(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent / '.state')
        self.store = Store(self.temp.name)
        self.store.put('enabled', False)

    def tearDown(self):
        self.temp.cleanup()

    def test_error_keeps_stage_and_code_but_never_raw_exception(self):
        exc = MetadataError('account/rateLimits/read', -32603)
        exc.args = ('Bearer private-token user@example.invalid prompt',)
        result = public_error(exc, 'warmup_refresh')
        self.assertEqual(result['code'], 'metadata_failed')
        self.assertEqual(result['method'], 'account/rateLimits/read')
        self.assertEqual(result['rpc_code'], -32603)
        self.assertNotIn('private', json.dumps(result))

    def test_failure_is_persisted_without_changing_pause_rules_or_snapshot(self):
        self.store.put('snapshot', {'fixture': 'unchanged'})
        with patch('server.tool', side_effect=MetadataError('account/read', -32603)):
            with self.assertRaises(MetadataError):
                server.execute_tool(self.store, 'warmup_refresh', {'secret': 'private'},
                                    meta={'codex-warmup/source': 'management_ui', 'token': 'private'})
        error = self.store.get('tool_last_error')
        self.assertEqual(error['source_hint'], 'management_ui')
        self.assertEqual(error['transport'], 'mcp')
        self.assertFalse(self.store.get('enabled'))
        self.assertEqual(self.store.get('snapshot'), {'fixture': 'unchanged'})
        self.assertNotIn('private', (self.store.root / 'diagnostics.jsonl').read_text())

    def test_pause_labels_mcp_hint_without_claiming_human_identity(self):
        self.store.put('enabled', True)
        server.execute_tool(self.store, 'warmup_pause', {}, meta={'codex-warmup/source': 'management_ui'})
        self.assertFalse(self.store.get('enabled'))
        self.assertEqual(self.store.get('tool_last_control')['source_hint'], 'management_ui')
        with self.store.db() as db:
            events = [row[0] for row in db.execute('SELECT name FROM events')]
        self.assertIn('pause_requested', events)
        self.assertNotIn('paused_by_user', events)

    def test_cli_and_unknown_mcp_sources_are_distinct(self):
        server.execute_tool(self.store, 'warmup_pause', {}, transport='cli')
        self.assertEqual(self.store.get('tool_last_control')['transport'], 'cli')
        server.execute_tool(self.store, 'warmup_pause', {}, meta={'codex-warmup/source': 'private-source'})
        current = self.store.get('tool_last_control')
        self.assertEqual((current['transport'], current['source_hint']), ('mcp', 'unknown'))
        self.assertNotIn('private', (self.store.root / 'diagnostics.jsonl').read_text())

    def test_normal_status_polls_do_not_fill_logs(self):
        with patch('server.tool', return_value={'enabled': False}):
            server.execute_tool(self.store, 'warmup_status', {})
        self.assertFalse((self.store.root / 'diagnostics.jsonl').exists())

    def test_launcher_identity_is_only_a_bounded_uuid_hint(self):
        with patch.dict(os.environ, {'CODEX_THREAD_ID': '11111111-1111-4111-8111-111111111111'}):
            server.execute_tool(self.store, 'warmup_pause', {})
        self.assertEqual(self.store.get('tool_last_control')['launch_thread_hint'],
                         '11111111-1111-4111-8111-111111111111')
        with patch.dict(os.environ, {'CODEX_THREAD_ID': 'private-token'}):
            server.execute_tool(self.store, 'warmup_pause', {})
        self.assertNotIn('launch_thread_hint', self.store.get('tool_last_control'))
        self.assertNotIn('private', (self.store.root / 'diagnostics.jsonl').read_text())

    def test_mutating_failure_is_not_retried(self):
        with patch('server.tool', side_effect=TimeoutError('private')) as tool:
            with self.assertRaises(TimeoutError):
                server.execute_tool(self.store, 'warmup_enable', {'confirm_quota_spend': True})
        tool.assert_called_once()
        self.assertEqual(self.store.get('tool_last_control')['outcome'], 'failed')
        self.assertFalse(self.store.get('enabled'))

    def test_mcp_failure_returns_safe_structured_error(self):
        req = {'id': 7, 'method': 'tools/call', 'params': {'name': 'warmup_refresh',
               'arguments': {}, '_meta': {'codex-warmup/source': 'management_ui'}}}
        output = io.StringIO()
        with patch('server.sys.stdin', io.StringIO(json.dumps(req) + '\n')), patch(
                'server.sys.stdout', output), patch('server.tool', side_effect=MetadataError('account/read', -32603)):
            server.mcp(self.store)
        result = json.loads(output.getvalue())['result']
        self.assertTrue(result['isError'])
        self.assertEqual(result['structuredContent']['error']['rpc_code'], -32603)
        self.assertIn('刷新额度', result['content'][0]['text'])


if __name__ == '__main__':
    unittest.main()
