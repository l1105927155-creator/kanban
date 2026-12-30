# -*- coding: utf-8 -*-
"""个人任务看板 - 本地服务端

仅使用 Python 标准库，无需安装第三方依赖。
职责：提供本地 HTTP 接口（任务 / 状态 / 日志的增删改查）与静态页面，
数据保存在本目录下的 data.json 中，任何修改都会立即写入文件。
"""

import datetime
import base64
import hashlib
import ipaddress
import json
import os
import posixpath
import re
import socket
import sys
import threading
import urllib.request
import urllib.error
import uuid
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "app")
DATA_DIR = os.environ.get("TASK_BOARD_DATA_DIR", APP_DIR)
ISOLATED = os.environ.get("TASK_BOARD_ISOLATED") == "1"
if ISOLATED and ("TASK_BOARD_DATA_DIR" not in os.environ or
                 os.path.realpath(DATA_DIR) == os.path.realpath(APP_DIR)):
    raise RuntimeError("隔离模式必须指定独立的 TASK_BOARD_DATA_DIR")
DATA_FILE = os.path.join(DATA_DIR, "data.json")
EXPORT_DIR = os.path.join(DATA_DIR, "backup")
PORT_RANGE = [int(os.environ["TASK_BOARD_TEST_PORT"])] if "TASK_BOARD_TEST_PORT" in os.environ else list(range(8737, 8747))
# 运行中服务的端口会写入该文件，启动器直接读取，无需扫描端口段
PORT_FILE = os.path.join(DATA_DIR, "port.txt")
HOST = os.environ.get("TASK_BOARD_HOST", "127.0.0.1")
if "TASK_BOARD_PORT" in os.environ:
    PORT_RANGE = [int(os.environ["TASK_BOARD_PORT"])]
ALLOWED_CLIENTS = [ipaddress.ip_network(value.strip()) for value in
                   os.environ.get("TASK_BOARD_ALLOWED_CLIENTS", "127.0.0.1/32").split(",") if value.strip()]
