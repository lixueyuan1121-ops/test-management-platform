"""提测自动录入 / 管理员派单 / 持久通知重试；全部使用隔离库与模拟推推。"""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker

from app.api import stats, task_ingest, tasks
from app.core.config import settings
from app.core.enums import ProjectRole
from app.core.errors import register_exception_handlers
from app.core.security import create_access_token
from app.db import migrate
from app.db.session import Base, get_db
from app.models import Project, ProjectMember, Task, TaskAssignmentNotice, User
from app.services import notify, task_assignment


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine(f'sqlite:///{self.tmp.name}/test.db', connect_args={'check_same_thread': False})
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add_all([User(id=i, username=f'u{i}', name=f'用户{i}', password_hash='x', is_platform_admin=i == 1)
                        for i in range(1, 7)])
            db.add_all([Project(id=1, name='提测项目', code='test'), Project(id=2, name='另一项目', code='other')])
            db.add_all([ProjectMember(project_id=1, user_id=i, role=role)
                        for i, role in [(2, ProjectRole.admin), (3, ProjectRole.member), (4, ProjectRole.guest), (6, ProjectRole.member)]])
            db.commit()
        app = FastAPI()
        register_exception_handlers(app)
        for router in [task_ingest.router, tasks.router, stats.router]:
            app.include_router(router)
        def get_test_db():
            with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = get_test_db
        self.client = TestClient(app)
        self.headers = {'Authorization': f'Bearer {create_access_token("2")}'}
        self.patches = [patch.object(task_assignment, 'SessionLocal', self.sessions),
                        patch.object(task_assignment, 'send_tuitui_message', return_value=True),
                        patch.object(settings, 'TUITUI_TASK_ASSIGN_GROUP', '7652944526714832'),
                        patch.object(settings, 'TUITUI_ACCOUNT_MAP', {'u2': 'domain2', 'u3': 'domain3', 'u6': 'domain6'}),
                        patch.object(settings, 'PLATFORM_BASE_URL', 'https://platform.example'),
                        patch.object(notify, '_tuitui_send')]
        for p in self.patches:
            p.start()
        self.sender = task_assignment.send_tuitui_message
        self.payload = dict(project_id=1, source_message_id='7652944526719730123', title='提测：新增搜索',
                            description='来源群：开发群\n开发：张三\n原消息内容：搜索功能已部署到测试环境',
                            developer='张三', requirement_url='https://example.com/requirement', target_version='3.28')

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches):
            p.stop()
        self.engine.dispose()
        self.tmp.cleanup()

    def ingest(self, **overrides):
        response = self.client.post('/api/tasks/ingest', json={**self.payload, **overrides}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def update(self, tid, body, uid=2):
        return self.client.patch(f'/api/tasks/{tid}', json=body,
                                 headers={'Authorization': f'Bearer {create_access_token(str(uid))}'})

    def create_manual(self, **overrides):
        response = self.client.post('/api/tasks', headers=self.headers, json={
            'project_id': 1, 'title': '普通入口录入的提测任务',
            'assigned_date': date.today().isoformat(), **overrides,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def test_manual_task_assignment_notifies_without_ingest_marker(self):
        task = self.create_manual()
        self.assertFalse(task['is_ingested'])
        self.sender.assert_not_called()
        response = self.update(task['id'], {'assigned_to_ids': [3, 6]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['data']['assignment_notification_queued'])
        self.sender.assert_called_once()
        self.assertEqual(self.sender.call_args.args[1], '7652944526714832')
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain3', 'domain6'])
        for body in [{'assigned_to_ids': [3, 6]}, {'assigned_to_ids': [6, 3]},
                     {'assigned_to': 6, 'title': '补充标题'}, {'status': 'testing'}]:
            self.assertEqual(self.update(task['id'], body).status_code, 200)
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.update(task['id'], {'assigned_to_ids': [6]}).status_code, 200)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain6'])
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task['id']).assignment_revision, 2)
            self.assertTrue(all(n.sent_at for n in db.query(TaskAssignmentNotice).all()))

    def test_manual_create_with_owners_uses_one_persistent_notice(self):
        with patch.object(settings, 'NOTIFY_TASK_ASSIGN', False), \
                patch.object(notify, 'notify_task_assigned') as legacy:
            task = self.create_manual(assigned_to_ids=[2, 3])
        self.assertTrue(task['assignment_notification_queued'])
        self.sender.assert_called_once()
        legacy.assert_not_called()
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain2', 'domain3'])
        self.assertIn(f'任务编号：#{task["id"]}', self.sender.call_args.args[0])
        self.assertIn('测试负责人：用户2、用户3', self.sender.call_args.args[0])
        self.update(task['id'], {'assigned_to_ids': [2, 3]})
        task_assignment.dispatch_assignment_notices()
        self.assertEqual(self.sender.call_count, 1)

    def test_copy_with_owners_sends_no_assignment_notice(self):
        first = self.create_manual(assigned_to_ids=[2, 3])
        second = self.create_manual(assigned_to=6)
        self.sender.reset_mock()
        for sources in ([first], [first, second]):
            with self.subTest(count=len(sources)):
                body = dict(project_id=1, task_ids=[row['id'] for row in sources], request_id=str(uuid4()))
                response = self.client.post('/api/tasks/duplicate', headers=self.headers, json=body)
                self.assertEqual(response.status_code, 200, response.text)
                created = response.json()['data']['created_ids']
                self.assertEqual(len(created), len(sources))
                replay = self.client.post('/api/tasks/duplicate', headers=self.headers, json=body)
                self.assertEqual(replay.json()['data']['created_ids'], [])
                with self.sessions() as db:
                    for tid, source in zip(created, sources):
                        self.assertEqual(db.get(Task, tid).assigned_to_ids, source['assigned_to_ids'])
                    self.assertEqual(db.query(TaskAssignmentNotice).filter(TaskAssignmentNotice.task_id.in_(created)).count(), 0)
                task_assignment.dispatch_assignment_notices()
                self.sender.assert_not_called()

        response = self.update(created[0], {'assigned_to_ids': [6]})
        self.assertEqual(response.status_code, 200, response.text)
        self.sender.assert_called_once()
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain6'])

    def test_manual_failed_notice_retries_and_clear_cancels(self):
        self.sender.return_value = False
        task = self.create_manual(assigned_to=3)
        with self.sessions() as db:
            notice = db.query(TaskAssignmentNotice).one()
            self.assertEqual(notice.attempts, 1)
            self.assertIsNone(notice.sent_at)
            notice.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.sender.return_value = True
        task_assignment.dispatch_assignment_notices()
        self.assertEqual(self.sender.call_count, 2)
        self.sender.return_value = False
        self.assertEqual(self.update(task['id'], {'assigned_to': 6}).status_code, 200)
        self.assertEqual(self.update(task['id'], {'assigned_to': None}).status_code, 200)
        with self.sessions() as db:
            self.assertIsNone(db.get(Task, task['id']).assigned_to)
            latest = db.query(TaskAssignmentNotice).order_by(TaskAssignmentNotice.id.desc()).first()
            self.assertIsNotNone(latest.cancelled_at)
        task_assignment.dispatch_assignment_notices()
        self.assertEqual(self.sender.call_count, 3)

    def test_ingest_is_unassigned_idempotent_and_preserves_manual_edits(self):
        first = self.ingest()
        task = first['task']
        self.assertTrue(first['created'])
        self.assertIsNone(task['assigned_to'])
        self.assertEqual(task['status'], 'unassigned')
        self.assertEqual(task['description'], self.payload['description'])
        self.assertEqual(task['title'], self.payload['description'])
        self.assertEqual(task['source_message_id'], self.payload['source_message_id'])
        self.sender.assert_not_called()
        result = self.update(task['id'], {'title': '管理员修订', 'assigned_to': 3})
        self.assertEqual(result.status_code, 200, result.text)
        retry = self.ingest()
        self.assertFalse(retry['created'])
        self.assertEqual(retry['task']['title'], '管理员修订')
        self.assertEqual(retry['task']['assigned_to'], 3)
        self.assertEqual(self.sender.call_count, 1)
        self.assertTrue(self.ingest(source_message_id='different-message')['created'])

    def test_deleted_ingest_stays_deleted_after_next_day_replay(self):
        task = self.ingest(assigned_date='2026-12-02')['task']
        self.assertEqual(self.client.delete(f"/api/tasks/{task['id']}", headers=self.headers).status_code, 200)
        for day in ('2026-12-03', '2026-12-04'):
            self.assertEqual(self.ingest(assigned_date=day), {'created': False, 'deleted': True, 'task': None})
            rows = self.client.get('/api/tasks', params={'project_id': 1, 'date': day}, headers=self.headers)
            self.assertEqual(rows.json()['data'], [])
        self.assertTrue(self.ingest(source_message_id='new-same-title')['created'])

    def test_deleting_a_preexisting_ingest_without_receipt(self):
        from app.models.task import TaskSourceReceipt
        task = self.ingest()['task']
        with self.sessions() as db:
            db.query(TaskSourceReceipt).delete()
            db.commit()
        self.assertEqual(self.client.delete(f"/api/tasks/{task['id']}", headers=self.headers).status_code, 200)
        self.assertTrue(self.ingest()['deleted'])

    def test_concurrent_replays_create_one_task(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.ingest(), range(3)))
        self.assertEqual(sum(r['created'] for r in results), 1)
        self.assertEqual(len({r['task']['id'] for r in results}), 1)

    def test_deleted_message_key_is_scoped_to_project(self):
        task = self.ingest()['task']
        self.client.delete(f"/api/tasks/{task['id']}", headers=self.headers)
        response = self.client.post('/api/tasks/ingest', json={**self.payload, 'project_id': 2},
                                    headers={'Authorization': f'Bearer {create_access_token("1")}'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['data']['created'])

    def test_concurrent_copy_retries_create_one_copy(self):
        self.create_manual(assigned_date='2026-12-02', assigned_to=3)
        def copy(_):
            response = self.client.post('/api/tasks/copy', params={'project_id': 1, 'target_date': '2026-12-03'},
                                        headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['data']['copied']
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sum(pool.map(copy, range(3))), 1)

    def test_copy_retry_preserves_deletion_and_allows_new_same_title_source(self):
        first = self.create_manual(assigned_date='2026-12-02', assigned_to=3)
        params = {'project_id': 1, 'target_date': '2026-12-03'}
        def copy():
            return self.client.post('/api/tasks/copy', params=params, headers=self.headers).json()['data']['copied']
        self.assertEqual(copy(), 1)
        self.assertEqual(copy(), 0)
        with self.sessions() as db:
            copied_id = db.query(Task.id).filter(Task.id != first['id']).scalar()
        self.assertEqual(self.client.delete(f'/api/tasks/{copied_id}', headers=self.headers).status_code, 200)
        self.assertEqual(copy(), 0)
        self.create_manual(assigned_date='2026-12-02', assigned_to=3)
        self.assertEqual(copy(), 1)

    def test_assignment_sends_once_to_dedicated_group(self):
        tid = self.ingest()['task']['id']
        response = self.update(tid, {'assigned_to': 3, 'status': 'unassigned'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['status'], 'pending')
        self.assertTrue(response.json()['data']['assignment_notification_queued'])
        self.assertEqual(self.sender.call_count, 1)
        content, group = self.sender.call_args.args
        self.assertEqual(group, '7652944526714832')
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain3'])
        for fragment in ['【测试任务派单】', '用户3', '张三', self.payload['description'],
                         f'https://platform.example/tasks?project_id=1&task_id={tid}']:
            self.assertIn(fragment, content)
        for body in [{'assigned_to': 3}, {'progress_note': '补充信息'}, {'status': 'testing'}]:
            self.assertEqual(self.update(tid, body).status_code, 200)
        task_assignment.dispatch_assignment_notices()
        self.assertEqual(self.sender.call_count, 1)
        self.update(tid, {'assigned_to': 6})
        self.assertEqual(self.sender.call_count, 2)

    def test_ingest_auth_and_no_automatic_assignment(self):
        self.assertEqual(self.client.post('/api/tasks/ingest', json=self.payload).status_code, 401)
        for uid in (3, 4, 5):
            response = self.client.post('/api/tasks/ingest', json=self.payload,
                                        headers={'Authorization': f'Bearer {create_access_token(str(uid))}'})
            self.assertEqual(response.status_code, 403)
        with patch.object(settings, 'TASK_INGEST_TOKEN', 'test-token'), patch.object(settings, 'TASK_INGEST_USER_ID', 2):
            response = self.client.post('/api/tasks/ingest', json=self.payload, headers={'X-Task-Ingest-Token': 'test-token'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.client.post('/api/tasks/ingest', json={**self.payload, 'project_id': 2},
                                              headers={'X-Task-Ingest-Token': 'test-token'}).status_code, 403)
            self.assertEqual(self.client.patch(f'/api/tasks/{response.json()["data"]["task"]["id"]}', json={'assigned_to': 3},
                                               headers={'X-Task-Ingest-Token': 'test-token'}).status_code, 403)
        for extra in [{'assigned_to': 3}, {'status': 'testing'}, {'source_group_id': 'wrong'},
                      {'source_message_id': 7652944526719730123}, {'title': '  '}, {'requirement_url': 'javascript:alert(1)'}]:
            self.assertEqual(self.client.post('/api/tasks/ingest', json={**self.payload, **extra}, headers=self.headers).status_code, 422)

    def test_full_description_survives_ingest_list_and_edit(self):
        content = '第一行\n' + '🙂' * 19996
        task = self.ingest(description=content)['task']
        self.assertEqual(task['title'], content)
        self.assertEqual(task['description'], content)
        listed = self.client.get('/api/tasks?project_id=1', headers=self.headers).json()['data']
        self.assertEqual(next(t for t in listed if t['id'] == task['id'])['title'], content)
        response = self.update(task['id'], {'title': content, 'progress_note': '保留原文'})
        self.assertEqual(response.status_code, 200, response.text)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task['id']).title, content)
        self.sender.assert_not_called()

    def test_manual_create_accepts_long_title_without_overriding_it(self):
        content = '功能说明\n' + '中文🙂' * 400
        task = self.create_manual(title=content, description='补充任务说明')
        self.assertEqual(task['title'], content)
        self.assertEqual(task['description'], '补充任务说明')
        for body in ({'title': '字' * 20001}, {'title': ''}):
            self.assertEqual(self.update(task['id'], body).status_code, 422)
        self.assertEqual(self.client.post('/api/tasks', headers=self.headers, json={
            'project_id': 1, 'title': '字' * 20001, 'assigned_date': date.today().isoformat(),
        }).status_code, 422)
        self.assertEqual(self.client.post('/api/tasks/ingest', headers=self.headers, json={
            **self.payload, 'description': '字' * 20001,
        }).status_code, 422)

    def test_mysql_text_capacity_expands_without_rewriting_rows(self):
        from sqlalchemy import String, Text
        from sqlalchemy.dialects.mysql import MEDIUMTEXT, LONGTEXT, dialect
        fake_engine = MagicMock()
        fake_engine.dialect.name = 'mysql'
        columns = [dict(name='title', type=String(255), nullable=False),
                   dict(name='description', type=Text(), nullable=True)]
        with patch.object(migrate, 'engine', fake_engine), patch.object(migrate, 'inspect') as inspector:
            inspector.return_value.get_columns.return_value = columns
            migrate.ensure_task_text_capacity()
            executed = fake_engine.begin.return_value.__enter__.return_value.execute.call_args_list
            self.assertEqual([str(c.args[0]) for c in executed], [
                'ALTER TABLE task MODIFY COLUMN title MEDIUMTEXT NOT NULL',
                'ALTER TABLE task MODIFY COLUMN description MEDIUMTEXT NULL',
            ])
            columns[0]['type'], columns[1]['type'] = MEDIUMTEXT(), LONGTEXT()
            fake_engine.reset_mock()
            migrate.ensure_task_text_capacity()
            fake_engine.begin.assert_not_called()
        for name in ('title', 'description'):
            self.assertEqual(Task.__table__.c[name].type.compile(dialect=dialect()), 'MEDIUMTEXT')

    def test_ingest_retry_assignment_and_transfer_history(self):
        tid = self.ingest()['task']['id']
        self.assertEqual(self.ingest()['task']['id'], tid)
        self.assertEqual(self.update(tid, {'assigned_to': 3}).status_code, 200)
        self.assertEqual(self.update(tid, {'assigned_to': 2}).status_code, 200)
        self.assertEqual(self.update(tid, {'assigned_to_ids': []}).status_code, 200)
        history = self.client.get(f'/api/tasks/{tid}', headers=self.headers).json()['data']['history']
        self.assertEqual([e['to_status'] for e in history], ['unassigned','pending',None,'unassigned'])
        self.assertEqual(history[0]['source'], 'ingest')
        self.assertEqual(history[1]['from_status'], 'unassigned')
        self.assertEqual(history[1]['to_owners'], '用户3')
        self.assertEqual(history[2]['from_owners'], '用户3')
        self.assertEqual(history[2]['to_owners'], '用户2')
        self.assertIsNone(history[3]['to_owners'])

    def test_only_admin_may_assign_and_only_valid_project_members(self):
        tid = self.ingest()['task']['id']
        self.assertEqual(self.update(tid, {'assigned_to': 3}, uid=3).status_code, 403)
        self.assertEqual(self.update(tid, {'progress_note': '信息补充'}, uid=3).status_code, 200)
        for uid in (4, 5, 999):
            self.assertEqual(self.update(tid, {'assigned_to': uid}).status_code, 404 if uid == 999 else 400)
        self.sender.assert_not_called()
        self.assertEqual(self.update(tid, {'assigned_to': 2}).status_code, 200)
        self.assertEqual(self.sender.call_count, 1)  # 管理员给自己派单也通知

    def test_multi_owner_selection_notifies_once_and_rejects_member_changes(self):
        tid = self.ingest()['task']['id']
        response = self.update(tid, {'assigned_to_ids': [3, 6]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['assigned_to_ids'], [3, 6])
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn('测试负责人：用户3、用户6', self.sender.call_args.args[0])
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain3', 'domain6'])
        for body in [{'assigned_to_ids': [3, 6]}, {'assigned_to_ids': [6, 3]}, {'assigned_to': 6, 'title': '旧表单更新'}]:
            self.assertEqual(self.update(tid, body).status_code, 200)
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.update(tid, {'assigned_to_ids': [3]}, uid=3).status_code, 403)
        self.assertEqual(self.update(tid, {'assigned_to_ids': [3, 4]}).status_code, 400)
        self.assertEqual(self.update(tid, {'assigned_to_ids': []}).status_code, 200)
        self.assertEqual(self.sender.call_count, 1)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, tid).assigned_to_ids, [])

    def test_failed_delivery_is_persistent_and_retried(self):
        self.sender.return_value = False
        tid = self.ingest()['task']['id']
        self.assertEqual(self.update(tid, {'assigned_to': 3}).status_code, 200)
        with self.sessions() as db:
            notice = db.query(TaskAssignmentNotice).one()
            self.assertIsNone(notice.sent_at)
            self.assertEqual(notice.attempts, 1)
            self.assertTrue(notice.last_error)
            notice.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.sender.return_value = True
        task_assignment.dispatch_assignment_notices()
        task_assignment.dispatch_assignment_notices()
        self.assertEqual(self.sender.call_count, 2)
        self.assertTrue(all(call.kwargs['at_accounts'] == ['domain3'] for call in self.sender.call_args_list))
        with self.sessions() as db:
            self.assertIsNotNone(db.query(TaskAssignmentNotice).one().sent_at)

    def test_missing_owner_mapping_waits_then_retries_with_all_mentions(self):
        tid = self.ingest()['task']['id']
        with patch.object(settings, 'TUITUI_ACCOUNT_MAP', {'u3': 'domain3'}):
            self.assertEqual(self.update(tid, {'assigned_to_ids': [3, 6]}).status_code, 200)
        self.sender.assert_not_called()
        with self.sessions() as db:
            notice = db.query(TaskAssignmentNotice).one()
            self.assertIsNone(notice.sent_at)
            self.assertIn('#6', notice.last_error)
            notice.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        task_assignment.dispatch_assignment_notices()
        self.sender.assert_called_once()
        self.assertEqual(self.sender.call_args.kwargs['at_accounts'], ['domain3', 'domain6'])

    def test_invalid_or_all_member_mentions_are_not_sent(self):
        for account in ['', '@用户3', 'all', 'domain3,domain6']:
            with self.subTest(account=account), patch.object(settings, 'TUITUI_ACCOUNT_MAP', {'u3': account}):
                tid = self.ingest(source_message_id='invalid-' + account)['task']['id']
                self.assertEqual(self.update(tid, {'assigned_to': 3}).status_code, 200)
        self.sender.assert_not_called()

    def test_transport_uses_native_at_field_and_keeps_plain_messages_compatible(self):
        response = Mock(status_code=200)
        response.json.return_value = {'errcode': 0}
        with patch.object(settings, 'TUITUI_BOT_APPID', 'test'), patch.object(settings, 'TUITUI_BOT_SECRET', 'secret'), \
                patch.object(notify.requests, 'post', return_value=response) as post:
            self.assertTrue(notify.send_tuitui_message('派单', '7652944526714832', at_accounts=['domain3', 'domain6', 'domain3']))
            self.assertEqual(post.call_args.kwargs['json'], {
                'togroups': ['7652944526714832'], 'msgtype': 'text',
                'text': {'content': '派单'}, 'at': ['domain3', 'domain6'],
            })
            self.assertTrue(notify.send_tuitui_message('普通通知', '7652944526714832'))
            self.assertNotIn('at', post.call_args.kwargs['json'])

    def test_old_pending_notice_cancelled_on_reassignment_or_clear(self):
        self.sender.return_value = False
        tid = self.ingest()['task']['id']
        self.update(tid, {'assigned_to': 3})
        self.update(tid, {'assigned_to': 6})
        self.update(tid, {'assigned_to': None})
        with self.sessions() as db:
            self.assertTrue(all(n.cancelled_at for n in db.query(TaskAssignmentNotice).all()))
            self.assertIsNone(db.get(Task, tid).assigned_to)
        self.assertEqual(self.sender.call_count, 2)

    def test_unassigned_tasks_excluded_from_personal_work_and_copy(self):
        self.ingest()
        response = self.client.get('/api/stats/daily', params={'project_id': 1, 'date': date.today().isoformat()}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['should_submit'], 0)
        response = self.client.get('/api/stats/workload', params={'project_id': 1, 'from': '2000-01-01', 'to': '2100-01-01'}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['total_tasks'], 0)
        self.ingest(source_message_id='yesterday', assigned_date=(date.today() - timedelta(days=1)).isoformat())
        response = self.client.post('/api/tasks/copy', params={'project_id': 1, 'target_date': date.today().isoformat()}, headers=self.headers)
        self.assertEqual(response.json()['data']['copied'], 0)

    def test_transport_requires_explicit_success_ack(self):
        with patch.object(settings, 'TUITUI_BOT_APPID', 'test'), patch.object(settings, 'TUITUI_BOT_SECRET', 'secret'):
            for value, expected in [({'errcode': 0}, True), ({'errcode': '0'}, True), ({'errcode': 1}, False), ({}, False), ([], False)]:
                response = Mock(status_code=200)
                response.json.return_value = value
                with patch.object(notify.requests, 'post', return_value=response):
                    self.assertEqual(notify.send_tuitui_message('测试', '7652944526714832'), expected)


