# -*- coding: utf-8 -*-
"""Local Kanban MCP adapter (stdio). Requires: pip install 'mcp>=1.28,<2'."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

ROOT = Path(__file__).resolve().parent.parent
mcp = FastMCP(
    "kanban",
    instructions=(
        "个人跨会话任务看板。查任务：task_brief 按完整标题精确读（未命中直接说明，"
        "不模糊匹配、不换任务），已知 id 用 get_task，list_tasks 仅限明确的系列查询。"
        "普通工作不算看板任务，查询不创建。改文件前确认范围；方向变化或理解不一致时停下提问。"
        "各工具的写入规则见其说明。"
    ),
)
BASE = None
_child = None


def _check(port):
    url = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=0.25) as response:
            data = json.load(response)
            if response.status == 200 and data.get("app") == "task-board":
                return url
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return None


def _find_board():
    port_file = ROOT / "port.txt"
    if port_file.exists():
        try:
            port = int(port_file.read_text(encoding="utf-8").strip())
            if 8737 <= port <= 8746:
                url = _check(port)
                if url:
                    return url
        except (ValueError, OSError):
            pass
    for port in range(8737, 8747):
        url = _check(port)
        if url:
            return url
    return None


def _base():
    global BASE, _child
    endpoint_file = ROOT / "remote-url.txt"
    remote = os.environ.get("TASK_BOARD_URL", "").strip()
    if os.environ.get("TASK_BOARD_ISOLATED") == "1":
        from urllib.parse import urlsplit
        parsed = urlsplit(remote)
        if (parsed.hostname != "127.0.0.1" or parsed.scheme != "http" or
                not parsed.port or parsed.path or parsed.query or parsed.fragment or parsed.username):
            raise RuntimeError("隔离 MCP 必须显式指定 http://127.0.0.1:端口 的 TASK_BOARD_URL")
        return remote
    if not remote and endpoint_file.exists():
        remote = endpoint_file.read_text(encoding="utf-8").strip()
    if remote:
        from urllib.parse import urlsplit
        parsed = urlsplit(remote)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.username:
            raise RuntimeError("TASK_BOARD_URL 必须为 HTTP(S) 服务根地址")
        # Remote failures must never create a separate local database.
        return remote.rstrip("/")
    if BASE and _check(int(BASE.rsplit(":", 1)[1])):
        return BASE
    BASE = _find_board()
    if BASE:
        return BASE

    # Spawn the existing service; it remains available for the browser.
    if _child is None or _child.poll() is not None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _child = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py")],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    for _ in range(35):
        time.sleep(0.15)
        BASE = _find_board()
        if BASE:
            return BASE
        if _child.poll() is not None:
            break
    raise RuntimeError("看板服务不可用：请手动运行 python server.py 查看错误")


def _api(path, method="GET", payload=None):
    started = time.perf_counter()
    url = _base() + path
    located = time.perf_counter()
    headers = {}
    if method != "GET":
        headers["X-Board-Request"] = "1"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc).get("error", str(exc))
        except (ValueError, UnicodeDecodeError):
            message = str(exc)
        raise ValueError(f"看板 API {exc.code}: {message}") from exc
    finally:
        if os.environ.get("TASK_BOARD_TRACE") == "1":
            print(json.dumps({"kanban_http": method + " " + path.split("?", 1)[0],
                              "locate_ms": round((located - started) * 1000, 2),
                              "http_ms": round((time.perf_counter() - located) * 1000, 2)},
                             ensure_ascii=False), file=sys.stderr)


def _task(task_id):
    if not task_id or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for c in task_id):
        raise ValueError("无效的 task_id")
    return "/api/tasks/" + task_id


def _result(data):
    """显式提供相同的结构化数据与紧凑文本，不把 JSON 字符串再次包装。"""
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(
        data, ensure_ascii=False, separators=(",", ":")))], structuredContent=data)


@mcp.tool()
def list_tasks(keyword: str = "", status: str = "", include_archived: bool = False,
               limit: int = 20, cursor: str = "", detail: bool = False) -> CallToolResult:
    """按系列关键词/状态查询任务，默认返回摘要；用 nextCursor 续页，筛选和 limit 保持不变。完整标题用 task_brief，配置用 get_board_config。"""
    return _result(_api("/api/tasks?" + urlencode({
        "keyword": keyword, "status": status, "include_archived": int(include_archived),
        "limit": limit, "cursor": cursor, "detail": int(detail)})))


@mcp.tool()
def get_board_config() -> CallToolResult:
    """读取实际配置的状态、状态说明和优先级选项，供创建或变更时使用。"""
    return _result(_api("/api/config"))


@mcp.tool()
def task_brief(title: str, include_archived: bool = False) -> CallToolResult:
    """用用户提供的完整标题精确读取任务及全部有效历史；未找到不降级模糊搜索。读取归档任务时传 include_archived=True。"""
    if not title.strip():
        raise ValueError("完整标题不能为空")
    data = _api("/api/tasks?" + urlencode({"keyword": title, "exact": 1,
                "include_archived": int(include_archived), "limit": 100}))
    if data["total"] != 1:
        return _result({"found": False, **data})
    result = _api(_task(data["tasks"][0]["id"]) + "?include_logs=1")
    # A concurrent rename must not silently resolve a different title.
    if result["task"]["title"] != title or (result["task"].get("archived") and not include_archived):
        raise ValueError("任务已变化，请按完整标题重新查询")
    return _result({"found": True, **result})


@mcp.tool()
def set_status_description(name: str, description: str) -> CallToolResult:
    """设置某个状态的简短说明（可留空清除）。说明会展示在看板列标题与任务详情中。"""
    _api("/api/statuses/description", "POST", {"name": name, "description": description})
    return _result({"ok": True})


@mcp.tool()
def get_task(task_id: str) -> CallToolResult:
    """按已知 task_id 读取完整目标、备注与全部有效历史（仅排除纯查看事件），续办和归档恢复均不截断。"""
    return _result(_api(_task(task_id) + "?include_logs=1"))


@mcp.tool()
def create_task(title: str, goal: str = "", note: str = "", status: str = "",
                priority: str = "", workspace: str = "", due_date: str = "") -> CallToolResult:
    """仅用户要求新增时创建。goal 写预期成果，note 写长期背景约束，不写流水账。默认首个状态；priority 来自配置，空值不设置；workspace 为任务目标工作目录：填写后 Agent 在该目录工作，优先于会话默认工作区，避免产物落在默认目录；为空且会话工作区不含任务内容时，先向用户确认目标位置。due_date 为可选截止日期，格式 YYYY-MM-DD，只能填今天及以后，空值不设置。"""
    data = {"title": title, "goal": goal, "note": note,
            "priority": priority, "workspace": workspace, "dueDate": due_date}
    if status:
        data["status"] = status
    task = _api("/api/tasks", "POST", data)["task"]
    return _result({"ok": True, "task_id": task["id"], **{k: task[k] for k in
                    ("title", "status", "priority", "workspace", "dueDate", "updatedAt")}})


@mcp.tool()
def update_task(task_id: str, title: Optional[str] = None,
                goal: Optional[str] = None, note: Optional[str] = None,
                status: Optional[str] = None, priority: Optional[str] = None,
                workspace: Optional[str] = None,
                due_date: Optional[str] = None) -> CallToolResult:
    """只更新传入字段；goal 为任务原有需求、note 为备注，两者严禁篡改：仅用户明确要求时才可修改，不擅自改写、补充或删减。进展用 add_progress；完成须验收；priority 为空时清除；workspace 为任务目标工作目录，填写后 Agent 在该目录工作，优先于会话默认工作区。due_date 为截止日期 YYYY-MM-DD，空字符串清除；已有逾期日期可原样保留，改成新日期只能填今天及以后。"""
    body = {k: v for k, v in
            {"title": title, "goal": goal, "note": note, "status": status,
             "priority": priority, "workspace": workspace, "dueDate": due_date}.items()
            if v is not None}
    if not body:
        raise ValueError("至少提供一个待更新字段")
    result = _api(_task(task_id), "PATCH", body)
    task = result["task"]
    return _result({"ok": True, "task_id": task_id, "changed": result["changed"],
                    "updatedAt": task["updatedAt"],
                    "values": {k: task[k] for k in body}})


@mcp.tool()
def archive_task(task_id: str) -> CallToolResult:
    """归档任务（不删除，可随时恢复）；仅在用户明确要求归档时调用。归档后默认查询不再返回，需 include_archived=True 才能读取。"""
    result = _api(_task(task_id) + "/archive", "POST", {})
    task = result["task"]
    return _result({"ok": True, "task_id": task_id, "archived": bool(task.get("archived")),
                    "changed": bool(result.get("changed")), "updatedAt": task["updatedAt"]})


@mcp.tool()
def restore_task(task_id: str) -> CallToolResult:
    """从归档箱恢复任务；仅在用户明确要求恢复时调用。恢复后任务重新出现在默认列表与看板中。"""
    result = _api(_task(task_id) + "/restore", "POST", {})
    task = result["task"]
    return _result({"ok": True, "task_id": task_id, "archived": bool(task.get("archived")),
                    "changed": bool(result.get("changed")), "updatedAt": task["updatedAt"]})


@mcp.tool()
def add_progress(task_id: str, text: str, status: Optional[str] = None,
                 request_id: str = "") -> CallToolResult:
    """阶段成果、结论变化、阻塞或验收时简短记录结果，通常一句话；不记琐碎操作。可原子变更状态，完成须先验收；request_id 用于同一请求重试去重。不覆盖备注。"""
    if not text.strip():
        raise ValueError("进展内容不能为空")
    body = {"text": text, "request_id": request_id}
    if status is not None:
        body["status"] = status
    result = _api(_task(task_id) + "/progress", "POST", body)
    return _result({"ok": True, "task_id": task_id, "log_id": result["log"]["id"],
                    "at": result["log"]["at"], "status": result["status"]})


if __name__ == "__main__":
    mcp.run(transport="stdio")
