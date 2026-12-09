import io
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import ai_eval
from app.core.deps import get_current_user
from app.core.enums import ProjectRole
from app.core.errors import register_exception_handlers
from app.db.session import Base, get_db
from app.models import EvalQuery, Project, ProjectMember, User
from app.services import eval_case_export


class ExportTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        root_patch = patch.object(ai_eval, '_INPUT_ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)
        self.db.add_all([User(id=1, username='owner', name='管理员', password_hash='x', is_platform_admin=True),
                         User(id=2, username='guest', name='访客', password_hash='x'),
                         User(id=3, username='outside', name='其他人', password_hash='x'),
                         Project(id=1, name='演示项目', code='demo'), Project(id=2, name='其他项目', code='other'),
                         ProjectMember(project_id=1, user_id=2, role=ProjectRole.guest)])
        self.db.commit()
        self.user_id = 1
        app = FastAPI()
        app.include_router(ai_eval.router)
        register_exception_handlers(app)
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: self.db.get(User, self.user_id)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def case(self, id, **fields):
        self.db.add(EvalQuery(id=id, project_id=fields.pop('project_id', 1), title=f'用例{id}', prompt=f'提问{id}', **fields))
        self.db.commit()

    def export(self, ids):
        return self.client.post('/api/ai/eval-queries/export', json={'query_ids': ids, 'project_id': 1})

    def test_mixed_selection_preserves_actual_uploaded_bytes_and_relative_paths(self):
        files = []
        for content in [b'\x00PDF-data\xff', b'another file']:
            response = self.client.post('/api/ai/eval-queries/import-attachment?project_id=1',
                                        files={'file': ('资料.pdf', content)})
            self.assertEqual(response.status_code, 200, response.text)
            files.append(response.json()['data'])
        self.case(1, attachments=json.dumps(files), conversation_group='g', turn_index=0)
        self.case(2, conversation_group='g', turn_index=1, expected='延续第一轮')
        self.case(3, attachments=json.dumps([{'name': 'missing', 'url': 'invalid'}]))
        self.user_id = 2
        response = self.export([2, 1, 1])
        self.assertEqual(response.status_code, 200, response.text if response.status_code != 200 else '')
        self.assertEqual(response.headers['content-type'], 'application/zip')
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            md = archive.read('对话测评用例.md').decode()
            paths = re.findall(r'"path": "([^"]+)"', md)
            self.assertEqual(set(archive.namelist()), set(paths + ['对话测评用例.md']))
            self.assertEqual([archive.read(path) for path in paths], [b'\x00PDF-data\xff', b'another file'])
            self.assertLess(md.index('## 用例 1'), md.index('## 用例 2'))
            self.assertIn('延续第一轮', md)
            self.assertNotIn('提问3', md)
            self.assertNotIn(files[0]['url'], md)
        plain = self.export([2])
        self.assertTrue(plain.headers['content-type'].startswith('text/markdown'))
        self.assertIn('提问2', plain.text)
        self.assertNotIn('提问1', plain.text)
        for entry in self.root.rglob('*.bin'):
            entry.unlink()
        missing = self.export([1, 2])
        self.assertEqual(missing.status_code, 422)
        self.assertIn('资料.pdf', missing.json()['msg'])

    def test_only_authorized_selected_cases_and_files(self):
        self.case(1)
        self.case(2, project_id=2)
        self.case(3, attachments=json.dumps([{'name': 'ref', 'url': 'http://testserver/uploads/eval_inputs/2/' + 'a'*48 + '.bin'}]))
        self.user_id = 2
        self.assertEqual(self.export([1, 2]).status_code, 404)
        self.assertEqual(self.export([1, 99]).status_code, 404)
        self.assertEqual(self.export([3]).status_code, 422)
        self.user_id = 3
        self.assertEqual(self.export([1]).status_code, 403)

    def test_external_and_token_files_with_unsafe_filenames(self):
        self.case(1, attachments=json.dumps([{'name': '../../资料.bin', 'url': 'https://example.org/input'},
                                             {'name': 'CON', 'file_token': 'media123'}]))
        with (patch.object(eval_case_export, '_remote', side_effect=[io.BytesIO(b'web'), io.BytesIO(b'feishu')]) as fetch,
              patch.object(eval_case_export.feishu, 'is_configured', return_value=True),
              patch.object(eval_case_export.feishu, '_get_token', return_value='test')):
            response = self.export([1])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(fetch.call_args_list[0].args, ('https://example.org/input',))
        self.assertTrue(fetch.call_args_list[1].args[0].endswith('/media123/download'))
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(archive.read('attachments/1/1/资料.bin'), b'web')
            self.assertEqual(archive.read('attachments/1/2/_CON'), b'feishu')


if __name__ == '__main__':
    unittest.main()