class MigrationTests(unittest.TestCase):
    def test_sqlite_nullable_migration_preserves_related_rows_and_indexes(self):
        engine = create_engine('sqlite://')
        @event.listens_for(engine, 'connect')
        def enable_fk(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
        with engine.begin() as c:
            c.exec_driver_sql('CREATE TABLE user (id INTEGER PRIMARY KEY)')
            c.exec_driver_sql('INSERT INTO user VALUES (1)')
            c.exec_driver_sql('CREATE TABLE task (id INTEGER PRIMARY KEY, assigned_to INTEGER NOT NULL REFERENCES user(id), title TEXT)')
            c.exec_driver_sql('CREATE INDEX legacy_task_title ON task(title)')
            c.exec_driver_sql("INSERT INTO task VALUES (7,1,'历史任务')")
            c.exec_driver_sql('CREATE TABLE report (id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES task(id) ON DELETE CASCADE)')
            c.exec_driver_sql('INSERT INTO report VALUES (9,7)')
        with patch.object(migrate, 'engine', engine):
            migrate.ensure_task_columns()
            migrate.ensure_task_columns()
        with engine.begin() as c:
            self.assertEqual(c.execute(text('SELECT title FROM task WHERE id=7')).scalar(), '历史任务')
            self.assertEqual(c.execute(text('SELECT task_id FROM report')).scalar(), 7)
            self.assertEqual(c.exec_driver_sql('PRAGMA foreign_keys').scalar(), 1)
            self.assertEqual(c.exec_driver_sql('PRAGMA foreign_key_check').all(), [])
            c.exec_driver_sql("INSERT INTO task (id,assigned_to,title) VALUES (8,NULL,'待分配')")
        self.assertIn('legacy_task_title', {i['name'] for i in inspect(engine).get_indexes('task')})
        engine.dispose()


if __name__ == '__main__':
    unittest.main()
