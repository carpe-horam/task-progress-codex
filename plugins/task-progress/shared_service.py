#!/usr/bin/env python3
"""One authenticated loopback Streamable HTTP MCP service per OS user.

The transport is stateless: JSON-RPC IDs belong to each HTTP request, while the
existing explicit session_id remains the business-data boundary. No client
connection spawns a Python child or holds a permanent worker thread.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hmac
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import sys
import threading
import time
import uuid

_widget_spec = importlib.util.spec_from_file_location('task_progress_widget_store', Path(__file__).with_name('widget_store.py'))
_widget_module = importlib.util.module_from_spec(_widget_spec)
_widget_spec.loader.exec_module(_widget_module)
WidgetStore = _widget_module.WidgetStore


def runtime_compatibility(root=None):
    """Identity of the shared protocol/engine, independent of host packaging.

    UI assets and service-manager wrappers are deliberately not protocol input.
    """
    root = Path(root or Path(__file__).parent)
    digest = hashlib.sha256()
    for name in ('shared_service.py', 'widget_store.py', 'codex_session_binding.py', 'server.py',
                 'execution_lifecycle.py', 'execution_worker.py', 'legacy_history.py'):
        data = (root / name).read_bytes()
        digest.update(name.encode() + b'\0' + data + b'\0')
    return digest.hexdigest()

DEFAULT_PORT = 53421
MAX_REQUEST_BYTES = 64 * 1024 * 1024  # Two base64-encoded 20 MiB exports + metadata.
HTTP_PROTOCOL_VERSIONS = {"2025-03-26", "2025-06-18", "2025-11-25"}


def read_authorization(state_dir: Path) -> str:
    path = state_dir / "http-headers.json"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("HTTP credentials must be a regular private file.")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("HTTP credentials must be owned by this user with mode 0600.")
    value = json.loads(path.read_text(encoding="utf-8")).get("Authorization")
    if not isinstance(value, str) or not value.startswith("Bearer ") or len(value[7:]) < 32:
        raise ValueError("Run service_manager.py prepare to create valid credentials.")
    return value


@contextmanager
def singleton_lock(state_dir: Path):
    """Hold an OS lock, not a stale PID check; never unlink the lock inode."""
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(state_dir / "daemon.lock", flags, 0o600)
    stream = os.fdopen(fd, "a+b")
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows only.
            import msvcrt
            stream.seek(0); stream.write(b"\0"); stream.flush(); stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError("A Task Progress shared service already owns this state directory.") from None
    try:
        yield
    finally:
        stream.close()


def load_core(session_dir: Path | None = None):
    spec = importlib.util.spec_from_file_location("task_progress_shared_core", Path(__file__).with_name("server.py"))
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    if session_dir is not None:
        session_dir.mkdir(parents=True, exist_ok=True)
        core.SESSION_DIR = session_dir
        # Explicit storage is an isolation boundary for every data generation.
        # Keep the production cache/sessions + sibling SQLite layout locally.
        core.LEGACY_DB_PATH = session_dir.parent / "progress-v3.sqlite3"
    return core


class SharedMCPServer(ThreadingHTTPServer):
    # Wait for accepted writes to finish on a normal stop, bounded by socket timeout.
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, port: int, authorization: str, core, *, max_workers: int = 32):
        self.authorization = authorization
        self.core = core
        self.instance_id = str(uuid.uuid4())
        self.started_at = time.time()
        self._slots = threading.BoundedSemaphore(max_workers)
        self._counter_lock = threading.Lock()
        self._request_count = 0
        self._widget_lock = threading.Lock()
        self._widget_views = {}
        self.widget_store = WidgetStore(core)
        self.compatibility_id = runtime_compatibility()
        super().__init__(("127.0.0.1", port), MCPRequestHandler)
        self.timeout = 0.25

    def widget_link(self, session_id=None, task_instance_id=None, source=None):
        if source is None:
            source = self.widget_store.session_source(session_id) if session_id else 'unknown'
        if source not in self.widget_store.SOURCES:
            raise ValueError('Invalid task source.')
        selected = None
        if session_id is not None:
            data = self.widget_store.snapshot(session_id, task_instance_id, source=source)['structuredContent']
            selected = data['widget_view_binding']
        elif task_instance_id is not None:
            raise ValueError('task_instance_id requires session_id.')
        now = time.time()
        with self._widget_lock:
            self._widget_views = {token: view for token, view in self._widget_views.items()
                                   if view['expires_at'] > now}
            token = next((token for token, view in self._widget_views.items()
                          if view['selection'] == selected and view['source'] == source), None)
            if token is None:
                if len(self._widget_views) >= 256:
                    raise ValueError('Too many active widget instances.')
                token = secrets.token_urlsafe(32)
                self._widget_views[token] = {'selection': selected, 'source': source, 'expires_at': now + 12 * 60 * 60}
            expires = self._widget_views[token]['expires_at']
        return {"url": f"http://127.0.0.1:{self.server_port}/widget#{token}",
                'selection': selected, 'source': source, 'expires_at': expires}

    def mcp_request(self, message, source=None):
        if source is not None and source not in self.widget_store.SOURCES[:-1]:
            return self.core._err(message.get('id') if isinstance(message, dict) else None,
                                  -32602, 'Invalid client source.')
        if isinstance(message, dict) and message.get('method') == 'task-progress/sync-host-archive':
            params = message.get('params')
            if (source != 'dsh' or message.get('jsonrpc') != '2.0' or 'id' not in message
                    or not isinstance(params, dict) or set(params) != {'session_id', 'host_session_id'}
                    or not isinstance(params['host_session_id'], str) or not 1 <= len(params['host_session_id']) <= 256):
                return self.core._err(message.get('id'), -32602, 'Invalid host archive request.')
            try:
                sid = self.core._normalize_session_id(params['session_id'])
                with self.core._session_lock(sid):
                    if self.widget_store.session_source(sid) != 'dsh' or self.core._read(sid) is None:
                        raise ValueError('Session unavailable in this source.')
                    marker = self.core._read_host_archive(sid)
                    if marker and (marker.get('source'), marker.get('host_session_id')) != ('dsh', params['host_session_id']):
                        raise ValueError('Conflicting host archive binding.')
                    if marker is None:
                        marker = {'source': 'dsh', 'host_session_id': params['host_session_id'],
                                  'reason': 'host_session_archived', 'archived_at': self.core._now()}
                        self.core._atomic_json(self.core._host_archive_file(sid), marker)
                return self.core._ok(message['id'], {'session_id': sid, 'archived': True})
            except (ValueError, OSError, self.core.ProgressError):
                return self.core._err(message.get('id'), -32602, 'Host archive could not be synchronized.')
        if isinstance(message, dict) and message.get('method') == 'task-progress/register-source':
            if message.get('jsonrpc') != '2.0' or 'id' not in message:
                return self.core._err(message.get('id'), -32600, 'Invalid source registration envelope.')
            params = message.get('params', {})
            ids = params.get('session_ids') if isinstance(params, dict) else None
            owner = params.get('source') if isinstance(params, dict) else None
            if (not isinstance(params, dict) or set(params) != {'session_ids', 'source'} or owner not in self.widget_store.SOURCES[:-1]
                    or source not in (None, owner) or not isinstance(ids, list) or not 1 <= len(ids) <= 100):
                return self.core._err(message.get('id'), -32602, 'Invalid source registration.')
            results = []
            for sid in ids:
                try:
                    self.widget_store.claim_source(sid, owner)
                    results.append({'session_id': sid, 'registered': True})
                except (ValueError, self.core.ProgressError, OSError):
                    results.append({'session_id': sid, 'registered': False})
            return self.core._ok(message.get('id'), {'sessions': results})
        params = message.get('params', {}) if isinstance(message, dict) else {}
        args = params.get('arguments', params) if isinstance(params, dict) else {}
        sid = args.get('session_id') if isinstance(args, dict) else None
        if source and sid:
            owner = self.widget_store.session_source(sid)
            if owner not in ('unknown', source):
                return self.core._err(message.get('id'), -32602, 'Task belongs to a different source.')
        response = self.core.handle(message)
        if source and response:
            wire = json.loads(response)
            result = wire.get('result', {})
            data = result.get('structuredContent', {}) if isinstance(result, dict) else {}
            sid = data.get('session_id')
            if sid and not result.get('isError') and self.core._session_file(sid).is_file():
                self.widget_store.claim_source(sid, source)
        return response

    def widget_session(self, authorization):
        if not authorization.startswith("Bearer "):
            return None
        with self._widget_lock:
            view = self._widget_views.get(authorization[7:])
            return view if view and view['expires_at'] > time.time() else None

    def widget_rpc(self, message, access):
        # This is a narrow App bridge, never a browser-accessible general MCP proxy.
        if not isinstance(message, dict):
            return self.core._err(None, -32600, 'Invalid widget request.')
        if (message.get('jsonrpc') != '2.0' or 'id' not in message or
                isinstance(message['id'], bool) or not isinstance(message['id'], (str, int, type(None)))):
            return self.core._err(message.get('id'), -32600, 'Invalid widget JSON-RPC request.')
        params = message.get("params")
        allowed = False
        if isinstance(params, dict):
            if message.get("method") == "resources/read":
                allowed = params.get("uri") == self.core.RESOURCE_URI
            elif message.get("method") == "tools/call":
                args = params.get("arguments")
                allowed = params.get('name') == 'get_progress_view' and isinstance(args, dict)
                if allowed:
                    try:
                        if set(args) - {'session_id', 'task_instance_id', 'include_history'}:
                            raise ValueError('Unsupported widget view arguments.')
                        result = self.widget_store.snapshot(args.get('session_id'), args.get('task_instance_id'),
                                                          include_history=args.get('include_history', False),
                                                          source=access.get('source', 'unknown'))
                        return self.core._ok(message['id'], result)
                    except (ValueError, self.core.ProgressError) as error:
                        return self.core._err(message['id'], -32602, str(error))
        if not allowed:
            return self.core._err(message.get('id'), -32602, 'Widget access is read-only.')
        return self.core.handle(message)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\nRetry-After: 1\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def record_request(self):
        with self._counter_lock:
            self._request_count += 1

    def health(self):
        with self._counter_lock:
            count = self._request_count
        return {"service": "task-progress", "transport": "streamable-http",
                "version": self.core._plugin_version(), "pid": os.getpid(),
                "instance_id": self.instance_id, "runtime_path": str(Path(__file__).resolve()),
                "port": self.server_port, "uptime_seconds": round(time.time() - self.started_at, 3),
                "request_count": count, "runtime_compatibility": self.compatibility_id,
                "runtime_host": "codex"}


class MCPRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TaskProgressHTTP"
    sys_version = ""

    def log_message(self, *_):
        # Never log payloads, credentials or session IDs; launchd captures startup errors.
        pass

    def _reply(self, status_code: int, payload=None, *, allow: str | None = None,
               content_type="application/json"):
        body = b"" if payload is None else (payload.encode("utf-8") if isinstance(payload, str)
                                            else json.dumps(payload).encode("utf-8"))
        self.send_response(status_code)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Task-Progress-Pid", str(os.getpid()))
        if allow:
            self.send_header("Allow", allow)
        if status_code == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="task-progress"')
        self.end_headers()
        self.close_connection = True
        if body:
            self.wfile.write(body)

    def _guard(self, *, widget=False, public=False) -> bool:
        # A browser page cannot use the user's loopback daemon via DNS rebinding
        # or cross-origin requests. Native MCP clients do not send Origin.
        expected_host = f"127.0.0.1:{self.server.server_port}"
        origins = self.headers.get_all("Origin", [])
        if (self.headers.get_all("Host", []) != [expected_host] or
                (origins and (not widget or origins != [f"http://{expected_host}"]))):
            self._reply(403, {"error": "Untrusted HTTP origin or host."})
            return False
        if public:
            return True
        values = self.headers.get_all("Authorization", [])
        if widget:
            self.widget_access = self.server.widget_session(values[0]) if len(values) == 1 else None
            if self.widget_access is None:
                self._reply(401, {'error': '控件访问已失效，请重新运行打开命令。'})
                return False
            return True
        if len(values) != 1 or not hmac.compare_digest(values[0].encode("utf-8"), self.server.authorization.encode("utf-8")):
            self._reply(401, {"error": "Task Progress credentials are required."})
            return False
        return True

    def do_GET(self):
        if self.path == "/widget/session":
            if self._guard(widget=True):
                self._reply(200, {**self.widget_access, 'scope': 'local_catalogue',
                                  'resource_uri': self.server.core.RESOURCE_URI})
            return
        if self.path.startswith('/widget/catalogue'):
            if self._guard(widget=True):
                from urllib.parse import urlsplit, parse_qs
                try:
                    url = urlsplit(self.path)
                    if url.path != '/widget/catalogue':
                        self._reply(404, {'error': 'Unknown widget endpoint.'}); return
                    query = parse_qs(url.query, strict_parsing=True)
                    if set(query) - {'offset', 'limit', 'query'} or any(len(value) != 1 for value in query.values()):
                        raise ValueError('Invalid catalogue query.')
                    result = self.server.widget_store.catalogue(offset=int(query.get('offset', ['0'])[0]),
                        limit=int(query.get('limit', ['100'])[0]), query=query.get('query', [''])[0],
                        source=self.widget_access['source'])
                except (ValueError, self.server.core.ProgressError) as error:
                    self._reply(400, {'error': str(error)})
                else:
                    self._reply(200, result)
            return
        if self.path == "/widget":
            if self._guard(widget=True, public=True):
                page = Path(__file__).with_name("assets") / "widget-panel.html"
                self._reply(200, page.read_text(encoding="utf-8"), content_type="text/html; charset=utf-8")
            return
        if not self._guard():
            return
        if self.path == "/healthz":
            self._reply(200, self.server.health())
        elif self.path == "/mcp":
            self._reply(405, allow="POST")  # Stateless JSON responses; no SSE stream.
        else:
            self._reply(404, {"error": "Unknown endpoint."})

    def do_POST(self):
        widget = self.path in ("/widget/rpc", "/widget/archive", "/widget/confirm-session-end")
        if not self._guard(widget=widget):
            return
        if self.path not in ("/mcp", "/widget/open", "/widget/rpc", "/widget/archive", "/widget/confirm-session-end"):
            self._reply(404, {"error": "Unknown endpoint."}); return
        if self.headers.get_content_type() != "application/json":
            self._reply(415, {"error": "Use application/json."}); return
        accept = self.headers.get("Accept", "")
        if "application/json" not in accept and "*/*" not in accept:
            self._reply(406, {"error": "Accept application/json responses."}); return
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version not in HTTP_PROTOCOL_VERSIONS:
            self._reply(400, {"error": "Unsupported MCP-Protocol-Version."}); return
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isdigit():
            self._reply(400, {"error": "A single Content-Length is required."}); return
        length = int(lengths[0])
        if length > MAX_REQUEST_BYTES:
            self._reply(413, {"error": "MCP request exceeds the local size limit."}); return
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                self._reply(400, {"error": "Incomplete request body."}); return
            message = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            self._reply(400, self.server.core._err(None, -32700, "Invalid JSON.")); return
        except (TimeoutError, socket.timeout):
            self._reply(408, {"error": "Request body timed out."}); return
        self.server.record_request()
        if self.path == "/widget/confirm-session-end":
            try:
                if not isinstance(message, dict) or set(message) != {'session_id', 'task_instance_id', 'fingerprint'}:
                    raise ValueError('无效的确认请求。')
                result = self.server.widget_store.confirm_session_end(message['session_id'], message['task_instance_id'],
                    message['fingerprint'], self.widget_access['source'])
                self._reply(200, result)
            except (ValueError, TypeError, AttributeError, self.server.core.ProgressError) as error:
                self._reply(400, {'error': str(error)})
            return
        if self.path == "/widget/archive":
            try:
                if not isinstance(message, dict) or set(message) != {'session_ids'}:
                    raise ValueError('Invalid archive request.')
                results = self.server.widget_store.archive_selected(message['session_ids'], self.widget_access['source'])
                self._reply(200, {'sessions': results})
            except (ValueError, TypeError, self.server.core.ProgressError) as error:
                self._reply(400, {'error': str(error)})
            return
        if self.path == "/widget/open":
            try:
                if not isinstance(message, dict) or set(message) - {'session_id', 'task_instance_id', 'source'}:
                    raise ValueError('Invalid widget selection.')
                link = self.server.widget_link(**message)
            except (ValueError, self.server.core.ProgressError) as error:
                self._reply(400, {"error": str(error)})
            else:
                self._reply(200, link)
            return
        try:
            response = (self.server.widget_rpc(message, self.widget_access) if widget
                        else self.server.mcp_request(message, self.headers.get('X-Task-Progress-Source')))
        except Exception:
            response = self.server.core._err(message.get("id") if isinstance(message, dict) else None,
                                             -32603, "Internal server error.")
        self._reply(202 if response is None else 200, response)

    def do_DELETE(self):
        if self._guard():
            self._reply(405, allow="POST" if self.path == "/mcp" else "GET")

    def do_OPTIONS(self):
        # No browser CORS permission is granted, including preflight requests.
        self._reply(403, {"error": "Browser cross-origin requests are not supported."})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".cache/task-progress/service")
    parser.add_argument("--session-dir", type=Path, help="Explicit isolated data directory for development/tests.")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    state_dir = args.state_dir.expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    stopping = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.set())
    try:
        authorization = read_authorization(state_dir)
        with singleton_lock(state_dir):
            core = load_core(args.session_dir.expanduser().resolve() if args.session_dir else None)
            with SharedMCPServer(args.port, authorization, core) as service:
                metadata = state_dir / "daemon.json"
                core._atomic_json(metadata, service.health())
                try:
                    print(json.dumps({"service": "task-progress", "pid": os.getpid(),
                                      "port": service.server_port, "version": core._plugin_version()}), flush=True)
                    while not stopping.is_set():
                        service.handle_request()
                finally:
                    # The lock excludes any successor until cleanup is finished.
                    metadata.unlink(missing_ok=True)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Task Progress shared service: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
