#!/usr/bin/env python3
"""Explicit local Codex thread bindings and positive-only archive reconciliation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid

from shared_service import load_core, WidgetStore

SOURCES = ['cli', 'vscode', 'exec', 'appServer', 'subAgent', 'subAgentReview',
           'subAgentCompact', 'subAgentThreadSpawn', 'subAgentOther', 'unknown']


def domain(home):
    home = Path(home).expanduser()
    if not home.is_absolute() or home.is_symlink():
        raise ValueError('Codex home must be an absolute non-symlink directory.')
    home = home.resolve(strict=True)
    directory = home.stat()
    db = home / 'state_5.sqlite'
    info = db.lstat()
    if not stat.S_ISDIR(directory.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError('Codex home or state database is not a regular local directory/database.')
    if os.name == 'posix' and (directory.st_uid != os.getuid() or info.st_uid != os.getuid()):
        raise ValueError('Codex home and state database must be owned by the current user.')
    fingerprints = {}
    for name in ('config.toml', 'auth.json'):
        path = home / name
        if not path.exists() and not path.is_symlink():
            fingerprints[name] = 'absent'
            continue
        metadata = path.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 4 * 1024 * 1024 or
                (os.name == 'posix' and metadata.st_uid != os.getuid())):
            raise ValueError('Unsafe Codex domain configuration file: ' + name)
        fingerprints[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'home': str(home), 'directory_dev': directory.st_dev, 'directory_ino': directory.st_ino,
            'database_dev': info.st_dev, 'database_ino': info.st_ino, 'configuration': fingerprints}


class Codex:
    def __init__(self, home):
        exe = shutil.which('codex')
        if not exe:
            raise ValueError('Codex executable not found on PATH.')
        self.p = subprocess.Popen([exe, 'app-server', '--listen', 'stdio://'], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                  env={**os.environ, 'CODEX_HOME': home})
        self.q = queue.Queue()
        self.deadline = time.monotonic() + 20
        def read():
            for line in self.p.stdout:
                try:
                    self.q.put(json.loads(line))
                except ValueError:
                    continue
        threading.Thread(target=read, daemon=True).start()
        self.serial = 0
        try:
            self.rpc('initialize', {'clientInfo': {'name': 'task-progress-explicit-binding', 'version': '1'},
                                    'capabilities': {'experimentalApi': True}})
            self.p.stdin.write('{"method":"initialized","params":{}}\n'); self.p.stdin.flush()
        except BaseException:
            self.close()
            raise

    def rpc(self, method, params):
        self.serial += 1
        ident = self.serial
        self.p.stdin.write(json.dumps({'id': ident, 'method': method, 'params': params}) + '\n')
        self.p.stdin.flush()
        end = min(time.monotonic() + 12, self.deadline)
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Codex app-server timed out.')
            try:
                item = self.q.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError('Codex app-server timed out.') from None
            if item.get('id') == ident:
                if 'error' in item:
                    raise ValueError('Codex app-server rejected ' + method + ': ' + str(item['error']))
                return item['result']

    def find(self, thread, archived):
        cursor = None
        visited = set()
        for _ in range(100):
            params = {'includedThreadIds': [thread], 'archived': archived,
                      'modelProviders': [], 'sourceKinds': SOURCES, 'limit': 100}
            if cursor is not None:
                params['cursor'] = cursor
            result = self.rpc('thread/list', params)
            data = result.get('data')
            if not isinstance(data, list):
                raise ValueError('Malformed Codex thread list.')
            for item in data:
                if isinstance(item, dict) and item.get('id') == thread:
                    return item
            cursor = result.get('nextCursor')
            if cursor is None:
                return None
            if not isinstance(cursor, str) or not cursor or cursor in visited:
                raise ValueError('Invalid or repeated Codex pagination cursor.')
            visited.add(cursor)
        raise ValueError('Codex pagination limit exceeded; retry later.')

    def close(self):
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.p.kill(); self.p.wait()
        self.p.stdin.close(); self.p.stdout.close()


def exact_uuid(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value.lower():
        raise ValueError('Expected an exact UUID.')
    return value.lower()


def binding_path(core, sid, iid):
    return core.SESSION_DIR / (sid + '.' + iid + '.codex-binding.json')


def marker_path(core, sid, iid):
    return core.SESSION_DIR / (sid + '.' + iid + '.codex-archive.json')


def recovery_path(core, sid, iid):
    return core.SESSION_DIR / (sid + '.' + iid + '.codex-recovery.json')


def _assert_not_recovering(core, sid, iid):
    # Caller holds the same session lock used by recover_archive and sync.
    pending = recovery_path(core, sid, iid)
    if pending.exists() or pending.is_symlink():
        raise ValueError('Archive recovery is in progress; complete recovery before changing the binding.')


def _binding_generation(core, sid, iid):
    prefix = sid + '.' + iid
    records = [p.name for suffix in ('.codex-recovery-audit-*.json', '.codex-binding-retired-*.json')
               for p in core.SESSION_DIR.glob(prefix + suffix)]
    return hashlib.sha256('\n'.join(sorted(records)).encode()).hexdigest()


def _preview(core, home, thread, sid, iid):
    before = domain(home)
    client = Codex(before['home'])
    try:
        row = client.find(thread, False) or client.find(thread, True)
    finally:
        client.close()
    if not row or domain(home) != before:
        raise ValueError('Thread not found in the unchanged local Codex domain.')
    store = WidgetStore(core)
    with core._session_lock(sid):
        _assert_not_recovering(core, sid, iid)
        document = core._read(sid)
        if store.session_source(sid) != 'codex' or document is None:
            raise ValueError('Task session does not exist or is not owned by Codex.')
        selected = next((v for key, v, _ in store._instances(document) if key == iid), None)
        if selected is None:
            raise ValueError('Selected task instance does not exist.')
        title = selected.get('task_title') or selected.get('display_title') or ''
        task_digest = hashlib.sha256(json.dumps(selected, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        recovery_generation = _binding_generation(core, sid, iid)
    thread_digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return {'domain': before, 'thread_id': thread, 'session_id': sid, 'task_instance_id': iid,
            'task_title': title, 'thread_preview': row.get('preview', ''), 'thread_cwd': row.get('cwd', ''),
            'thread_source': row.get('source'), 'thread_content_sha256': thread_digest, 'task_content_sha256': task_digest,
            'recovery_generation': recovery_generation}


def bind(core, home, thread, sid, iid, confirmation):
    thread = exact_uuid(thread)
    sid = core._normalize_session_id(sid)
    iid = exact_uuid(iid)
    if confirmation is None:
        view = _preview(core, home, thread, sid, iid)
        token = secrets.token_urlsafe(32)
        key = hashlib.sha256(token.encode()).hexdigest()
        path = core.SESSION_DIR / ('.codex-confirm-' + key + '.json')
        payload = {'expires': time.time() + 300, 'preview': view}
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(payload, stream)
        return {'preview': {k: v for k, v in view.items() if k != 'domain'},
                'codex_home': view['domain']['home'], 'confirmation_token': token, 'expires_in_seconds': 300}
    if not isinstance(confirmation, str) or len(confirmation) < 32 or len(confirmation) > 128:
        raise ValueError('Invalid confirmation token; request a fresh preview.')
    key = hashlib.sha256(confirmation.encode()).hexdigest()
    path = core.SESSION_DIR / ('.codex-confirm-' + key + '.json')
    # The session lock serializes consuming the same token across processes.
    with core._session_lock(sid):
        _assert_not_recovering(core, sid, iid)
        if path.is_symlink() or not path.is_file():
            raise ValueError('Confirmation token invalid or already used; request a fresh preview.')
        payload = json.loads(path.read_text())
        path.unlink()
    if not isinstance(payload, dict) or time.time() > payload.get('expires', 0):
        raise ValueError('Confirmation token expired; request a fresh preview.')
    expected = payload.get('preview')
    if not isinstance(expected, dict) or (expected.get('session_id'), expected.get('task_instance_id'), expected.get('thread_id')) != (sid, iid, thread):
        raise ValueError('Confirmation token identity mismatch; request a fresh preview.')
    current = _preview(core, home, thread, sid, iid)
    if current != expected:
        raise ValueError('Preview changed; review a fresh preview before binding.')
    store = WidgetStore(core)
    with core._session_lock(sid):
        _assert_not_recovering(core, sid, iid)
        document = core._read(sid)
        selected = next((v for key, v, _ in store._instances(document) if key == iid), None) if document else None
        title = (selected.get('task_title') or selected.get('display_title') or '') if selected else None
        task_digest = hashlib.sha256(json.dumps(selected, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest() if selected else None
        recovery_generation = _binding_generation(core, sid, iid)
        if (store.session_source(sid) != 'codex' or title != expected['task_title'] or
                task_digest != expected['task_content_sha256'] or recovery_generation != expected['recovery_generation'] or
                domain(home) != expected['domain']):
            raise ValueError('Task or Codex domain changed before binding.')
        target = binding_path(core, sid, iid)
        if target.is_symlink():
            raise ValueError('Unsafe binding path.')
        value = {'version': 1, 'domain': expected['domain'], 'thread_id': thread, 'session_id': sid, 'task_instance_id': iid}
        if target.exists() and json.loads(target.read_text()) != value:
            raise ValueError('This task already has a different binding; refusing to replace it.')
        core._atomic_json(target, value)
    return {'bound': True, 'session_id': sid, 'thread_id': thread}


def sync(core, sid, iid):
    sid = core._normalize_session_id(sid)
    iid = exact_uuid(iid)
    path = binding_path(core, sid, iid)
    with core._session_lock(sid):
        if recovery_path(core, sid, iid).exists() or recovery_path(core, sid, iid).is_symlink():
            raise ValueError('Archive recovery is in progress; complete recovery before synchronization.')
        if path.is_symlink() or not path.is_file():
            raise ValueError('No safe explicit Codex binding exists for this task.')
        value = json.loads(path.read_text())
    if (not isinstance(value, dict) or value.get('version') != 1 or value.get('session_id') != sid or value.get('task_instance_id') != iid
            or not isinstance(value.get('domain'), dict)):
        raise ValueError('Invalid Codex binding.')
    thread = exact_uuid(value.get('thread_id'))
    recorded = value['domain']
    if domain(recorded.get('home', '')) != recorded:
        raise ValueError('Codex configuration domain changed; explicit re-selection required.')
    client = Codex(recorded['home'])
    try:
        found = client.find(thread, True)
    finally:
        client.close()
    if not found:
        return {'session_id': sid, 'archived': False, 'reason': 'no positive archive match'}
    with core._session_lock(sid):
        if recovery_path(core, sid, iid).exists() or recovery_path(core, sid, iid).is_symlink() or path.is_symlink() or json.loads(path.read_text()) != value or domain(recorded['home']) != recorded:
            raise ValueError('Binding or Codex domain changed during synchronization.')
        store = WidgetStore(core)
        document = core._read(sid)
        if store.session_source(sid) != 'codex' or document is None or not any(key == iid for key, _, _ in store._instances(document)):
            raise ValueError('Task session is unavailable or not Codex-owned.')
        archive = marker_path(core, sid, iid)
        if archive.is_symlink():
            raise ValueError('Unsafe archive marker.')
        old = json.loads(archive.read_text()) if archive.exists() else None
        if old and (old.get('source'), old.get('host_session_id')) != ('codex', thread):
            raise ValueError('Conflicting existing archive marker.')
        if not old:
            core._atomic_json(archive, {'source': 'codex', 'host_session_id': thread, 'task_instance_id': iid,
                                        'reason': 'host_session_archived', 'archived_at': core._now()})
    return {'session_id': sid, 'archived': True}


def unbind(core, sid, iid, confirmation):
    sid = core._normalize_session_id(sid)
    iid = exact_uuid(iid)
    with core._session_lock(sid):
        _assert_not_recovering(core, sid, iid)
        path = binding_path(core, sid, iid)
        if path.is_symlink() or not path.is_file():
            raise ValueError('No safe explicit Codex binding exists for this task.')
        value = json.loads(path.read_text())
        if (value.get('session_id') != sid or value.get('task_instance_id') != iid or
                exact_uuid(value.get('thread_id')) != exact_uuid(confirmation)):
            raise ValueError('Binding identity or explicit thread confirmation does not match.')
        if marker_path(core, sid, iid).exists() or marker_path(core, sid, iid).is_symlink():
            raise ValueError('This binding has an archive marker; preserve it and seek manual recovery.')
        retired = core.SESSION_DIR / (sid + '.' + iid + '.codex-binding-retired-' + uuid.uuid4().hex + '.json')
        path.rename(retired)
    return {'unbound': True, 'session_id': sid, 'task_instance_id': iid, 'preserved_record': retired.name}


def recover_archive(core, sid, iid, confirmation):
    sid, iid = core._normalize_session_id(sid), exact_uuid(iid)
    with core._session_lock(sid):
        pending = recovery_path(core, sid, iid)
        path, marker = binding_path(core, sid, iid), marker_path(core, sid, iid)
        if any(p.is_symlink() for p in (pending, path, marker)):
            raise ValueError('Unsafe recovery path.')
        if pending.exists():
            record = json.loads(pending.read_text())
        else:
            if not path.is_file() or not marker.is_file():
                raise ValueError('Expected an explicit binding and its Codex archive marker.')
            value, archive = json.loads(path.read_text()), json.loads(marker.read_text())
            if (value.get('session_id') != sid or value.get('task_instance_id') != iid or
                    archive.get('source') != 'codex' or archive.get('task_instance_id') != iid or
                    archive.get('host_session_id') != value.get('thread_id')):
                raise ValueError('Binding and archive identity do not match.')
            record = {'version': 1, 'binding': value, 'archive': archive, 'recovered_at': core._now()}
        if exact_uuid(record['binding']['thread_id']) != exact_uuid(confirmation):
            raise ValueError('Explicit thread confirmation does not match.')
        if not pending.exists():
            core._atomic_json(pending, record)
        # Keep the pending record until both removals finish; sync fails closed.
        for target, expected in ((path, record['binding']), (marker, record['archive'])):
            if target.exists():
                if json.loads(target.read_text()) != expected:
                    raise ValueError('Recovery target changed; preserve all files for inspection.')
                target.unlink()
        audit = core.SESSION_DIR / (sid + '.' + iid + '.codex-recovery-audit-' + uuid.uuid4().hex + '.json')
        pending.rename(audit)
    return {'recovered': True, 'audit_record': audit.name}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session-dir', type=Path, help='Use an explicit isolated Task Progress session directory')
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('bind', help='Review and explicitly confirm an exact local Codex thread and task session')
    b.add_argument('--codex-home', required=True); b.add_argument('--thread', required=True)
    b.add_argument('--session', required=True); b.add_argument('--task-instance', required=True); b.add_argument('--confirm-token')
    s = sub.add_parser('sync', help='Retry archive reconciliation for an explicit binding')
    s.add_argument('--session', required=True); s.add_argument('--task-instance', required=True)
    u = sub.add_parser('unbind', help='Retire an unarchived binding before explicitly choosing another')
    u.add_argument('--session', required=True); u.add_argument('--task-instance', required=True); u.add_argument('--confirm-thread', required=True)
    r = sub.add_parser('recover-archive', help='Retire an archived Codex binding and marker with an audit record')
    r.add_argument('--session', required=True); r.add_argument('--task-instance', required=True); r.add_argument('--confirm-thread', required=True)
    args = parser.parse_args(argv)
    core = load_core(args.session_dir.resolve() if args.session_dir else None)
    try:
        if args.command == 'bind':
            result = bind(core, args.codex_home, args.thread, args.session, args.task_instance, args.confirm_token)
        elif args.command == 'sync':
            result = sync(core, args.session, args.task_instance)
        elif args.command == 'unbind':
            result = unbind(core, args.session, args.task_instance, args.confirm_thread)
        else:
            result = recover_archive(core, args.session, args.task_instance, args.confirm_thread)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as error:
        print('Codex binding: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
