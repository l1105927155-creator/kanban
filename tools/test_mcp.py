# -*- coding: utf-8 -*-
"""真实 MCP stdio 集成测试。只写临时副本，不接受生产服务 URL。

运行：安装 MCP 的 Python tools/test_mcp.py [--snapshot 只读数据文件] [--report 结果.json]
默认复制项目 data.json；若文件不存在则使用空数据。测试不修改连接配置。
"""
import argparse
import asyncio
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
CHECKS = []
CALL_COUNT = 0


def check(name, condition):
    if not condition:
        raise AssertionError(name)
    CHECKS.append(name)
    print("PASS", name, flush=True)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def http(base, path, payload=None, method="GET", expected=200):
    body = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    request = urllib.request.Request(base + path, data=body, method=method,
                                     headers={"X-Board-Request": "1", "Content-Type": "application/json"})
    try:
        response = urllib.request.urlopen(request, timeout=3)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        data = json.load(response)
        assert response.status == expected, (response.status, expected, data)
        return data


def start_backend(env):
    process = subprocess.Popen([sys.executable, str(ROOT / "server.py")], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError(process.stderr.read().decode(errors="replace"))
        try:
            health = http(env["TASK_BOARD_URL"], "/api/health")
            if not health.get("isolated"):
                stop_backend(process)
                raise RuntimeError("拒绝测试：目标未确认处于隔离模式")
            return process
        except OSError:
            time.sleep(.05)
    stop_backend(process)
    raise RuntimeError("隔离后端启动超时")


def stop_backend(process):
    if process is not None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if process.stderr:
            process.stderr.close()


async def exercise(env, data_file, restart):
    base = env["TASK_BOARD_URL"]
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp" / "server.py")], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            check("MCP initialize 返回完整标题及写入规则指导", "完整标题" in initialized.instructions and
                  "各工具的写入规则" in initialized.instructions)
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            check("MCP tools/list 包含查询、写入与归档工具且不暴露删除", set(tools) == {
                "list_tasks", "get_task", "task_brief", "get_board_config", "create_task",
                "update_task", "archive_task", "restore_task", "add_progress", "set_status_description"})

            async def call(name, args=None, error=False):
                global CALL_COUNT
                CALL_COUNT += 1
                result = await session.call_tool(name, args or {})
                if error:
                    check(name + " 错误通过 isError 传递", bool(result.isError))
                    return None
                assert not result.isError, result
                check_data = json.loads(result.content[0].text)
                assert result.structuredContent == check_data
                assert "result" not in check_data
                assert result.content[0].text == json.dumps(check_data, ensure_ascii=False, separators=(",", ":"))
                return check_data

            config = await call("get_board_config")
            state = http(base, "/api/state")
            check("隔离数据副本与配置可读取", config["statuses"] == state["statuses"])
            old_list = {"statuses": state["statuses"], "statusDescriptions": state.get("statusDescriptions", {}),
                        "tasks": [t for t in state["tasks"] if not t.get("archived")]}
            new_tasks, cursor = [], ""
            while True:
                page = await call("list_tasks", {"limit": 100, "cursor": cursor})
                new_tasks.extend(page["tasks"])
                cursor = page["nextCursor"]
                if not cursor:
                    break
            compact = lambda obj: len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
            metrics = {"snapshot_tasks": len(new_tasks), "snapshot_logs": len(http(base, "/api/logs")["logs"]),
                       "old_list_compact_chars": compact(old_list),
                       "new_list_compact_chars": compact({"tasks": new_tasks, "total": len(new_tasks), "nextCursor": ""})}
            check("列表摘要保留定位信息但不回显目标备注", all(set(t) == {
                "id", "title", "status", "priority", "workspace", "dueDate", "updatedAt", "archived"} for t in new_tasks))
            check("列表未丢失快照任务", {t["id"] for t in new_tasks} == {t["id"] for t in old_list["tasks"]})

            # Snapshot histories must match every non-view event before any mutation.
            metrics["old_get_compact_chars_sum"] = 0
            metrics["new_get_compact_chars_sum"] = 0
            metrics["effective_history_events"] = 0
            for task in state["tasks"]:
                full = await call("get_task", {"task_id": task["id"]})
                raw_logs = http(base, "/api/logs?taskId=" + task["id"])["logs"]
                expected = [e for e in raw_logs if e.get("type") != "view"]
                metrics["old_get_compact_chars_sum"] += compact({"task": full["task"], "logs": raw_logs})
                metrics["new_get_compact_chars_sum"] += compact(full)
                metrics["effective_history_events"] += len(expected)
                assert full["logCount"] == len(expected) == len(full["logs"])
                for actual, original in zip(full["logs"], expected):
                    restored = dict(actual, taskId=original["taskId"], taskTitle=original["taskTitle"])
                    if "text" in restored:
                        restored["snapshot"] = {"text": restored.pop("text")}
                    assert restored == original
            check("快照所有任务的完整有效历史逐条无损", True)

            status_a = config["statuses"][0]
            status_b = config["statuses"][-1]
            title = "MCP隔离精确标题-" + str(time.time_ns())
            goal, note = "完整目标" * 1000, "长期约束" * 1000
            today = datetime.date.today()
            due_date = (today + datetime.timedelta(days=3)).isoformat()
            later_due_date = (today + datetime.timedelta(days=7)).isoformat()
            past_date = (today - datetime.timedelta(days=1)).isoformat()
            for field in ("status", "priority"):
                await call("create_task", {"title": title, field: "不存在-" + title}, error=True)
            created = await call("create_task", {"title": title, "goal": goal, "note": note,
                               "priority": config["priorities"][0], "workspace": "D:/mcp-test", "status": status_a,
                               "due_date": due_date})
            task_id = created["task_id"]
            check("创建确认精简且返回实际规范化字段", created["title"] == title and
                  created["workspace"] == "D:\\mcp-test" and created["dueDate"] == due_date and
                  "goal" not in created and "note" not in created)
            await call("create_task", {"title": title}, error=True)
            duplicate = await call("create_task", {"title": title + "系列", "status": status_b})
            check("创建拒绝重名", duplicate["title"] == title + "系列")
            await call("update_task", {"task_id": duplicate["task_id"], "title": title}, error=True)
            exact = await call("task_brief", {"title": title})
            check("完整标题唯一定位且目标备注不截断", exact["found"] and exact["task"]["id"] == task_id and
                  exact["task"]["goal"] == goal and exact["task"]["note"] == note)
            missing = await call("task_brief", {"title": title[:-1]})
            check("完整标题未命中不降级模糊选择", not missing["found"] and missing["total"] == 0)
            series = await call("list_tasks", {"keyword": title, "limit": 1})
            second = await call("list_tasks", {"keyword": title, "limit": 1, "cursor": series["nextCursor"]})
            check("系列搜索与稳定分页", series["total"] == 2 and second["total"] == 2 and
                  second["tasks"][0]["id"] != series["tasks"][0]["id"] and not second["nextCursor"])
            filtered = await call("list_tasks", {"keyword": title, "status": [status_a],
                                  "priority": [config["priorities"][0]],
                                  "due_from": due_date, "due_to": due_date})
            check("组合筛选状态优先级和日期", [t["id"] for t in filtered["tasks"]] == [task_id])
            excluded = await call("list_tasks", {"keyword": title, "exclude_status": [status_a]})
            check("排除状态", [t["id"] for t in excluded["tasks"]] == [duplicate["task_id"]])
            detail = await call("list_tasks", {"keyword": title, "detail": True})
            check("显式列表详情保留完整目标与截止日期",
                  any(t.get("goal") == goal and t.get("dueDate") == due_date for t in detail["tasks"]))
            due_updated = await call("update_task", {"task_id": task_id, "due_date": later_due_date})
            check("MCP 更新截止日期并返回实际字段",
                  due_updated["changed"] and due_updated["values"] == {"dueDate": later_due_date})
            await call("update_task", {"task_id": task_id, "due_date": "2026/01/01"}, error=True)
            await call("update_task", {"task_id": task_id, "due_date": past_date}, error=True)
            due_cleared = await call("update_task", {"task_id": task_id, "due_date": ""})
            check("MCP 可用空字符串清除截止日期",
                  due_cleared["changed"] and due_cleared["values"] == {"dueDate": ""})
            await call("list_tasks", {"limit": 0}, error=True)
            await call("list_tasks", {"cursor": "not-a-cursor"}, error=True)
            await call("list_tasks", {"keyword": title, "limit": 2, "cursor": series["nextCursor"]}, error=True)
            unchanged = await call("update_task", {"task_id": task_id, "status": status_a})
            check("无变化更新明确确认且不返回整条任务", not unchanged["changed"] and "task" not in unchanged)
            updated = await call("update_task", {"task_id": task_id, "status": status_b})
            check("更新确认返回实际写入字段", updated["changed"] and updated["values"] == {"status": status_b})
            await call("list_tasks", {"keyword": title, "limit": 1, "cursor": series["nextCursor"]}, error=True)
            before = data_file.read_bytes()
            await call("add_progress", {"task_id": task_id, "text": "不得落盘", "status": "不存在的状态"}, error=True)
            check("非法合并状态不会留下半成功记录", data_file.read_bytes() == before)
            await call("add_progress", {"task_id": task_id, "text": " "}, error=True)
            await call("get_task", {"task_id": "../invalid"}, error=True)
            await call("get_task", {"task_id": "task-does-not-exist"}, error=True)
            await call("get_task", {"taskId": task_id}, error=True)

            payload = {"task_id": task_id, "text": "阶段结果已确认", "status": status_a, "request_id": "isolated-retry"}
            receipt = await call("add_progress", payload)
            after = data_file.read_bytes()
            again = await call("add_progress", payload)
            check("合并进度和状态并返回精简确认", receipt["status"] == status_a and "text" not in receipt)
            check("重复请求不重复写入", again == receipt and data_file.read_bytes() == after)
            await call("add_progress", {**payload, "text": "不同内容"}, error=True)
            check("请求键冲突不修改数据", data_file.read_bytes() == after)
            await asyncio.to_thread(restart)
            replay = await call("add_progress", payload)
            check("后端重启后幂等记录仍有效", replay == receipt and data_file.read_bytes() == after)

            exported = http(base, "/api/export", {"mode": "all"}, "POST")
            backup = json.loads(Path(exported["file"]).read_text(encoding="utf-8"))
            check("完整备份保留重试去重记录", "isolated-retry" in backup["progressRequests"])
            concurrent = {"task_id": task_id, "text": "并行重试结果", "request_id": "parallel-retry"}
            pair = await asyncio.gather(call("add_progress", concurrent), call("add_progress", concurrent))
            check("并行重试只产生一条进展", pair[0] == pair[1])

            # More than three progress events must all be returned.
            for index in range(5):
                await call("add_progress", {"task_id": task_id, "text": "阶段结果 " + str(index)})
            history = await call("get_task", {"task_id": task_id})
            progress = [e for e in history["logs"] if e["type"] == "progress"]
            check("续办读取全部进展而非最近三条", len(progress) == 7 and history["logCount"] == len(history["logs"]))
            check("状态变更历史保留 from/to", any(e.get("changes") == [
                {"field": "status", "from": status_b, "to": status_a}] for e in history["logs"]))
            archived_result = await call("archive_task", {"task_id": task_id})
            archived_again = await call("archive_task", {"task_id": task_id})
            check("MCP 归档任务返回精简确认且重复归档幂等",
                  archived_result["ok"] and archived_result["archived"] is True and
                  archived_result["changed"] is True and "task" not in archived_result and
                  archived_again["archived"] is True and archived_again["changed"] is False)
            hidden = await call("task_brief", {"title": title})
            archived = await call("task_brief", {"title": title, "include_archived": True})
            await call("update_task", {"task_id": task_id, "note": "不得修改"}, error=True)
            await call("add_progress", {"task_id": task_id, "text": "不得追加"}, error=True)
            check("归档查询显式开启并读取完整历史", not hidden["found"] and archived["found"] and
                  len([e for e in archived["logs"] if e["type"] == "progress"]) == 7)
            restored_result = await call("restore_task", {"task_id": task_id})
            restored_again = await call("restore_task", {"task_id": task_id})
            check("MCP 恢复归档任务且重复恢复幂等",
                  restored_result["ok"] and restored_result["archived"] is False and
                  restored_result["changed"] is True and "task" not in restored_result and
                  restored_again["archived"] is False and restored_again["changed"] is False)
            restored = await call("task_brief", {"title": title})
            check("从归档恢复后历史完整", restored["found"] and any(e["type"] == "restore" for e in restored["logs"]))
            await call("delete_task", {"task_id": task_id}, error=True)
            still_exists = await call("get_task", {"task_id": task_id})
            check("MCP 不开放删除任务接口", "delete_task" not in tools and
                  all("delete" not in name for name in tools) and still_exists["task"]["id"] == task_id)
            await call("set_status_description", {"name": status_a, "description": "隔离说明"})
            check("自定义配置可读写且不硬编码", (await call("get_board_config"))["statusDescriptions"][status_a] == "隔离说明")
            custom_status = "MCP临时自定义状态"
            custom_priority = "MCP临时自定义优先级"
            http(base, "/api/statuses", {"name": custom_status}, "POST")
            http(base, "/api/priorities", {"name": custom_priority}, "POST")
            custom = await call("get_board_config")
            check("新增自定义状态与优先级可发现", custom_status in custom["statuses"] and custom_priority in custom["priorities"])
            await call("update_task", {"task_id": task_id, "priority": custom_priority})
            await call("add_progress", {"task_id": task_id, "text": "等待外部条件", "status": custom_status})
            filtered = await call("list_tasks", {"keyword": title, "status": custom_status})
            check("自定义状态筛选与优先级保持", filtered["total"] == 1 and filtered["tasks"][0]["priority"] == custom_priority)
            check("所有成功 MCP 调用的紧凑文本与结构化内容一致", True)
            metrics["tools_schema_chars"] = compact([t.model_dump(mode="json", exclude_none=True) for t in tools.values()])
            return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=ROOT / "data.json")
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    before = digest(options.snapshot)
    remote_file = ROOT / "remote-url.txt"
    remote_before = digest(remote_file)
    with tempfile.TemporaryDirectory(prefix="kanban-mcp-copy-") as temp:
        data_file = Path(temp) / "data.json"
        if before:
            shutil.copy2(options.snapshot, data_file)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = dict(os.environ, TASK_BOARD_ISOLATED="1", TASK_BOARD_DATA_DIR=temp,
                   TASK_BOARD_HOST="127.0.0.1", TASK_BOARD_ALLOWED_CLIENTS="127.0.0.1/32",
                   TASK_BOARD_PORT=str(port), TASK_BOARD_URL="http://127.0.0.1:" + str(port),
                   PYTHONIOENCODING="utf-8")
        process = None
        try:
            process = start_backend(env)

            def restart():
                nonlocal process
                stop_backend(process)
                process = start_backend(env)

            metrics = asyncio.run(exercise(env, data_file, restart))
        finally:
            stop_backend(process)
            check("源快照文件 SHA256 未变", before == digest(options.snapshot))
            check("生产连接配置未变", remote_before == digest(remote_file))
    result = {"passed": len(CHECKS), "checks": CHECKS, "metrics": metrics,
              "transport": "MCP stdio ClientSession", "tool_calls": CALL_COUNT, "isolated": True,
              "source_sha256": before}
    if options.report:
        options.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": len(CHECKS), "metrics": metrics}, ensure_ascii=True))


if __name__ == "__main__":
    main()
