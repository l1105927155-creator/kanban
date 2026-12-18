# -*- coding: utf-8 -*-
"""Isolated LAN access controls and remote proxy checks; no live data."""
import json, os, pathlib, shutil, socket, subprocess, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
root = pathlib.Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory() as temp:
    def port():
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            return s.getsockname()[1]
    backend_port = port()
    os.makedirs(os.path.join(temp, 'project-a', 'nested'))
    os.makedirs(os.path.join(temp, '.hidden'))
    env = dict(os.environ, TASK_BOARD_ISOLATED='1', TASK_BOARD_DATA_DIR=temp, TASK_BOARD_FS_ROOT=temp, TASK_BOARD_HOST='127.0.0.1', TASK_BOARD_PORT=str(backend_port), TASK_BOARD_ALLOWED_CLIENTS='192.0.2.0/24')
    process = subprocess.Popen([sys.executable, str(root/'server.py')], env=env, stdout=subprocess.DEVNULL)
    base = 'http://127.0.0.1:%d' % backend_port
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base+'/api/health', timeout=.2).close()
                break
            except OSError:
                time.sleep(.05)
        def request(path, method='GET', payload=None, headers=None, expected=200):
            body = json.dumps(payload).encode() if payload is not None else None
            req=urllib.request.Request(base+path, data=body, method=method, headers=headers or {})
            try:
                response=urllib.request.urlopen(req)
            except urllib.error.HTTPError as exc:
                response=exc
            with response:
                assert response.status==expected, (response.status, expected)
                return response.read()
        request('/')
        request('/api/state', headers={'Host':'evil.example'}, expected=403)
        request('/api/tasks', 'POST', {'title':'blocked'}, expected=403)
        request('/api/tasks', 'POST', {'title':'blocked'}, {'X-Board-Request':'1','Origin':'http://evil.example'}, 403)
        with socket.socket() as s:
            s.bind(('127.0.0.2',0))
            s.connect(('127.0.0.1',backend_port))
            s.sendall(b'GET /api/state HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n')
            assert b'403' in s.recv(4096)
        body=request('/api/tasks','POST',{'title':'LAN test'},{'X-Board-Request':'1','Origin':base})
        task=json.loads(body)['task']
        request('/api/tasks/'+task['id'],'PATCH',{'note':'persisted'},{'X-Board-Request':'1'})
        assert json.loads((pathlib.Path(temp)/'data.json').read_text(encoding='utf-8'))['tasks'][0]['note']=='persisted'
        fs_root = json.loads(request('/api/fs/list', headers={'X-Board-Request':'1'}))
        assert fs_root['root'] == os.path.realpath(temp) and fs_root['atRoot'] is True
        assert [item['name'] for item in fs_root['dirs']] == ['project-a']
        child = os.path.join(temp, 'project-a')
        fs_child = json.loads(request('/api/fs/list?path=' + urllib.parse.quote(child),
                                      headers={'X-Board-Request':'1'}))
        assert fs_child['path'] == os.path.realpath(child)
        assert [item['name'] for item in fs_child['dirs']] == ['nested']
        request('/api/fs/list', headers={}, expected=403)
        outside = os.path.dirname(os.path.realpath(temp))
        request('/api/fs/list?path=' + urllib.parse.quote(outside),
                headers={'X-Board-Request':'1'}, expected=403)
        print('PASS: page, Host, Origin, mutation header, client whitelist, create/update persistence')
        print('PASS: server directory browser reads backend FS_ROOT and blocks outside paths')
        # The proxy is another temporary source copy; never edit the real remote-url.txt.
        with tempfile.TemporaryDirectory() as proxy_temp:
            proxy_root = pathlib.Path(proxy_temp)
            shutil.copy2(root/'server.py', proxy_root/'server.py')
            (proxy_root/'remote-url.txt').write_text(base, encoding='utf-8')
            proxy_port = port()
            proxy_base = 'http://127.0.0.1:%d' % proxy_port
            proxy_env = dict(env, TASK_BOARD_ISOLATED='0', TASK_BOARD_PORT=str(proxy_port),
                             TASK_BOARD_DATA_DIR=str(proxy_root/'unused-local-data'))
            proxy = subprocess.Popen([sys.executable, str(proxy_root/'server.py')], env=proxy_env,
                                     stdout=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen(proxy_base+'/api/health', timeout=.2).close()
                        break
                    except OSError:
                        time.sleep(.05)
                with urllib.request.urlopen(proxy_base+'/api/tasks/'+task['id']+'?include_logs=1') as response:
                    forwarded = json.load(response)
                assert forwarded['task']['note']=='persisted' and forwarded['logCount']>0
                progress_request = urllib.request.Request(proxy_base+'/api/tasks/'+task['id']+'/progress',
                    data=json.dumps({'text':'proxy result','status':'进行中','request_id':'proxy-retry'}).encode(),
                    headers={'X-Board-Request':'1','Content-Type':'application/json'}, method='POST')
                with urllib.request.urlopen(progress_request) as response:
                    assert json.load(response)['status']=='进行中'
                assert not (proxy_root/'unused-local-data'/'data.json').exists()
                process.terminate()
                process.wait(timeout=5)
                try:
                    urllib.request.urlopen(proxy_base+'/api/health', timeout=15)
                    raise AssertionError('unavailable remote must fail')
                except urllib.error.HTTPError as exc:
                    assert exc.code==502
                assert not (proxy_root/'unused-local-data'/'data.json').exists()
                print('PASS: new GET/progress routes proxy to isolated remote; remote failure never creates local data')
            finally:
                proxy.terminate()
                proxy.wait(timeout=5)
    finally:
        process.terminate()
        process.wait(timeout=5)
