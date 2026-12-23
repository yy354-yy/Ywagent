import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from backend.core.api.v1 import message_attachments as api
from backend.shared.common.errors import ApiError


class Missing(Exception):
    code = 'NoSuchKey'


class Store:
    def __init__(self):
        self.objects = {}
        self.fail = False

    def get_bytes(self, key):
        if key not in self.objects:
            raise Missing()
        return self.objects[key]

    def put_bytes(self, key, data, *args):
        if self.fail and key.endswith('manifest.json'):
            raise OSError('private endpoint')
        self.objects[key] = data


class MessageAttachments(unittest.TestCase):
    path = '/api/v1/conversations/c/messages/m/attachments'
    files = [('files', ('排查.log', b'hello', 'text/plain')), ('files', ('b.txt', b'world', 'text/plain'))]

    def setUp(self):
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        self.db = engine.connect()
        self.addCleanup(self.db.close)
        sql = self.db.exec_driver_sql
        sql('CREATE TABLE session_state(session_id INTEGER,public_id TEXT,user_id INTEGER,dynamic_state_json TEXT)')
        sql('CREATE TABLE message(session_id INTEGER,public_id TEXT,role TEXT,content TEXT)')
        sql("INSERT INTO session_state VALUES (1,'c',42,'{}'), (2,'other',42,'{}')")
        sql("INSERT INTO message VALUES (1,'m','user',''), (1,'a','assistant',''),(2,'n','user','')")
        self.content('【附件：排查.log】\nhello\n\n【附件：b.txt】\nworld')
        self.store = Store()
        self.user = SimpleNamespace(user_id=42)
        app = FastAPI()
        app.include_router(api.router, prefix='/api/v1')
        app.dependency_overrides[api._chat] = lambda: self.user
        app.add_exception_handler(ApiError, lambda req, e: JSONResponse(e.envelope(), status_code=e.status_code))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        for mock in (patch.object(api, 'ArtifactStore', return_value=self.store),
                     patch.object(api, 'current_session', return_value=self),
                     patch.object(api, '_access', api._access.__wrapped__)):
            mock.start()
            self.addCleanup(mock.stop)

    def execute(self, stmt, params):
        # SQLite supports the JSON predicate, but not PostgreSQL's row lock.
        return self.db.execute(text(str(stmt).removesuffix(' FOR UPDATE OF m')), params)

    def content(self, value):
        self.db.exec_driver_sql("UPDATE message SET content=? WHERE public_id='m'",
                                ('问答\n<user_attachments>\n'+value+'\n</user_attachments>',))

    def test_order_download_and_no_overwrite(self):
        self.assertEqual(self.client.get(self.path).json(), {'data': []})
        expected = {'data': [{'index': 0, 'name': '排查.log', 'size': 5}, {'index': 1, 'name': 'b.txt', 'size': 5}]}
        for _ in range(2):
            self.assertEqual(self.client.post(self.path, files=self.files).json(), expected)
        self.assertEqual(self.client.get(self.path).json(), expected)
        self.assertEqual(len(self.store.objects), 3)
        changed = [self.files[0], ('files', ('b.txt', b'other', 'text/plain'))]
        self.assertEqual(self.client.post(self.path, files=changed).status_code, 409)
        self.assertEqual(self.client.get(self.path+'/1').content, b'world')
        first = self.client.get(self.path+'/0')
        self.assertIn('no-store', first.headers['Cache-Control'])
        self.assertIn('UTF-8', first.headers['Content-Disposition'])
        for index in ('-1','2'):
            self.assertEqual(self.client.get(self.path+'/'+index).status_code, 404)

    def test_authorization(self):
        self.assertEqual(self.client.post(self.path, files=self.files).status_code, 200)
        for path in (self.path.replace('/m/', '/a/'), self.path.replace('/m/', '/n/'), self.path.replace('/c/', '/other/')):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.user.user_id = 999
        self.assertEqual(self.client.get(self.path+'/0').status_code, 404)
        self.assertEqual(self.client.post(self.path, files=self.files).status_code, 404)
        self.user.user_id = 42
        self.db.exec_driver_sql('UPDATE session_state SET dynamic_state_json=?', ('{"deleted_at":"date"}',))
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertEqual(self.client.get(self.path+'/0').status_code, 404)

    def test_reject_before_write(self):
        for files in (self.files[::-1], self.files[:1], self.files*4,
                      [self.files[0], ('files', ('b.txt', b'', 'text/plain'))],
                      [self.files[0], ('files', ('b.txt', b'bad', 'image/png'))]):
            self.assertEqual(self.client.post(self.path, files=files).status_code, 422)
        self.content('【附件：../b.txt】\nx')
        self.assertEqual(self.client.post(self.path, files={'files': ('../b.txt',b'x','text/plain')}).status_code,422)
        self.assertFalse(self.store.objects)

    def test_scanned_pdf(self):
        self.content('【附件：扫描.pdf 第1页】（图片）\n\n【附件：扫描.pdf 第2页】（图片）\n\n【附件：扫描.pdf（说明）】\n说明')
        api._validate_names('x<user_attachments>\n【附件：扫描.pdf 第1页】（图片）\n</user_attachments>',
                            [SimpleNamespace(filename='扫描.pdf')])
        result = self.client.post(self.path, files={'files': ('扫描.pdf', b'%PDF-1.4', 'application/pdf')})
        self.assertEqual(result.json()['data'], [{'index':0,'name':'扫描.pdf','size':8}])

    def test_failed_commit_and_retry(self):
        self.store.fail = True
        result = self.client.post(self.path, files=self.files)
        self.assertEqual(result.status_code,503)
        self.assertNotIn('private endpoint', result.text)
        self.assertEqual(self.client.get(self.path).json(), {'data': []})
        self.store.fail = False
        self.assertEqual(self.client.post(self.path, files=self.files).status_code,200)
        self.assertEqual(self.client.get(self.path+'/0').content,b'hello')
