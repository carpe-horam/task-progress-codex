"""Explicit binding must never infer ownership or archive from a negative lookup."""
import contextlib
import io
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / 'plugins/task-progress'
sys.path.insert(0, str(PLUGIN))
import codex_session_binding as binding
import shared_service


class CodexBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.home = root / 'codex'; self.home.mkdir()
        (self.home / 'state_5.sqlite').write_bytes(b'domain')
        self.core = shared_service.load_core(root / 'sessions')
        wire = json.loads(self.core.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                    'params': {'name': 'init_task_network', 'arguments': {'task_title': 'First', 'atomic_reason': 'fixture'}}}))
        result = wire['result']['structuredContent']
        self.sid, self.iid = result['session_id'], result['task_instance_id']
        self.store = shared_service.WidgetStore(self.core); self.store.claim_source(self.sid, 'codex')
        self.thread = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'

    def client(self, result):
        class Fake:
            def __init__(self, home): pass
            def find(self, thread, archived):
                if isinstance(result, Exception): raise result
                return {'id': thread, 'preview': 'fixture'} if (result or not archived) else None
            def close(self): pass
        return patch.object(binding, 'Codex', Fake)

    def confirmed_bind(self):
        token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
        return binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)

    def test_confirmation_failure_retry_domain_replacement_and_instance_scope(self):
        with self.client(False), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, 'token'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, self.thread)
            self.assertFalse(binding.binding_path(self.core, self.sid, self.iid).exists())
            self.confirmed_bind()
            self.assertFalse(binding.sync(self.core, self.sid, self.iid)['archived'])
        with self.client(RuntimeError('offline')):
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                binding.sync(self.core, self.sid, self.iid)
        self.assertFalse(binding.marker_path(self.core, self.sid, self.iid).exists())
        with self.client(True):
            self.assertTrue(binding.sync(self.core, self.sid, self.iid)['archived'])
        current = self.store.catalogue(source='codex')['tasks'][0]
        self.assertTrue(current['archived'])
        # An independent parallel task in the same session does not inherit its marker.
        wire = json.loads(self.core.handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'route_request','arguments':{
            'session_id': self.sid, 'task_instance_id':self.iid, 'request_id':'parallel-test',
            'request_text':'Independent work', 'task_title':'Second', 'mode':'parallel',
            'reason':'Independent fixture', 'acceptance_criteria':['Evidence']}}}))
        self.assertFalse(wire['result'].get('isError'), wire)
        document = self.core._read(self.sid)
        second = document['session_work_state']['requests'][-1]['task_instance_id']
        self.assertNotEqual(second, self.iid)
        rows = self.store.catalogue(source='codex')['tasks'][0]['instances']
        self.assertTrue(next(x for x in rows if x['task_instance_id'] == self.iid)['archived'])
        self.assertFalse(next(x for x in rows if x['task_instance_id'] == second)['archived'])
        (self.home/'state_5.sqlite').rename(self.home/'previous.sqlite')
        (self.home/'state_5.sqlite').write_bytes(b'replacement')
        with self.client(True), self.assertRaisesRegex(ValueError, 'domain changed'):
            binding.sync(self.core, self.sid, self.iid)

    def test_pagination_and_bad_cursor_fail_closed(self):
        client = object.__new__(binding.Codex)
        pages = iter([{'data': [], 'nextCursor': 'next'}, {'data': [{'id': self.thread}], 'nextCursor': None}])
        calls = []
        client.rpc = lambda method, params: (calls.append(params), next(pages))[1]
        self.assertEqual(client.find(self.thread, True)['id'], self.thread)
        self.assertEqual(calls[1]['cursor'], 'next')
        pages = iter([{'data': [], 'nextCursor': 'same'}, {'data': [], 'nextCursor': 'same'}])
        client.rpc = lambda method, params: next(pages)
        with self.assertRaisesRegex(ValueError, 'cursor'):
            client.find(self.thread, True)

    def test_reselect_after_domain_change_preserves_old_binding(self):
        with self.client(False), contextlib.redirect_stdout(io.StringIO()):
            self.confirmed_bind()
            stale = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
        (self.home/'state_5.sqlite').rename(self.home/'previous.sqlite')
        (self.home/'state_5.sqlite').write_bytes(b'new-domain')
        with self.client(True), self.assertRaisesRegex(ValueError, 'domain changed'):
            binding.sync(self.core, self.sid, self.iid)
        with self.assertRaises(ValueError):
            binding.unbind(self.core, self.sid, self.iid, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb')
        result = binding.unbind(self.core, self.sid, self.iid, self.thread)
        self.assertTrue((self.core.SESSION_DIR / result['preserved_record']).exists())
        with self.client(False), self.assertRaisesRegex(ValueError, 'Preview changed'):
            binding.bind(self.core, self.home, self.thread, self.sid, self.iid, stale)
        with self.client(True), contextlib.redirect_stdout(io.StringIO()):
            self.confirmed_bind()
            binding.sync(self.core, self.sid, self.iid)
        with self.assertRaisesRegex(ValueError, 'archive marker'):
            binding.unbind(self.core, self.sid, self.iid, self.thread)

    def test_configuration_change_stops_sync(self):
        with self.client(False), contextlib.redirect_stdout(io.StringIO()):
            self.confirmed_bind()
        (self.home/'config.toml').write_text('model_provider = "different"\n')
        with self.client(True), self.assertRaisesRegex(ValueError, 'domain changed'):
            binding.sync(self.core, self.sid, self.iid)
        self.assertFalse(binding.marker_path(self.core, self.sid, self.iid).exists())

    def test_unbind_invalidates_prior_preview(self):
        with self.client(False):
            self.confirmed_bind()
            stale = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            binding.unbind(self.core, self.sid, self.iid, self.thread)
            with self.assertRaisesRegex(ValueError, 'Preview changed'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, stale)

    def test_catalogue_retries_failed_background_sync(self):
        with self.client(False), contextlib.redirect_stdout(io.StringIO()):
            self.confirmed_bind()
        calls = []
        real_sync = binding.sync
        def failing_then_success(core, sid, iid):
            calls.append((sid, iid))
            if len(calls) == 1:
                raise RuntimeError('temporary failure')
            with self.client(True):
                return real_sync(core, sid, iid)
        with patch.object(binding, 'sync', side_effect=failing_then_success):
            for _ in range(2):
                self.store._codex_sync_next = 0
                self.store.catalogue(source='codex')
                deadline = time.monotonic() + 2
                while self.store._codex_sync_lock.locked() and time.monotonic() < deadline:
                    time.sleep(.01)
            self.assertEqual(calls, [(self.sid, self.iid), (self.sid, self.iid)])
            self.assertTrue(binding.marker_path(self.core, self.sid, self.iid).exists())

    def test_token_expiry_replay_and_changed_previews(self):
        with self.client(False):
            with self.assertRaisesRegex(ValueError, 'token'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, self.thread)
            preview = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)
            token = preview['confirmation_token']
            token_path = self.core.SESSION_DIR / ('.codex-confirm-' + hashlib.sha256(token.encode()).hexdigest() + '.json')
            payload = json.loads(token_path.read_text()); payload['expires'] = time.time() - 1
            token_path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError, 'expired'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            with self.assertRaisesRegex(ValueError, 'identity mismatch'):
                binding.bind(self.core, self.home, self.thread, self.sid, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', token)
            with self.assertRaisesRegex(ValueError, 'already used'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            (self.home/'config.toml').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'Preview changed'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            document = self.core._read(self.sid); document['task_title'] = 'Changed task'
            self.core._atomic_json(self.core._session_file(self.sid), document)
            with self.assertRaisesRegex(ValueError, 'Preview changed'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            class Changed:
                def __init__(self, home): pass
                def find(self, thread, archived): return {'id':thread, 'preview':'changed host metadata'}
                def close(self): pass
            with patch.object(binding, 'Codex', Changed), self.assertRaisesRegex(ValueError, 'Preview changed'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            token = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)
            with self.assertRaisesRegex(ValueError, 'already used'):
                binding.bind(self.core, self.home, self.thread, self.sid, self.iid, token)

    def test_audited_recovery_preserves_manual_marker(self):
        with self.client(True):
            self.confirmed_bind(); binding.sync(self.core, self.sid, self.iid)
        manual = self.core.SESSION_DIR / (self.sid + '.widget-archive.json')
        manual.write_text('{"reason":"user_widget_archive"}')
        result = binding.recover_archive(self.core, self.sid, self.iid, self.thread)
        audit = json.loads((self.core.SESSION_DIR / result['audit_record']).read_text())
        self.assertEqual(audit['binding']['thread_id'], self.thread)
        self.assertEqual(audit['archive']['task_instance_id'], self.iid)
        self.assertFalse(binding.binding_path(self.core, self.sid, self.iid).exists())
        self.assertFalse(binding.marker_path(self.core, self.sid, self.iid).exists())
        self.assertEqual(json.loads(manual.read_text())['reason'], 'user_widget_archive')

    def test_recovery_resumes_after_interruption(self):
        with self.client(True):
            self.confirmed_bind(); binding.sync(self.core, self.sid, self.iid)
            same = binding.bind(self.core, self.home, self.thread, self.sid, self.iid, None)['confirmation_token']
            other_thread = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
            other = binding.bind(self.core, self.home, other_thread, self.sid, self.iid, None)['confirmation_token']
        pending = binding.recovery_path(self.core, self.sid, self.iid)
        record = {'version':1, 'binding':json.loads(binding.binding_path(self.core,self.sid,self.iid).read_text()),
                  'archive':json.loads(binding.marker_path(self.core,self.sid,self.iid).read_text()), 'recovered_at':'fixture'}
        self.core._atomic_json(pending, record)
        with self.assertRaisesRegex(ValueError, 'recovery is in progress'):
            binding.unbind(self.core,self.sid,self.iid,self.thread)
        binding.binding_path(self.core,self.sid,self.iid).unlink()
        manual = self.core.SESSION_DIR / (self.sid + '.widget-archive.json')
        manual.write_text('{"reason":"user_widget_archive"}')
        with self.client(True):
            for thread, token in ((self.thread, same), (other_thread, other)):
                with self.assertRaisesRegex(ValueError, 'recovery is in progress'):
                    binding.bind(self.core,self.home,thread,self.sid,self.iid,token)
                with self.assertRaisesRegex(ValueError, 'recovery is in progress'):
                    binding.bind(self.core,self.home,thread,self.sid,self.iid,None)
        with self.assertRaisesRegex(ValueError, 'recovery is in progress'):
            binding.unbind(self.core,self.sid,self.iid,self.thread)
        self.assertFalse(binding.binding_path(self.core,self.sid,self.iid).exists())
        with self.assertRaisesRegex(ValueError, 'recovery is in progress'):
            binding.sync(self.core,self.sid,self.iid)
        result = binding.recover_archive(self.core,self.sid,self.iid,self.thread)
        self.assertTrue((self.core.SESSION_DIR/result['audit_record']).exists())
        self.assertFalse(pending.exists())
        self.assertFalse(binding.marker_path(self.core,self.sid,self.iid).exists())
        self.assertEqual(json.loads(manual.read_text())['reason'], 'user_widget_archive')
        with self.client(True):
            for thread, token in ((self.thread, same), (other_thread, other)):
                with self.assertRaisesRegex(ValueError, 'Preview changed'):
                    binding.bind(self.core,self.home,thread,self.sid,self.iid,token)
            self.confirmed_bind()

    def test_same_token_concurrent_processes_only_one_commits(self):
        with self.client(False):
            token = binding.bind(self.core,self.home,self.thread,self.sid,self.iid,None)['confirmation_token']
        program = '''import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import codex_session_binding as b
from shared_service import load_core
class Fake:
 def __init__(self,home): pass
 def find(self,thread,archived): return {'id':thread,'preview':'fixture'} if not archived else None
 def close(self): pass
b.Codex=Fake
sys.stdin.readline()
try:
 b.bind(load_core(Path(sys.argv[2])),sys.argv[3],sys.argv[4],sys.argv[5],sys.argv[6],sys.argv[7])
 print('committed')
except Exception as e:
 print('rejected:'+str(e))
'''
        args = [sys.executable, '-c', program, str(PLUGIN), str(self.core.SESSION_DIR), str(self.home),
                self.thread, self.sid, self.iid, token]
        workers = [subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env={**os.environ, 'PYTHONDONTWRITEBYTECODE':'1'}) for _ in range(8)]
        for worker in workers:
            worker.stdin.write('\n'); worker.stdin.flush()
        outputs = [worker.communicate(timeout=15) for worker in workers]
        self.assertTrue(all(worker.returncode == 0 for worker in workers), outputs)
        self.assertEqual(sum(out.strip() == 'committed' for out, _ in outputs), 1, outputs)
        self.assertEqual(sum('already used' in out for out, _ in outputs), 7, outputs)

    def test_batch_fairness_bounded_workers_and_visible_errors(self):
        import threading
        paths = []
        for index in range(20):
            sid = f'00000000-0000-4000-8000-{index:012d}'
            iid = f'11111111-1111-4111-8111-{index:012d}'
            path = binding.binding_path(self.core, sid, iid); path.write_text('{}'); paths.append(path.name)
        seen, active, maximum = [], [0], [0]
        lock = threading.Lock()
        def fake(core, sid, iid):
            with lock:
                active[0] += 1; maximum[0] = max(maximum[0], active[0]); seen.append(sid)
            time.sleep(.01)
            with lock: active[0] -= 1
            if sid.endswith('000000000000'): raise RuntimeError('private detail')
        with patch.object(binding, 'sync', side_effect=fake):
            for _ in range(3):
                self.store._codex_sync_next = 0; self.store.catalogue(source='codex')
                deadline = time.monotonic()+3
                while self.store._codex_sync_lock.locked() and time.monotonic()<deadline: time.sleep(.01)
            self.assertEqual(len(set(seen)), 20)
            self.assertLessEqual(maximum[0], 4)
            errors = self.store.catalogue(source='codex')['codex_sync_errors']
            self.assertEqual(len(errors), 1)
            self.assertNotIn('private detail', json.dumps(errors))


if __name__ == '__main__': unittest.main()
