"""Minimal MCP stdio controller and explicit local lifecycle commands."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

# MCP transports UTF-8, not Windows' background-process CP936 default.
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from engine import Store, data_home, enable, tick, worker
from runtime import Rpc
from diagnostics import failure, process_alive, public_error, record

ROOT = Path(__file__).resolve().parent
VERSION = "0.6.9"
UI_URI = "ui://codex-warmup/manage-v" + VERSION.replace(".", "-")


def icons():
    raw = (ROOT / "ui/icon.svg").read_bytes()
    return [{"src": "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii"),
             "mimeType": "image/svg+xml", "sizes": ["any"]}]


def resource(uri):
    if uri != UI_URI:
        raise ValueError("Unknown UI resource")
    return {"contents": [{"uri": UI_URI, "mimeType": "text/html;profile=mcp-app",
        "text": (ROOT / "ui/dist/app.html").read_text(encoding="utf-8"),
        "_meta": {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}},
                  "openai/ui": {"availableDisplayModes": ["fullscreen"], "preferredDisplayMode": "fullscreen"}}}]}


def worker_script():
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\CodexWarmup") as key:
                p = Path(winreg.QueryValueEx(key, "SourceDir")[0]) / "server.py"
                if p.is_file():
                    return p
        except OSError:
            pass
    return ROOT / "server.py"


def launch(store, *, newly_enabled=False):
    now = int(time.time())
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        def value(key, default=None):
            row = db.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default
        if value('enabled', False) is not True:
            db.execute('COMMIT')
            return {'not_started': 'paused'}
        state = value('worker', {}) or {}
        started = value('worker_last_start', {}) or {}
        pid = state.get('pid')
        alive = process_alive(pid)
        # An overdue heartbeat is not permission to replace a living process.
        if alive is True or (pid is not None and alive is None):
            db.execute('COMMIT')
            return {'already_running': True} if alive else {'not_started': 'process_state_unknown'}
        previous = value('worker_last_launch', {}) or {}
        pending_pid = previous.get('worker_pid')
        pending_alive = process_alive(pending_pid) if pending_pid else None
        if pending_pid and pending_pid != pid and pending_alive is not False:
            db.execute('COMMIT')
            return {'not_started': 'launch_pending'}
        claim = db.execute("SELECT owner,until FROM leases WHERE name='worker_launch'").fetchone()
        dead_launch = (pending_pid == pid == started.get('pid') and pending_alive is False
                       and previous.get('launch_id') == (claim[0] if claim else None))
        if claim and claim[1] > now and not dead_launch:
            db.execute('COMMIT')
            return {'not_started': 'launch_pending'}
        lease = db.execute("SELECT owner,until FROM leases WHERE name='worker'").fetchone()
        if lease and lease[1] > now:
            # A hard-killed worker cannot release its four-minute lease. Reclaim
            # only the exact lease whose recorded owner has been confirmed dead.
            if alive is False and started.get('pid') == pid and started.get('owner') == lease[0]:
                db.execute("UPDATE leases SET until=0 WHERE name='worker' AND owner=?", (lease[0],))
            else:
                db.execute('COMMIT')
                return {'not_started': 'worker_lease_unconfirmed'}
        # Several chats may initialize MCP simultaneously. Reserve the launch
        # before spawning, including the gap before the first worker heartbeat.
        launch_id = str(uuid.uuid4())
        db.execute("INSERT OR REPLACE INTO leases VALUES ('worker_launch',?,?)", (launch_id, now + 15))
        db.execute('COMMIT')
    python = Path(sys.executable)
    if os.name == "nt" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    cmd = [str(python), "-B", str(worker_script()), "--data-dir", str(store.root), "worker"]
    opts = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=store.root)
    mode = 'independent'
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS |
             subprocess.CREATE_BREAKAWAY_FROM_JOB) if os.name == "nt" else 0
    try:
        try:
            proc = subprocess.Popen(cmd, **opts, creationflags=flags)
        except OSError as denied:
            # A managed host may require children to stay in its Windows job.
            # Retry only a rejected CreateProcess, never a started worker.
            if os.name != 'nt' or getattr(denied, 'winerror', None) != 5:
                raise
            proc = subprocess.Popen(cmd, **opts, creationflags=subprocess.CREATE_NO_WINDOW)
            mode = 'hosted'
    except OSError as exc:
        if newly_enabled:
            # No process exists. Leave previously enabled supervisors alone.
            with store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute("DELETE FROM leases WHERE name='worker_launch' AND owner=?", (launch_id,)).rowcount:
                    db.execute("UPDATE kv SET value='false' WHERE key='enabled'")
                db.execute('COMMIT')
        exc.startup_reason = 'worker_spawn'
        record(store, 'worker_launch_failed', failure(exc, 'launch'), 'worker_last_error')
        raise
    record(store, 'worker_launched', {'worker_pid': proc.pid, 'version': VERSION, 'launch_id': launch_id, 'mode': mode}, 'worker_last_launch')
    return {"started_pid": proc.pid}


def recover_worker(store, trigger='plugin_loaded'):
    """Restore existing consent on MCP load; never re-enable or rebind an account."""
    try:
        if store.get('enabled', False) is not True:
            return {'not_started': 'paused'}
        result = launch(store)
        if result.get('started_pid'):
            record(store, 'worker_auto_recovered', {'worker_pid': result['started_pid'], 'trigger': trigger})
        return result
    except Exception as exc:
        # A background launch failure must not break MCP discovery or the UI
        # through which the user can inspect diagnostics and pause the plugin.
        record(store, 'worker_recovery_failed', failure(exc, 'plugin_load' if trigger == 'plugin_loaded' else trigger), 'worker_last_error')
        return {'not_started': 'launch_failed'}


class WorkerSupervisor:
    """MCP-scoped health checks, independent of read-only status/UI calls."""
    def __init__(self, store, interval=60):
        self.store, self.interval = store, interval
        self.stopped = threading.Event()
        self.thread = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, name='warmup-health', daemon=True)
            self.thread.start()

    def check(self):
        result = recover_worker(self.store, trigger='health_check')
        try:
            self.store.put('worker_supervision', {'at': int(time.time()), 'pid': os.getpid(),
                           'version': VERSION, 'result': result})
        except Exception:
            pass
        return result

    def run(self):
        # Initial recovery is handled by the handshake. Stop promptly at MCP EOF;
        # never stop the detached worker just because its observer disconnected.
        while not self.stopped.wait(self.interval):
            self.check()

    def close(self):
        self.stopped.set()


def autostart(store, enabled):
    if os.name != "nt":
        raise RuntimeError("Login autostart is implemented only for Windows")
    import winreg
    python = Path(sys.executable)
    if python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\CodexWarmup") as key:
        winreg.SetValueEx(key, "DataDir", 0, winreg.REG_SZ, str(store.root))
        winreg.SetValueEx(key, "SourceDir", 0, winreg.REG_SZ, str(ROOT))
    value = subprocess.list2cmdline([str(python), "-B", str(ROOT / "server.py"), "--data-dir", str(store.root), "worker"])
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        try:
            existing = winreg.QueryValueEx(key, "CodexWarmup")[0]
        except FileNotFoundError:
            existing = None
        if existing and existing != value:
            raise RuntimeError("Unrecognized existing CodexWarmup login entry; left unchanged")
        if enabled:
            winreg.SetValueEx(key, "CodexWarmup", 0, winreg.REG_SZ, value)
        elif existing:
            winreg.DeleteValue(key, "CodexWarmup")
    store.put("autostart", enabled)
    return {"login_autostart": enabled}


TOOLS = [
    {"name": "warmup_manage", "title": "预热管理", "description": "从原生导航打开本地预热管理页面，不发送模型请求。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False, "destructiveHint": False},
     "icons": icons(),
     "_meta": {"ui": {"resourceUri": UI_URI, "visibility": ["app"]},
               "openai/ui": {"entrypoints": [{"type": "global"}]}, "openai/iconStyle": "monochrome"}},
    {"name": "warmup_chats", "title": "选择续聊对话", "description": "只读搜索本机已有对话，不发送消息。",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "maxLength": 120}, "cursor": {"type": "string"}}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True}, "_meta": {"ui": {"visibility": ["app", "model"]}}},
    {"name": "warmup_rule_save", "title": "保存续聊规则", "description": "经同意安排夜间续聊用 trigger=night_guard，单次锁定本回合的额度中断。低额度提示给出 checkpoint_for 和 expected_revision 时可按授权把自己的下一步存成 after_recovery，正常收尾也可在恢复后续接。quota_stop 仅限确定的额度中断。保存时不发。",
     "inputSchema": {"type": "object", "properties": {"thread_id": {"type": "string"}, "message": {"type": "string", "maxLength": 4000},
                     "repeat": {"type": "boolean"}, "enabled": {"type": "boolean"}, "confirm_send": {"type": "boolean"},
                     "checkpoint_for": {"type": "string", "maxLength": 36},
                     "trigger": {"type": "string", "enum": ["quota_stop", "after_recovery", "night_guard"]},
                     "run_limit": {"type": ["integer", "null"], "minimum": 1, "maximum": 1000}, "expected_revision": {"type": "integer", "minimum": 0}},
                     "required": ["thread_id", "message", "confirm_send"], "additionalProperties": False}},
    {"name": "warmup_rule_set_enabled", "title": "快捷加入或取消续聊", "description": "按用户点击设定指定对话的自动续聊开关。首次加入默认继续、单次，再次加入保留原消息及重复设置；取消只停用，不删除配置，不立即发消息。",
     "inputSchema": {"type": "object", "properties": {"thread_id": {"type": "string"}, "enabled": {"type": "boolean"},
                     "expected_revision": {"type": "integer", "minimum": 0}, "confirm_send": {"type": "boolean"}},
                     "required": ["thread_id", "enabled", "expected_revision"], "additionalProperties": False}},
    {"name": "warmup_rule_set_mode", "title": "设置续聊次数", "description": "由用户选择单次、每次恢复后重复或指定执行次数；不使用账号重置券，不立即发送，不改变规则启用状态。",
     "inputSchema": {"type": "object", "properties": {"rule_id": {"type": "string"}, "expected_revision": {"type": "integer", "minimum": 1},
                     "run_limit": {"type": ["integer", "null"], "minimum": 1, "maximum": 1000}, "confirm_send": {"type": "boolean"}},
                     "required": ["rule_id", "expected_revision", "run_limit", "confirm_send"], "additionalProperties": False}},
    {"name": "warmup_rule_remove", "title": "移除续聊规则", "description": "移除用户指定的本地续聊规则，不删除对话或发送历史。",
     "inputSchema": {"type": "object", "properties": {"rule_id": {"type": "string"}}, "required": ["rule_id"], "additionalProperties": False}},
    {"name": "warmup_status", "description": "查看续聊与预热状态、真实额度快照和最近结果；不会发模型请求。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "warmup_auto_resume_configure", "title": "额度耗尽自动续聊", "description": "用户明确启用后，仅对新发生且确认usageLimitExceeded的主对话登记单次继续；沿用人工暂停、审批和Aion保护。不扫描历史；关闭取消未被手动改动的自动规则。",
     "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}, "confirm_send": {"type": "boolean"}},
                     "required": ["enabled"], "additionalProperties": False}},
    {"name": "warmup_warning_configure", "title": "设置低额度提醒", "description": "配置当前回合的低额度提示，阈值3%或5%，每周期每对话一次。不发聊天、不保存续聊规则，仍需用户审阅并信任插件Hook。",
     "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}, "threshold": {"type": "integer", "enum": [3, 5]}},
                     "required": ["enabled", "threshold"], "additionalProperties": False}},
    {"name": "warmup_enable", "description": "经授权启用后台，按已保存的规则续聊。预热只使用 gpt-5.6-luna low。仅有周额度或预热模型不可用时，默认不预热。仅授权续聊时传 resume_only=true。",
     "inputSchema": {"type": "object", "properties": {"confirm_quota_spend": {"type": "boolean"}, "resume_only": {"type": "boolean"}},
                     "required": ["confirm_quota_spend"], "additionalProperties": False}},
    {"name": "warmup_pause", "description": "暂停续聊与预热，后台当前操作结束后退出。不会中断桌面端其他对话。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "warmup_refresh", "description": "只读刷新当前额度和登录绑定状态，不发送模型请求、不使用重置券。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
]


def tool(store, name, args, context=None):
    if name == 'warmup_auto_resume_configure':
        from auto_resume import configure
        return configure(store, args)
    if name == 'warmup_warning_configure':
        from quota_warning import configure
        return configure(store, args)
    if name in ("warmup_status", "warmup_manage"):
        return {**store.status(), 'plugin_version': VERSION}
    if name == 'warmup_chats':
        query = args.get('query', '')
        if not isinstance(query, str) or len(query) > 120:
            raise ValueError('Invalid search')
        params = {'limit': 50, 'sortKey': 'updated_at', 'archived': False, 'currentAccountOnly': True, 'useStateDbOnly': True,
                  'searchTerm': query, 'cursor': args.get('cursor')}
        with Rpc(store.root / 'empty-workspace') as rpc:
            page = rpc.call('thread/list', params)
        return {'chats': [{'id': row['id'], 'title': row.get('name') or '未命名对话', 'model': row.get('model'),
                           'effort': row.get('reasoningEffort'), 'cwd': row.get('cwd')}
                          for row in page.get('data', []) if not row.get('parentThreadId') and not row.get('ephemeral')],
                'next_cursor': page.get('nextCursor'), 'message_sent': False}
    if name == 'warmup_rule_save':
        from resume import save_rule
        return save_rule(store, args, Rpc)
    if name == 'warmup_rule_set_enabled':
        from resume import set_rule_enabled
        return set_rule_enabled(store, args, Rpc)
    if name == 'warmup_rule_set_mode':
        from resume import set_rule_mode
        return set_rule_mode(store, args)
    if name == 'warmup_rule_remove':
        from resume import remove_rule
        return remove_rule(store, args.get('rule_id'))
    if name == "warmup_enable":
        if (args.get("confirm_quota_spend") is not True or type(args.get('resume_only',False)) is not bool
                or set(args) - {'confirm_quota_spend','resume_only'}):
            raise ValueError("Explicit authorization required")
        newly_enabled = not store.get('enabled', False)
        enable(store, resume_only=args.get("resume_only"))
        return {**launch(store, newly_enabled=newly_enabled), "enabled": store.get('enabled', False)}
    if name == "warmup_pause":
        store.put("enabled", False)
        record(store, "pause_requested", context or {"transport": "internal", "source_hint": "unknown"})
        return {"enabled": False, "stops_after_current_operation": True}
    if name == "warmup_refresh":
        with Rpc(store.root / "empty-workspace") as rpc:
            snapshot = rpc.snapshot()
        # A refresh must not overwrite the scheduler's previous observation.
        return {"snapshot": snapshot, "model_request_sent": False}
    raise ValueError("Unknown tool")


def execute_tool(store, name, args, transport="mcp", meta=None):
    known = {definition['name'] for definition in TOOLS}
    operation = name if isinstance(name, str) and name in known else 'unknown_tool'
    # A client-supplied hint aids diagnosis, but is never proof of a human click or authorization.
    hint = 'management_ui' if isinstance(meta, dict) and meta.get('codex-warmup/source') == 'management_ui' else 'unknown'
    context = {'transport': transport, 'source_hint': hint, 'operation': operation}
    try:
        thread_hint = str(uuid.UUID(os.environ.get('CODEX_THREAD_ID', '')))
    except (ValueError, TypeError, AttributeError):
        thread_hint = None
    if thread_hint:
        # This identifies the launching context, not necessarily a later shared-view caller.
        context['launch_thread_hint'] = thread_hint
    mutating = operation not in ('warmup_status', 'warmup_manage', 'warmup_refresh', 'warmup_chats')
    if mutating:
        record(store, 'control_started', {**context, 'outcome': 'started', 'version': VERSION}, 'tool_last_control')
    try:
        value = tool(store, name, args, context)
    except Exception as exc:
        error = public_error(exc, operation)
        record(store, 'tool_failed', {**failure(exc, 'tool'), **context, 'error': error}, 'tool_last_error')
        if mutating:
            record(store, 'control_failed', {**context, 'outcome': 'failed'}, 'tool_last_control')
        raise
    if mutating:
        record(store, 'control_completed', {**context, 'outcome': 'completed'}, 'tool_last_control')
    return value


def _mcp(store, supervisor):
    initialized = recovery_checked = False
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                continue
            if request.get('method') == 'notifications/initialized' and 'id' not in request:
                if initialized and not recovery_checked:
                    recovery_checked = True
                    recover_worker(store)
                    supervisor.start()
                continue
            if 'id' not in request:
                continue
            rid, method = request["id"], request.get("method")
            if method == "initialize":
                version = (request.get("params") or {}).get("protocolVersion", "2024-11-05")
                if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                    version = "2025-11-25"
                result = {"protocolVersion": version, "capabilities": {"tools": {}, "resources": {}},
                          "serverInfo": {"name": "codex-warmup", "title": "预热管理", "version": VERSION, "icons": icons()}}
                initialized = True
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "resources/list":
                result = {"resources": [{"uri": UI_URI, "name": "warmup-manager", "title": "预热管理",
                                         "mimeType": "text/html;profile=mcp-app"}]}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": []}
            elif method == "resources/read":
                try:
                    result = resource((request.get("params") or {}).get("uri"))
                except (ValueError, OSError):
                    print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "UI resource unavailable"}}), flush=True)
                    continue
            elif method == "tools/call":
                params = request.get("params") or {}
                try:
                    value = execute_tool(store, params.get("name"), params.get("arguments") or {},
                                         meta=params.get("_meta"))
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                              "structuredContent": value}
                except Exception as exc:
                    operation = params.get("name")
                    if not isinstance(operation, str) or operation not in {definition['name'] for definition in TOOLS}:
                        operation = 'unknown_tool'
                    error = public_error(exc, operation)
                    result = {"isError": True, "structuredContent": {"error": error},
                              "content": [{"type": "text", "text": error["message"]}]}
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}}), flush=True)
                continue
            print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}, ensure_ascii=False), flush=True)
        except (ValueError, KeyError, TypeError):
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid request"}}), flush=True)


def mcp(store):
    supervisor = WorkerSupervisor(store)
    try:
        _mcp(store, supervisor)
    finally:
        supervisor.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir")
    parser.add_argument("--probe-id", default="supervised_probe", help="Separate probe ID only after new explicit user approval")
    parser.add_argument("--probe-timeout", type=int, default=90)
    parser.add_argument("--bridge-cli", help="Absolute path to the trusted local Aion recovery CLI")
    parser.add_argument("--node-path", help="Absolute Node executable path; otherwise discover on PATH")
    parser.add_argument("command", nargs="?", default="mcp",
                        choices=["mcp", "status", "enable", "pause", "worker", "autostart-on", "autostart-off", "check", "verify-send", "bridge-config"])
    args = parser.parse_args()
    store = Store(args.data_dir)
    if args.command == "mcp":
        mcp(store)
    elif args.command == "worker":
        worker(store)
    elif args.command == "status":
        print(json.dumps(store.status(), ensure_ascii=False, indent=2))
    elif args.command == "pause":
        print(json.dumps(execute_tool(store, "warmup_pause", {}, transport="cli")))
    elif args.command == "enable":
        print(json.dumps(execute_tool(store, "warmup_enable", {"confirm_quota_spend": True}, transport="cli")))
    elif args.command.startswith("autostart-"):
        print(json.dumps(autostart(store, args.command == "autostart-on")))
    elif args.command == "check":
        print(json.dumps({"reason": tick(store)}))
    elif args.command == "bridge-config":
        if not args.bridge_cli:
            parser.error("bridge-config requires --bridge-cli")
        from collaboration import configure
        print(json.dumps(configure(store, args.bridge_cli, args.node_path)))
    elif args.command == "verify-send":
        # This explicit CLI command is for ONE supervised transport test only.
        with Rpc(store.root / "empty-workspace") as rpc:
            snapshot = rpc.snapshot()
            from engine import valid
            if not valid(snapshot, int(time.time())) or snapshot.get("blocked"):
                raise RuntimeError("Included quota unavailable")
            from engine import window_keys
            if window_keys(snapshot) == ('primary',):
                raise RuntimeError("Only weekly quota available. Preheat probe disabled.")
            if any(snapshot[k]["usedPercent"] >= 99.5 for k in window_keys(snapshot)):
                raise RuntimeError("Included quota exhausted")
            if not rpc.model_available():
                raise RuntimeError("Requested model unavailable")
            if not store.claim(snapshot["account"], 1, int(time.time()), args.probe_id):
                raise RuntimeError("Probe already attempted; no retry")
            try:
                result = rpc.warmup(timeout=args.probe_timeout)
            except Exception as exc:
                result = {"request_completed": False, "error": type(exc).__name__, "ambiguous_no_retry": True}
            store.finish(snapshot["account"], 1, result, args.probe_id)
            print(json.dumps(result))


if __name__ == "__main__":
    main()
