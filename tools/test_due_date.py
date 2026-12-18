# -*- coding: utf-8 -*-
"""截止日期字段集成测试：隔离临时数据，不访问日常看板。

用法：python tools/test_due_date.py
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
import urllib.parse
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


def task_from_state(task_id):
    status, state = request("GET", "/api/state")
    if status != 200:
        return None
    for task in state.get("tasks", []):
        if task.get("id") == task_id:
            return task
    return None


def run_tests(base):
    global BASE
    BASE = base
    today = datetime.date.today()
    today_s = today.isoformat()
    tomorrow_s = (today + datetime.timedelta(days=1)).isoformat()
    other_past_s = (today - datetime.timedelta(days=2)).isoformat()
    seed_past = (today - datetime.timedelta(days=1)).isoformat()

    task = task_from_state("task-past")
    check("已有逾期任务的过去日期原样保留", task and task.get("dueDate") == seed_past, task)
    legacy = task_from_state("task-legacy")
    check("旧数据缺少截止日期时规范化为空", legacy and legacy.get("dueDate") == "", legacy)
    status, state = request("GET", "/api/state")
    check("旧数据缺失核心状态时自动补齐",
          status == 200 and all(name in state.get("statuses", [])
                                for name in ("待处理", "进行中", "已完成")),
          state.get("statuses"))
    status, result = request("POST", "/api/statuses/rename", {"from": "已完成", "to": "完成"})
    check("已完成状态不可重命名", status == 409, (status, result))
    status, result = request("POST", "/api/statuses/delete", {"name": "待处理"})
    check("待处理状态不可删除", status == 409, (status, result))
    status, result = request("POST", "/api/statuses/description",
                             {"name": "已完成", "description": "核心状态说明仍可修改"})
    check("核心状态说明仍可编辑", status == 200, (status, result))
    status, result = request("POST", "/api/statuses/color", {"name": "已完成", "color": "#16a34a"})
    check("核心状态主题色仍可编辑", status == 200 and result.get("color") == "#16a34a", (status, result))

    status, result = request("PATCH", "/api/tasks/task-past", {"title": "已有逾期-改名"})
    check("修改其他字段不影响已有截止日期",
          status == 200 and result.get("task", {}).get("dueDate") == seed_past, (status, result))

    status, result = request("PATCH", "/api/tasks/task-past",
                             {"goal": "保留旧日期", "dueDate": seed_past})
    check("已有逾期任务可原样提交旧日期而不报错且只改目标",
          status == 200 and result.get("changed") and result.get("task", {}).get("dueDate") == seed_past,
          (status, result))

    status, result = request("PATCH", "/api/tasks/task-past", {"dueDate": other_past_s})
    check("不能把截止日期改成另一个过去日期", status == 400, (status, result))
    status, result = request("PATCH", "/api/tasks/task-past", {"dueDate": "2096-02-30"})
    check("不存在的日历日期被拒绝", status == 400, (status, result))
    status, result = request("PATCH", "/api/tasks/task-past", {"dueDate": "2026/12/20"})
    check("非 YYYY-MM-DD 格式被拒绝", status == 400, (status, result))

    status, result = request("PATCH", "/api/tasks/task-past", {"dueDate": today_s})
    check("截止日期可改为今天", status == 200 and result.get("task", {}).get("dueDate") == today_s,
          (status, result))
    status, logs = request("GET", "/api/logs?taskId=task-past")
    due_logs = [entry for entry in logs.get("logs", [])
                if any(change.get("field") == "dueDate" and change.get("from") == seed_past
                       and change.get("to") == today_s for change in entry.get("changes", []))]
    check("截止日期变更写入日志且含前后值", len(due_logs) == 1, logs)

    status, result = request("PATCH", "/api/tasks/task-past", {"dueDate": ""})
    check("截止日期可清空", status == 200 and result.get("task", {}).get("dueDate") == "",
          (status, result))
    status, logs = request("GET", "/api/logs?taskId=task-past")
    due_logs = [entry for entry in logs.get("logs", [])
                if any(change.get("field") == "dueDate" and change.get("from") == today_s
                       and change.get("to") == "" for change in entry.get("changes", []))]
    check("清空截止日期也记录修改前后值", len(due_logs) == 1, logs)

    status, result = request("POST", "/api/tasks",
                             {"title": "带截止日期的新任务", "dueDate": tomorrow_s})
    new_task = result.get("task", {})
    check("创建任务可填明天截止", status == 200 and new_task.get("dueDate") == tomorrow_s,
          (status, result))
    check("创建任务日志快照保存截止日期",
          any((entry.get("snapshot") or {}).get("dueDate") == tomorrow_s
              for entry in request("GET", "/api/logs?taskId=" + str(new_task.get("id")))[1].get("logs", [])),
          result)
    status, listed = request("GET", "/api/tasks?keyword=" + urllib.parse.quote("带截止日期的新任务"))
    listed_tasks = listed.get("tasks", [])
    check("任务列表摘要返回截止日期",
          status == 200 and listed_tasks and listed_tasks[0].get("dueDate") == tomorrow_s,
          (status, listed))

    for label, due in (("过去日期", seed_past), ("无效格式", "tomorrow"), ("不存在的日期", "2096-02-30")):
        status, result = request("POST", "/api/tasks", {"title": "非法期限-" + label, "dueDate": due})
        check("创建任务使用%s被拒绝" % label, status == 400, (status, result))

    status, result = request("POST", "/api/tasks", {"title": "无截止日期的新任务"})
    check("不填写截止日期时默认为空字符串",
          status == 200 and result.get("task", {}).get("dueDate") == "", (status, result))


def main():
    temp_dir = tempfile.TemporaryDirectory(prefix="kanban-due-date-test-")
    process = None
    try:
        today = datetime.date.today()
        seed = {
            "version": 1,
            "statuses": ["待处理", "已完成"],
            "statusDescriptions": {},
            "priorities": ["中"],
            "priorityColors": {},
            "tasks": [
                {
                    "id": "task-past", "title": "已有逾期", "workspace": "", "goal": "",
                    "note": "", "status": "待处理", "priority": "",
                    "dueDate": (today - datetime.timedelta(days=1)).isoformat(),
                    "createdAt": "2026-01-01T00:00:00+08:00",
                    "updatedAt": "2026-01-01T00:00:00+08:00",
                    "archived": False, "archivedAt": None,
                },
                {
                    "id": "task-legacy", "title": "旧任务", "workspace": "", "goal": "",
                    "note": "", "status": "待处理",
                    "createdAt": "2026-01-01T00:00:00+08:00",
                    "updatedAt": "2026-01-01T00:00:00+08:00",
                    "archived": False, "archivedAt": None,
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
    print("截止日期测试完成：通过 %d 项，失败 %d 项" % (passed, failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
