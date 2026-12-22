"""本地 HTTP 接口（学 FDM/IDM 浏览器接管）：浏览器扩展/脚本把下载任务发给迅羽.

安全边界：只监听 127.0.0.1；可选 token（设置 local_api_token 后请求须带
X-XunYu-Token 头）。接口：
  GET  /api/health  → {"ok": true, "app": "xunyu", "version": ...}
  GET  /api/tasks   → 任务列表（简要）
  POST /api/add     → {"url": "...", "name": "..."} 新建任务
"""
from __future__ import annotations

import json
import threading
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from app import __version__


class LocalApi:
    def __init__(self, add_task: Callable[[str, str], int],
                 list_tasks: Optional[Callable[[], list]] = None,
                 port: int = 18080, token: str = ""):
        self.add_task = add_task
        self.list_tasks = list_tasks
        self.port = int(port)
        self.token = token or ""
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> str:
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # 静默
                pass

            def _send(self, code: int, obj: dict) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _auth_ok(self) -> bool:
                return not api.token or self.headers.get("X-XunYu-Token") == api.token

            def do_GET(self):
                if not self._auth_ok():
                    return self._send(401, {"ok": False, "error": "token 错误"})
                if urlparse(self.path).path == "/api/health":
                    return self._send(200, {"ok": True, "app": "xunyu",
                                            "version": __version__})
                if urlparse(self.path).path == "/api/tasks":
                    tasks = api.list_tasks() if api.list_tasks else []
                    brief = [{k: t.get(k) for k in
                              ("id", "name", "status", "downloaded", "total_size")}
                             for t in tasks]
                    return self._send(200, {"ok": True, "tasks": brief})
                return self._send(404, {"ok": False, "error": "未知接口"})

            def do_POST(self):
                if not self._auth_ok():
                    return self._send(401, {"ok": False, "error": "token 错误"})
                if urlparse(self.path).path != "/api/add":
                    return self._send(404, {"ok": False, "error": "未知接口"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length < 0 or length > 65536:
                        return self._send(413, {"ok": False,
                                                "error": "请求体过大"})
                    data = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(data, dict):
                        raise ValueError("not a dict")
                except Exception:
                    return self._send(400, {"ok": False, "error": "JSON 无效"})
                url = str(data.get("url") or "").strip()
                if not url.startswith(("http://", "https://", "magnet:",
                                       "ftp://", "ftps://", "ed2k://")):
                    return self._send(400, {"ok": False,
                                            "error": "url 无效（支持 http/https/ftp/magnet/ed2k）"})
                tid = api.add_task(url, str(data.get("name") or ""))
                return self._send(200, {"ok": True, "task_id": tid})

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True, name="xy-local-api")
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
