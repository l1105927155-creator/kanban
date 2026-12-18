# -*- coding: utf-8 -*-
"""复制任务接口测试：隔离临时数据，不访问日常看板。

用法：python tools/test_duplicate.py
"""

import datetime
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = ""
passed = 0
failed = 0


def check(name, condition, extra=""):
    global passed, failed
    if condition:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, ("| " + str(extra)) if extra else "")


def request(method, path, body=None):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=payload,
        method=method,
        headers={"Content-Type": "application/json", "X-Board-Request": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8"))


def get_state():
    status, data = request("GET", "/api/state")
    return data if status == 200 else {}


def find_task(task_id):
    for task in get_state().get("tasks", []):
        if task.get("id") == task_id:
            return task
    return None


def run_tests(base):
    global BASE
    BASE = base
    today = datetime.date.today()
    future = (today + datetime.timedelta(days=5)).isoformat()
    past = (today - datetime.timedelta(days=2)).isoformat()

    original = find_task("task-all")
    status, result = request("POST", "/api/tasks/task-all/duplicate")
    copied = result.get("task", {})
    copied_id = copied.get("id", "")
    check("复制任务返回 200 且生成新 id",
          status == 200 and copied_id and copied_id != "task-all", (status, result))
    check("标题追加 -copy",
          copied.get("title") == "完整任务-copy", copied)
    check("其余业务字段与原任务一致",
          copied.get("workspace") == original.get("workspace")
          and copied.get("goal") == original.get("goal")
          and copied.get("note") == original.get("note")
          and copied.get("status") == original.get("status")
          and copied.get("priority") == original.get("priority")
          and copied.get("dueDate") == original.get("dueDate") == future,
          (copied, original))
    check("新任务未归档且使用新时间戳",
          copied.get("archived") is False and copied.get("archivedAt") is None
          and copied.get("createdAt") and copied.get("updatedAt")
          and copied.get("createdAt") != original.get("createdAt"),
          copied)
    check("原任务保持不变", find_task("task-all") == original)

    status, logs = request("GET", "/api/logs?taskId=" + copied_id)
    copied_logs = logs.get("logs", [])
    check("新任务记录一条创建日志且快照完整",
          status == 200 and len(copied_logs) == 1
          and copied_logs[0].get("type") == "create"
          and (copied_logs[0].get("snapshot") or {}).get("title") == copied.get("title")
          and (copied_logs[0].get("snapshot") or {}).get("dueDate") == future,
          copied_logs)
    status, logs = request("GET", "/api/logs?taskId=task-all")
    check("原任务不新增复制日志", status == 200 and logs.get("logs") == [], logs)

    status, result = request("POST", "/api/tasks/task-all/duplicate")
    again = result.get("task", {})
    check("重复复制时标题自动去重",
          status == 200 and again.get("title") == "完整任务-copy (1)"
          and again.get("id") not in ("task-all", copied_id),
          (status, result))

    status, result = request("POST", "/api/tasks/task-overdue/duplicate")
    overdue_copy = result.get("task", {})
    check("复制已有逾期任务保留原截止日期",
          status == 200 and overdue_copy.get("dueDate") == past,
          (status, result))
    check("逾期任务复制后标题同样追加 -copy",
          overdue_copy.get("title") == "逾期任务-copy", overdue_copy)

    status, result = request("POST", "/api/tasks/task-archived/duplicate")
    archived_copy = result.get("task", {})
    check("复制归档任务得到未归档的新任务",
          status == 200 and archived_copy.get("archived") is False
          and archived_copy.get("archivedAt") is None
          and archived_copy.get("title") == "归档任务-copy"
          and archived_copy.get("goal") == "归档任务目标",
          (status, result))

    status, result = request("POST", "/api/tasks/task-missing/duplicate")
    check("复制不存在的任务返回 404",
          status == 404 and result.get("error") == "任务不存在", (status, result))

    status, result = request("POST", "/api/tasks/task-all/duplicate")
    final_copy = result.get("task", {})
    status, patched = request("PATCH", "/api/tasks/" + final_copy.get("id", ""),
                              {"title": "复制后可编辑", "status": "已完成"})
    check("复制后的任务可直接编辑且不影响原任务",
          patched.get("changed") is True
          and find_task(final_copy.get("id", "")).get("status") == "已完成"
          and find_task("task-all") == original,
          (status, patched))


def main():
    temp_dir = tempfile.TemporaryDirectory(prefix="kanban-duplicate-test-")
    process = None
    try:
        today = datetime.date.today()
        nonlocal_future = (today + datetime.timedelta(days=5)).isoformat()
        nonlocal_past = (today - datetime.timedelta(days=2)).isoformat()
        seed = {
            "version": 1,
            "statuses": ["待处理", "进行中", "已完成"],
            "statusDescriptions": {},
            "priorities": ["高", "中", "低"],
            "priorityColors": {},
            "tasks": [
                {
                    "id": "task-all", "title": "完整任务",
                    "workspace": "D:\\Project\\copy-test",
                    "goal": "第一行目标\n第二行目标",
                    "note": "第一行备注\n第二行备注",
                    "status": "进行中", "priority": "高", "dueDate": nonlocal_future,
                    "createdAt": "2026-01-01T00:00:00+08:00",
                    "updatedAt": "2026-01-01T00:00:00+08:00",
                    "archived": False, "archivedAt": None,
                },
                {
                    "id": "task-overdue", "title": "逾期任务",
                    "workspace": "", "goal": "目标", "note": "",
                    "status": "待处理", "priority": "", "dueDate": nonlocal_past,
                    "createdAt": "2026-01-01T00:00:00+08:00",
                    "updatedAt": "2026-01-01T00:00:00+08:00",
                    "archived": False, "archivedAt": None,
                },
                {
                    "id": "task-archived", "title": "归档任务",
                    "workspace": "", "goal": "归档任务目标", "note": "",
                    "status": "已完成", "priority": "低", "dueDate": "",
                    "createdAt": "2026-01-01T00:00:00+08:00",
                    "updatedAt": "2026-01-01T00:00:00+08:00",
                    "archived": True, "archivedAt": "2026-01-02T00:00:00+08:00",
                },
            ],
            "logs": [],
        }
        data_file = pathlib.Path(temp_dir.name) / "data.json"
        data_file.write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = dict(os.environ, TASK_BOARD_ISOLATED="1", TASK_BOARD_HOST="127.0.0.1",
                   TASK_BOARD_ALLOWED_CLIENTS="127.0.0.1/32",
                   TASK_BOARD_DATA_DIR=temp_dir.name, TASK_BOARD_PORT=str(port))
        env.pop("TASK_BOARD_URL", None)
        env.pop("TASK_BOARD_TEST_PORT", None)
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py")], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        base = "http://127.0.0.1:%d" % port
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError(process.stderr.read().decode(errors="replace"))
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=0.2) as response:
                    if response.status == 200 and json.load(response).get("isolated") is True:
                        break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("隔离测试服务启动超时")
        run_tests(base)
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            process.stderr.close()
        temp_dir.cleanup()
    print()
    print("复制任务测试完成：通过 %d 项，失败 %d 项" % (passed, failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