LOOPBACK_CLIENTS = (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1"))
ALLOWED_HOSTS = {"127.0.0.1", "localhost", HOST}

DEFAULT_STATUSES = ["待处理", "进行中", "等待中", "已完成"]
PROTECTED_STATUSES = ("待处理", "进行中", "已完成")
DEFAULT_PRIORITIES = ["低", "中", "高"]

# 目录浏览接口的根目录：只能在其内部逐级浏览，避免暴露服务端整盘
FS_ROOT = os.path.realpath(os.environ.get("TASK_BOARD_FS_ROOT") or os.path.expanduser("~"))
MAX_DIRS = 500

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DUE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 是否记录“查看”日志：默认关闭以避免重复记录快速堆积；置为 True 可重新启用。
# 说明：仅影响新产生的日志，历史查看日志仍可查询和清理。
LOG_VIEWS = False

_lock = threading.RLock()

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def gen_id(prefix):
    return prefix + uuid.uuid4().hex[:10]


def default_data():
    return {"version": 1, "statuses": list(DEFAULT_STATUSES), "statusColors": {},
            "priorities": list(DEFAULT_PRIORITIES), "priorityColors": {},
            "tasks": [], "logs": []}


def save_data(data):
    tmp = DATA_FILE + ".tmp"
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


class BoardDataError(RuntimeError):
    """无法安全读取现有数据，禁止覆盖。"""


def load_data():
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (ValueError, OSError, RecursionError) as exc:
        raise BoardDataError("无法读取 data.json，已停止写入，请检查文件或恢复备份") from exc

    def invalid(field):
        raise BoardDataError(f"data.json 中 {field} 结构异常，已停止写入，请检查文件或恢复备份")

    if not isinstance(data, dict):
        invalid("根节点")
    for key in ("tasks", "logs"):
        if not isinstance(data.get(key), list):
            invalid(key)
        ids = set()
        for entry in data[key]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"] or entry["id"] in ids:
                invalid(key)
            ids.add(entry["id"])
    for key in ("statuses", "priorities", "boardOrder"):
        if key in data and (not isinstance(data[key], list) or
                            any(not isinstance(v, str) or not v.strip() for v in data[key])):
            invalid(key)
    if not data.get("statuses"):
        invalid("statuses")
    for key in ("statusDescriptions", "statusColors", "priorityColors", "progressRequests"):
        if key in data and not isinstance(data[key], dict):
            invalid(key)
    data.setdefault("version", 1)
    # 核心状态固定存在，供新建任务默认状态和已完成任务的期限筛选使用
    for name in PROTECTED_STATUSES:
        if name not in data["statuses"]:
            data["statuses"].append(name)
    order = data.get("boardOrder")
    if isinstance(order, list):
        data["boardOrder"] = list(dict.fromkeys(
            [name for name in order if name in data["statuses"]] + data["statuses"]))
    descs = data.get("statusDescriptions")
    if not isinstance(descs, dict):
        descs = {}
    data["statusDescriptions"] = {
        str(k): ("" if v is None else str(v)) for k, v in descs.items()
    }
    colors = data.get("statusColors")
    if not isinstance(colors, dict):
        colors = {}
    data["statusColors"] = {
        str(k): str(v) for k, v in colors.items()
        if k in data["statuses"] and isinstance(v, str) and COLOR_RE.match(v)
    }
    priorities = data.get("priorities")
    if not isinstance(priorities, list) or not priorities:
        priorities = list(DEFAULT_PRIORITIES)
    cleaned_priorities = []
    for item in priorities:
        name = str(item).strip()
        if name and name not in cleaned_priorities:
            cleaned_priorities.append(name)
    data["priorities"] = cleaned_priorities or list(DEFAULT_PRIORITIES)
    pcolors = data.get("priorityColors")
    if not isinstance(pcolors, dict):
        pcolors = {}
    data["priorityColors"] = {
        str(k): str(v) for k, v in pcolors.items()
        if k in data["priorities"] and isinstance(v, str) and COLOR_RE.match(v)
    }
    for task in data["tasks"]:
        if any(not isinstance(task.get(k), str) or not task[k].strip() for k in ("title", "status")):
            invalid("任务标题或状态")
        # 优先级可留空；已删除的优先级在任务上回退为未设置
        if task.get("priority") not in data["priorities"]:
            task["priority"] = ""
        if not isinstance(task.get("workspace"), str):
            task["workspace"] = ""
        try:
            task["dueDate"] = normalize_due_date(task.get("dueDate", ""))
        except ValueError:
            invalid("任务截止日期")
    return data


def data_rev():
    """数据文件的修订标记（修改时间 + 文件大小）。

    用作前端轮询的“是否有变化”判据：任何写入都会经 save_data() 原子替换
    data.json，从而改变该标记；组合 mtime_ns 与 size 既能覆盖普通写入，
    也能覆盖手工替换 / 恢复 data.json 的情形。
    """
    try:
        st = os.stat(DATA_FILE)
    except OSError:
        return "0-0"
    return "%d-%d" % (st.st_mtime_ns, st.st_size)


def find_task(data, task_id):
    for t in data["tasks"]:
        if t.get("id") == task_id:
            return t
    return None


def unique_task_title(data, title, exclude_id=None):
    """在全部任务（包含归档）中选择未占用标题。修改时忽略自身。"""
    used = {t.get("title") for t in data["tasks"] if t.get("id") != exclude_id}
    if title not in used:
        return title
    number = 1
    while f"{title} ({number})" in used:
        number += 1
    return f"{title} ({number})"


def parse_task_filters(query):
    """将保留空值的查询参数转换为 filter_tasks 参数。"""
    due_from = query.get("due_from", [""])[0]
    due_to = query.get("due_to", [""])[0]
    due_filter = query.get("due_filter", ["all"])[0]
    for date in (due_from, due_to):
        if date and normalize_due_date(date) != date:
            raise ValueError("日期格式错误")
    if due_from and due_to and due_from > due_to:
        raise ValueError("开始日期不能晚于结束日期")
    if due_filter not in ("all", "overdue", "not_overdue", "notDue"):
        raise ValueError("无效的期限筛选")
    return dict(keyword=query.get("keyword", [""])[0],
                exact=query.get("exact", ["0"])[0] == "1",
                statuses=query.get("status", []), exclude_statuses=query.get("exclude_status", []),
                priorities=query.get("priority", []), due_from=due_from, due_to=due_to,
                due_filter=due_filter)


def filter_tasks(tasks, *, keyword="", exact=False, statuses=(), exclude_statuses=(),
                 priorities=(), due_from="", due_to="", due_filter="all"):
    """按标题、状态、优先级和期限组合筛选。归档范围由调用方决定。"""
    today = today_date_str()
    result = []
    for task in tasks:
        title = task.get("title", "")
        status = task.get("status")
        due = task.get("dueDate", "")
        if keyword and not (title == keyword if exact else keyword.casefold() in title.casefold()):
            continue
        if any(statuses) and status not in statuses or status in exclude_statuses:
            continue
        if priorities and task.get("priority", "") not in priorities:
            continue
        if due_from and (not due or due < due_from) or due_to and (not due or due > due_to):
            continue
        if due_filter != "all":
            if not due or status == "已完成":
                continue
            if (due < today) != (due_filter == "overdue"):
                continue
        result.append(task)
    return result


def normalize_workspace(value):
    """统一「项目/工作区」路径写法，保证不同来源写入后格式一致。

    规则：去掉首尾空白与常见引号；分隔符统一为反斜杠；合并重复分隔符；
    盘符字母大写；去掉末尾多余的反斜杠（盘符根目录如 D:\\ 保留）。
    """
    path = ("" if value is None else str(value)).strip().strip('"').strip("'").strip()
    if not path:
        return ""
    if path.startswith("/") and not path.startswith("//"):
        return posixpath.normpath(path)
    path = path.replace("/", "\\")
    unc = path.startswith("\\\\")
    parts = [part for part in path.split("\\") if part]
    if not parts:
        return ""
    drive = parts[0]
    if len(drive) == 2 and drive[1] == ":" and drive[0].isalpha():
        parts[0] = drive[0].upper() + ":"
    joined = "\\".join(parts)
    if unc:
        return "\\\\" + joined
    if len(joined) == 2 and joined[1] == ":":
        return joined + "\\"
    return joined


def normalize_due_date(value):
    """校验截止日期（YYYY-MM-DD，可为空）；空字符串表示未设置。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("截止日期格式应为 YYYY-MM-DD")
    value = value.strip()
    if not value:
        return ""
    if not DUE_DATE_RE.fullmatch(value):
        raise ValueError("截止日期格式应为 YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError("截止日期不是有效的日期")
    return value


def today_date_str():
    return datetime.date.today().isoformat()


def add_log(data, log_type, task, changes=None, snapshot=None):
    """追加一条操作日志。taskTitle 记录操作时的标题快照，taskId 保证改名后仍可关联。"""
    entry = {
        "id": gen_id("log-"),
        "at": now_iso(),
        "taskId": task.get("id"),
        "taskTitle": task.get("title", ""),
        "type": log_type,
    }
    if changes:
        entry["changes"] = changes
    if snapshot is not None:
        entry["snapshot"] = snapshot
    data["logs"].append(entry)
    return entry


def compact_log(entry):
    """保留全部业务内容，省去所属任务的重复标识和标题；未知字段不丢弃。"""
    result = {k: v for k, v in entry.items() if k not in ("taskId", "taskTitle")}
    if entry.get("type") == "progress" and set(entry.get("snapshot", {})) == {"text"}:
        result["text"] = result.pop("snapshot")["text"]
    return result


def remove_logs_by_ids(data, ids):
    """删除 id 在给定集合中的日志，返回删除条数。

    ids 由前端按当前列表的筛选结果传入（类型 / 时间范围 / 关键词），
    仅做 id 精确匹配删除：任务与状态数据不受影响，重复 id 只删除一次。
    """
    if not ids:
        return 0
    wanted = set(ids)
    before = len(data["logs"])
    data["logs"] = [log for log in data["logs"] if log.get("id") not in wanted]
    return before - len(data["logs"])


# ---------- 窗口置顶（仅 Windows 本机） ----------
# 浏览器本身不提供置顶能力，只能由本机服务调用 Win32 接口调整看板窗口的 Z 序。
# 桌面启动器打开的应用窗口标题固定为页面标题，据此定位窗口；优先取前台窗口，
# 避免同时开了多个看板窗口时改错对象。

BOARD_WINDOW_TITLE = "个人任务看板"
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008

_window_api = None
_window_api_error = ""


class _WindowApi:
    """Win32 窗口操作的轻量封装；只在 Windows 上构造。"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.wintypes = wintypes
        self.enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        u = self.user32
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.EnumWindows.argtypes = [self.enum_proc, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SetWindowPos.restype = wintypes.BOOL

    def title(self, hwnd):
        length = self.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = self.ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def is_topmost(self, hwnd):
        return bool(self.user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)

    def find_board(self):
        """返回 (窗口句柄, 是否置顶)，找不到看板窗口时返回 None。"""
        foreground = self.user32.GetForegroundWindow()
        if foreground and self.title(foreground) == BOARD_WINDOW_TITLE:
            return foreground, self.is_topmost(foreground)
        found = []

        def collect(hwnd, _param):
            if self.user32.IsWindowVisible(hwnd) and self.title(hwnd) == BOARD_WINDOW_TITLE:
                found.append(hwnd)
                return False
            return True

        self.user32.EnumWindows(self.enum_proc(collect), 0)
        if not found:
            return None
        return found[0], self.is_topmost(found[0])

    def set_topmost(self, hwnd, enabled):
        target = HWND_TOPMOST if enabled else HWND_NOTOPMOST
        ok = self.user32.SetWindowPos(hwnd, self.wintypes.HWND(target), 0, 0, 0, 0,
                                      SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        if not ok:
            raise OSError(self.ctypes.get_last_error(), "SetWindowPos 调用失败")
        return self.is_topmost(hwnd)


def window_api():
    """按需构造窗口操作对象；不支持的环境返回 None（接口降级为不可用）。"""
    global _window_api, _window_api_error
    if _window_api is not None:
        return _window_api
    if _window_api_error:
        return None
    if os.name != "nt":
        _window_api_error = "仅 Windows 本机支持窗口置顶"
        return None
    try:
        _window_api = _WindowApi()
    except (AttributeError, OSError) as exc:
        _window_api_error = "窗口控制不可用：%s" % exc
    return _window_api


class BoardServer(ThreadingHTTPServer):
    """独占端口的看板服务。

    为什么必须独占：
        Python 的 HTTPServer 默认 allow_reuse_address=True，在 Windows 上
        即 SO_REUSEADDR，它允许同一端口被多个进程同时绑定。一旦出现重复
        实例，连接会被内核分摊到不同进程，表现为「/api/health 正常、但
        页面空响应（ERR_EMPTY_RESPONSE）」，且重复实例互相看不见、
        谁都不退出。改为独占后，后启动的实例会绑定失败，从而顺延到下一个
        端口或被 already_running() 挡下，避免半死状态。
    """

    # Linux SO_REUSEADDR permits restart across TIME_WAIT, without SO_REUSEPORT.
    # Windows must remain exclusive to prevent concurrent listeners.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self):
        # Windows 下再显式声明独占，双保险（非 Windows 无此选项）
        try:
            self.socket.setsockopt(socket.SOL_SOCKET,
                                   socket.SO_EXCLUSIVEADDRUSE, 1)
        except (AttributeError, OSError):
            pass
        super().server_bind()


class BoardHandler(BaseHTTPRequestHandler):
    server_version = "TaskBoard/1.0"

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except BoardDataError as exc:
            self.close_connection = True
            self._send_error_json(503, str(exc))

    def log_message(self, *args):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        address = ipaddress.ip_address(self.client_address[0])
        host = self.headers.get("Host", "").lower().split(":", 1)[0]
        if (host not in ALLOWED_HOSTS
                or not (address in LOOPBACK_CLIENTS
                        or any(address in network for network in ALLOWED_CLIENTS))):
            self._send_error_json(403, "客户端或访问地址不被允许")
            return False
        remote_file = os.path.join(APP_DIR, "remote-url.txt")
        if not ISOLATED and HOST == "127.0.0.1" and os.path.isfile(remote_file):
            self._proxy_remote(remote_file)
            return False
        return True

    def _proxy_remote(self, remote_file):
        """Compatibility for existing local bookmarks and already-running MCP clients."""
        if self.command not in ("GET", "POST", "PATCH", "DELETE"):
            return self._send_error_json(405, "不支持的请求方法")
        if self.command != "GET" and not self._allow_mutation():
            return
        try:
            with open(remote_file, encoding="utf-8") as source:
                remote = source.read().strip().rstrip("/")
            from urllib.parse import urlsplit
            parsed = urlsplit(remote)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
                raise ValueError("远端地址无效")
            headers = {"X-Board-Request": "1", "Content-Type": "application/json"}
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else None
            request = urllib.request.Request(remote + self.path, data=body, headers=headers, method=self.command)
            try:
                response = urllib.request.urlopen(request, timeout=10)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                content = response.read()
                self.send_response(response.status)
                self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)
        except (OSError, ValueError):
            self._send_error_json(502, "远端看板不可用，请检查局域网连接")

    # ---------- 基础工具 ----------

    def _allow_mutation(self):
        # Custom header forces browser CORS preflight and blocks cross-site forms.
        host = self.headers.get("Host", "").lower()
        hostname = host.rsplit(":", 1)[0]
        if hostname not in ALLOWED_HOSTS or self.headers.get("X-Board-Request") != "1":
            self._send_error_json(403, "请求来源不被允许")
            return False
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/").lower() != "http://" + host:
            self._send_error_json(403, "请求来源不被允许")
            return False
        return True


    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error_json(self, status, message):
        self._send_json({"error": message}, status)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("请求数据格式错误")
        if not isinstance(body, dict):
            raise ValueError("请求数据格式错误")
        return body

    @staticmethod
    def _clean(value):
        return "" if value is None else str(value).strip()

    @staticmethod
    def _clean_multiline(value):
        return "" if value is None else str(value).replace("\r\n", "\n").strip()

    # ---------- 目录浏览（供前端选择服务器目录） ----------

    def _list_dirs(self, query):
        """列出 FS_ROOT 内的子目录，供前端「服务器目录」选择器逐级浏览。"""
        if self.headers.get("X-Board-Request") != "1":
            return self._send_error_json(403, "请求来源不被允许")
        from urllib.parse import parse_qs
        requested = parse_qs(query).get("path", [""])[0]
        root = FS_ROOT
        target = os.path.realpath(requested) if requested else root
        prefix = root.rstrip(os.sep) + os.sep
        if not (target == root or target.startswith(prefix)):
            return self._send_error_json(403, "只能浏览指定根目录内的路径")
        if not os.path.isdir(target):
            return self._send_error_json(404, "目录不存在")
        dirs = []
        try:
            with os.scandir(target) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if not entry.is_dir():
                            continue
                    except OSError:
                        continue
                    real = os.path.realpath(entry.path)
                    if not (real == root or real.startswith(prefix)):
                        continue
                    dirs.append({"name": entry.name, "path": real})
        except OSError as exc:
            return self._send_error_json(500, "无法读取目录：%s" % exc)
        dirs.sort(key=lambda item: item["name"].lower())
        return self._send_json({
            "root": root,
            "path": target,
            "parent": None if target == root else os.path.dirname(target),
            "atRoot": target == root,
            "dirs": dirs[:MAX_DIRS],
            "truncated": len(dirs) > MAX_DIRS,
        })

    # ---------- 窗口置顶 ----------

    def _window_state(self):
        """当前看板窗口的置顶状态；非本机访问或非 Windows 时标记为不支持。"""
        if not ipaddress.ip_address(self.client_address[0]).is_loopback or window_api() is None:
            return {"supported": False, "found": False, "topmost": False}
        hit = window_api().find_board()
        if hit is None:
            return {"supported": True, "found": False, "topmost": False}
        return {"supported": True, "found": True, "topmost": hit[1]}

    def _set_topmost(self, body):
        state = self._window_state()
        if not state["supported"]:
            return self._send_json({"supported": False, "found": False,
                                    "topmost": False, "error": _window_api_error})
        want = body.get("topmost")
        if not isinstance(want, bool):
            return self._send_error_json(400, "topmost 必须是 true 或 false")
        api = window_api()
        hit = api.find_board()
        if hit is None:
            return self._send_error_json(409, "未找到看板窗口：请通过桌面图标或应用窗口打开后再试")
        try:
            topmost = api.set_topmost(hit[0], want)
        except OSError as exc:
            return self._send_error_json(500, "窗口置顶失败：%s" % exc)
        return self._send_json({"supported": True, "found": True, "topmost": topmost})

    # ---------- 静态文件 ----------

    def _serve_static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
            self._send_error_json(404, "页面不存在")
            return
        ext = os.path.splitext(full)[1].lower()
        ctype = MIME_TYPES.get(ext, "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---------- 路由 ----------

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._send_json({"ok": True, "app": "task-board", "time": now_iso(), "isolated": ISOLATED})
        if path == "/api/state":
            try:
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                filters = parse_task_filters(query)
            except ValueError as exc:
                return self._send_error_json(400, str(exc))
            with _lock:
                data = load_data()
            active = (task for task in data["tasks"] if not task.get("archived"))
            matches = [task["id"] for task in filter_tasks(active, **filters)]
            if query.get("matches_only") == ["1"]:
                return self._send_json({"matchedTaskIds": matches})
            return self._send_json({
                "matchedTaskIds": matches,
                "statuses": data["statuses"],
                "boardOrder": data.get("boardOrder", data["statuses"]),
                "statusDescriptions": data.get("statusDescriptions", {}),
                "statusColors": data.get("statusColors", {}),
                "priorities": data.get("priorities", []),
                "priorityColors": data.get("priorityColors", {}),
                "tasks": data["tasks"],
                "serverTime": now_iso(),
            })
        if path == "/api/config":
            with _lock:
                data = load_data()
            return self._send_json({k: data.get(k, {}) for k in
                                    ("statuses", "statusDescriptions", "priorities")})
        if path == "/api/tasks":
            return self._list_tasks()
        match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)", path)
        if match:
            with _lock:
                data = load_data()
                task = find_task(data, match.group(1))
                if task is None:
                    return self._send_error_json(404, "任务不存在")
                result = {"task": task}
                if parse_qs(urlsplit(self.path).query).get("include_logs") == ["1"]:
                    logs = [compact_log(e) for e in reversed(data["logs"])
                            if e.get("taskId") == task["id"] and e.get("type") != "view"]
                    result.update(logs=logs, logCount=len(logs))
            return self._send_json(result)
        if path == "/api/logs":
            with _lock:
                data = load_data()
            query = parse_qs(urlsplit(self.path).query)
            task_id = query.get("taskId", [""])[0]
            logs = [e for e in reversed(data["logs"])
                    if not task_id or e.get("taskId") == task_id]
            return self._send_json({"logs": logs})
        if path == "/api/fs/list":
            return self._list_dirs(self.path.split("?", 1)[1] if "?" in self.path else "")
        if path == "/api/window":
            return self._send_json(self._window_state())
        if path == "/api/rev":
            # 轻量接口：只返回修订标记，供前端轮询判断是否需要重新拉取数据
            with _lock:
                rev = data_rev()
            return self._send_json({"rev": rev})
        return self._serve_static(path)

    def do_POST(self):
        if not self._allow_mutation():
            return
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_body()
        except ValueError as exc:
            return self._send_error_json(400, str(exc))
        if path == "/api/tasks":
            return self._create_task(body)
        if path == "/api/export":
            return self._export_data(body)
        if path == "/api/export/open":
            return self._open_export_dir()
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/progress", path)
        if m:
            return self._add_progress(m.group(1), body)
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/view", path)
        if m:
            return self._view_task(m.group(1))
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/archive", path)
        if m:
            return self._set_archive(m.group(1), True)
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/restore", path)
        if m:
            return self._set_archive(m.group(1), False)
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/duplicate", path)
        if m:
            return self._duplicate_task(m.group(1))
        if path == "/api/logs/cleanup":
            return self._cleanup_logs(body)
        if path == "/api/window/topmost":
            return self._set_topmost(body)
        if path == "/api/statuses":
            return self._add_status(body)
        if path == "/api/config/batch":
            return self._config_batch(body)
        if path == "/api/statuses/order":
            return self._order_statuses(body)
        if path == "/api/statuses/rename":
            return self._rename_status(body)
        if path == "/api/statuses/description":
            return self._set_status_description(body)
        if path == "/api/statuses/color":
            return self._set_status_color(body)
        if path == "/api/statuses/delete":
            return self._delete_status(body)
        if path == "/api/priorities":
            return self._add_priority(body)
        if path == "/api/priorities/rename":
            return self._rename_priority(body)
        if path == "/api/priorities/color":
            return self._set_priority_color(body)
        if path == "/api/priorities/delete":
            return self._delete_priority(body)
        return self._send_error_json(404, "接口不存在")

    def do_PATCH(self):
        if not self._allow_mutation():
            return
        path = self.path.split("?", 1)[0]
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)", path)
        if m:
            try:
                body = self._read_body()
            except ValueError as exc:
                return self._send_error_json(400, str(exc))
            return self._update_task(m.group(1), body)
        return self._send_error_json(404, "接口不存在")

    def do_DELETE(self):
        if not self._allow_mutation():
            return
        path = self.path.split("?", 1)[0]
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)", path)
        if m:
            return self._delete_task(m.group(1))
        return self._send_error_json(404, "接口不存在")

    # ---------- 任务 ----------

    def _list_tasks(self):
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        values = {key: query.get(key, [default])[0] for key, default in
                  (("keyword", ""), ("status", ""), ("include_archived", "0"),
                   ("exact", "0"), ("detail", "0"), ("limit", "20"))}
        try:
            limit = int(values["limit"])
            if not 1 <= limit <= 100:
                raise ValueError()
        except ValueError:
            return self._send_error_json(400, "limit 必须为 1–100 的整数")
        try:
            filters = parse_task_filters(query)
        except ValueError as exc:
            return self._send_error_json(400, str(exc))
        scope = hashlib.sha256(json.dumps(
            [values, filters],
            sort_keys=True).encode()).hexdigest()
        with _lock:
            data = load_data()
            rev = data_rev()
            offset = 0
            cursor = query.get("cursor", [""])[0]
            if cursor:
                try:
                    page = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                    if (page["rev"] != rev or page["scope"] != scope):
                        return self._send_error_json(409, "列表或筛选已变化，请从第一页重新查询")
                    offset = page["offset"]
                    if type(offset) is not int or offset < 0:
                        raise ValueError()
                except (ValueError, KeyError, TypeError, UnicodeError):
                    return self._send_error_json(400, "无效的列表游标")
            tasks = filter_tasks(
                [t for t in data["tasks"] if values["include_archived"] == "1" or not t.get("archived")],
                **filters)
            tasks.sort(key=lambda t: t["id"])
            total = len(tasks)
            selected = tasks[offset:offset + limit]
            if values["detail"] != "1":
                selected = [{k: t.get(k, "") for k in
                             ("id", "title", "status", "priority", "workspace", "dueDate", "updatedAt", "archived")}
                            for t in selected]
            next_cursor = ""
            if offset + limit < total:
                next_cursor = base64.urlsafe_b64encode(json.dumps(
                    {"rev": rev, "scope": scope, "offset": offset + limit}).encode()).decode()
        return self._send_json({"tasks": selected, "total": total, "nextCursor": next_cursor})

    def _create_task(self, body):
        title = self._clean(body.get("title"))
        if not title:
            return self._send_error_json(400, "标题不能为空")
        goal = self._clean_multiline(body.get("goal"))
        note = self._clean_multiline(body.get("note"))
        workspace = normalize_workspace(body.get("workspace"))
        status = self._clean(body.get("status"))
        priority = self._clean(body.get("priority"))
        try:
            due_date = normalize_due_date(body.get("dueDate", ""))
        except ValueError as exc:
            return self._send_error_json(400, str(exc))
        if due_date and due_date < today_date_str():
            return self._send_error_json(400, "截止日期不能早于今天")
        with _lock:
            data = load_data()
            for field in ("status", "priority"):
                if field in body and not isinstance(body[field], str):
                    return self._send_error_json(400, field + " 必须为字符串")
            if not status:
                status = data["statuses"][0]
            elif status not in data["statuses"]:
                return self._send_error_json(400, "状态不存在，请查看看板配置")
            if priority and priority not in data["priorities"]:
                return self._send_error_json(400, "优先级不存在，请查看看板配置")
            if any(t.get("title") == title for t in data["tasks"]):
                return self._send_error_json(409, "任务标题已存在")
            ts = now_iso()
            task = {
                "id": gen_id("task-"),
                "title": title,
                "workspace": workspace,
                "goal": goal,
                "note": note,
                "status": status,
                "priority": priority,
                "dueDate": due_date,
                "createdAt": ts,
                "updatedAt": ts,
                "archived": False,
                "archivedAt": None,
            }
            data["tasks"].append(task)
            add_log(data, "create", task,
                    snapshot={"title": title, "workspace": workspace, "goal": goal,
                              "note": note, "status": status, "priority": priority,
                              "dueDate": due_date})
            save_data(data)
        return self._send_json({"task": task})

    def _duplicate_task(self, task_id):
        """复制任务：标题追加 -copy，业务字段保持一致；新任务为未归档状态。"""
        with _lock:
            data = load_data()
            task = find_task(data, task_id)
            if not task:
                return self._send_error_json(404, "任务不存在")
            title = unique_task_title(data, (task.get("title") or "") + "-copy")
            status = task.get("status", "")
            if status not in data["statuses"]:
                status = data["statuses"][0]
            priority = task.get("priority", "")
            if priority not in data["priorities"]:
                priority = ""
            ts = now_iso()
            copied = {
                "id": gen_id("task-"),
                "title": title,
                "workspace": task.get("workspace", ""),
                "goal": task.get("goal", ""),
                "note": task.get("note", ""),
                "status": status,
                "priority": priority,
                "dueDate": task.get("dueDate", ""),
                "createdAt": ts,
                "updatedAt": ts,
                "archived": False,
                "archivedAt": None,
            }
            data["tasks"].append(copied)
            add_log(data, "create", copied,
                    snapshot={"title": title, "workspace": copied["workspace"],
                              "goal": copied["goal"], "note": copied["note"],
                              "status": status, "priority": priority,
                              "dueDate": copied["dueDate"]})
            save_data(data)
        return self._send_json({"task": copied})

    def _add_progress(self, task_id, body):
        message = self._clean_multiline(body.get("text"))
        if not message:
            return self._send_error_json(400, "进展内容不能为空")
        with _lock:
            data = load_data()
            status = self._clean(body["status"]) if "status" in body else None
            request_id = body.get("request_id", "")
            if not isinstance(request_id, str) or len(request_id) > 128:
                return self._send_error_json(400, "request_id 必须为不超过 128 字符的字符串")
            fingerprint = hashlib.sha256(json.dumps(
                [task_id, message, status], ensure_ascii=False).encode()).hexdigest()
            requests = data.get("progressRequests", {})
            if request_id and request_id in requests:
                previous = requests[request_id]
                if previous["fingerprint"] != fingerprint:
                    return self._send_error_json(409, "request_id 已用于不同请求")
                return self._send_json(previous["result"])
            task = find_task(data, task_id)
            if task is None:
                return self._send_error_json(404, "任务不存在")
            if task.get("archived"):
                return self._send_error_json(409, "归档任务只读，请先恢复")
            if status is not None and status not in data["statuses"]:
                return self._send_error_json(400, "状态不存在")
            if status is not None and task.get("status") != status:
                changes = [{"field": "status", "from": task.get("status", ""), "to": status}]
                task["status"] = status
                task["updatedAt"] = now_iso()
                add_log(data, "update", task, changes=changes)
            entry = add_log(data, "progress", task, snapshot={"text": message})
            result = {"log": entry, "status": task["status"]}
            if request_id:
                # Persist only the request digest and short receipt, not the progress body twice.
                result = {"log": {k: entry[k] for k in ("id", "at")}, "status": task["status"]}
                data.setdefault("progressRequests", {})[request_id] = {
                    "fingerprint": fingerprint, "result": result}
            save_data(data)
        return self._send_json(result)

    def _view_task(self, task_id):
        with _lock:
            data = load_data()
            task = find_task(data, task_id)
            if not task:
                return self._send_error_json(404, "任务不存在")
            if LOG_VIEWS:
                add_log(data, "view", task)
                save_data(data)
        return self._send_json({"ok": True})

    def _update_task(self, task_id, body):
        new_due_date = None
        if "dueDate" in body:
            try:
                new_due_date = normalize_due_date(body.get("dueDate"))
            except ValueError as exc:
                return self._send_error_json(400, str(exc))
        with _lock:
            data = load_data()
            task = find_task(data, task_id)
            if not task:
                return self._send_error_json(404, "任务不存在")
            if task.get("archived"):
                return self._send_error_json(409, "归档任务只读，请先恢复")
            if ("dueDate" in body and new_due_date != task.get("dueDate", "")
                    and new_due_date and new_due_date < today_date_str()):
                return self._send_error_json(400, "截止日期不能早于今天")
            changes = []
            if "title" in body:
                title = self._clean(body.get("title"))
                if not title:
                    return self._send_error_json(400, "标题不能为空")
                if title != task.get("title"):
                    if any(t.get("title") == title and t.get("id") != task_id for t in data["tasks"]):
                        return self._send_error_json(409, "任务标题已存在")
                    changes.append({"field": "title", "from": task.get("title", ""), "to": title})
                    task["title"] = title
            if "workspace" in body:
                workspace = normalize_workspace(body.get("workspace"))
                if workspace != task.get("workspace", ""):
                    changes.append({"field": "workspace", "from": task.get("workspace", ""), "to": workspace})
                    task["workspace"] = workspace
            if "goal" in body:
                goal = self._clean_multiline(body.get("goal"))
                if goal != task.get("goal", ""):
                    changes.append({"field": "goal", "from": task.get("goal", ""), "to": goal})
                    task["goal"] = goal
            if "note" in body:
                note = self._clean_multiline(body.get("note"))
                if note != task.get("note", ""):
                    changes.append({"field": "note", "from": task.get("note", ""), "to": note})
                    task["note"] = note
            if "status" in body:
                status = self._clean(body.get("status"))
                if status not in data["statuses"]:
                    return self._send_error_json(400, "状态不存在")
                if status != task.get("status"):
                    changes.append({"field": "status", "from": task.get("status", ""), "to": status})
                    task["status"] = status
            if "priority" in body:
                priority = self._clean(body.get("priority"))
                if priority and priority not in data["priorities"]:
                    return self._send_error_json(400, "优先级不存在")
                if priority != task.get("priority", ""):
                    changes.append({"field": "priority", "from": task.get("priority", ""), "to": priority})
                    task["priority"] = priority
            if "dueDate" in body and new_due_date != task.get("dueDate", ""):
                changes.append({"field": "dueDate", "from": task.get("dueDate", ""), "to": new_due_date})
                task["dueDate"] = new_due_date
            if changes:
                task["updatedAt"] = now_iso()
                add_log(data, "update", task, changes=changes)
                save_data(data)
            return self._send_json({"task": task, "changed": bool(changes)})

    def _set_archive(self, task_id, archived):
        with _lock:
            data = load_data()
            task = find_task(data, task_id)
            if not task:
                return self._send_error_json(404, "任务不存在")
            if bool(task.get("archived")) == archived:
                return self._send_json({"task": task, "changed": False})
            task["archived"] = archived
            task["archivedAt"] = now_iso() if archived else None
            task["updatedAt"] = now_iso()
            add_log(data, "archive" if archived else "restore", task)
            save_data(data)
        return self._send_json({"task": task, "changed": True})

    def _delete_task(self, task_id):
        with _lock:
            data = load_data()
            task = find_task(data, task_id)
            if not task:
                return self._send_error_json(404, "任务不存在")
            if task.get("archived"):
                return self._send_error_json(409, "归档任务只读，请先恢复")
            add_log(data, "delete", task, snapshot={
                "title": task.get("title", ""),
                "workspace": task.get("workspace", ""),
                "goal": task.get("goal", ""),
                "note": task.get("note", ""),
                "status": task.get("status", ""),
                "priority": task.get("priority", ""),
                "dueDate": task.get("dueDate", ""),
                "createdAt": task.get("createdAt"),
                "archived": bool(task.get("archived")),
            })
            data["tasks"].remove(task)
            save_data(data)
        return self._send_json({"ok": True})

    def _config_batch(self, body):
        """在内存中验证全部配置操作，成功后一次保存。"""
        operations = body.get("operations")
        if not isinstance(operations, list) or len(operations) > 500:
            return self._send_error_json(400, "配置操作列表无效")
        with _lock:
            data = load_data()
            try:
                for operation in operations:
                    if not isinstance(operation, dict):
                        raise ValueError("配置操作无效")
                    path = operation.get("path")
                    values = operation.get("body")
                    if not isinstance(values, dict):
                        raise ValueError("配置参数无效")
                    self._apply_config_operation(data, path, values)
            except ValueError as exc:
                return self._send_error_json(409, str(exc))
            if operations:
                save_data(data)
        return self._send_json({"ok": True})

    def _apply_config_operation(self, data, path, values):
        routes = {
            "/api/statuses": ("status", "add"),
            "/api/statuses/delete": ("status", "delete"),
            "/api/statuses/rename": ("status", "rename"),
            "/api/statuses/description": ("status", "description"),
            "/api/statuses/color": ("status", "color"),
            "/api/priorities": ("priority", "add"),
            "/api/priorities/delete": ("priority", "delete"),
            "/api/priorities/rename": ("priority", "rename"),
            "/api/priorities/color": ("priority", "color"),
        }
        if not isinstance(path, str) or path not in routes:
            raise ValueError("未知配置操作")
        kind, action = routes[path]
        status = kind == "status"
        names = data["statuses" if status else "priorities"]
        colors = data.setdefault("statusColors" if status else "priorityColors", {})
        name = self._clean(values.get("name"))
        if action == "add":
            if not name or name in names:
                raise ValueError("名称为空或已存在")
            names.append(name)
            if status:
                data.setdefault("boardOrder", list(data["statuses"][:-1])).append(name)
            return
        if action == "rename":
            old = self._clean(values.get("from"))
            new = self._clean(values.get("to"))
            if old not in names or not new or (new != old and new in names):
                raise ValueError("原名称不存在或新名称无效")
            if new == old:
                return
            if status and old in PROTECTED_STATUSES:
                raise ValueError("核心状态不可重命名")
            if any(t.get("archived") and t.get(kind) == old for t in data["tasks"]):
                raise ValueError("归档任务使用此配置，请先恢复任务")
            names[names.index(old)] = new
            if status and "boardOrder" in data:
                data["boardOrder"][data["boardOrder"].index(old)] = new
            mappings = [colors]
            if status:
                mappings.append(data.setdefault("statusDescriptions", {}))
            for mapping in mappings:
                if old in mapping:
                    mapping[new] = mapping.pop(old)
            for task in data["tasks"]:
                if task.get(kind) == old:
                    task[kind] = new
                    task["updatedAt"] = now_iso()
                    add_log(data, "update", task, changes=[{"field": kind, "from": old, "to": new}])
            return
        if name not in names:
            raise ValueError("配置名称不存在")
        if action == "delete":
            if (status and name in PROTECTED_STATUSES or
                    any(t.get(kind) == name for t in data["tasks"])):
                raise ValueError("核心状态或仍被任务使用的配置不可删除")
            names.remove(name)
            colors.pop(name, None)
            if status:
                data.get("statusDescriptions", {}).pop(name, None)
                if "boardOrder" in data:
                    data["boardOrder"].remove(name)
        elif action == "color":
            color = self._clean(values.get("color"))
            if color and not COLOR_RE.match(color):
                raise ValueError("颜色格式应为 #RRGGBB")
            if color:
                colors[name] = color
            else:
                colors.pop(name, None)
        elif action == "description":
            data.setdefault("statusDescriptions", {})[name] = self._clean_multiline(values.get("description"))

    # ---------- 状态 ----------

    def _add_status(self, body):
        name = self._clean(body.get("name"))
        if not name:
            return self._send_error_json(400, "状态名称不能为空")
        with _lock:
            data = load_data()
            if name in data["statuses"]:
                return self._send_error_json(409, "状态名称已存在")
            data["statuses"].append(name)
            data.setdefault("statusDescriptions", {})
            data["statusDescriptions"].setdefault(name, "")
            save_data(data)
        return self._send_json({"statuses": data["statuses"]})

    def _set_status_description(self, body):
        """设置某个状态的说明文字（可留空清除）。"""
        name = self._clean(body.get("name"))
        desc = self._clean_multiline(body.get("description"))
        with _lock:
            data = load_data()
            if name not in data["statuses"]:
                return self._send_error_json(404, "状态不存在")
            descs = data.setdefault("statusDescriptions", {})
            if descs.get(name, "") != desc:
                descs[name] = desc
                save_data(data)
        return self._send_json({"ok": True, "name": name, "description": desc})

    def _set_status_color(self, body):
        """设置某个状态的主题色；传入空字符串表示恢复默认色。"""
        name = self._clean(body.get("name"))
        color = self._clean(body.get("color"))
        if color and not COLOR_RE.match(color):
            return self._send_error_json(400, "颜色格式应为 #RRGGBB")
        with _lock:
            data = load_data()
            if name not in data["statuses"]:
                return self._send_error_json(404, "状态不存在")
            colors = data.setdefault("statusColors", {})
            if color:
                colors[name] = color.lower()
            else:
                colors.pop(name, None)
            save_data(data)
        return self._send_json({"ok": True, "name": name, "color": colors.get(name, "")})

    def _order_statuses(self, body):
        order = body.get("boardOrder")
        if not isinstance(order, list) or not all(isinstance(n, str) for n in order):
            return self._send_error_json(400, "状态排序格式错误")
        with _lock:
            data = load_data()
            current = data.get("boardOrder", data["statuses"])
            if body.get("previous") != current or sorted(order) != sorted(current):
                return self._send_error_json(409, "状态已变化，请刷新后重试")
            data["boardOrder"] = order
            save_data(data)
        return self._send_json({"boardOrder": order})

    def _rename_status(self, body):
        old = self._clean(body.get("from"))
        new = self._clean(body.get("to"))
        if not new:
            return self._send_error_json(400, "状态名称不能为空")
        with _lock:
            data = load_data()
            if old not in data["statuses"]:
                return self._send_error_json(404, "状态不存在")
            if new == old:
                return self._send_json({"statuses": data["statuses"], "renamed": 0})
            if old in PROTECTED_STATUSES:
                return self._send_error_json(409, "核心状态「%s」不可重命名" % old)
            if new in data["statuses"]:
                return self._send_error_json(409, "状态名称已存在")
            if any(t.get("archived") and t.get("status") == old for t in data["tasks"]):
                return self._send_error_json(409, "归档任务使用此配置，请先恢复任务")
            idx = data["statuses"].index(old)
            data["statuses"][idx] = new
            if "boardOrder" in data:
                data["boardOrder"][data["boardOrder"].index(old)] = new
            descs = data.setdefault("statusDescriptions", {})
            if old in descs:
                descs[new] = descs.pop(old)
            colors = data.setdefault("statusColors", {})
            if old in colors:
                colors[new] = colors.pop(old)
            renamed = 0
            ts = now_iso()
            for task in data["tasks"]:
                if task.get("status") == old:
                    task["status"] = new
                    task["updatedAt"] = ts
                    add_log(data, "update", task,
                            changes=[{"field": "status", "from": old, "to": new}])
                    renamed += 1
            save_data(data)
        return self._send_json({"statuses": data["statuses"], "renamed": renamed})

    def _delete_status(self, body):
        name = self._clean(body.get("name"))
        with _lock:
            data = load_data()
            if name not in data["statuses"]:
                return self._send_error_json(404, "状态不存在")
            if name in PROTECTED_STATUSES:
                return self._send_error_json(409, "核心状态「%s」不可删除" % name)
            used = [t for t in data["tasks"] if t.get("status") == name]
            if used:
                return self._send_error_json(
                    409, "该状态仍被 %d 个任务使用，请先修改这些任务的状态" % len(used))
            if len(data["statuses"]) <= 1:
                return self._send_error_json(409, "至少需要保留一个状态")
            data["statuses"].remove(name)
            if "boardOrder" in data:
                data["boardOrder"].remove(name)
            data.get("statusDescriptions", {}).pop(name, None)
            data.get("statusColors", {}).pop(name, None)
            save_data(data)
        return self._send_json({"statuses": data["statuses"]})

    # ---------- 优先级 ----------

    def _add_priority(self, body):
        name = self._clean(body.get("name"))
        if not name:
            return self._send_error_json(400, "优先级名称不能为空")
        with _lock:
            data = load_data()
            if name in data["priorities"]:
                return self._send_error_json(409, "优先级名称已存在")
            data["priorities"].append(name)
            save_data(data)
        return self._send_json({"priorities": data["priorities"]})

    def _set_priority_color(self, body):
        """设置某个优先级的主题色；传入空字符串表示恢复默认色。"""
        name = self._clean(body.get("name"))
        color = self._clean(body.get("color"))
        if color and not COLOR_RE.match(color):
            return self._send_error_json(400, "颜色格式应为 #RRGGBB")
        with _lock:
            data = load_data()
            if name not in data["priorities"]:
                return self._send_error_json(404, "优先级不存在")
            colors = data.setdefault("priorityColors", {})
            if color:
                colors[name] = color.lower()
            else:
                colors.pop(name, None)
            save_data(data)
        return self._send_json({"ok": True, "name": name, "color": colors.get(name, "")})

    def _rename_priority(self, body):
        old = self._clean(body.get("from"))
        new = self._clean(body.get("to"))
        if not new:
            return self._send_error_json(400, "优先级名称不能为空")
        with _lock:
            data = load_data()
            if old not in data["priorities"]:
                return self._send_error_json(404, "优先级不存在")
            if new == old:
                return self._send_json({"priorities": data["priorities"], "renamed": 0})
            if new in data["priorities"]:
                return self._send_error_json(409, "优先级名称已存在")
            if any(t.get("archived") and t.get("priority") == old for t in data["tasks"]):
                return self._send_error_json(409, "归档任务使用此配置，请先恢复任务")
            idx = data["priorities"].index(old)
            data["priorities"][idx] = new
            colors = data.setdefault("priorityColors", {})
            if old in colors:
                colors[new] = colors.pop(old)
            renamed = 0
            ts = now_iso()
            for task in data["tasks"]:
                if task.get("priority") == old:
                    task["priority"] = new
                    task["updatedAt"] = ts
                    add_log(data, "update", task,
                            changes=[{"field": "priority", "from": old, "to": new}])
                    renamed += 1
            save_data(data)
        return self._send_json({"priorities": data["priorities"], "renamed": renamed})

    def _delete_priority(self, body):
        name = self._clean(body.get("name"))
        with _lock:
            data = load_data()
            if name not in data["priorities"]:
                return self._send_error_json(404, "优先级不存在")
            used = [t for t in data["tasks"] if t.get("priority") == name]
            if used:
                return self._send_error_json(
                    409, "该优先级仍被 %d 个任务使用，请先修改这些任务的优先级" % len(used))
            data["priorities"].remove(name)
            data.get("priorityColors", {}).pop(name, None)
            save_data(data)
        return self._send_json({"priorities": data["priorities"]})

    # ---------- 日志 ----------

    def _cleanup_logs(self, body):
        """清理日志：按前端传入的 id 列表精确删除（即当前列表筛选出的日志）。

        只删除 id 命中的条目（前端按当前筛选结果传入）；无 id 列表视为参数错误，
        避免误删。不存在于列表中的 id 会被忽略。
        """
        raw_ids = body.get("ids")
        if not isinstance(raw_ids, list):
            return self._send_error_json(400, "参数错误：需要提供日志 id 列表")
        ids = [str(i) for i in raw_ids]
        with _lock:
            data = load_data()
            removed = remove_logs_by_ids(data, ids)
            if removed:
                save_data(data)
        return self._send_json({"removed": removed})

    # ---------- 导出 ----------

    def _export_data(self, request):
        """将全量数据保存到 backup 目录，返回保存信息（供界面展示路径与打开目录）。"""
        mode = request.get("mode", "all")
        if mode not in ("all", "filtered"):
            return self._send_error_json(400, "无效的导出范围")
        if mode == "filtered":
            task_ids, log_ids = request.get("taskIds"), request.get("logIds")
            if (not isinstance(task_ids, list) or not isinstance(log_ids, list)
                    or any(not isinstance(i, str) for i in task_ids + log_ids)):
                return self._send_error_json(400, "筛选导出需要任务及日志 ID 列表")
        with _lock:
            data = load_data()
            tasks, logs = data["tasks"], data["logs"]
            if mode == "filtered":
                task_ids, log_ids = set(task_ids), set(log_ids)
                tasks = [t for t in tasks if t.get("id") in task_ids]
                logs = [l for l in logs if l.get("id") in log_ids]
            payload = {
                "exportedAt": now_iso(),
                "version": data.get("version", 1),
                "statuses": data["statuses"],
                "boardOrder": data.get("boardOrder", data["statuses"]),
                "statusDescriptions": data.get("statusDescriptions", {}),
                "statusColors": data.get("statusColors", {}),
                "priorities": data.get("priorities", []),
                "priorityColors": data.get("priorityColors", {}),
                "tasks": tasks,
                "logs": logs,
            }
            if mode == "all" and data.get("progressRequests"):
                payload["progressRequests"] = data["progressRequests"]
            os.makedirs(EXPORT_DIR, exist_ok=True)
            fname = "task-board-" + ("backup" if mode == "all" else "filtered") + "-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
            fpath = os.path.join(EXPORT_DIR, fname)
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            base, ext = os.path.splitext(fpath)
            counter = 1
            while True:
                try:
                    f = open(fpath, "xb")
                    break
                except FileExistsError:
                    fpath = "%s-%d%s" % (base, counter, ext)
                    counter += 1
            with f:
                f.write(body)
        return self._send_json({
            "ok": True,
            "file": fpath,
            "dir": EXPORT_DIR,
            "name": fname,
            "size": len(body),
            "exportedAt": payload["exportedAt"],
        })

    def _open_export_dir(self):
        """在资源管理器中打开备份目录（固定目录，不接受客户端传入路径）。"""
        os.makedirs(EXPORT_DIR, exist_ok=True)
        if not hasattr(os, "startfile"):
            return self._send_error_json(500, "当前系统不支持自动打开目录")
        try:
            os.startfile(EXPORT_DIR)
        except OSError as exc:
            return self._send_error_json(500, "打开目录失败：%s" % exc)
        return self._send_json({"ok": True, "dir": EXPORT_DIR})


