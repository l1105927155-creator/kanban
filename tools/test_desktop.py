# -*- coding: utf-8 -*-
"""桌面前端转发测试，独立假后端，不访问真实任务数据。"""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import json
import os
import socket
import subprocess
import time
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shell import create_frontend, task_filename, write_task_file


class DesktopTests(unittest.TestCase):
    def test_task_export(self):
        task = {"id": "task-1", "title": "../计划:周五?", "note": "第一行\n第二行",
                "archived": False, "extra": [{"value": None}]}
        with tempfile.TemporaryDirectory() as folder:
            path = write_task_file(folder, task)
            self.assertEqual(path, Path(folder, ".._计划_周五_.json"))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), task)
        self.assertEqual(task_filename("项目计划"), "项目计划.json")
        self.assertEqual(task_filename("con.txt"), "_con.txt.json")
        self.assertEqual(task_filename(" ... "), "任务.json")
        self.assertEqual(task_filename("😀" * 200), "😀" * 70 + ".json")

    def test_local_assets_and_remote_api(self):
        seen = []

        class Backend(BaseHTTPRequestHandler):
            def do_GET(self):
                self.reply()

            def do_PATCH(self):
                self.reply()

            def reply(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                seen.append((self.command, self.path, body))
                self.send_response(409 if self.command == 'PATCH' else 200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"test":true}')

            def log_message(self, *_args):
                pass

        backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'index.html').write_text('LOCAL PAGE', encoding='utf-8')
            front = create_frontend('http://127.0.0.1:%s' % backend.server_port, folder)
            threading.Thread(target=front.serve_forever, daemon=True).start()

            def request(method, path, body=None, headers=None):
                conn = http.client.HTTPConnection('127.0.0.1', front.server_port, timeout=3)
                try:
                    conn.request(method, path, body, headers or {})
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()

            try:
                self.assertEqual(request('GET', '/'), (200, b'LOCAL PAGE'))
                self.assertEqual(request('GET', '/api/state?x=1'), (200, b'{"test":true}'))
                self.assertEqual(request('PATCH', '/api/tasks/example', b'{"x":1}')[0], 409)
                self.assertEqual(seen[-1], ('PATCH', '/api/tasks/example', b'{"x":1}'))
                self.assertEqual(request('GET', '/api/window')[0], 404)
                self.assertEqual(request('POST', '/api/tasks', b'{}', {'Origin': 'https://other.example'})[0], 403)
                self.assertEqual(request('GET', '/api/state', headers={'Host': 'other.example'})[0], 403)
                backend.shutdown()
                backend.server_close()
                self.assertEqual(request('GET', '/api/state')[0], 502)
                self.assertEqual(request('GET', '/')[0], 200)
            finally:
                front.shutdown()
                front.server_close()
                backend.server_close()

    def test_real_backend_save_through_frontend(self):
        # 真实后端 + 临时数据目录：覆盖来源校验与持久化，绝不使用日常数据。
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            env = os.environ.copy()
            for key in ('TASK_BOARD_PORT', 'TASK_BOARD_URL'):
                env.pop(key, None)
            env.update(TASK_BOARD_ISOLATED='1', TASK_BOARD_HOST='127.0.0.1',
                       TASK_BOARD_ALLOWED_CLIENTS='127.0.0.1/32',
                       TASK_BOARD_DATA_DIR=folder, TASK_BOARD_TEST_PORT=str(port))
            process = subprocess.Popen([sys.executable, str(root / 'server.py')], env=env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            front = create_frontend('http://127.0.0.1:%s' % port)
            threading.Thread(target=front.serve_forever, daemon=True).start()

            def request(method, path, body=None, marker=True, origin=None):
                headers = {'Content-Type': 'application/json'}
                if marker:
                    headers['X-Board-Request'] = '1'
                if origin:
                    headers['Origin'] = origin
                conn = http.client.HTTPConnection('127.0.0.1', front.server_port, timeout=3)
                try:
                    conn.request(method, path, json.dumps(body) if body is not None else None, headers)
                    response = conn.getresponse()
                    raw = response.read()
                    return response.status, json.loads(raw) if raw.startswith(b'{') else None
                finally:
                    conn.close()

            try:
                for _ in range(100):
                    if request('GET', '/api/health')[0] == 200:
                        break
                    time.sleep(.05)
                else:
                    self.fail('Isolated backend failed to start')
                origin = 'http://127.0.0.1:%s' % front.server_port
                self.assertEqual(request('POST', '/api/tasks', {'title': 'blocked'}, marker=False)[0], 403)
                self.assertEqual(request('POST', '/api/tasks', {'title': 'blocked'}, origin='https://other.example')[0], 403)
                status, task = request('POST', '/api/tasks', {'title': 'desktop save regression'}, origin=origin)
                self.assertIn(status, (200, 201), task)
                task_id = task.get('id') or task.get('task', {}).get('id')
                self.assertTrue(task_id, task)
                self.assertEqual(request('PATCH', '/api/tasks/' + task_id, {'title': 'saved edit'}, origin=origin)[0], 200)
                status, state = request('GET', '/api/state')
                self.assertEqual(status, 200)
                self.assertTrue(any(t['id'] == task_id and t['title'] == 'saved edit' for t in state['tasks']))
                disk = json.loads(Path(folder, 'data.json').read_text(encoding='utf-8'))
                self.assertTrue(any(t['title'] == 'saved edit' for t in disk['tasks']))
            finally:
                front.shutdown()
                front.server_close()
                process.terminate()
                process.wait(timeout=5)

    def test_invalid_service_addresses(self):
        for value in ['file:///x', 'http://user:pass@host', 'http://host/api', 'http://host?x=1']:
            with self.assertRaises(ValueError):
                create_frontend(value)


if __name__ == '__main__':
    unittest.main()
