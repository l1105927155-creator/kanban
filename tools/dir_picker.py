# -*- coding: utf-8 -*-
"""本机目录选择助手：给看板网页提供系统目录对话框的能力。

浏览器出于安全限制拿不到本地绝对路径（showDirectoryPicker 只给句柄，
webkitdirectory 只有相对路径），所以由这个运行在前端电脑上的小程序弹出
系统目录对话框，页面通过 http://127.0.0.1:8799/pick 取回该前端电脑的绝对路径。
它不依赖看板后端的操作系统；前端电脑需要有可用图形界面（依赖 tkinter，
Linux 需安装 python3-tk），无图形界面的环境只能手动填写路径。

用法：
    py tools/dir_picker.py          保持窗口运行（关闭即停止服务）
    tools/dir_picker.vbs            无控制台窗口后台运行

环境变量：DIR_PICKER_PORT（默认 8799）
"""

import json
import os
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import tkinter as tk
    from tkinter import filedialog
except ImportError:
    raise SystemExit("需要 tkinter（Windows 官方 Python 自带，Linux 需安装 python3-tk）")

PORT = int(os.environ.get("DIR_PICKER_PORT", "8799"))
WAIT_TIMEOUT = 600  # 用户可能在对话框里停留较久，最多等 10 分钟

dialog_requests = queue.Queue()


def pick_directory():
    """在主线程弹出系统目录选择框，返回绝对路径；取消时返回空字符串。"""
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass
    try:
        path = filedialog.askdirectory(title="选择项目/工作区目录", mustexist=True)
    finally:
        root.destroy()
    return path or ""


class PickerHandler(BaseHTTPRequestHandler):
    server_version = "DirPicker/1.0"

    def log_message(self, *args):
        pass

    def _send(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        # 页面与服务不同源（看板在局域网主机上），需要放开 CORS；
        # Chrome 从私有地址访问 127.0.0.1 还要求私有网络预检声明。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Board-Request, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Board-Request, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/ping":
            return self._send({"ok": True, "app": "dir-picker"})
        if path != "/pick":
            return self._send({"error": "接口不存在"}, 404)
        box = {}
        done = threading.Event()
        dialog_requests.put((box, done))
        if not done.wait(WAIT_TIMEOUT):
            return self._send({"error": "等待选择超时"}, 504)
        return self._send({"path": box.get("path", "")})


def main():
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), PickerHandler)
    except OSError:
        # 端口已被占用：说明已有实例在运行（启动器会先探测），静默退出即可
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("目录选择助手已启动：http://127.0.0.1:%d/（保持运行；Ctrl+C 退出）" % PORT)
    try:
        while True:
            box, done = dialog_requests.get()
            try:
                box["path"] = pick_directory()
            except Exception:
                box["path"] = ""
            finally:
                done.set()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
