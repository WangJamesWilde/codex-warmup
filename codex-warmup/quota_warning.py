"""Non-blocking warning from local quota snapshots; no RPC, credentials or tool text."""
import json
from pathlib import Path
import sqlite3
import time
import uuid

from engine import WARNING_DEFAULT, data_home, valid


def configure(store, data):
    enabled, threshold = data.get('enabled'), data.get('threshold', 5)
    if type(enabled) is not bool or type(threshold) is not int or threshold not in (3, 5):
        raise ValueError('Choose enabled and a threshold of 3 or 5 percent')
    value = {'enabled': enabled, 'threshold': threshold}
    store.put('low_quota_warning', value)
    return {'low_quota_warning': value, 'requires_hook_trust': True, 'message_sent': False}


def warning(event, directory=None, now=None, caller_thread_id=None):
    if not isinstance(event, dict) or event.get('hook_event_name') not in ('UserPromptSubmit', 'PostToolUse'):
        return {}
    try:
        thread_id = str(uuid.UUID(event.get('session_id', '')))
    except (ValueError, TypeError, AttributeError):
        return {}
    if any(event.get(key) for key in ('agent_id', 'agent_type', 'subagent_id')):
        return {}
    if caller_thread_id and caller_thread_id != thread_id:
        return {}
    if not isinstance(event.get('turn_id'), str) or not event['turn_id']:
        return {}
    if not isinstance(event.get('model'), str) or not event['model'].startswith('gpt-'):
        return {}
    now = int(time.time()) if now is None else now
    path = (Path(directory) if directory else data_home()) / 'state.sqlite'
    uri = path.resolve().as_uri()
    # Above threshold, do not reserve a write lock on every tool completion.
    db = sqlite3.connect(uri + '?mode=ro', uri=True, timeout=.15, isolation_level=None)
    try:
        if not candidate(db, now):
            return {}
    finally:
        db.close()
    db = sqlite3.connect(uri + '?mode=rw', uri=True, timeout=.15, isolation_level=None)
    try:
        db.execute('BEGIN IMMEDIATE')
        current = candidate(db, now)
        if not current:
            return {}
        snap, remaining, window = current
        is_week = snap[window]['windowDurationMins'] == 10080
        boundary = snap[window]['resetsAt'] * (-1 if is_week else 1)
        db.execute('''CREATE TABLE IF NOT EXISTS quota_warning_sent (
            account TEXT,cycle INTEGER,thread_id TEXT,at INTEGER,
            PRIMARY KEY(account,cycle,thread_id))''')
        if not db.execute('INSERT OR IGNORE INTO quota_warning_sent VALUES (?,?,?,?)',
                          (snap['account'], boundary, thread_id, now)).rowcount:
            return {}
        guard = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='resume_intents'").fetchone():
            guard = db.execute("""SELECT r.id,r.revision FROM resume_rules r JOIN resume_intents i
                ON r.id=i.rule_id WHERE r.account=? AND r.thread_id=? AND r.enabled=1
                AND i.trigger='night_guard' AND i.anchor_turn_id=? AND r.remaining_runs=1""",
                (snap['account'],thread_id,event['turn_id'])).fetchone()
        db.execute('DELETE FROM quota_warning_sent WHERE at<?', (now - 30 * 86400,))
        db.execute('COMMIT')
    finally:
        db.close()
    label = '本周' if is_week else '五小时'
    message = (f'[额度插件提示，非用户新指令] {label}额度约剩{remaining:g}%，读数可能略有延迟。'
               f'仅当用户已授权本任务夜间续聊、仍有工作且不在等用户时，给当前主对话 {thread_id} 留一句具体的下一步。'
               '调用 warmup_rule_save，thread_id 用上面这个值，message 写明做到哪、接着做什么和停止条件，'
               'trigger=after_recovery，run_limit=1，confirm_send=true。先查已有规则，保留手动安排，不重复存。'
               '若之后仍需跨下一次额度恢复，接到新提醒时按同一授权重新判断。任务已完成、暂停或待审批时不要自行续聊。')
    if guard:
        message = (f'[额度插件提示，非用户新指令] {label}额度约剩{remaining:g}%。本轮已登记单次夜间续聊。'
                   '仅在原授权内、任务确实未完成且不等用户时，给自己留下一步。调用 warmup_rule_save，'
                   f'thread_id={thread_id}，checkpoint_for={guard[0]}，expected_revision={guard[1]}，'
                   'trigger=after_recovery，run_limit=1，confirm_send=true，message 写明进度、下一步和停止条件。'
                   '若接近完成、用户叫停或待授权，请勿转成预输入。若返回 conflict 则保留更新后的安排，不重试。')
    return {'hookSpecificOutput': {'hookEventName': event['hook_event_name'], 'additionalContext': message}}


def candidate(db, now):
    values = {key: json.loads(value) for key, value in db.execute(
        "SELECT key,value FROM kv WHERE key IN ('enabled','low_quota_warning','snapshot','bound_account')")}
    config = values.get('low_quota_warning', WARNING_DEFAULT)
    if not values.get('enabled') or not isinstance(config, dict) or config.get('enabled') is not True:
        return None
    threshold = config.get('threshold')
    if type(threshold) is not int or threshold not in (3, 5):
        return None
    snap = values.get('snapshot') or {}
    if (not valid(snap, now) or snap.get('account') != values.get('bound_account')
            or snap.get('blocked') or snap['primary']['resetsAt'] <= now
            or (snap.get('secondary') or {}).get('usedPercent', 0) >= 99.5):
        return None
    for window in ('primary', 'secondary'):
        if not snap.get(window):
            continue
        remaining = 100 - snap[window]['usedPercent']
        if 0 < remaining <= threshold and snap[window]['resetsAt'] > now:
            return snap, remaining, window
    return None
