"""任务台账：旧数据、字段取值、筛选日报快照、发版幂等与权限回归。
运行：cd backend && .venv/bin/python -m scripts.test_task_ledger
"""
import base64
import hashlib
import json
import unittest
import tempfile
from pathlib import Path
from datetime import date, datetime, timedelta
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import task_ledger, tasks, release, checklist
from app.models.task_digest import TaskDigestPublication
from app.core.deps import get_current_user
from app.core.enums import TaskStatus, ProjectRole
from app.core.errors import register_exception_handlers
from app.db import migrate
from app.db.session import Base, get_db
from app.models import AiJob, User, Project, ProjectMember, Task, DailyReport, TaskDigest, ReleaseRecord, ChecklistItem


class LedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from scripts.test_task_daily_report_skill import install_test_skill
        cls.skill_temp = tempfile.TemporaryDirectory()
        cls.skill_dir, _, _ = install_test_skill(cls.skill_temp.name)
        cls.skill_patch = patch('app.services.task_digest_skill.get_skill_dir', return_value=cls.skill_dir)
        cls.skill_patch.start()
        from scripts.test_task_daily_report_skill import SummaryEngine
        cls.engine_patch = patch('app.services.generators.get_provider', return_value=SummaryEngine())
        cls.engine_patch.start()
        cls.deploy_patch = patch('app.services.report_publishing.publish_html', side_effect=lambda html, fallback=None, **kwargs: {'url':fallback,'hosting':'platform'})
        cls.deploy_patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.skill_patch.stop()
        cls.engine_patch.stop()
        cls.deploy_patch.stop()
        cls.skill_temp.cleanup()

    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([User(id=1, username='admin', name='平台负责人', password_hash='x', is_platform_admin=True),
                         User(id=2, username='member', name='平台成员', password_hash='x'),
                         User(id=3, username='guest', name='访客', password_hash='x'),
                         User(id=4, username='outsider', name='其他人', password_hash='x'),
                         Project(id=1, name='台账项目', code='ledger'), Project(id=2, name='其他项目', code='other'),
                         ProjectMember(project_id=1, user_id=2, role=ProjectRole.member),
                         ProjectMember(project_id=1, user_id=3, role=ProjectRole.guest)])
        self.db.commit()
        self.user_id = 1
        app = FastAPI()
        register_exception_handlers(app)
        for router in (checklist.router, tasks.router, task_ledger.router, task_ledger.public_router, release.router):
            app.include_router(router)
        def db_dep():
            try:
                yield self.db
            finally:
                self.db.rollback()
        app.dependency_overrides[get_db] = db_dep
        app.dependency_overrides[get_current_user] = lambda: self.db.get(User, self.user_id)
        self.client = TestClient(app)
        # 台账测试只写隔离库；通知发送由 test_task_ingest 覆盖。
        self.notice_patch = patch('app.services.task_assignment.dispatch_assignment_notices')
        self.notice_patch.start()
        self.addCleanup(self.notice_patch.stop)
        self.today = date.today().isoformat()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def task(self, **kw):
        payload = dict(project_id=1, title='原任务', assigned_to=1, assigned_date=self.today)
        payload.update(kw)
        response = self.client.post('/api/tasks', json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def generate(self, payload):
        from app.services import ai_jobs
        response = self.client.post('/api/task-ledger/digests/generate', json=payload)
        self.assertEqual(response.status_code,200,response.text)
        queued = response.json()['data']
        job = self.db.get(AiJob, queued['job_id'])
        self.assertEqual(job.kind, 'task_digest')
        self.assertEqual(self.client.get(f"/api/task-ledger/digests/generations/{queued['generation_id']}").status_code,409)
        job.status = 'running'; self.db.commit()
        ai_jobs.run_job(sessionmaker(bind=self.engine),job.id)
        self.db.expire_all()
        result = self.client.get(f"/api/task-ledger/digests/generations/{queued['generation_id']}")
        self.assertEqual(result.status_code,200,result.text)
        return result.json()['data']

    def test_published_html_keeps_snapshot_requires_project_access_and_preserves_history(self):
        task = self.task(title='筛选内任务', status='testing')
        outside = self.task(title='筛选外任务', status='online')
        self.client.patch(f"/api/tasks/{task['id']}", json={'status':'testing'})
        selection = dict(project_id=1, task_ids=[task['id']], report_date=self.today)
        generated = self.generate(selection)
        draft = dict(selection, title=generated['title'], content=generated['content'] + '\n人工补充')
        result = self.client.post('/api/task-ledger/digests/publish', json=draft)
        self.assertEqual(result.status_code, 200, result.text)
        saved = result.json()['data']
        url = '/api/task-ledger/digests/shared/' + self.db.query(TaskDigestPublication).one().code
        html = self.client.get(url).json()['data']['html']
        self.assertIn('筛选内任务', html); self.assertNotIn('筛选外任务', html)
        self.assertIn('人工补充', html); self.assertIn('平台负责人（测试中 1 项，待跟进 0 项，共 1 项）', html)
        self.assertNotIn('测试中</h2>',html)
        again = self.client.post('/api/task-ledger/digests/publish', json=saved).json()['data']
        self.assertEqual(again['share_path'], saved['share_path'])
        equivalent = dict(saved, content=saved['content'].replace('**' + saved['title'] + '**', '**另一条测试日报**', 1))
        equivalent_result = self.client.post('/api/task-ledger/digests/publish', json=equivalent).json()['data']
        self.assertIsNone(equivalent_result['share_path'])
        self.assertEqual(equivalent_result['share_link_type'], 'pending')
        self.user_id = 4
        self.assertEqual(self.client.get(url).status_code, 403)
        self.user_id = 3
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post('/api/task-ledger/digests/publish', json=saved).status_code, 403)
        self.user_id = 2
        self.assertEqual(self.client.post('/api/task-ledger/digests/publish', json=saved).status_code, 404)
        self.user_id = 1
        self.db.delete(self.db.get(Task, task['id'])); self.db.commit()
        edited = dict(saved, content=saved['content'] + '\n新的补充说明')
        saved_edit = self.client.post('/api/task-ledger/digests', json=edited).json()['data']
        self.assertIsNone(saved_edit['share_path'])
        revised = self.client.post('/api/task-ledger/digests/publish', json=edited).json()['data']
        self.assertIsNone(revised['share_path'])
        self.assertGreater(self.db.query(TaskDigestPublication).count(), 1)
        self.assertEqual(self.client.get(url).json()['data']['html'], html)
        self.assertEqual(self.client.get('/api/task-ledger/digests', params={'project_id':1}).json()['data'][0]['share_path'], revised['share_path'])
        # Remove the test identity override: unauthenticated readers must be rejected.
        del self.client.app.dependency_overrides[get_current_user]
        self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_release_copy_uses_publication_sources_once_and_preserves_each_item(self):
        from app.services import ai_jobs, task_release_copy as copy
        from app.models import RequirementAnalysis, AiTask, TestCase as Case
        title = '账单按月份导出'
        task = self.task(title=title, target_version='1.0', feature_description='在账单页导出')
        key = task['id']
        row = self.db.get(Task, key)
        row.feature_html_name = '操作.html'
        row.feature_html = b'<html><head><style>hidden-style</style></head><body>Click Export<img src="unused"/></body></html>'
        self.db.add(RequirementAnalysis(project_id=1, task_id=key, created_by=1, source_text='导出当前所选月份',
            source_hash='unit-test', provider='claude'))
        job = AiTask(project_id=1, task_id=key, user_id=1)
        self.db.add(job)
        self.db.flush()
        self.db.add(Case(project_id=1, task_id=key, ai_task_id=job.id, title='导出步骤', steps='选择月份，再点导出',
                         expected='文件仅含所选月份', review_status='adopted'))
        self.db.commit()
        content = """## 1.0 版本更新说明
### 更新内容
1. **账单按月份导出**
   一次导出一个月。
### 遗留问题
2. **导出期间不能关闭窗口**
## 2.0 测试日报
1. **试验中功能**
"""
        draft = dict(project_id=1, task_ids=[key], report_date=self.today, title='产品 1.0 版本更新说明', content=content)
        # Emulate a historical publication that predates prepared release editions.
        with patch.object(copy, 'release_items', return_value=[]):
            saved = self.client.post('/api/task-ledger/digests/publish', json=draft).json()['data']
        url = '/api/task-ledger/digests/shared/' + saved['project_html_path'].split('/')[-1] + '/release-copy'
        self.user_id = 4
        self.assertEqual(self.client.post(url).status_code, 403)
        self.user_id = 3
        first = self.client.post(url).json()['data']
        self.assertEqual(first, self.client.post(url).json()['data'])
        captured = []
        def rewrite(items, engine):
            captured.extend(items)
            return {1: '在账单页选好月份再导出，文件里就只有这个月的账单。', 2: '请等导出完成再关闭窗口。'}
        with patch.object(copy, 'rewrite', side_effect=rewrite):
            ai_jobs.run_job(sessionmaker(bind=self.engine), first['job_id'])
        self.db.expire_all()
        result = self.client.post(url).json()['data']
        self.assertEqual(result['body'].splitlines(), ['1. 账单按月份导出', '   在账单页选好月份再导出，文件里就只有这个月的账单。',
                                                      '', '遗留问题', '2. 导出期间不能关闭窗口', '   请等导出完成再关闭窗口。'])
        self.assertEqual([item['title'] for item in captured], [title, '导出期间不能关闭窗口'])
        ref = captured[0]['reference']
        self.assertEqual(ref['requirement'], '导出当前所选月份')
        self.assertEqual(ref['manual'], 'Click Export')
        self.assertEqual(ref['steps'][0]['actions'], '选择月份，再点导出')
        self.assertNotIn('reference', captured[1])
        self.assertEqual(self.db.get(TaskDigest, saved['id']).content, content)
        self.assertEqual(self.db.query(AiJob).filter_by(kind='task_release_copy').count(), 1)

        from app.models.task_digest import TaskDigestReleaseCopy
        cached = self.db.query(TaskDigestReleaseCopy).one()
        cached.body = '1. 在账单页选好月份再导出，文件里就只有这个月的账单。\n遗留问题\n2. 请等导出完成再关闭窗口。'
        self.db.commit()
        self.assertEqual(self.client.post(url).json()['data'], result)

    def test_publish_prepares_details_and_compact_highlights_once_for_the_exact_draft(self):
        from app.services import ai_jobs, task_release_edition as edition
        from app.models.task_digest import TaskDigestReleaseCopy
        key = self.task()['id']
        content = '## 1.0 版本更新说明\n### 更新内容\n07、**搜索任务**\n   原始说明\n   标签：优化\n12. **导出账单**\n   - 子项保留'
        draft = dict(project_id=1, task_ids=[key], report_date=self.today, title='版本更新说明', content=content)
        path = '/api/task-ledger/digests/publish'
        queue = self.client.post(path + '?defer_release=true', json=draft).json()['data']
        draft['id'] = queue['id']
        self.assertEqual(self.client.post(path + '?defer_release=true', json=draft).json()['data']['job_id'], queue['job_id'])
        highlights = '• 输入关键词即可找到以前的任务。\n• 账单可以按月份导出。'
        texts = {1: '输入关键词找回任务。', 2: '选择一个月份后就能导出账单。'}
        with patch.object(edition, 'rewrite', return_value=texts) as rewrite, patch.object(edition, 'make_highlights', return_value=highlights):
            ai_jobs.run_job(sessionmaker(bind=self.engine), queue['job_id'])
            final = self.client.post(path, params={'prepared_hash': queue['source_sha256']}, json=draft).json()['data']
            again = self.client.post(path + '?defer_release=true', json=draft).json()['data']
        self.assertEqual(final['release_highlights'], highlights)
        self.assertEqual(again['project_html_path'], final['project_html_path'])
        rewrite.assert_called_once()
        pub = self.db.query(TaskDigestPublication).one()
        self.assertIn('<span class="no">07</span>', pub.html)
        self.assertIn('<span class="no">12</span>', pub.html)
        self.assertIn('搜索任务', pub.html)
        self.assertIn('导出账单', pub.html)
        for value in texts.values():
            self.assertIn(value, pub.html)
        self.assertIn('子项保留', pub.html)
        self.assertNotIn('原始说明', pub.html)
        self.assertEqual(final['content'], content)
        old = self.db.get(TaskDigestReleaseCopy, pub.id)
        from app.services.task_release_copy import release_items
        self.assertEqual(edition.cached_texts(draft['title'], release_items(content), old.body), texts)
        self.assertIsNone(edition.cached_texts(draft['title'], release_items(content), old.body.replace('搜索任务','其他任务')))
        self.client.post('/api/task-ledger/digests', json=dict(draft, content=content+'改'))
        self.assertEqual(self.client.post(path, params={'prepared_hash':queue['source_sha256']}, json=draft).status_code, 409)

    def test_highlights_reject_extra_sentences_and_retry(self):
        from app.services import task_release_edition as edition
        good = ['以前的任务可以用关键词查找。','选择月份后就能导出账单。']
        with patch.object(edition, 'collect', side_effect=[{'highlights':['一句。两句。','无效。']}, {'highlights':good}]):
            self.assertEqual(edition._summarize_group(None, []), good)

    def test_publish_repairs_only_missing_release_items_and_keeps_known_issues(self):
        from app.services import ai_jobs
        from app.models.task_digest import TaskDigestReleaseCopy
        titles = [f'更新功能{i}' for i in range(1, 10)] + ['本机预览地址在对话结束后失效', '生成过程中无法打开画布']
        keys = [self.task(title=title, target_version='3.56.0')['id'] for title in titles]
        lines = ['## 3.56.0 版本更新说明', '状态：测试完成', '条目数：11', '### 更新内容']
        for i, title in enumerate(titles, 1):
            if i == 10:
                lines.append('### 遗留问题 / 主要问题')
            marker = '⚠ ' if i >= 10 else ''
            lines.extend([f'{i}. {marker}**{title}**', '   标签：问题修复', f'   原始说明{i}。'])
        draft = dict(project_id=1, task_ids=keys, report_date=self.today, title='产品 3.56.0 版本更新说明',
                     content='\n'.join(lines))
        path = '/api/task-ledger/digests/publish'
        queue = self.client.post(path + '?defer_release=true', json=draft).json()['data']
        requests = []

        def generate(requirement, *, prompt_builder, **kwargs):
            prompt = prompt_builder()
            if '"highlights"' in prompt:
                data = {'highlights': ['可查看功能更新。', '生成过程中仍无法打开画布。']}
            else:
                batch = json.loads(prompt.splitlines()[-1])
                ids = [row['id'] for row in batch]
                requests.append(ids)
                # A mixed response can omit the issue section. A targeted retry can return it out of order.
                if len(ids) > 2:
                    ids = ids[:9]
                data = {'items': [dict(id=i, text=f'逐项说明{i}。') for i in reversed(ids)]}
            yield {'type': 'result', 'text': json.dumps(data), 'complete': True}

        with patch('scripts.test_task_daily_report_skill.SummaryEngine.stream_generate', side_effect=generate):
            ai_jobs.run_job(sessionmaker(bind=self.engine), queue['job_id'])
        self.db.expire_all()
        job = self.db.get(AiJob, queue['job_id'])
        self.assertEqual(job.status, 'done', job.error)
        self.assertEqual(requests, [list(range(1, 12)), [10, 11]])
        result = self.client.post(path, params={'prepared_hash': queue['source_sha256']}, json=dict(draft, id=queue['id']))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['data']['content'], draft['content'])
        html = self.db.query(TaskDigestPublication).one().html
        body = self.db.query(TaskDigestReleaseCopy).one().body
        self.assertIn('遗留问题 / 主要问题', html)
        self.assertIn('⚠', html)
        for i, title in enumerate(titles, 1):
            self.assertIn(f'{title}\n   逐项说明{i}。', body)
            self.assertEqual(html.count(f'逐项说明{i}。'), 1)

    def test_release_copy_uses_one_id_per_item_and_accepts_decimal_string_ids(self):
        from app.services import task_release_copy as copy
        items = copy.release_items('## 1.0 版本更新说明\n07、**导出账单**\n12. 搜索任务')
        items[0]['reference'] = {'id': 1059, 'title': '导出账单', 'steps': [{'actions': '选择月份'}]}
        result = {'items': [{'id': '2', 'text': '可以搜索。'}, {'id': '1', 'text': '按月导出。'}]}
        with patch.object(copy, 'collect', return_value=result) as model:
            self.assertEqual(copy.rewrite(items, None), {1: '按月导出。', 2: '可以搜索。'})
        self.assertEqual(model.call_count, 1)
        payload = json.loads(model.call_args.args[1].splitlines()[-1])
        self.assertNotIn('id', payload[0]['reference'])
        self.assertNotIn('marker', payload[0])
        self.assertEqual(payload[0]['reference']['steps'], [{'actions': '选择月份'}])
        self.assertEqual(items[0]['reference']['id'], 1059)
        self.assertEqual(items[0]['marker'], '07、')

    def test_release_copy_retries_ambiguous_and_invalid_text_without_overwriting_valid_items(self):
        from app.services import task_release_copy as copy
        items = copy.release_items('## 1.0 版本更新说明\n1. 甲\n2. 乙\n3. 丙\n4. 丁')
        bad = {'items': [dict(id=1, text='甲说明'), dict(id=2, text='乙一'), dict(id='2', text='乙二'),
                         dict(id=3, text='https://example.test/'), dict(id=4, text='   ')]}
        repair = {'items': [dict(id=4, text='丁说明'), dict(id=2, text='乙说明'), dict(id=3, text='丙说明')]}
        with patch.object(copy, 'collect', side_effect=[bad, repair]):
            self.assertEqual(copy.rewrite(items, None), {1: '甲说明', 2: '乙说明', 3: '丙说明', 4: '丁说明'})

    def test_copy_keeps_exact_numbering_titles_and_explanation_lines(self):
        from app.services.task_release_copy import release_items, format_release_copy
        items = release_items('## 3.47.0 版本更新说明\n07、**小纳支持查历史会话**\n12. 保留原标题')
        self.assertEqual(format_release_copy('产品 3.47.0 版本更新说明', items, {2: '第二条的解释', 1: '用法一\n用法二'}),
                         '07、小纳支持查历史会话\n   用法一\n   用法二\n\n12. 保留原标题\n   第二条的解释')

    def test_release_copy_retries_missing_or_duplicate_items_instead_of_omitting_points(self):
        from app.services import task_release_copy as copy
        items = copy.release_items('## 1.0 版本更新说明\n1. 第一项\n2. 第二项')
        repeated = {'items': [{'id': 1, 'text': '第一项'}, {'id': 1, 'text': '重复'}]}
        complete = {'items': [{'id': 2, 'text': '第二项说明'}, {'id': 1, 'text': '第一项说明'}]}
        with patch.object(copy, 'collect', side_effect=[repeated, complete]):
            self.assertEqual(copy.rewrite(items, None), {1: '第一项说明', 2: '第二项说明'})
        with patch.object(copy, 'collect', return_value=repeated), self.assertRaises(ValueError):
            copy.rewrite(items, None)

    def test_invalid_release_copy_stops_before_rendering_and_reports_the_reason(self):
        from app.models.task_digest import TaskDigestReleaseEdition
        from app.services import task_release_copy as copy
        draft = dict(project_id=1, task_ids=[self.task()['id']], report_date=self.today, title='版本说明',
                     content='## 1.0 版本更新说明\n07、**导出账单**\n   - 仅支持本月')
        cases = [
            ([], '遗漏'),
            ([dict(id=True, text='错误编号')], '编号'),
            ([dict(id=1, text='已导出'), dict(id=1059, text='其他任务')], '编号'),
            ([dict(id=1, text='说明'), dict(id='1', text='重复说明')], '重复'),
            ([dict(id=1, text='见 https://example.test/private')], '链接'),
            ([dict(id=1, text='过' * 2501)], '过长'),
            ([dict(id=1, text=' \n')], '为空'),
        ]
        for rows, reason in cases:
            with self.subTest(reason=reason), patch.object(copy, 'collect', return_value={'items': rows}):
                response = self.client.post('/api/task-ledger/digests/publish', json=draft)
                self.assertEqual(response.status_code, 502)
                self.assertIn(reason, response.json()['msg'])
                self.assertNotIn('example.test', response.text)
                self.assertEqual(self.db.query(TaskDigestReleaseEdition).count(), 0)
                self.assertEqual(self.db.query(TaskDigestPublication).count(), 0)

    def test_malformed_release_output_is_not_reported_as_missing_requirements(self):
        from app.services import task_release_copy as copy
        items = copy.release_items('## 1.0 版本更新说明\n1. 第一项')
        with patch.object(copy, 'collect', side_effect=ValueError('private model response')), \
                self.assertRaisesRegex(ValueError, '格式') as failure:
            copy.rewrite(items, None)
        self.assertNotIn('private', str(failure.exception))

    def test_unavailable_short_link_keeps_private_html_and_recovers_without_upload(self):
        from app.services import nami_deploy as nd
        from app.models.task_digest import TaskDigestDeployment

        task = self.task()
        draft = dict(project_id=1, task_ids=[task['id']], report_date=self.today, title='日报', content='项目正文')
        url = 'https://work.n.cn/sharefile/p0123456789abcdef0123'
        direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html'
        with (patch('app.services.report_publishing.publish_html', return_value={'url': direct}) as upload,
              patch.object(nd, 'verify_public_html', side_effect=[nd.NamiDeployError('unavailable'), None, None, None, None]),
              patch('app.services.nami_file_share.create_share', side_effect=[nd.NamiDeployError('unavailable'), url]) as create,
              patch('app.services.nami_file_share.verify_share', side_effect=[None, None, nd.NamiDeployError('disabled')])):
            result = self.client.post('/api/task-ledger/digests/publish', json=draft).json()['data']
            self.assertIsNone(result['share_path'])
            code = result['project_html_path'].split('/')[-1]
            html = self.client.get('/api/task-ledger/digests/shared/' + code).json()['data']['html']
            self.assertIn('项目正文', html)
            self.assertEqual(self.db.query(TaskDigestDeployment).one().url, direct)
            history = self.client.get('/api/task-ledger/digests', params={'project_id': 1}).json()['data'][0]
            self.assertIsNone(history['share_path'])
            verified = self.client.post('/api/task-ledger/digests/publish', json=result).json()['data']
            self.assertEqual((verified['share_path'], verified['share_link_type']), (direct, 'direct'))
            history = self.client.get('/api/task-ledger/digests', params={'project_id': 1}).json()['data'][0]
            self.assertEqual(history['share_path'], direct)
            upgraded = self.client.post('/api/task-ledger/digests/publish', json=result).json()['data']
            self.assertEqual((upgraded['share_path'], upgraded['share_link_type']), (url, 'work_share'))
            self.db.query(TaskDigestDeployment).one().url = 'https://p0123456789abcdef0123.work.n.cn'
            self.db.commit()
            history = self.client.get('/api/task-ledger/digests', params={'project_id': 1}).json()['data']
            self.assertEqual(history[0]['share_path'], url)
            self.assertEqual(self.client.post('/api/task-ledger/digests/publish', json=result).json()['data']['share_path'], url)
            self.assertEqual(upgraded['verified_direct_url'], direct)
            # Once accepted, a short link can become unavailable later. No second upload.
            expired = self.client.post('/api/task-ledger/digests/publish', json=result).json()['data']
            self.assertEqual((expired['share_path'], expired['share_link_type']), (direct, 'direct'))
            upload.assert_called_once()
            self.assertEqual(create.call_count, 2)
            self.assertEqual(self.db.query(TaskDigestPublication).count(), 1)
            self.assertEqual(self.db.query(TaskDigestDeployment).count(), 1)

    def test_public_alias_only_redirects_to_verified_html_for_that_snapshot(self):
        from app.models.task_digest import TaskDigestDeployment
        task = self.task()
        draft = dict(project_id=1, task_ids=[task['id']], report_date=self.today, title='版本说明', content='版本一')
        direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/version1/index.html'
        with patch('app.services.report_publishing.publish_digest_html', return_value=(direct, 'nami_direct', direct)):
            first = self.client.post('/api/task-ledger/digests/publish', json=draft).json()['data']
            path = first['public_short_path']
            self.assertRegex(path, r'^/s/[A-Za-z0-9_-]{16}$')
            again = self.client.post('/api/task-ledger/digests/publish', json=first).json()['data']
            self.assertEqual(again['public_short_path'], path)
            history = self.client.get('/api/task-ledger/digests', params={'project_id': 1}).json()['data']
            self.assertEqual(history[0]['public_short_path'], path)
            second_url = direct.replace('version1', 'version2')
            with patch('app.services.report_publishing.publish_digest_html', return_value=(second_url, 'nami_direct', second_url)):
                second = self.client.post('/api/task-ledger/digests/publish', json=dict(first, content='版本二')).json()['data']
        del self.client.app.dependency_overrides[get_current_user]
        for target, expected in [(path, direct), (second['public_short_path'], second_url)]:
            response = self.client.get(target, follow_redirects=False)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers['location'], expected)
        self.assertIn(self.client.get('/api/task-ledger/digests/shared/' + path.split('/')[-1]).status_code, (401, 403))
        record = self.db.query(TaskDigestDeployment).order_by(TaskDigestDeployment.publication_id).first()
        record.hosting = 'nami_pending'
        self.db.commit()
        self.assertEqual(self.client.get(path, follow_redirects=False).status_code, 404)

    def test_task_history_preserves_changes_ignores_noops_and_respects_project(self):
        from app.models.task import TaskEvent
        with patch("app.services.task_history._now", return_value=datetime(2026, 12, 21, 20, 1, 2)):
            row = self.task(assigned_to_ids=[1,2], assigned_date='2026-12-26')
        path = f"/api/tasks/{row['id']}"
        def events():
            return self.client.get(path).json()['data']['history']
        self.assertNotIn('history', row)
        self.assertEqual(events()[0]['time'], '2026-12-22T04:01:02+08:00')
        self.assertEqual(events()[0]['to_owners'], '平台负责人、平台成员')
        with patch('app.services.task_history._now', return_value=datetime(2026,12,22,6,3,4)):
            for endpoint, body in [
                ('/sync', {'status':'testing'}),
                ('/sync', {'status':'testing'}),
                ('/sync', {'status':'blocked','expected_status':'pending'}),
                ('', {'description':'只是编辑说明'}),
                ('', {'assigned_to_ids':[2], 'status':'blocked'}),
                ('/sync', {'status':'online'}),
                ('', {'assigned_to_ids':[]}),
                ('', {'assigned_to_ids':[1]}),
                ('', {'status':'testing'}),
                ('', {'status':'ready_online'}),
                ('', {'status':'online'}),
                ('', {'status':'closed'}),
                ('', {'status':'online'}),
            ]:
                response = self.client.patch(path+endpoint, json=body)
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.patch(path,json={'status':'testing','expected_status':'pending'}).status_code,409)
        self.user_id = 3
        history = events()
        self.assertEqual([e['to_status'] for e in history],
                         ['pending','testing','blocked',None,None,'testing','ready_online','online','closed','online'])
        self.assertEqual(history[1]['source'], 'sync')
        self.assertEqual(history[2]['from_status'], 'testing')
        self.assertEqual(history[2]['actor'], '平台负责人')
        self.assertEqual(history[2]['to_owners'], '平台成员')
        self.assertEqual(history[3]['from_owners'], '平台成员')
        self.assertIsNone(history[3]['to_owners'])
        self.assertEqual(history[-1]['time'], '2026-12-22T14:03:04+08:00')
        self.assertEqual(self.db.get(Task,row['id']).online_at,datetime(2026,12,22,6,3,4))
        self.user_id = 4
        self.assertEqual(self.client.get(path).status_code,403)
        self.user_id = 1
        self.assertEqual(self.client.delete(path).status_code,200)
        self.assertFalse(self.db.query(TaskEvent).filter_by(task_id=row['id']).first())

    def test_history_keeps_only_verified_legacy_times_on_reopen_and_duplicate(self):
        from app.models.task import TaskEvent
        from app.models import TaskAssignmentNotice
        from uuid import uuid4
        row = self.task()
        tid = row['id']
        path = f"/api/tasks/{tid}"
        self.db.query(TaskEvent).filter_by(task_id=tid).delete()
        task = self.db.get(Task,tid)
        self.db.query(TaskAssignmentNotice).filter_by(task_id=tid).one().created_at = datetime(2025,1,1,3,10,6)
        task.created_at = datetime(2025,1,1,3,10,5)
        task.online_at = datetime(2025,1,2,22,11,6)
        task.status = TaskStatus.testing
        self.db.commit()
        before = self.client.get(path).json()['data']['history']
        self.assertEqual([e['kind'] for e in before], ['created','assignment','change'])
        self.assertTrue(all(e['source']=='legacy' for e in before))
        self.assertIsNone(before[0]['to_status'])
        self.assertEqual(before[-1]['time'],'2025-01-03T06:11:06+08:00')
        self.assertEqual(self.client.patch(path, json={'status':'online'}).status_code,200)
        self.assertEqual(self.client.get(path).json()['data']['history'][:-1], before)
        data = self.client.post('/api/tasks/duplicate',json={
            'task_ids':[tid], 'project_id':1, 'request_id':str(uuid4())}).json()['data']
        copy = self.client.get("/api/tasks/" + str(data['created_ids'][0])).json()['data']
        self.assertEqual(len(copy['history']),1)
        self.assertEqual(copy['history'][0]['source'],'duplicate')

    def test_history_daily_report_only_records_actual_online_transition(self):
        from app.api import reports
        self.client.app.include_router(reports.router)
        row = self.task()
        for _ in range(2):
            response = self.client.post('/api/daily-reports',json={
                'task_id': row['id'], 'report_date': self.today, 'is_online': True, 'summary': '发布成功'})
            self.assertEqual(response.status_code,200,response.text)
        history = self.client.get(f"/api/tasks/{row['id']}").json()['data']['history']
        self.assertEqual([(e['source'], e['to_status']) for e in history], [('manual','pending'),('report','online')])

    def test_requirement_file_lifecycle_and_project_permissions(self):
        url = 'https://example.org/requirement'
        data = b'%PDF-1.7\n\x00\xff'
        upload = {'name': '需求说明.pdf', 'content_base64': base64.b64encode(data).decode()}
        task = self.task(requirement_url=url, requirement_file=upload,
                         feature_html={'name': '功能.html', 'content': '<body>说明</body>'})
        self.assertEqual(task['requirement_file_name'], upload['name'])
        self.assertNotIn('requirement_file', task)
        path = f"/api/tasks/{task['id']}"
        download = path + '/requirement-file'
        self.user_id = 4
        self.assertEqual(self.client.get(download).status_code, 403)
        self.user_id = 3
        response = self.client.get(download)
        self.assertEqual(response.content, data)
        self.assertIn("attachment; filename*=UTF-8''%", response.headers['content-disposition'])
        self.assertEqual(self.client.patch(path, json={'requirement_file': None}).status_code, 403)
        self.user_id = 2
        self.assertEqual(self.client.patch(path, json={'title': '改标题'}).status_code, 200)
        for invalid in ({'name': '../test.pdf'}, {'name': 'test.exe'}, {'content_base64': 'bad!'}, {'content_base64': ''}):
            response = self.client.patch(path, json={'requirement_file': {**upload, **invalid}})
            self.assertEqual(response.status_code, 422, response.text)
        with patch.object(tasks, 'MAX_REQUIREMENT_BYTES', 1):
            self.assertEqual(self.client.patch(path, json={'requirement_file': upload}).status_code, 422)
        self.assertEqual(self.client.get(download).content, data)
        new = {'name': '更新.md', 'content_base64': 'YWJj'}
        updated = self.client.patch(path, json={'requirement_file': new}).json()['data']
        self.assertEqual(updated['requirement_file_name'], new['name'])
        self.assertEqual(self.client.get(download).content, b'abc')
        removed = self.client.patch(path, json={'requirement_file': None}).json()['data']
        self.assertIsNone(removed['requirement_file_name'])
        self.assertEqual(removed['requirement_url'], url)
        self.assertEqual(removed['feature_html_name'], '功能.html')
        self.assertEqual(self.client.get(download).status_code, 404)

    def test_feature_html_upload_and_manual_retry_belong_to_selected_tasks(self):
        from app.services import task_feature_manual as manual
        first = self.task(title='导出')
        second = self.task(title='检索')
        outside = self.task(title='不在日报范围')
        def attach(task_id, text):
            return self.client.patch(f'/api/tasks/{task_id}', json={
                'feature_description': text,
                'feature_html': {'name': '说明.html', 'content': f'<body><h2>{text}</h2></body>'}})
        for task in (first, second, outside):
            response = attach(task['id'], task['title'])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data']['feature_html_name'], '说明.html')
            self.assertNotIn('feature_html', response.json()['data'])
        self.user_id = 3
        self.assertEqual(attach(first['id'], '越权').status_code, 403)
        self.user_id = 1
        self.assertEqual(self.client.patch(f"/api/tasks/{first['id']}", json={
            'feature_html': {'name': 'a.txt', 'content': '<body>a</body>'}}).status_code, 422)
        self.client.patch(f"/api/tasks/{first['id']}", json={'module': '新模块'})
        draft = dict(project_id=1, task_ids=[second['id'], first['id']], report_date=self.today,
                     title='版本更新说明', content='发布正文')
        def publish(body):
            response = self.client.post('/api/task-ledger/digests/publish', json=body)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['data']
        short = 'https://work.n.cn/sharefile/p0123456789abcdef0123'
        direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/manual/index.html'
        with (patch.object(manual.settings, 'NAMI_DEPLOY_ENABLED', True),
              patch.object(manual.nami_deploy, 'is_configured', return_value=True),
              patch.object(manual, 'merge_manual', return_value='<html>两章</html>') as merge,
              patch.object(manual.nami_deploy, 'deploy_html', return_value=direct) as upload,
              patch.object(manual.nami_deploy, 'verify_public_html') as check_html,
              patch.object(manual.nami_file_share, 'create_share', return_value=short) as share,
              patch.object(manual.nami_file_share, 'verify_share', side_effect=[manual.nami_deploy.NamiDeployError('校验失败'), None]) as check_share):
            partial = publish(draft)
            self.assertEqual(partial['manual_status'], 'failed')
            self.assertIsNone(partial['manual_url'])
            self.assertIsNone(partial['share_path'])
            self.assertEqual([data.decode() for _, data in merge.call_args.args[0]],
                             ['<body><h2>检索</h2></body>', '<body><h2>导出</h2></body>'])
            ready = publish(partial)
            self.assertEqual(ready['manual_url'], short)
            self.assertEqual(publish(ready)['manual_status'], 'ready')
            merge.assert_called_once()
            upload.assert_called_once()
            self.assertEqual(share.call_count, 2)
            share.assert_called_with(direct)
            checksum = hashlib.sha256('<html>两章</html>'.encode()).hexdigest()
            check_html.assert_called_with(direct, checksum, manual.MAX_TOTAL + 5 * 1024 * 1024)
            check_share.assert_called_with(short, direct)
            # A legacy manual must migrate using the same upload. A failed attempt
            # retains the old working link and a later retry publishes the Work share.
            record = self.db.query(manual.TaskDigestManual).one()
            legacy = 'https://manual.zhaomi.cn/'
            record.short_url = legacy
            self.db.commit()
            check_html.side_effect = manual.nami_deploy.NamiDeployError('暂时无法验证')
            failed = publish(ready)
            self.assertEqual((failed['manual_url'], failed['manual_status']), (legacy, 'failed'))
            self.assertEqual(share.call_count, 2)
            check_html.side_effect = check_share.side_effect = None
            migrated = publish(failed)
            self.assertEqual((migrated['manual_url'], migrated['manual_status']), (short, 'ready'))
            self.assertEqual(share.call_count, 3)
            merge.assert_called_once()
            upload.assert_called_once()
            history = self.client.get('/api/task-ledger/digests?project_id=1').json()['data']
            self.assertEqual(history[0]['manual_url'], short)
            attach(first['id'], '新版导出')
            publish(ready)
            self.assertEqual(merge.call_count, 2)
            self.assertEqual(upload.call_count, 2)
            for task in (first, second):
                self.client.patch(f"/api/tasks/{task['id']}", json={'feature_html': None})
            empty = publish(ready)
            self.assertEqual(empty['manual_status'], 'none')
            self.assertIsNone(empty['manual_url'])
            self.assertEqual(empty['share_path'], ready['share_path'])

    def test_changed_digest_does_not_shorten_the_previous_content_url(self):
        task = self.task()
        draft = dict(project_id=1, task_ids=[task['id']], report_date=self.today, title='日报', content='第一版')
        with patch('app.services.report_publishing.publish_digest_html', return_value=('https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html', 'nami_direct', 'https://ns.chat.360.cn/zhaomi-so/client-up/abc/index.html')) as publish:
            first = self.client.post('/api/task-ledger/digests/publish', json=draft).json()['data']
            first['content'] = '修改后的第二版'
            self.client.post('/api/task-ledger/digests/publish', json=first)
            self.assertEqual(publish.call_count, 2)
            self.assertIsNone(publish.call_args.args[1])

    def test_generation_keeps_input_snapshot_and_is_private_to_author(self):
        from app.services import ai_jobs
        task = self.task(title='入队时标题',target_version='3.27.0')
        self.client.patch(f"/api/tasks/{task['id']}", json={'status':'testing'})
        payload = dict(project_id=1, task_ids=[task['id']], report_date=self.today)
        queued = self.client.post('/api/task-ledger/digests/generate', json=payload).json()['data']
        url = f"/api/task-ledger/digests/generations/{queued['generation_id']}"
        self.client.patch(f"/api/tasks/{task['id']}", json={'title':'后来修改的标题','status':'online','target_version':'3.28.0'})
        self.db.get(Project, 1).name = '入队后改名'
        job = self.db.get(AiJob, queued['job_id']); job.status = 'running'; self.db.commit()
        ai_jobs.run_job(sessionmaker(bind=self.engine), job.id)
        self.db.expire_all()
        result = self.client.get(url).json()['data']
        self.assertEqual(result['title'], '台账项目 3.27.0 测试日报')
        content = result['content']
        self.assertIn('入队时标题', content)
        self.assertNotIn('后来修改的标题', content)
        self.assertIn('### 平台负责人（测试中 1 项，待跟进 0 项，共 1 项）',content)
        self.assertNotIn('已上线',content)
        self.assertIn('3.27.0 测试日报',content)
        self.assertNotIn('3.28.0',content)
        self.user_id = 2
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_failed_publish_does_not_save_partial_snapshot(self):
        from fastapi import HTTPException
        task = self.task()
        draft = dict(project_id=1, task_ids=[task['id']], report_date=self.today, title='标题', content='正文')
        with patch('app.services.task_digest_skill.render_task_digest_html', side_effect=HTTPException(503, detail='skill missing')):
            self.assertEqual(self.client.post('/api/task-ledger/digests/publish', json=draft).status_code, 503)
        self.assertEqual(self.db.query(TaskDigest).count(), 0)

    def test_reconcile_backed_up_create_close_and_preserve_owners(self):
        from scripts.reconcile_task_ledger import prepare, apply
        primary=self.task(title='Existing primary',developer='平台开发',description='历史验收说明')
        duplicate=self.task(title='Duplicate')
        self.client.patch(f"/api/tasks/{primary['id']}",json={'status':'online'})
        source={'url':'https://example.test/sheet','rows':[
            {'source_row':2,'功能/需求':'飞书需求','状态':'测试中','风险等级':'红','归属版本':'3.27.0'},
            {'source_row':3,'功能/需求':'无人负责','日期':'1016','状态':'测试中','测试负责人':'保留原说明'}]}
        mapping={'primary':{'2':primary['id']},'new_owners':{'3':[]},'duplicates':{str(duplicate['id']):[primary['id']]}}
        plan=prepare(self.db,source,mapping,'台账项目',2026,1)
        with tempfile.TemporaryDirectory() as d:
            backup,result=Path(d)/'backup.json',Path(d)/'result.json'
            outcome=apply(self.db,plan,backup,result)
            self.assertTrue(backup.exists() and result.exists());self.assertTrue(outcome['verified'])
            with self.assertRaises(ValueError):apply(self.db,plan,backup,result)
        old=self.db.get(Task,primary['id'])
        self.assertEqual(old.title,'飞书需求');self.assertEqual(old.status,TaskStatus.online)
        self.assertEqual(old.assigned_to_ids,[1]);self.assertEqual(old.developer,'平台开发')
        self.assertEqual(old.description,'历史验收说明')
        closed=self.db.get(Task,duplicate['id'])
        self.assertEqual(closed.status,TaskStatus.closed);self.assertIn(str(primary['id']),closed.close_note)
        created=self.db.get(Task,outcome['created'][0]['task_id'])
        self.assertIsNone(created.assigned_to);self.assertEqual(created.assigned_to_ids,[])
        self.assertEqual(created.status,TaskStatus.testing);self.assertIn('保留原说明',created.description)

    def test_reconcile_stale_preview_aborts_before_any_write(self):
        from scripts.reconcile_task_ledger import prepare, apply
        primary=self.task(title='Primary')
        source={'url':'https://example.test/sheet','rows':[
            {'source_row':2,'功能/需求':'Primary','状态':'测试中'},
            {'source_row':3,'功能/需求':'New task','日期':'1016'}]}
        mapping={'primary':{'2':primary['id']},'new_owners':{'3':[1]},'duplicates':{}}
        plan=prepare(self.db,source,mapping,'台账项目',2026,1)
        self.client.patch(f"/api/tasks/{primary['id']}",json={'title':'Changed by colleague'})
        with tempfile.TemporaryDirectory() as d:
            backup=Path(d)/'backup.json'
            with self.assertRaises(ValueError):apply(self.db,plan,backup,Path(d)/'result.json')
            self.assertFalse(backup.exists())
        self.assertEqual(self.db.query(Task).count(),1)
        self.assertEqual(self.db.get(Task,primary['id']).title,'Changed by colleague')

    def test_legacy_roundtrip_null_and_status_values(self):
        old = self.task(description='历史说明', developer='平台开发')
        self.assertIsNone(old['risk_level'])
        self.assertIsNone(old['affects_release'])
        fields = dict(target_version=' 3.27.0 ', risk_level='red', affects_release=False,
                      progress_note='第一行\n第二行', expected_completion=self.today,
                      next_action='回归验证', action_owner='平台负责人', feedback_due_at=f'{self.today}T15:00:00', conclusion='待回归')
        r = self.client.patch(f"/api/tasks/{old['id']}", json=fields).json()['data']
        self.assertEqual(r['target_version'], '3.27.0')
        self.assertEqual(r['assigned_to'], old['assigned_to'])
        self.assertEqual(r['description'], '历史说明')
        self.client.patch(f"/api/tasks/{old['id']}", json={'module': '旧客户端更新'})
        self.assertEqual(self.db.get(Task, old['id']).progress_note, fields['progress_note'])
        self.client.patch(f"/api/tasks/{old['id']}", json={'risk_level': None, 'feedback_due_at': None, 'target_version': ''})
        self.db.expire_all()
        self.assertIsNone(self.db.get(Task, old['id']).risk_level)
        self.assertIsNone(self.db.get(Task, old['id']).target_version)
        for value in TaskStatus:
            r = self.client.patch(f"/api/tasks/{old['id']}", json={'status': value.value})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()['data']['status'], value.value)
        self.assertEqual(self.client.patch(f"/api/tasks/{old['id']}", json={'risk_level': 'purple'}).status_code, 422)

    def test_app_task_product_follows_project_release_options(self):
        self.db.get(Project, 1).platform_type = 'app'
        self.db.get(Project, 2).platform_type = 'pc'
        self.db.commit()
        product = '纳米AI Android端'
        self.assertEqual(self.client.post('/api/releases/products', json={'project_id': 1, 'name': product}).status_code, 200)
        task = self.task(sub_product='  纳米Work iOS端  ')
        self.assertEqual(task['sub_product'], '纳米Work iOS端')
        path = f"/api/tasks/{task['id']}"
        self.assertEqual(self.client.patch(path, json={'sub_product': product}).json()['data']['sub_product'], product)
        self.assertEqual(self.client.patch(path, json={'module': '检索'}).json()['data']['sub_product'], product)
        self.assertEqual(self.client.patch(path, json={'sub_product': '未登记产品'}).status_code, 400)
        self.assertEqual(self.client.get('/api/tasks?project_id=1').json()['data'][0]['sub_product'], product)
        self.assertIsNone(self.client.patch(path, json={'sub_product': None}).json()['data']['sub_product'])
        pc = self.task(project_id=2)
        self.assertEqual(self.client.patch(f"/api/tasks/{pc['id']}", json={'sub_product': product}).status_code, 400)
        self.db.get(Project, 2).platform_type = 'app'
        self.db.commit()
        self.assertEqual(self.client.patch(f"/api/tasks/{pc['id']}", json={'sub_product': product}).status_code, 400)

    def test_duplicate_selected_tasks_are_independent_and_retry_safe(self):
        from uuid import uuid4
        from app.models.task import TaskProductRelease
        self.db.get(Project, 1).platform_type = 'app'
        self.db.commit()
        task = self.task(assigned_to_ids=[1, 2], title="扫码登录", target_version="1.2", sub_product="纳米Work Android端",
                         requirement_file={"name": "需求.docx", "content_base64": "YWJj"},
                         progress_note="回归通过", feature_html={"name":"qr.html", "content":"<html>扫码</html>"})
        other = self.task(title="扫码设置")
        source = self.db.get(Task, task["id"])
        source.status = TaskStatus.ready_online
        source.ingest_key = "original-message"
        source.release_record_id = 123
        self.db.add(TaskProductRelease(task_id=source.id, product="Android", release_id=123))
        self.db.add(ChecklistItem(task_id=source.id, project_id=1, test_case_id=8, exec_status="passed"))
        self.db.commit()
        self.user_id = 2
        payload = dict(project_id=1, task_ids=[source.id, other["id"], source.id], request_id=str(uuid4()))
        url = "/api/tasks/duplicate"
        response = self.client.post(url, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        ids = response.json()["data"]["created_ids"]
        self.assertEqual(len(ids), 2)
        copy = self.db.get(Task, ids[0])
        self.assertNotEqual(copy.id, source.id)
        for field in ("title", "assigned_date", "sub_product", "target_version", "progress_note", "status",
                      "requirement_file", "requirement_file_name", "feature_html",
                      "feature_html_name", "feature_html_hash", "assigned_to_ids"):
            self.assertEqual(getattr(copy, field), getattr(source, field), field)
        self.assertEqual(copy.assigned_by, 2)
        self.assertIsNone(copy.ingest_key)
        self.assertIsNone(copy.release_record_id)
        self.assertFalse(copy.product_releases)
        item = self.db.query(ChecklistItem).filter_by(task_id=copy.id).one()
        self.assertEqual((item.test_case_id, item.exec_status.value), (8, "pending"))
        self.assertEqual(self.client.patch(f"/api/tasks/{copy.id}", json={"title":"新任务", "feature_html":None}).status_code, 200)
        self.assertEqual(self.db.get(Task, source.id).title, "扫码登录")
        self.assertIsNotNone(self.db.get(Task, source.id).feature_html)
        self.assertEqual(self.client.post(url, json=payload).json()["data"]["created_ids"], [])
        self.assertEqual(self.db.query(Task).count(), 4)
        payload["request_id"] = str(uuid4())
        self.assertEqual(len(self.client.post(url, json=payload).json()["data"]["created_ids"]), 2)

    def test_duplicate_checks_permissions_and_all_sources_before_creating(self):
        from uuid import uuid4
        own = self.task()
        other = self.task(project_id=2)
        payload = dict(project_id=1, task_ids=[own["id"], other["id"]], request_id=str(uuid4()))
        self.assertEqual(self.client.post("/api/tasks/duplicate", json=payload).status_code, 400)
        self.user_id = 3
        payload["task_ids"] = [own["id"]]
        self.assertEqual(self.client.post("/api/tasks/duplicate", json=payload).status_code, 403)
        self.assertEqual(self.db.query(Task).count(), 2)

    def test_copy_keeps_fields_without_release_link(self):
        old = self.task(assigned_date=(date.today()-timedelta(days=1)).isoformat(), target_version='3.27.0', risk_level='yellow', affects_release=False)
        r = self.client.post('/api/tasks/copy', params={'project_id':1, 'target_date':self.today})
        self.assertEqual(r.json()['data']['copied'], 1)
        copies = self.db.query(Task).filter(Task.id != old['id']).all()
        self.assertEqual(copies[0].target_version, '3.27.0')
        self.assertEqual(copies[0].risk_level, 'yellow')
        self.assertIsNone(copies[0].release_record_id)

    def test_filter_selection_digest_save_history_and_report_reuse(self):
        a = self.task(title='筛选内任务', risk_level='yellow', next_action='确认口径', action_owner='平台负责人')
        b = self.task(title='筛选外任务')
        self.db.add(DailyReport(task_id=a['id'], project_id=1, user_id=1, report_date=date.today(), summary='旧日报反馈保留', workload_hours=2))
        self.db.commit()
        payload = dict(project_id=1, task_ids=[a['id'],a['id']], report_date=self.today, filter_summary='风险：黄')
        generated = self.generate(payload)
        self.assertIn('筛选内任务',generated['content'])
        self.assertNotIn('共 1 个任务',generated['content'])
        self.assertNotIn('旧日报反馈保留', generated['content'])
        from app.models.task_digest import TaskDigestGeneration
        stored = __import__('json').loads(self.db.query(TaskDigestGeneration).one().input)
        self.assertEqual(stored, {'product_name':'台账项目', 'tasks':[{'id':a['id'],'title':'筛选内任务','status':a['status'],'target_version':a['target_version'],'owner':'平台负责人'}]})
        self.assertNotIn('filter_summary', stored)
        self.assertEqual(self.db.query(DailyReport).one().summary, '旧日报反馈保留')
        self.assertNotIn(b['title'], generated['content'])
        payload.update(generated, content=generated['content']+'\n手工补充')
        saved = self.client.post('/api/task-ledger/digests', json=payload).json()['data']
        self.assertEqual(saved['task_ids'], [a['id']])
        self.assertTrue(saved['content'].endswith('手工补充'))
        self.assertEqual(self.db.query(DailyReport).one().workload_hours, 2)
        self.client.delete(f"/api/tasks/{a['id']}")
        payload.update(id=saved['id'],content='删除任务后仍可维护历史日报')
        self.assertEqual(self.client.post('/api/task-ledger/digests',json=payload).status_code,200)
        self.user_id = 2
        history = self.client.get('/api/task-ledger/digests',params={'project_id':1}).json()['data']
        self.assertEqual([row['id'] for row in history], [saved['id']])
        self.assertEqual(history[0]['author_id'], 1)
        self.assertEqual(history[0]['author_name'], '平台负责人')
        self.assertEqual(self.client.post('/api/task-ledger/digests',json=payload).status_code,404)

    def test_project_history_includes_all_authors_but_is_read_only_for_others(self):
        task = self.task()
        payload = dict(project_id=1, task_ids=[task['id']], report_date=self.today,
                       title='项目日报', content='管理员提交的正文')
        saved = self.client.post('/api/task-ledger/digests', json=payload).json()['data']
        other = self.task(project_id=2)
        self.client.post('/api/task-ledger/digests', json=dict(payload, project_id=2, task_ids=[other['id']]))
        self.user_id = 2
        mine = self.client.post('/api/task-ledger/digests', json=dict(payload, content='成员的正文')).json()['data']
        for uid in (1, 2, 3):
            self.user_id = uid
            response = self.client.get('/api/task-ledger/digests', params={'project_id':1})
            self.assertEqual(response.status_code, 200)
            rows = response.json()['data']
            self.assertEqual([row['id'] for row in rows], [mine['id'], saved['id']])
            self.assertEqual([row['author_name'] for row in rows], ['平台成员', '平台负责人'])
            self.assertEqual(rows[1]['content'], '管理员提交的正文')
        for uid in (2, 3):
            self.user_id = uid
            for endpoint in ('/digests', '/digests/publish'):
                response = self.client.post('/api/task-ledger'+endpoint, json=dict(payload, id=saved['id'], content='覆盖'))
                self.assertIn(response.status_code, (403, 404))
        self.db.expire_all()
        self.assertEqual(self.db.get(TaskDigest, saved['id']).content, '管理员提交的正文')
        self.user_id = 4
        self.assertEqual(self.client.get('/api/task-ledger/digests', params={'project_id':1}).status_code, 403)
        self.user_id = 2
        self.assertEqual(self.client.get('/api/task-ledger/digests', params={'project_id':2}).status_code, 403)

    def test_administrators_edit_and_publish_other_authors_without_changing_ownership(self):
        task = self.task()
        self.user_id = 2
        payload = dict(project_id=1, task_ids=[task['id']], report_date=self.today,
                       title='成员日报', content='原始正文')
        saved = self.client.post('/api/task-ledger/digests/publish', json=payload).json()['data']
        original_url = '/api/task-ledger/digests/shared/' + self.db.query(TaskDigestPublication).one().code
        original_html = self.client.get(original_url).json()['data']['html']
        self.db.add(ProjectMember(project_id=1, user_id=4, role=ProjectRole.admin))
        self.db.commit()
        for uid in (1, 4):
            with self.subTest(administrator=uid):
                self.user_id = uid
                edited = dict(saved, title=f'管理员 {uid} 修订', content=f'修订正文 {uid}',
                              report_date=(date.today() - timedelta(days=1)).isoformat())
                response = self.client.post('/api/task-ledger/digests', json=edited)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()['data']
                self.assertEqual(result['id'], saved['id'])
                self.assertEqual(result['author_id'], 2)
                self.assertEqual(result['author_name'], '平台成员')
                self.assertEqual(result['title'], edited['title'])
                self.assertEqual(result['content'], edited['content'])
                self.assertEqual(result['report_date'], edited['report_date'])
                self.assertIsNone(result['share_path'])
                response = self.client.post('/api/task-ledger/digests/publish', json=edited)
                self.assertEqual(response.status_code, 200, response.text)
                published = response.json()['data']
                self.assertIsNone(published['share_path'])
                self.assertEqual(published['share_link_type'], 'pending')
                self.assertEqual(published['author_id'], 2)
                self.assertEqual(self.client.get(original_url).json()['data']['html'], original_html)

    def test_project_administrator_cannot_edit_another_projects_digest(self):
        task = self.task(project_id=2)
        payload = dict(project_id=2, task_ids=[task['id']], report_date=self.today,
                       title='其他项目日报', content='原始正文')
        saved = self.client.post('/api/task-ledger/digests', json=payload).json()['data']
        self.db.add(ProjectMember(project_id=1, user_id=4, role=ProjectRole.admin))
        self.db.commit()
        self.user_id = 4
        for endpoint in ('/digests', '/digests/publish'):
            self.assertEqual(self.client.post('/api/task-ledger'+endpoint, json=saved).status_code, 403)
            forged = dict(saved, project_id=1)
            self.assertEqual(self.client.post('/api/task-ledger'+endpoint, json=forged).status_code, 404)
        self.db.expire_all()
        self.assertEqual(self.db.get(TaskDigest, saved['id']).content, '原始正文')

    def test_permissions_and_cross_project(self):
        own = self.task(); other = self.task(project_id=2)
        payload = dict(project_id=1, task_ids=[own['id'],other['id']], report_date=self.today)
        self.assertEqual(self.client.post('/api/task-ledger/digests/generate',json=payload).status_code,400)
        for uid in (3,4):
            self.user_id = uid
            self.assertEqual(self.client.post('/api/task-ledger/digests/generate',json=payload).status_code,403)
            self.assertEqual(self.client.patch(f"/api/tasks/{own['id']}",json={'risk_level':'green'}).status_code,403)
            self.assertEqual(self.client.post('/api/task-ledger/releases',json=dict(project_id=1, task_ids=[own['id']],version='1',release_date=self.today,content='内容')).status_code,403)
        self.user_id = 2
        # 成员可填写发版，但未上线/版本不匹配仍不允许归档。
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=dict(project_id=1, task_ids=[own['id']],version='1',release_date=self.today,content='内容')).status_code,400)

    def test_members_and_project_admins_can_fill_release_and_retry_safely(self):
        self.db.add(ProjectMember(project_id=1, user_id=4, role=ProjectRole.admin))
        self.db.commit()
        for uid in (2, 4):
            with self.subTest(user_id=uid):
                self.user_id = 1
                task = self.task(target_version=f'3.27.{uid}')
                self.client.patch(f"/api/tasks/{task['id']}", json={'status': 'online'})
                self.user_id = uid
                payload = dict(project_id=1, task_ids=[task['id']], version=f'3.27.{uid}',
                               release_date=self.today, content='成员填写的上线内容')
                result = self.client.post('/api/task-ledger/releases', json=payload)
                self.assertEqual(result.status_code, 200, result.text)
                data = result.json()['data']
                self.assertEqual(data['added'], 1)
                rel = self.db.get(ReleaseRecord, data['release']['id'])
                self.assertEqual(rel.created_by, uid)
                self.assertEqual(self.db.get(Task, task['id']).release_record_id, rel.id)
                self.assertEqual(self.client.post('/api/task-ledger/releases', json=payload).json()['data']['added'], 0)
                self.assertEqual(rel.req_count, 1)

    def test_member_can_append_to_admin_release_but_cannot_cross_projects(self):
        first = self.task(target_version='3.27.0')
        second = self.task(target_version='3.27.0')
        foreign = self.task(project_id=2, target_version='3.27.0')
        for task in (first, second, foreign):
            self.client.patch(f"/api/tasks/{task['id']}", json={'status': 'online'})
        payload = dict(project_id=1, task_ids=[first['id']], version='3.27.0',
                       release_date=self.today, content='管理员的上线内容')
        rel = self.client.post('/api/task-ledger/releases', json=payload).json()['data']['release']
        foreign_rel = self.client.post('/api/task-ledger/releases', json=dict(payload, project_id=2,
            task_ids=[foreign['id']])).json()['data']['release']
        self.user_id = 2
        for url in ('/api/releases/products', '/api/releases'):
            self.assertEqual(self.client.get(url, params={'project_id': 1}).status_code, 200)
        appended = dict(payload, task_ids=[second['id']], release_id=rel['id'], content='成员追加的上线内容')
        self.assertEqual(self.client.post('/api/task-ledger/releases', json=dict(appended, project_id=2,
            task_ids=[foreign['id']], release_id=foreign_rel['id'])).status_code, 403)
        self.assertEqual(self.client.post('/api/task-ledger/releases', json=dict(appended,
            task_ids=[foreign['id']])).status_code, 400)
        self.assertEqual(self.client.post('/api/task-ledger/releases', json=dict(appended,
            release_id=foreign_rel['id'])).status_code, 400)
        result = self.client.post('/api/task-ledger/releases', json=appended)
        self.assertEqual(result.status_code, 200, result.text)
        saved = self.db.get(ReleaseRecord, rel['id'])
        self.assertEqual(saved.content, '管理员的上线内容\n\n成员追加的上线内容')
        self.assertEqual(saved.req_count, 2)
        self.assertEqual(saved.created_by, 1)
        self.assertEqual(self.db.get(ReleaseRecord, foreign_rel['id']).req_count, 1)

    def app_release_selection(self, title):
        proj = self.db.get(Project, 1)
        proj.name, proj.platform_type = "纳米Work APP端", "app"
        self.db.commit()
        task = self.task(title=title, target_version="1.2")
        self.client.patch(f"/api/tasks/{task['id']}", json={"status": "online"})
        return {"project_id": 1, "task_ids": [task["id"]], "version": "1.2"}

    def test_app_release_platforms_supplement_and_retry(self):
        base = self.app_release_selection("【Android】扫码登录\n【iOS】优化相册")
        url = "/api/task-ledger/app-releases"
        sections = self.client.post(url + "/preview", json=base).json()["data"]["sections"]
        self.assertEqual([(s["platform"], s["text"]) for s in sections], [("Android", "扫码登录"), ("iOS", "优化相册")])
        for section, product in zip(sections, ["纳米Work Android端", "纳米Work iOS端"]):
            payload = dict(base, release_date=self.today, products=[dict(product=product, content=section["text"])],
                           assignments={section["key"]: [product]})
            saved = self.client.post(url, json=payload)
            self.assertEqual(saved.status_code, 200, saved.text)
            rid = saved.json()["data"][0]["id"]
            record = self.client.get(f"/api/releases/{rid}").json()["data"]
            self.assertEqual((record["sub_product"], record["content"], record["req_count"]), (product, section["text"], 1))
            self.assertEqual([t["id"] for t in record["tasks"]], base["task_ids"])
            self.assertEqual(self.client.post(url, json=payload).status_code, 409)
        self.assertEqual(self.db.query(ReleaseRecord).count(), 2)

    def test_app_release_requires_assignments_and_rolls_back_batch(self):
        base = self.app_release_selection("需求概述\n【Android】扫码\n继续扫码\n【iOS】相册")
        url = "/api/task-ledger/app-releases"
        sections = self.client.post(url + "/preview", json=base).json()["data"]["sections"]
        common, android, ios = [s["key"] for s in sections]
        a, b, c = "纳米Work Android端", "360安全龙虾Android端", "纳米Work iOS端"
        drafts = [dict(product=name, content=content) for name, content in [(a, "需求概述"), (b, "扫码"), (c, "相册")]]
        payload = dict(base, release_date=self.today, products=drafts, assignments={ios: [c]})
        self.assertEqual(self.client.post(url, json=payload).status_code, 409)
        payload["assignments"].update({common: [a], android: [c]})
        self.assertEqual(self.client.post(url, json=payload).status_code, 409)
        payload["assignments"][android] = [b]
        drafts[-1]["release_id"] = 9999
        self.assertEqual(self.client.post(url, json=payload).status_code, 409)
        self.assertEqual(self.db.query(ReleaseRecord).count(), 0)
        drafts[-1].pop("release_id")
        saved = self.client.post(url, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(len(saved.json()["data"]), 3)

    def test_release_create_retry_append_and_delete(self):
        a = self.task(target_version='3.27.0'); b = self.task(title='第二项',target_version='3.27.0')
        payload = dict(project_id=1, task_ids=[a['id']], version='3.27.0', release_date=self.today, content='人工确认的上线内容')
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).status_code,400)
        for item in (a,b):
            self.client.patch(f"/api/tasks/{item['id']}",json={'status':'online'})
        result = self.client.post('/api/task-ledger/releases',json=payload)
        self.assertEqual(result.status_code,200,result.text)
        rel = result.json()['data']['release']
        self.assertEqual(rel['req_count'],1)
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).json()['data']['added'],0)
        self.assertEqual(self.db.get(ReleaseRecord,rel['id']).content, payload['content'])
        self.assertEqual(self.client.patch(f"/api/tasks/{a['id']}",json={'target_version':'other'}).status_code,400)
        payload.update(task_ids=[b['id']],content='新增内容')
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).status_code,409)
        payload['release_id'] = rel['id']
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).json()['data']['added'],1)
        detail = self.client.get(f"/api/releases/{rel['id']}").json()['data']
        self.assertEqual(detail['req_count'],2)
        self.assertEqual(detail['content'],'人工确认的上线内容\n\n新增内容')
        self.assertEqual(len(detail['tasks']),2)
        self.client.patch(f"/api/releases/{rel['id']}",json={'version':'3.28.0'})
        self.assertEqual(self.db.get(Task,a['id']).target_version,'3.28.0')
        self.client.delete(f"/api/releases/{rel['id']}")
        self.assertIsNone(self.db.get(Task,a['id']).release_record_id)
        self.assertEqual(self.db.get(Task,a['id']).target_version,'3.28.0')

    def test_digest_backfill_keep_all_platform_assignees_and_custom_products(self):
        from scripts.backfill_task_ledger import make_plan, apply_plan
        task = self.task(title='多人测试任务', assigned_to_ids=[1,2], target_version='3.27.0')
        self.client.patch(f"/api/tasks/{task['id']}", json={'risk_level':'red','assigned_to':1})
        self.assertEqual(self.db.get(Task,task['id']).assigned_to_ids,[1,2])
        digest=self.generate({'project_id':1,'task_ids':[task['id']],'report_date':self.today})
        self.assertIn('平台负责人、平台成员',digest['content'])
        self.assertIn('3.27.0',digest['content'])
        self.assertEqual(self.db.get(Task,task['id']).assigned_to_ids,[1,2])
        source={'rows':[{'source_row':2,'功能/需求':'来源简称','风险等级':'黄','测试负责人':'未知昵称'}]}
        plan=make_plan(self.db,self.db.get(Project,1),source,{'2':{'task_id':task['id'],'title':task['title']}})
        with tempfile.TemporaryDirectory() as temp:
            apply_plan(self.db,plan,Path(temp)/'backup.json')
        self.assertEqual(self.db.get(Task,task['id']).assigned_to_ids,[1,2])
        self.client.post('/api/releases/products',json={'project_id':1,'name':'平台自定义产品'})
        self.client.patch(f"/api/tasks/{task['id']}",json={'status':'online'})
        result=self.client.post('/api/task-ledger/releases',json={'project_id':1,'task_ids':[task['id']],'version':'3.27.0','release_date':self.today,'sub_product':'平台自定义产品','content':'上线'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['data']['release']['sub_product'],'平台自定义产品')

    def test_legacy_digest_deployment_gains_nullable_backup_once(self):
        old = create_engine('sqlite://')
        with old.begin() as conn:
            conn.execute(text('CREATE TABLE task_digest_deployment (publication_id INTEGER, url TEXT, hosting TEXT)'))
            conn.execute(text("INSERT INTO task_digest_deployment VALUES (1, 'old', 'nami')"))
        with patch.object(migrate, 'engine', old):
            migrate.ensure_digest_direct_url()
            migrate.ensure_digest_direct_url()
        with old.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT url, verified_direct_url FROM task_digest_deployment')).one(), ('old', None))
        old.dispose()

    def test_legacy_migration_is_additive_and_repeatable(self):
        old_engine = create_engine('sqlite://')
        with old_engine.begin() as c:
            c.execute(text('CREATE TABLE task (id INTEGER PRIMARY KEY, title VARCHAR(255), status VARCHAR(16))'))
            c.execute(text("INSERT INTO task VALUES (1,'历史任务','doing')"))
        with patch.object(migrate,'engine',old_engine):
            migrate.ensure_task_columns(); migrate.migrate_task_status()
            migrate.ensure_task_columns(); migrate.migrate_task_status()
        with old_engine.connect() as c:
            row = c.execute(text('SELECT title,status,risk_level,target_version,affects_release,sub_product FROM task')).one()
        self.assertEqual(tuple(row),('历史任务','testing',None,None,None,None))
        columns = {c['name'] for c in inspect(old_engine).get_columns('task')}
        self.assertTrue({'feedback_due_at', 'requirement_file_name', 'requirement_file'} <= columns)
        old_engine.dispose()

    def test_checklist_summary_all_dates_and_completed_today(self):
        old_date = date.today() - timedelta(days=2)
        old = self.task(title='较早完成', assigned_date=old_date.isoformat())
        current = self.task(title='今天上线', assigned_date=old_date.isoformat())
        for task_id in (old['id'], current['id']):
            row = self.db.get(Task, task_id)
            row.status = TaskStatus.online
            row.online_at = datetime.combine(old_date if task_id == old['id'] else date.today(), datetime.min.time())
            self.db.add(ChecklistItem(task_id=task_id, test_case_id=task_id, project_id=1))
        self.db.commit()
        all_summary = self.client.get('/api/tasks/checklist-summary', params={'project_id':1})
        self.assertEqual(all_summary.status_code, 200, all_summary.text)
        self.assertEqual(set(all_summary.json()['data']), {str(old['id']),str(current['id'])})
        today_summary = self.client.get('/api/tasks/checklist-summary', params={'project_id':1,'date':self.today}).json()['data']
        self.assertEqual(set(today_summary), {str(current['id'])})

    def test_release_rejects_wrong_project_version_and_oversize_atomically(self):
        task = self.task(target_version='3.27.0')
        self.client.patch(f"/api/tasks/{task['id']}", json={'status':'online'})
        payload = dict(project_id=1,task_ids=[task['id']],version='3.28.0',release_date=self.today,content='上线内容')
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).status_code,400)
        payload.update(project_id=2,version='3.27.0')
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).status_code,400)
        payload.update(project_id=1,content='中'*22000)
        self.assertEqual(self.client.post('/api/task-ledger/releases',json=payload).status_code,400)
        self.assertEqual(self.db.query(ReleaseRecord).count(),0)
        self.assertIsNone(self.db.get(Task,task['id']).release_record_id)

    def test_backfill_keeps_platform_owners_avoids_terminal_regression_and_stale_plan(self):
        from scripts.backfill_task_ledger import make_plan, apply_plan
        a = self.task(title='连接器功能回归测试', developer='平台开发名')
        b = self.task(title='已发布功能回归测试')
        self.client.patch(f"/api/tasks/{b['id']}",json={'status':'online'})
        self.task(title='重复需求'); self.task(title='重复需求')
        source={'rows':[
            {'source_row':2,'功能/需求':a['title'],'测试负责人':'飞书昵称','开发负责人':'开发简称','状态':'测试中','优先级':'P1','归属版本':'3.27.0','风险等级':'黄','动作负责人':'你','最晚反馈时间':'今日 15:00'},
            {'source_row':3,'功能/需求':b['title'],'状态':'测试完成','归属版本':'3.26.0'},
            {'source_row':4,'功能/需求':'重复需求','状态':'测试中'}]}
        plan=make_plan(self.db,self.db.get(Project,1),source)
        self.assertEqual(len(plan['changes']),2)
        self.assertEqual(len(plan['unresolved']),1)
        self.assertNotIn('status',plan['changes'][1]['values'])
        self.assertNotIn('assigned_to',plan['changes'][0]['values'])
        self.assertNotIn('developer',plan['changes'][0]['values'])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(apply_plan(self.db,plan,Path(tmp)/'backup.json'),2)
            self.assertEqual(self.db.get(Task,a['id']).assigned_to,1)
            self.assertEqual(self.db.get(Task,a['id']).developer,'平台开发名')
            self.assertEqual(self.db.get(Task,b['id']).status,TaskStatus.online)
            with self.assertRaisesRegex(ValueError,'已变化'):
                apply_plan(self.db,plan,Path(tmp)/'again.json')
            self.db.rollback()


if __name__ == '__main__':
    unittest.main()
