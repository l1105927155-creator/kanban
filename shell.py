# -*- coding: utf-8 -*-
"""本机桌面前端；静态资源在本机，任务 API 转发到配置的服务。"""
import ctypes
from ctypes import wintypes
import http.client
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
APP_ID = "TaskBoard.Desktop"


def create_frontend(upstream, app_dir=None):
    target = urlsplit(upstream)
    if target.scheme not in ("http", "https") or not target.hostname or target.username or target.password or target.path not in ("", "/") or target.query or target.fragment:
        raise ValueError("服务地址必须是 http(s)://主机:端口")

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(app_dir or ROOT / "app"), **kwargs)

        def log_message(self, *_args):
            pass

        def _handle(self):
            origin = "http://127.0.0.1:%s" % self.server.server_port
            if self.headers.get("Host") != origin[7:] or self.headers.get("Origin", origin) != origin:
                self.send_error(403)
                return
            if not self.path.startswith("/api/"):
                if self.command == "GET":
                    return super().do_GET()
                if self.command == "HEAD":
                    return super().do_HEAD()
                self.send_error(405)
                return
            if self.path.split("?", 1)[0].startswith("/api/window"):
                self.send_error(404, "Window control belongs to the desktop bridge")
                return
            conn = None
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 16 * 1024 * 1024:
                    self.send_error(413)
                    return
                body = self.rfile.read(length) if length else None
                cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
                conn = cls(target.hostname, target.port, timeout=15)
                headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
                # 保留页面发来的防跨站标记；不替缺少标记的请求自动补齐。
                if self.headers.get("X-Board-Request") is not None:
                    headers["X-Board-Request"] = self.headers["X-Board-Request"]
                conn.request(self.command, self.path, body=body, headers=headers)
                response = conn.getresponse()
                payload = response.read()
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)
            except (OSError, ValueError, http.client.HTTPException):
                payload = json.dumps({"error": "无法连接任务服务，请检查网络和服务地址"}, ensure_ascii=False).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            finally:
                if conn:
                    conn.close()

        do_GET = do_HEAD = do_POST = do_PATCH = do_DELETE = _handle

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def task_filename(title):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip().rstrip(". ")
    # Limit UTF-16 length to leave space for the temporary directory on Windows.
    name = name.encode("utf-16-le")[:280].decode("utf-16-le", "ignore").rstrip(". ")
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]", name.split(".")[0].rstrip(), re.I):
        name = "_" + name
    return (name or "任务") + ".json"


def write_task_file(folder, task):
    path = Path(folder) / task_filename(task["title"])
    path.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class WindowApi:
    def __init__(self):
        self._hwnd = None
        self._lock = threading.Lock()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        u = self._user32
        u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SetWindowPos.restype = wintypes.BOOL

    def _bind(self, window):
        self._form = window.native
        self._hwnd = self._form.Handle.ToInt64()

    def drag_task(self, task):
        from System import Action, Array, String
        from System.Windows.Forms import Control, DataFormats, DataObject, DragDropEffects, MouseButtons

        with tempfile.TemporaryDirectory(prefix="board-") as folder:
            path = write_task_file(folder, task)

            # OLE drag-and-drop must run on the window's STA thread.
            errors = []

            def start_drag():
                try:
                    if Control.MouseButtons == MouseButtons.Left:
                        data = DataObject()
                        data.SetData(DataFormats.FileDrop, Array[String]([str(path)]))
                        self._form.DoDragDrop(data, DragDropEffects.Copy)
                except Exception as exc:
                    errors.append(exc)

            self._form.Invoke(Action(start_drag))
            if errors:
                raise errors[0]

    def get_state(self):
        supported = bool(self._hwnd and self._user32.IsWindow(self._hwnd))
        return {"supported": supported, "topmost": bool(supported and self._user32.GetWindowLongPtrW(self._hwnd, -20) & 8)}

    def set_topmost(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("置顶状态必须是布尔值")
        with self._lock:
            if not self.get_state()["supported"]:
                raise RuntimeError("窗口尚未就绪")
            if not self._user32.SetWindowPos(self._hwnd, wintypes.HWND(-1 if enabled else -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010):
                raise ctypes.WinError(ctypes.get_last_error())
            return self.get_state()


def main():
    import webview
    upstream = sys.argv[1] if len(sys.argv) > 1 else (ROOT / "remote-url.txt").read_text().strip()
    server = create_frontend(upstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [wintypes.LPCWSTR]
        set_id.restype = ctypes.c_long
        set_id(APP_ID)
        api = WindowApi()
        window = webview.create_window("个人任务看板", "http://127.0.0.1:%s/" % server.server_port, js_api=api, width=1480, height=920, min_size=(400, 550), text_select=True)
        window.events.shown += lambda: api._bind(window)
        icon = Path(os.environ["LOCALAPPDATA"]) / "TaskBoard" / "app-icon.ico"
        if not icon.is_file():
            icon = ROOT / "app" / "favicon.ico"
        # WebView2 隐私模式可能阻止复制内容进入 Windows 剪贴板历史。
        profile = Path(os.environ["LOCALAPPDATA"]) / "TaskBoard" / "WebView2"
        profile.mkdir(parents=True, exist_ok=True)
        webview.start(gui="edgechromium", icon=str(icon), private_mode=False, storage_path=str(profile))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        log = ROOT / "shell-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        ctypes.windll.user32.MessageBoxW(None, "桌面看板启动失败：%s\n\n详细日志：%s\n请检查 pywebview 与 WebView2 Runtime。" % (exc, log), "个人任务看板", 0x10)
        sys.exit(1)