def is_board_ready(port, timeout=0.4):
    """判断该端口上的看板是否真的可用（接口 + 页面都能正常返回）。

    先用很短的超时做一次 TCP 探测，再发 HTTP 请求。原因：本机连接未监听的
    端口不会立即收到拒绝，而是要等满超时，若直接发 HTTP 请求，扫描 10 个
    端口会耗时数秒；TCP 预探测可把这一步压到 0.1 秒级。

    另外，只检查 /api/health 不够：端口可能被"半死"实例占用——它能应答接口，
    却发不出页面，浏览器会显示 ERR_EMPTY_RESPONSE。因此额外要求根路径 /
    也能返回非空内容。
    """
    try:
        with socket.create_connection((HOST, port), timeout=0.1):
            pass
    except OSError:
        return False
    try:
        with urllib.request.urlopen(
                "http://%s:%d/api/health" % (HOST, port), timeout=timeout) as resp:
            if resp.status != 200:
                return False
            body = json.loads(resp.read().decode("utf-8"))
            if body.get("app") != "task-board":
                return False
    except Exception:
        return False
    try:
        with urllib.request.urlopen(
                "http://%s:%d/" % (HOST, port), timeout=timeout) as resp:
            return resp.status == 200 and len(resp.read()) > 0
    except Exception:
        return False


