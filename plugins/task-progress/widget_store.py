"""Catalogue and fixed-instance projections for the native widget."""
from __future__ import annotations

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
import time
import uuid


class WidgetStore:
    SOURCES = ('codex', 'dsh', 'unknown')

    def __init__(self, core):
        self.core = core
        self._cache = {}
        self._lock = threading.Lock()
        self._codex_sync_lock = threading.Lock()
        self._codex_sync_next = 0.0
        self._codex_sync_cursor = 0
        self._codex_sync_results = {}

    def _schedule_codex_sync(self):
        # Catalogue reads remain responsive if Codex is offline or slow. The
        # next read retries failures; binding records are never consumed.
        present = {path.name for path in self.core.SESSION_DIR.glob('*.codex-binding.json')}
        with self._lock:
            self._codex_sync_results = {key: value for key, value in self._codex_sync_results.items() if key in present}
        if not present:
            return
        if not self._codex_sync_lock.acquire(blocking=False):
            return
        if time.monotonic() < self._codex_sync_next:
            self._codex_sync_lock.release()
            return
        self._codex_sync_next = time.monotonic() + 30
        def reconcile():
            try:
                paths = sorted(self.core.SESSION_DIR.glob('*.codex-binding.json'))
                if not paths:
                    return
                from codex_session_binding import sync
                start = self._codex_sync_cursor % len(paths)
                batch = (paths[start:] + paths[:start])[:8]
                self._codex_sync_cursor = (start + len(batch)) % len(paths)
                def run(path):
                    try:
                        sid, iid = path.name[:-len('.codex-binding.json')].split('.')
                        sync(self.core, sid, iid)
                        result = {'state': 'ok'}
                    except Exception as error:
                        result = {'state': 'error', 'error_type': type(error).__name__,
                                  'message': '同步失败；请使用 sync 命令查看原因并重试。'}
                    with self._lock:
                        self._codex_sync_results[path.name] = result
                with ThreadPoolExecutor(max_workers=4) as executor:
                    list(executor.map(run, batch))
                with self._lock:
                    present = {path.name for path in paths}
                    self._codex_sync_results = {key: value for key, value in self._codex_sync_results.items() if key in present}
            finally:
                self._codex_sync_lock.release()
        threading.Thread(target=reconcile, daemon=True).start()

    def session_source(self, sid):
        sid = self.core._normalize_session_id(sid)
        path = self.core.SESSION_DIR / (sid + '.source.json')
        if path.is_symlink():
            raise ValueError('Unsafe task source record.')
        if not path.exists():
            return 'unknown'
        import json
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('Invalid task source record.')
        source = value.get('source')
        if type(value.get('version')) is not int or value['version'] != 1 or source not in (*self.SOURCES[:-1], 'cindy'):
            raise ValueError('Invalid task source record.')
        # Preserve retired host ownership without exposing or reassigning its data.
        return 'retired' if source == 'cindy' else source

    def claim_source(self, sid, source):
        if source not in self.SOURCES[:-1]:
            raise ValueError('Invalid task source.')
        sid = self.core._normalize_session_id(sid)
        with self.core._session_lock(sid):
            if self.core._read(sid) is None:
                raise ValueError('Task session does not exist.')
            previous = self.session_source(sid)
            if previous not in ('unknown', source):
                raise ValueError('Task belongs to a different source.')
            if previous == 'unknown':
                self.core._atomic_json(self.core.SESSION_DIR / (sid + '.source.json'),
                                       {'version': 1, 'source': source})
        return sid

    def archive_selected(self, session_ids, source):
        """Archive catalogue entries explicitly selected by the user, preserving task state."""
        if not isinstance(session_ids, list) or not 1 <= len(session_ids) <= 100:
            raise ValueError('Select between 1 and 100 sessions.')
        if len(set(session_ids)) != len(session_ids):
            raise ValueError('Duplicate sessions.')
        results = []
        for raw in session_ids:
            try:
                sid = self.core._normalize_session_id(raw)
                with self.core._session_lock(sid):
                    if self.session_source(sid) != source or self.core._read(sid) is None:
                        raise ValueError('Session unavailable in this source.')
                    path = self.core.SESSION_DIR / (sid + '.widget-archive.json')
                    if path.is_symlink():
                        raise ValueError('Unsafe archive marker.')
                    if not path.exists():
                        self.core._atomic_json(path, {'reason': 'user_widget_archive', 'archived_at': self.core._now()})
                results.append({'session_id': sid, 'archived': True})
            except (ValueError, TypeError, OSError, self.core.ProgressError):
                results.append({'session_id': raw, 'archived': False})
        return results

    def _manual_end_path(self, sid, iid):
        return self.core.SESSION_DIR / (sid + '.' + iid + '.user-session-end.json')

    def _instance_fingerprint(self, instance):
        # The foreground JSON also embeds peer instances and shared revision
        # metadata. Peer activity must not invalidate this instance's history.
        excluded = {'session_work_state', 'session_work', 'task_history', 'state_revision', 'updated_at'}
        own = {key: value for key, value in instance.items() if key not in excluded}
        return hashlib.sha256(json.dumps(own, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def confirm_session_end(self, sid, iid, fingerprint, source):
        """Record a user's session-end assertion without changing task results."""
        sid = self.core._normalize_session_id(sid)
        iid = str(uuid.UUID(iid))
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise ValueError('任务状态校验无效，请刷新后重试。')
        with self.core._session_lock(sid):
            document = self.core._read(sid)
            if document is None or self.session_source(sid) != source:
                raise ValueError('任务不存在或不属于当前来源。')
            instance = next((item for key, item, _ in self._instances(document) if key == iid), None)
            if instance is None or self._instance_fingerprint(instance) != fingerprint:
                raise ValueError('任务状态已改变，请刷新并重新核对。')
            target = self._manual_end_path(sid, iid)
            if target.is_symlink():
                raise ValueError('不安全的确认记录路径。')
            record = {'version': 1, 'session_id': sid, 'task_instance_id': iid,
                      'source': source, 'fingerprint': fingerprint, 'confirmed_at': self.core._now(),
                      'meaning': 'user_confirmed_session_end_not_task_acceptance'}
            audit = self.core.SESSION_DIR / (sid + '.' + iid + '.user-session-end-audit-' + uuid.uuid4().hex + '.json')
            self.core._atomic_json(audit, record)
            self.core._atomic_json(target, record)
        return {'session_id': sid, 'task_instance_id': iid, 'confirmed': True}

    def _instances(self, document):
        seen = set()
        current = self.core._task_instance_id(document)
        seen.add(current)
        yield current, document, False
        for iid, instance in document.get('session_work_state', {}).get('instances', {}).items():
            if iid not in seen and isinstance(instance, dict):
                seen.add(iid)
                yield iid, instance, bool(self.core._parallel_is_archivable(instance))
        for instance in document.get('task_history', []):
            iid = instance.get('task_instance_id')
            # Old archives without identity remain available in the original
            # App's history tab; never borrow the foreground's identity.
            if iid and iid not in seen:
                seen.add(iid)
                yield iid, instance, True

    def _summary(self, sid, iid, instance, archived):
        if isinstance(instance.get('nodes'), list):
            progress = self.core._project_titles(self.core._project_leaf_metrics(instance))
        else:
            progress = self.core._project_titles(self.core._project_leaf_metrics(
                self.core._progress_payload(deepcopy(instance))))
        status = progress.get('status', 'unknown')
        closed = status in ('completed', 'closed', 'handed_off')
        if not closed:
            if progress.get('pending_review_count'):
                status = 'awaiting_review'
            elif progress.get('executing_count') or progress.get('root_status') == 'executing':
                status = 'executing'
            elif progress.get('root_status') == 'waiting_synthesis':
                status = 'waiting_synthesis'
            elif progress.get('blocked_count'):
                status = 'blocked'
        model = (instance.get('main_session') or {}).get('model')
        percent = (progress.get('accepted_resolved_percent', 0) if progress.get('schema_version') == 2
                   else progress.get('percent', 0))
        fingerprint = self._instance_fingerprint(instance)
        manual_end = self._manual_end_path(sid, iid)
        confirmed = False
        if not manual_end.is_symlink() and manual_end.is_file():
            record = json.loads(manual_end.read_text(encoding='utf-8'))
            legacy_fingerprint = hashlib.sha256(json.dumps(instance, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            confirmed = (record.get('version') == 1 and record.get('session_id') == sid and
                         record.get('task_instance_id') == iid and record.get('source') == self.session_source(sid) and
                         record.get('meaning') == 'user_confirmed_session_end_not_task_acceptance' and
                         record.get('fingerprint') in (fingerprint, legacy_fingerprint))
        return {'id': sid + ':' + iid, 'session_id': sid, 'task_instance_id': iid,
                'title': progress.get('display_title') or progress.get('task_title') or '未命名任务',
                'status': status, 'percent': percent, 'closed': closed, 'archived': archived or confirmed,
                'historical': archived,
                'user_confirmed_session_end': confirmed, 'confirmation_fingerprint': fingerprint,
                'source': model if isinstance(model, str) and model else '本机任务',
                'created_at': instance.get('created_at'), 'updated_at': instance.get('updated_at'),
                'state_revision': instance.get('state_revision', 0)}

    def _codex_archive(self, sid, iid):
        import json
        path = self.core.SESSION_DIR / (sid + '.' + iid + '.codex-archive.json')
        if path.is_symlink() or not path.is_file():
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or value.get('source') != 'codex' or value.get('task_instance_id') != iid:
            raise ValueError('Invalid Codex archive marker.')
        return value

    def catalogue(self, *, offset=0, limit=100, query='', source=None):
        if source is not None and source not in self.SOURCES:
            raise ValueError('Invalid task source.')
        if (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or
                isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100 or
                not isinstance(query, str) or len(query) > 200):
            raise ValueError('Invalid widget catalogue pagination or search.')
        if source == 'codex':
            self._schedule_codex_sync()
        rows, failed, present = [], 0, set()
        for path in self.core.SESSION_DIR.glob('*.json'):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                sid = self.core._normalize_session_id(path.stem)
            except self.core.ProgressError:
                continue  # Order files, view leases and initialization ledgers.
            if path.stem != sid:
                continue
            present.add(sid)
            try:
                owner = self.session_source(sid)
                if source is not None and owner != source:
                    continue
                stat = path.stat()
                archive_path = self.core._host_archive_file(sid)
                archive_stat = archive_path.stat() if archive_path.exists() else None
                manual_path = self.core.SESSION_DIR / (sid + '.widget-archive.json')
                manual_stat = manual_path.stat() if manual_path.exists() and not manual_path.is_symlink() else None
                codex_markers = tuple(sorted((p.name, p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_size)
                    for p in self.core.SESSION_DIR.glob(sid + '.*.codex-archive.json') if not p.is_symlink()))
                manual_ends = tuple(sorted((p.name, p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_size)
                    for p in self.core.SESSION_DIR.glob(sid + '.*.user-session-end.json') if not p.is_symlink()))
                fingerprint = (stat.st_ino, stat.st_mtime_ns, stat.st_size,
                               (archive_stat.st_ino, archive_stat.st_mtime_ns, archive_stat.st_size) if archive_stat else None,
                               (manual_stat.st_ino, manual_stat.st_mtime_ns, manual_stat.st_size) if manual_stat else None, codex_markers, manual_ends)
                with self._lock:
                    cached = self._cache.get(sid)
                if cached and cached[0] == fingerprint:
                    items = cached[1]
                else:
                    with self.core._session_lock(sid):
                        # A legacy unknown session may be claimed after the
                        # first source read, before its document is locked.
                        if source is not None and self.session_source(sid) != source:
                            continue
                        document = self.core._read(sid)
                        if document is None:
                            continue
                        if document.get('session_id') != sid:
                            raise ValueError('Session identity mismatch.')
                        items = [self._summary(sid, iid, instance, archived)
                                 for iid, instance, archived in self._instances(document)]
                        host_archive = self.core._read_host_archive(sid)
                        if host_archive or manual_stat:
                            for item in items:
                                item.update(archived=True, host_archive=host_archive)
                        if owner == 'codex':
                            for item in items:
                                marker = self._codex_archive(sid, item['task_instance_id'])
                                if marker:
                                    item.update(archived=True, host_archive=marker)
                    with self._lock:
                        self._cache[sid] = (fingerprint, items)
                # Catalogue identity and pagination belong to the session. Keep
                # fixed-instance identities nested for explicit record viewing.
                row = dict(items[0])
                active = [item for item in items if not (item['archived'] or item['closed'] or item['historical'])]
                row.update(id=sid, instances=items, task_source=owner,
                           archived=all(item['archived'] or item['historical'] for item in items),
                           closed=not active,
                           other_active_instances=any(item['task_instance_id'] != items[0]['task_instance_id'] for item in active))
                if active:
                    priority = {'executing':0, 'running':0, 'in_progress':0, 'awaiting_review':1,
                                'waiting_synthesis':1, 'blocked':2, 'failed':2, 'open':2}
                    representative = min(active, key=lambda item: priority.get(item['status'], 3))
                    row.update(status=representative['status'], percent=representative['percent'])
                rows.append(row)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, self.core.ProgressError):
                failed += 1
        with self._lock:
            self._cache = {sid: item for sid, item in self._cache.items() if sid in present}
        term = query.strip().casefold()
        if term:
            rows = [row for row in rows if any(
                term in (item['title'] + ' ' + item['source']).casefold()
                for item in row['instances'])]
        rows.sort(key=lambda row: row.get('updated_at') or row.get('created_at') or '', reverse=True)
        rows.sort(key=lambda row: bool(row['archived'] or row['closed']))
        total = len(rows)
        with self._lock:
            sync_errors = [{'binding': key, **value} for key, value in self._codex_sync_results.items() if value['state'] == 'error']
        return {'tasks': deepcopy(rows[offset:offset + limit]), 'total': total, 'offset': offset,
                'has_more': offset + limit < total, 'next_offset': offset + limit if offset + limit < total else None,
                'unreadable_sessions': failed, 'codex_sync_errors': sync_errors[:100] if source == 'codex' else [],
                'codex_sync_error_count': len(sync_errors) if source == 'codex' else 0}

    def snapshot(self, sid, iid=None, *, include_history=False, source=None):
        sid = self.core._normalize_session_id(sid)
        if not isinstance(include_history, bool):
            raise ValueError('include_history must be boolean.')
        with self.core._session_lock(sid):
            if source is not None and (source not in self.SOURCES or self.session_source(sid) != source):
                raise ValueError('Task is outside this source list.')
            document = self.core._read(sid)
            if document is None:
                raise ValueError('任务已不存在，请刷新任务列表。')
            target = next(((key, instance, archived) for key, instance, archived in self._instances(document)
                           if iid is None or key == iid), None)
            if target is None:
                raise ValueError('任务实例已不存在，请刷新任务列表。')
            iid, instance, archived = target
            user_confirmed = self._summary(sid, iid, instance, archived)['user_confirmed_session_end']
            # Frozen archives include both HTN and legacy linear records. They
            # must never be routed through the current-instance lookup.
            projected_archive = archived
            if projected_archive:
                frozen = deepcopy(instance)
                if isinstance(frozen.get('nodes'), dict):
                    frozen = self.core._progress_payload(frozen)
                progress = self.core._project_titles(self.core._project_leaf_metrics(frozen))
                progress = self.core._project_execution_records(progress, include_history)
                progress['history_summary'] = {'task_count': len(progress.get('task_history', [])),
                    'plan_count': len(progress.get('history', [])), 'legacy_task_count': 0}
                progress['history_included'] = include_history
                if not include_history:
                    for field in ('task_history', 'history', 'plan_snapshots', 'plan_revisions'):
                        progress.pop(field, None)
                order = self.core._read_order(sid)
                result = {'content': [], 'structuredContent': {'session_id': sid,
                    'state_revision': order['state_revision'], 'view_sequence': order['view_sequence'],
                    'progress': progress}}
        if not projected_archive:
            # get_progress_view owns its lock; a second flock on a separate
            # descriptor would deadlock despite the reentrant Python lock.
            result = self.core.get_progress_view(sid, task_instance_id=iid, include_history=include_history)
        # The widget is an independent fixed-instance viewer. Its selection must
        # not follow the agent's foreground request or duplicate peer roots.
        state = result['structuredContent']
        state.pop('session_work', None)
        state['progress'].pop('session_work', None)
        state['progress'].pop('parallel_tasks', None)
        host_archive = self.core._read_host_archive(sid)
        if source == 'codex' and not host_archive:
            host_archive = self._codex_archive(sid, iid)
        if host_archive:
            state['host_archive'] = host_archive
        manual_path = self.core.SESSION_DIR / (sid + '.widget-archive.json')
        state['widget_view_binding'] = {'session_id': sid, 'task_instance_id': iid,
                                       'user_confirmed_session_end': user_confirmed,
                                       'archived': bool(archived or host_archive or user_confirmed or (manual_path.exists() and not manual_path.is_symlink()))}
        # Current-instance projection reacquires the core lock separately.
        # Do not return newly classified data to an older unknown token.
        if source is not None and self.session_source(sid) != source:
            raise ValueError('Task is outside this source list.')
        return result
