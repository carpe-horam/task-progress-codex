#!/usr/bin/env python3
"""Serialize DSH binding deltas across runtimes without rewriting stale snapshots."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import shlex
import stat
import sys
import uuid


def valid_task(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError):
        return False


def legacy_snapshot(path):
    if path.is_symlink():
        raise ValueError('Refusing symlink legacy binding file.')
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return 'absent', None
    if len(data) > 4 * 1024 * 1024:
        raise ValueError('Legacy binding file too large.')
    return 'sha256:' + hashlib.sha256(data).hexdigest(), data


def recovery_message(legacy):
    return ('Legacy bindings require an offline migration; stop all older DeepSeekRuntime '
            'writers and run: python3 ' + shlex.quote(str(Path(__file__).resolve())) +
            ' --migrate-legacy --file ' + shlex.quote(str(legacy)) +
            ' --old-writers-stopped; do not restart older writers.')


def apply(request, *, migrate=False):
    legacy = Path(request['file']).expanduser()
    if not legacy.is_absolute():
        raise ValueError('Binding path must be absolute.')
    legacy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db_path = Path(str(legacy) + '.sqlite3')
    if db_path.is_symlink():
        raise ValueError('Refusing symlink database.')
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(db_path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or (os.name == 'posix' and info.st_uid != os.getuid()):
            raise ValueError('Unsafe binding database.')
        if os.name == 'posix':
            os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)
    db = sqlite3.connect(db_path, timeout=5, isolation_level=None)
    try:
        db.execute('PRAGMA busy_timeout=5000')
        db.execute('BEGIN IMMEDIATE')
        # Inspect inside the write transaction: another process may have created
        # the file but not initialized it when this process opened it.
        has_schema = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone() is not None
        db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS bindings (host TEXT PRIMARY KEY, task TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS verified (host TEXT NOT NULL, task TEXT NOT NULL, PRIMARY KEY(host, task))')
        db.execute('CREATE TABLE IF NOT EXISTS tombstones (task TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE IF NOT EXISTS applied (id TEXT PRIMARY KEY)')
        fingerprint, legacy_data = legacy_snapshot(legacy)
        recorded = db.execute("SELECT value FROM meta WHERE key='legacy_fingerprint'").fetchone()
        if not migrate:
            # Existing pre-fence databases are not proof that old writers stopped.
            if recorded is None and has_schema and legacy_data is None:
                raise ValueError('Existing binding database has no trusted migration fingerprint and the legacy JSON is missing. '
                                 'Stop all older writers, restore the original JSON from backup, then run the offline migration. '
                                 + recovery_message(legacy))
            if (recorded is None and legacy_data is not None) or (recorded and recorded[0] != fingerprint):
                raise ValueError(recovery_message(legacy))
            if recorded is None:
                db.execute("INSERT INTO meta VALUES ('legacy_fingerprint', ?)", (fingerprint,))
                db.execute("INSERT OR REPLACE INTO meta VALUES ('migrated', '1')")
        else:
            if legacy_data is None:
                raise ValueError('No legacy JSON exists; automatic initialization needs no migration.')
            old = json.loads(legacy_data.decode('utf-8'))
            if not isinstance(old, dict) or not isinstance(old.get('bindings', {}), dict) or not isinstance(old.get('verified', {}), dict):
                raise ValueError('Invalid legacy binding file; preserve it and repair before retrying.')
            for host, task in old.get('bindings', {}).items():
                if not isinstance(host, str) or not host or len(host) > 256 or not valid_task(task):
                    raise ValueError('Invalid legacy binding entry; preserve the file and repair it.')
                task = task.lower()
                if db.execute('SELECT 1 FROM tombstones WHERE task=?', (task,)).fetchone():
                    continue
                current = db.execute('SELECT task FROM bindings WHERE host=?', (host,)).fetchone()
                if current and current[0] != task:
                    raise ValueError('Conflicting host binding in JSON and database; preserve both files and resolve before retrying.')
                db.execute('INSERT OR IGNORE INTO bindings VALUES (?, ?)', (host, task))
            for host, values in old.get('verified', {}).items():
                if not isinstance(host, str) or not host or len(host) > 256:
                    raise ValueError('Invalid legacy verified host; preserve the file and repair it.')
                for task in values if isinstance(values, list) else [values]:
                    if not valid_task(task):
                        raise ValueError('Invalid legacy verified task; preserve the file and repair it.')
                    task = task.lower()
                    if not db.execute('SELECT 1 FROM tombstones WHERE task=?', (task,)).fetchone():
                        db.execute('INSERT OR IGNORE INTO verified VALUES (?, ?)', (host, task))
            if old.get('last') is not None:
                if not valid_task(old['last']):
                    raise ValueError('Invalid legacy last task; preserve the file and repair it.')
                task = old['last'].lower()
                if not db.execute('SELECT 1 FROM tombstones WHERE task=?', (task,)).fetchone():
                    db.execute("INSERT OR IGNORE INTO meta VALUES ('last', ?)", (task,))
            # Detect writes by any old process after this operator-declared fence.
            if legacy_snapshot(legacy)[0] != fingerprint:
                raise ValueError('Legacy bindings changed during migration; stop old writers and retry.')
            db.execute("INSERT OR REPLACE INTO meta VALUES ('legacy_fingerprint', ?)", (fingerprint,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('migrated', '1')")
        for op in request.get('operations', []):
            op_id = op['id']
            if not isinstance(op_id, str) or not op_id:
                raise ValueError('Invalid operation ID.')
            if db.execute('SELECT 1 FROM applied WHERE id=?', (op_id,)).fetchone():
                continue
            kind, task = op['kind'], op['task']
            if not valid_task(task):
                raise ValueError('Invalid task ID.')
            task = task.lower()
            if kind == 'forget':
                db.execute('INSERT OR IGNORE INTO tombstones VALUES (?)', (task,))
                db.execute('DELETE FROM bindings WHERE task=?', (task,))
                db.execute('DELETE FROM verified WHERE task=?', (task,))
                db.execute("DELETE FROM meta WHERE key='last' AND value=?", (task,))
            elif kind == 'remember':
                host = op.get('host')
                if host is not None and (not isinstance(host, str) or not host or len(host) > 256):
                    raise ValueError('Invalid host ID.')
                if not db.execute('SELECT 1 FROM tombstones WHERE task=?', (task,)).fetchone():
                    if host:
                        db.execute('INSERT OR REPLACE INTO bindings VALUES (?, ?)', (host, task))
                        if op.get('verified') is True:
                            db.execute('INSERT OR IGNORE INTO verified VALUES (?, ?)', (host, task))
                    db.execute("INSERT OR REPLACE INTO meta VALUES ('last', ?)", (task,))
            else:
                raise ValueError('Invalid operation kind.')
            db.execute('INSERT INTO applied VALUES (?)', (op_id,))
        bindings = dict(db.execute('SELECT host, task FROM bindings'))
        verified = {}
        for host, task in db.execute('SELECT host, task FROM verified ORDER BY host, task'):
            verified.setdefault(host, []).append(task)
        last = db.execute("SELECT value FROM meta WHERE key='last'").fetchone()
        db.execute('COMMIT')
        return {'bindings': bindings, 'verified': verified, 'last': last[0] if last else None}
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--migrate-legacy', action='store_true')
    parser.add_argument('--file', help='Absolute path to the legacy JSON binding file')
    parser.add_argument('--old-writers-stopped', action='store_true', help='Assert all old writers are stopped and will not restart')
    args = parser.parse_args()
    try:
        if args.migrate_legacy:
            if not args.file or not args.old_writers_stopped:
                parser.error('--migrate-legacy requires --file and --old-writers-stopped')
            result = apply({'file': args.file}, migrate=True)
            print(json.dumps({'migrated': True, 'bindings': len(result['bindings']),
                              'verified_hosts': len(result['verified'])}), flush=True)
        else:
            if args.file or args.old_writers_stopped:
                parser.error('--file and --old-writers-stopped require --migrate-legacy')
            print(json.dumps(apply(json.load(sys.stdin)), ensure_ascii=False), flush=True)
    except Exception as error:
        print(str(error), file=sys.stderr, flush=True)
        sys.exit(1)