def read_port_file():
    """读取端口文件，返回端口号；文件不存在或内容非法时返回 None。"""
    try:
        with open(PORT_FILE, "r", encoding="utf-8") as f:
            text = f.read().strip()
        port = int(text)
        if port in PORT_RANGE:
            return port
    except (OSError, ValueError):
        pass
    return None


def write_port_file(port):
    """把当前端口写入文件（原子替换，避免读到写了一半的内容）。"""
    tmp = PORT_FILE + ".tmp"
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(str(port))
        os.replace(tmp, PORT_FILE)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def already_running():
    """检测是否已有可用实例在运行（避免重复启动）。

    优先读端口文件：正常情况下服务启动时已把端口写入文件，这里只需验证
    这一个端口，无需扫描整个端口段（未监听的端口每次都要等满超时，很慢）。
    仅当端口文件缺失（首次运行或已被删除）时，才退回扫描作为兜底。
    """
    port = read_port_file()
    if port is not None:
        return port if is_board_ready(port) else None
    for p in PORT_RANGE:
        if is_board_ready(p):
            return p
    return None


def main():
    if ISOLATED or not os.path.isfile(os.path.join(APP_DIR, "remote-url.txt")):
        with _lock:
            # 仅启动时初始化新看板，运行中丢失数据文件不得自动重建。
            if not os.path.lexists(DATA_FILE):
                save_data(default_data())
    port = already_running()
    if port:
        # 补写端口文件：即使文件曾被删除，也能让启动器直接读到端口
        write_port_file(port)
        print("任务看板已在运行：http://127.0.0.1:%d/ ，本次启动退出。" % port)
        return
    httpd = None
    bound_port = None
    for p in PORT_RANGE:
        try:
            httpd = BoardServer((HOST, p), BoardHandler)
            bound_port = p
            break
        except OSError:
            httpd = None
    if httpd is None:
        print("无法绑定端口 %d-%d，任务看板启动失败。" % (PORT_RANGE[0], PORT_RANGE[-1]))
        sys.exit(1)
    print("个人任务看板服务已启动：http://%s:%d/" % (HOST, bound_port))
    write_port_file(bound_port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        # 服务退出后不再可用，清掉端口文件，避免启动器读到过期端口
        try:
            if os.path.exists(PORT_FILE):
                os.remove(PORT_FILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
