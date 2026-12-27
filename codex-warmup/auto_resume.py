"""Passive failed-request observations, confirmed by typed terminal metadata.

Never infer a quota failure from prose, account percentage, or an interruption.
The opt-in only applies to new main-chat events, not historical thread scans.
"""
import json
from pathlib import Path
import sqlite3
import time
import uuid

from engine import data_home, valid
from resume import setup

DEFAULT = {'enabled': False}


def schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS auto_quota_events (
            account TEXT,thread_id TEXT,turn_id TEXT,generation TEXT,
            at REAL,status TEXT,PRIMARY KEY(account,thread_id,turn_id));
        CREATE TABLE IF NOT EXISTS auto_quota_rules (
            rule_id TEXT PRIMARY KEY,revision INTEGER,generation TEXT);
        CREATE TABLE IF NOT EXISTS auto_quota_manual (
            rule_id TEXT PRIMARY KEY,revision INTEGER,prior TEXT);
    ''')


def restore_spent(db):
    """Return a spent preinput to the UI after a later automatic fallback."""
    for rid, rev, raw in db.execute('SELECT rule_id,revision,prior FROM auto_quota_manual').fetchall():
        row = db.execute('SELECT revision,enabled FROM resume_rules WHERE id=?', (rid,)).fetchone()
        if row == (rev, 1):
            continue
        if row == (rev, 0):
            old = json.loads(raw)
            db.execute('''UPDATE resume_rules SET title=?,message=?,repeat=?,armed_at=?,revision=?,
                last_result=?,run_limit=?,remaining_runs=? WHERE id=?''',
                (*old[:4], rev+1, *old[4:7], rid))
            db.execute('INSERT OR REPLACE INTO resume_intents VALUES (?,?,?)',(rid,*old[7:]))
        db.execute('DELETE FROM auto_quota_manual WHERE rule_id=?', (rid,))


def configure(store, data, now=None):
    enabled = data.get('enabled')
    if type(enabled) is not bool or (enabled and data.get('confirm_send') is not True):
        raise ValueError('Explicit permission for automatic quota recovery is required')
    account = store.get('bound_account')
    if enabled and not account:
        raise ValueError('A verified account binding is required')
    now = time.time() if now is None else now
    with store.db() as db:
        setup(db); schema(db)
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT value FROM kv WHERE key='auto_quota_resume'").fetchone()
        old = json.loads(row[0]) if row else DEFAULT
        if enabled and old.get('enabled') and old.get('account') == account:
            value = old
        else:
            value = {'enabled': enabled, 'account': account, 'since': now, 'generation': str(uuid.uuid4())}
        db.execute('INSERT OR REPLACE INTO kv VALUES (?,?)', ('auto_quota_resume', json.dumps(value)))
        if not enabled:
            # Only cancel unchanged auto-owned rules; never alter a manual rule.
            db.execute('''UPDATE resume_rules SET enabled=0,remaining_runs=0
                WHERE EXISTS(SELECT 1 FROM auto_quota_rules a WHERE a.rule_id=resume_rules.id
                AND a.revision=resume_rules.revision) AND enabled=1''')
            # Invalidate an in-flight reservation even if enabled was already
            # consumed. Revocations never apply to manually edited rows.
            restore_spent(db)
            db.execute('''UPDATE resume_rules SET revision=revision+1
                WHERE EXISTS(SELECT 1 FROM auto_quota_rules a WHERE a.rule_id=resume_rules.id
                AND a.revision=resume_rules.revision)''')
            db.execute('''UPDATE auto_quota_rules SET revision=revision+1 WHERE generation=?
                AND rule_id IN (SELECT id FROM resume_rules WHERE remaining_runs=0
                AND revision=auto_quota_rules.revision+1 AND enabled=0)''', (old.get('generation'),))
        db.execute('COMMIT')
    store.event('auto_quota_configured', 'enabled' if enabled else 'disabled')
    return {'auto_quota_resume': value, 'message_sent': False, 'requires_hook_trust': True}


def observe(event, directory=None, now=None, caller_thread_id=None):
    if not isinstance(event, dict) or event.get('hook_event_name') != 'PostModelRequest' or event.get('status') != 'failed':
        return {}
    if any(event.get(k) for k in ('agent_id', 'agent_type', 'subagent_id')):
        return {}
    try:
        thread = str(uuid.UUID(event.get('session_id', '')))
        turn = str(uuid.UUID(event.get('turn_id', '')))
    except (ValueError, TypeError, AttributeError):
        return {}
    if caller_thread_id and caller_thread_id != thread:
        return {}
    if not isinstance(event.get('model'), str) or not event['model'].startswith('gpt-'):
        return {}
    now = time.time() if now is None else now
    path = (Path(directory) if directory else data_home()) / 'state.sqlite'
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=.15, isolation_level=None)
    try:
        # The schema is prepared by the control tool; unconfigured installs do
        # not create tables or mutate state on every model failure.
        db.execute('BEGIN IMMEDIATE')
        values = {k: json.loads(v) for k,v in db.execute(
            "SELECT key,value FROM kv WHERE key IN ('enabled','auto_quota_resume','snapshot','bound_account')")}
        config, snap = values.get('auto_quota_resume', DEFAULT), values.get('snapshot') or {}
        if (not values.get('enabled') or not config.get('enabled') or config.get('since', now+1) > now
                or not config.get('generation') or not valid(snap, now)
                or snap.get('account') != values.get('bound_account') or config.get('account') != snap.get('account')):
            return {}
        db.execute('INSERT OR IGNORE INTO auto_quota_events VALUES (?,?,?,?,?,?)',
                   (snap['account'], thread, turn, config['generation'], now, 'pending'))
        db.execute("DELETE FROM auto_quota_events WHERE at<? AND status!='armed'", (now-30*86400,))
        db.execute('COMMIT')
    finally:
        db.close()
    # Diagnostic hook: no context injection and no continuation prompt.
    return {}


def collect(store, rpc, snap, now):
    config = store.get('auto_quota_resume', DEFAULT)
    if not config.get('enabled') or not store.get('enabled') or config.get('account') != snap.get('account') or not valid(snap, now):
        return
    with store.db() as db:
        setup(db); schema(db)
        db.execute('BEGIN IMMEDIATE')
        restore_spent(db)
        db.execute('COMMIT')
        rows = db.execute("SELECT thread_id,turn_id,at FROM auto_quota_events WHERE account=? AND generation=? AND status='pending' ORDER BY at LIMIT 20",
                          (snap['account'], config['generation'])).fetchall()
    for tid, turn_id, at in rows:
        outcome = 'pending'
        if at < config['since'] or now-at > 8*86400:
            outcome = 'expired'
        else:
            try:
                thread = rpc.call('thread/read', {'threadId':tid, 'includeTurns':False}).get('thread') or {}
                page = rpc.call('thread/turns/list', {'threadId':tid,'limit':1,'sortDirection':'desc'})
            except (RuntimeError, TimeoutError, OSError):
                # One unavailable chat must not stop normal warm-up/other rules.
                continue
            turn = (page.get('data') or [{}])[0]
            if (thread.get('id') != tid or not thread.get('model') or thread.get('ephemeral')
                    or thread.get('parentThreadId') or thread.get('archived') or turn.get('id') != turn_id):
                outcome = 'not_current_main_turn'
            elif type(turn.get('completedAt')) is not int:
                continue
            elif not at-3 <= turn['completedAt'] <= now:
                outcome = 'terminal_time_mismatch'
            elif (turn.get('status') not in ('failed','interrupted')
                    or (turn.get('error') or {}).get('codexErrorInfo') != 'usageLimitExceeded'):
                outcome = 'not_quota_failure'
            else:
                with store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    current = json.loads(db.execute("SELECT value FROM kv WHERE key='auto_quota_resume'").fetchone()[0])
                    enabled = json.loads(db.execute("SELECT value FROM kv WHERE key='enabled'").fetchone()[0])
                    account = json.loads(db.execute("SELECT value FROM kv WHERE key='bound_account'").fetchone()[0])
                    if current != config or not enabled or account != snap['account']:
                        db.execute('ROLLBACK'); return
                    old = db.execute('''SELECT r.id,r.revision,r.enabled,r.remaining_runs,a.revision,a.generation
                        FROM resume_rules r LEFT JOIN auto_quota_rules a ON a.rule_id=r.id
                        WHERE r.account=? AND r.thread_id=?''', (snap['account'], tid)).fetchone()
                    # Do not treat an explicit pause as a spent attempt.
                    prior = None
                    if old and not old[2] and old[3] == 0 and old[1] != old[4]:
                        prior = db.execute("""SELECT r.title,r.message,r.repeat,r.armed_at,r.last_result,
                            r.run_limit,r.remaining_runs,i.trigger,i.anchor_turn_id FROM resume_rules r
                            JOIN resume_intents i ON i.rule_id=r.id WHERE r.id=? AND i.trigger='after_recovery'
                            AND r.run_limit=1 AND i.anchor_turn_id!=?""", (old[0], turn_id)).fetchone()
                        if not prior or not (json.loads(prior[4] or '{}') or {}).get('queued'):
                            prior = None
                    rearm = old and not old[2] and old[3] == 0 and (old[1] == old[4] or prior is not None)
                    if old and not rearm:
                        outcome = 'existing_rule_preserved'
                    elif db.execute('SELECT count(*) FROM resume_rules WHERE enabled=1 AND account=?', (account,)).fetchone()[0] >= 20:
                        db.execute('ROLLBACK')
                        continue  # wait for room; don't discard an observed stop
                    else:
                        rid, rev = (old[0],old[1]+1) if old else (str(uuid.uuid4()),1)
                        if prior:
                            db.execute('INSERT OR REPLACE INTO auto_quota_manual VALUES (?,?,?)',
                                       (rid,rev,json.dumps(prior)))
                        db.execute('INSERT OR REPLACE INTO resume_rules VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                            (rid,snap['account'],tid,thread.get('name') or '未命名对话','继续',0,1,int(at),rev,None,1,1))
                        db.execute('INSERT OR REPLACE INTO resume_intents VALUES (?,?,?)',(rid,'quota_stop',turn_id))
                        db.execute('INSERT OR REPLACE INTO auto_quota_rules VALUES (?,?,?)',(rid,rev,config['generation']))
                        outcome = 'armed'
                    db.execute('UPDATE auto_quota_events SET status=? WHERE account=? AND thread_id=? AND turn_id=?',
                               (outcome,snap['account'],tid,turn_id))
                    db.execute('COMMIT')
                if outcome == 'armed': store.event('auto_quota_rule_armed', tid)
                continue
        if outcome != 'pending':
            with store.db() as db:
                db.execute('UPDATE auto_quota_events SET status=? WHERE account=? AND thread_id=? AND turn_id=?',
                           (outcome,snap['account'],tid,turn_id))
