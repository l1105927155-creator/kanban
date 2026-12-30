# -*- coding: utf-8 -*-
"""组合筛选及工作目录规范化测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import filter_tasks, normalize_workspace, parse_task_filters


class TaskFilterTests(unittest.TestCase):
    def test_combined_filters(self):
        tasks = [
            dict(title="ABC A", status="进行中", priority="高", dueDate="2000-01-01"),
            dict(title="ABC B", status="已完成", priority="高", dueDate="2000-01-01"),
            dict(title="ABC C", status="进行中", priority="", dueDate=""),
        ]
        query = dict(keyword=["abc"], exclude_status=["已完成"], priority=["高"], due_filter=["overdue"])
        self.assertEqual(filter_tasks(tasks, **parse_task_filters(query)), tasks[:1])
        self.assertEqual(filter_tasks(tasks, **parse_task_filters(dict(priority=[""]))), tasks[2:])

    def test_deadline_filters(self):
        tasks = [dict(title="a", status="已完成", dueDate="2000-01-01"),
                 dict(title="b", status="进行中", dueDate=""),
                 dict(title="c", status="进行中", dueDate="2999-01-01")]
        self.assertEqual(filter_tasks(tasks, due_filter="not_overdue"), tasks[2:])
        self.assertEqual(filter_tasks(tasks, due_from="2000-01-01", due_to="2000-12-31"), tasks[:1])

    def test_invalid_dates(self):
        for query in (dict(due_from=["bad"]), dict(due_from=["2026-12-30"], due_to=["2026-01-01"]),
                      dict(due_filter=["bad"])):
            with self.assertRaises(ValueError):
                parse_task_filters(query)

    def test_workspace(self):
        self.assertEqual(normalize_workspace("/home/user/project/"), "/home/user/project")
        self.assertEqual(normalize_workspace("d:/project/"), "D:\\project")
        self.assertEqual(normalize_workspace("//server/share"), "\\\\server\\share")


if __name__ == "__main__":
    unittest.main()
