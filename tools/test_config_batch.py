# -*- coding: utf-8 -*-
"""配置批量保存的隔离回归测试。"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request


class ConfigBatchTests(unittest.TestCase):
    def test_atomic_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            env = dict(os.environ, TASK_BOARD_ISOLATED="1", TASK_BOARD_DATA_DIR=directory,
                       TASK_BOARD_PORT=str(port), TASK_BOARD_HOST="127.0.0.1",
                       TASK_BOARD_ALLOWED_CLIENTS="127.0.0.1/32")
            root = Path(__file__).resolve().parents[1]
            process = subprocess.Popen([sys.executable, "-B", str(root / "server.py")], env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            base = "http://127.0.0.1:%d" % port

            def call(path, body=None):
                req = urllib.request.Request(base + path,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json", "X-Board-Request": "1"})
                try:
                    with urllib.request.urlopen(req, timeout=2) as response:
                        return response.status, json.load(response)
                except urllib.error.HTTPError as exc:
                    return exc.code, json.load(exc)

            try:
                for _ in range(100):
                    try:
                        self.assertTrue(call("/api/health")[1]["isolated"])
                        break
                    except OSError:
                        time.sleep(.05)
                else:
                    self.fail("隔离服务启动失败")
                before = call("/api/config")[1]
                add = {"path": "/api/statuses", "body": {"name": "测试状态"}}
                bad = {"path": "/api/statuses/color", "body": {"name": "测试状态", "color": "invalid"}}
                self.assertEqual(call("/api/config/batch", {"operations": [add, bad]})[0], 409)
                self.assertEqual(call("/api/config")[1], before)
                desc = {"path": "/api/statuses/description", "body": {"name": "测试状态", "description": "说明"}}
                self.assertEqual(call("/api/config/batch", {"operations": [add, desc]})[0], 200)
                after = call("/api/config")[1]
                self.assertIn("测试状态", after["statuses"])
                self.assertEqual(after["statusDescriptions"]["测试状态"], "说明")
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
