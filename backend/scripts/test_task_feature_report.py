"""Feature-report API updates only an existing task's HTML attachment."""
import hashlib
import unittest
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.auth import router as auth_router
from app.api.checklist import router as checklist_router
from app.api.tasks import router as tasks_router
from app.core.enums import ProjectRole, TaskStatus
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.models import Project, ProjectMember, Task, User


class FeatureReportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.project = Project(name='报告项目', code='reports')
        self.db.add(self.project)
        self.users = {}
        password_hash = hash_password('test-password')
        for name in ('member', 'guest', 'outsider', 'admin'):
            user = User(username=name, name=name, password_hash=password_hash, is_platform_admin=name == 'admin')
            self.db.add(user)
            self.users[name] = user
        self.db.flush()
        for name, role in [('member', ProjectRole.member), ('guest', ProjectRole.guest)]:
            self.db.add(ProjectMember(user_id=self.users[name].id, project_id=self.project.id, role=role))
        self.task = Task(project_id=self.project.id, assigned_by=self.users['member'].id,
                         assigned_to=self.users['member'].id, assigned_date=date.today(), title='指定需求',
                         status=TaskStatus.ready_online, status_locked=True, feature_description='原功能说明',
                         description='保留备注')
        self.db.add(self.task)
        self.db.commit()
        app = FastAPI()
        app.include_router(auth_router)
        app.include_router(tasks_router)
        # Match production registration order: task details precede checklist routes.
        app.include_router(checklist_router)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.path = f'/api/tasks/{self.task.id}/feature-report'
        self.report = {'name': '功能报告.html', 'content': '<!doctype html><html><body>截图与说明</body></html>'}
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        self.addCleanup(self.client.close)

    def headers(self, username='member'):
        response = self.client.post('/api/auth/login', json={'username': username, 'password': 'test-password'})
        self.assertEqual(response.status_code, 200)
        return {'Authorization': 'Bearer ' + response.json()['data']['access_token']}

    def test_login_upload_download_and_repeat_preserve_task(self):
        headers = self.headers()
        lookup = self.client.get(f'/api/tasks/{self.task.id}', headers=headers).json()['data']
        self.assertEqual(lookup['id'], self.task.id)
        self.assertTrue(lookup['can_upload_feature_report'])
        result = self.client.put(self.path, headers=headers, json=self.report)
        self.assertEqual(result.status_code, 200, result.text)
        receipt = result.json()['data']
        expected = self.report['content'].encode()
        self.assertEqual(receipt['task_id'], self.task.id)
        self.assertEqual(receipt['sha256'], hashlib.sha256(expected).hexdigest())
        self.assertEqual(receipt['size_bytes'], len(expected))
        self.assertFalse(receipt['unchanged'])
        download = self.client.get(self.path, headers=headers)
        self.assertEqual(download.content, expected)
        self.assertTrue(download.headers['content-disposition'].startswith('attachment;'))
        self.assertEqual(download.headers['content-security-policy'], 'sandbox')
        again = self.client.put(self.path, headers=headers, json=self.report)
        self.assertTrue(again.json()['data']['unchanged'])
        self.db.expire_all()
        self.assertEqual(self.task.feature_html_name, '功能报告.html')
        self.assertEqual(self.task.status, TaskStatus.ready_online)
        self.assertTrue(self.task.status_locked)
        self.assertEqual(self.task.feature_description, '原功能说明')
        self.assertEqual(self.task.description, '保留备注')
        self.assertEqual(self.task.assigned_to, self.users['member'].id)
        self.assertEqual(self.db.query(Task).count(), 1)

    def test_existing_attachment_is_replaced_without_new_task(self):
        headers = self.headers()
        self.client.put(self.path, headers=headers, json=self.report)
        newer = {'name': '新版.html', 'content': '<main>新版说明</main>'}
        self.assertEqual(self.client.put(self.path, headers=headers, json=newer).status_code, 200)
        self.assertEqual(self.client.get(self.path, headers=headers).content, newer['content'].encode())
        self.assertEqual(self.db.query(Task).count(), 1)

    def test_task_lookup_does_not_shadow_checklist_summary(self):
        headers = self.headers()
        summary = self.client.get('/api/tasks/checklist-summary',
                                  params={'project_id': self.project.id}, headers=headers)
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()['data'], {})
        lookup = self.client.get(f'/api/tasks/{self.task.id}', headers=headers)
        self.assertEqual(lookup.status_code, 200, lookup.text)
        self.assertEqual(lookup.json()['data']['id'], self.task.id)

    def test_permissions_and_missing_tasks(self):
        self.assertIn(self.client.put(self.path, json=self.report).status_code, (401, 403))
        member_headers = self.headers('member')
        self.assertEqual(self.client.put(self.path, headers=member_headers, json=self.report).status_code, 200)
        for username in ('guest', 'outsider'):
            headers = self.headers(username)
            self.assertEqual(self.client.put(self.path, headers=headers, json=self.report).status_code, 403)
        guest_download = self.client.get(self.path, headers=self.headers('guest'))
        self.assertEqual(guest_download.status_code, 200)
        self.assertEqual(guest_download.content, self.report['content'].encode())
        lookup = self.client.get(f'/api/tasks/{self.task.id}', headers=self.headers('guest')).json()['data']
        self.assertFalse(lookup['can_upload_feature_report'])
        self.assertEqual(self.client.get(f'/api/tasks/{self.task.id}', headers=self.headers('outsider')).status_code, 403)
        self.assertEqual(self.client.put('/api/tasks/9999/feature-report', headers=self.headers(), json=self.report).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.headers()).status_code, 404)
        self.assertEqual(self.client.put(self.path, headers=self.headers('admin'), json=self.report).status_code, 200)

    def test_invalid_html_never_overwrites_attachment(self):
        headers = self.headers()
        self.client.put(self.path, headers=headers, json=self.report)
        for invalid in ({'name': '../x.html', 'content': '<html>hi</html>'},
                        {'name': 'x.txt', 'content': '<html>hi</html>'},
                        {'name': 'x.html', 'content': 'plain text'},
                        {'name': 'x.html', 'content': '<html>\0</html>'},
                        {'name': 'x.html', 'content': ''}):
            self.assertEqual(self.client.put(self.path, headers=headers, json=invalid).status_code, 422)
        self.assertEqual(self.client.get(self.path, headers=headers).content, self.report['content'].encode())

    def test_report_rejects_non_embedded_images_with_exact_sources(self):
        headers = self.headers()
        self.assertEqual(self.client.put(self.path, headers=headers, json=self.report).status_code, 200)
        invalid = {
            'name': '图片报告.html',
            'content': (
                '<html><body>'
                '<img src="screenshots/入口.png">'
                '<img src="/tmp/结果.png">'
                '</body></html>'
            ),
        }
        response = self.client.put(self.path, headers=headers, json=invalid)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn('第 1 张图片', response.text)
        self.assertIn('screenshots/入口.png', response.text)
        self.assertIn('第 2 张图片', response.text)
        self.assertIn('/tmp/结果.png', response.text)
        self.assertEqual(self.client.get(self.path, headers=headers).content, self.report['content'].encode())

        embedded = {
            'name': '图片报告.html',
            'content': '<html><body><img src="data:image/png;base64,iVBORw0KGgo="></body></html>',
        }
        self.assertEqual(self.client.put(self.path, headers=headers, json=embedded).status_code, 200)


if __name__ == '__main__':
    unittest.main()
