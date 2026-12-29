"""Regression coverage for team attribution, publication and the private entry point."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import stats
from app.core.deps import get_current_user
from app.db.session import Base, get_db
from app.models import DailyReport, EvalRun, Project, ProjectMember, ReleaseRecord, RemainingIssue, Task, TaskAssignee, User
from app.services.weekly_report import collect_week
from app.services.weekly_report_html import render_week
from app.services.weekly_report_share import share_week

MONDAY = date(2026, 12, 7)
START = datetime(2026, 12, 6, 16)  # Monday midnight in Shanghai
NOW = datetime(2026, 12, 11, 9, tzinfo=timezone.utc)
WORK = "https://work.n.cn/sharefile/p0123456789abcdef0123"
DIRECT = "https://ns.chat.360.cn/zhaomi-so/client-up/sample/index.html"


class WeeklyTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.owner = User(id=1, username="lixueyuan", name="李", password_hash="x")
        self.other = User(id=2, username="other", name="lixueyuan", password_hash="x", is_platform_admin=True)
        self.db.add_all([self.owner, self.other, User(id=3, username="idle", name="周", password_hash="x")])
        for i, name in enumerate(["桌面端", "移动端", "无权限项目", "只读项目"], 1):
            self.db.add(Project(id=i, code=f"p{i}", name=name))
        for pid, uid, role in [(1, 1, "member"), (1, 2, "member"), (1, 3, "member"),
                               (2, 1, "admin"), (4, 1, "guest")]:
            self.db.add(ProjectMember(project_id=pid, user_id=uid, role=role))
        self.db.commit()

    def task(self, title, assigned, status, updated, **kwargs):
        task = Task(project_id=1, title=title, assigned_date=assigned, assigned_by=1, assigned_to=1,
                    status=status, updated_at=updated, **kwargs)
        self.db.add(task)
        self.db.flush()
        return task

    def collect(self, now=NOW, offset=0):
        return collect_week(self.db, [1, 2], now, now.replace(tzinfo=None) + timedelta(hours=offset))

    def test_week_boundary_collaboration_and_carryover(self):
        old = START - timedelta(microseconds=1)
        friday = MONDAY - timedelta(days=3)
        shared = self.task("头像预览", MONDAY, "testing", START)
        shared.assignees = [TaskAssignee(user_id=1), TaskAssignee(user_id=2)]
        self.task("发版阻塞", friday, "blocked", old, affects_release=True, next_action="修复签名后回归")
        self.task("跨周上线", friday, "online", old, online_at=START)
        self.task("上周结束", friday, "online", old, online_at=old)
        self.task("明日安排", date(2026, 12, 12), "testing", old)
        self.db.add(DailyReport(project_id=1, task_id=shared.id, user_id=2, report_date=MONDAY,
                                summary="小头像已验证", workload_hours=2.5))
        for pid, day, version in [(2, MONDAY, "2.4"), (1, friday, "过期版本"), (1, date(2026, 12, 12), "预定版本")]:
            self.db.add(ReleaseRecord(project_id=pid, release_date=day, version=version,
                                      content="跨端同步 <script>alert(1)</script>", req_count=2))
        self.db.commit()
        report = self.collect()
        desktop = next(p for p in report.projects if p.id == 1)
        people = {p.name: p for p in desktop.people.values()}
        self.assertEqual((people["李"].assigned, people["李"].weekly_tasks, people["李"].ongoing), (1, 2, 2))
        self.assertEqual((people["lixueyuan"].assigned, people["lixueyuan"].reports), (1, 1))
        self.assertEqual((people["李"].reports, people["周"].weekly_tasks), (0, 0))
        self.assertEqual(sum(desktop.assigned_by_day.values()), 1)
        result = render_week(report)
        for phrase in ["移动端｜", "发布了 2.4", "PC 端｜", "跨周上线", "头像预览"]:
            self.assertIn(phrase, result["summary"])
        for phrase in ["发版阻塞", "修复签名后回归"]:
            self.assertNotIn(phrase, result["summary"])
        for phrase in ["2 项任务有更新", "本周上线", "&lt;script&gt;"]:
            self.assertIn(phrase, result["html"])
        self.assertIn("本周任务进展", result["html"])
        self.assertIn("头像预览", result["html"])
        for phrase in ["工时", "2.5 小时", "业务模块进展", "项任务记录", "<script>", "发版阻塞", "修复签名后回归", "上周结束", "明日安排", "预定版本", "过期版本"]:
            self.assertNotIn(phrase, result["html"])
        self.assertIn("小头像已验证", result["html"])

    def test_historical_open_tasks_are_not_weekly_progress_and_weekly_tasks_are_listed(self):
        old = START - timedelta(days=4)
        self.task("历史积压", old.date(), "testing", old, module="旧模块")
        self.task("本周回归", MONDAY, "testing", START, module="登录", progress_note="本周完成登录验证")
        self.task("本周修复", MONDAY, "closed", START, module="支付", conclusion="本周完成修复验证")
        self.db.commit()
        report = self.collect()
        desktop = next(p for p in report.projects if p.id == 1)
        result = render_week(report)
        self.assertEqual(sum(work.weekly for work in desktop.tasks), 2)
        self.assertIn("2 项任务有更新", result["html"])
        self.assertIn("2 项待跟进", result["html"])
        self.assertIn("本周任务进展", result["html"])
        self.assertIn("本周回归", result["html"])
        self.assertIn("本周修复", result["html"])
        self.assertIn("当前待跟进包含此前未结束任务", result["html"])
        self.assertNotIn("历史积压", result["summary"])
        self.assertNotIn("历史积压", result["html"])

    def test_task_update_at_database_midnight_boundary(self):
        database_midnight = START + timedelta(hours=8)
        before = self.task("边界前更新", MONDAY - timedelta(days=7), "testing",
                           database_midnight - timedelta(seconds=1))
        at = self.task("边界时更新", MONDAY - timedelta(days=7), "testing", database_midnight)
        self.db.commit()
        report = self.collect(START.replace(tzinfo=timezone.utc), offset=8)
        tasks = {work.task.title: work for project in report.projects for work in project.tasks}
        self.assertFalse(tasks[before.title].weekly)
        self.assertTrue(tasks[at.title].weekly)

    def test_task_and_report_people_must_belong_to_the_project(self):
        outsider = User(id=4, username="outsider", name="跨项目成员", password_hash="x")
        self.db.add_all([outsider, ProjectMember(project_id=2, user_id=4, role="member")])
        task = Task(project_id=1, title="跨项目指派", assigned_date=MONDAY, assigned_by=1,
                    assigned_to=4, status="testing", updated_at=START)
        self.db.add(task)
        self.db.flush()
        self.db.add(DailyReport(project_id=1, task_id=task.id, user_id=4, report_date=MONDAY,
                                summary="跨项目日报"))
        self.db.commit()
        report = self.collect()
        desktop = next(project for project in report.projects if project.id == 1)
        self.assertNotIn(4, desktop.people)
        self.assertEqual(desktop.people[1].reports, 0)
        page = render_week(report)["html"]
        pc = page.split('<section class="attribution-region" id="platform-pc"', 1)[1]
        self.assertNotIn("跨项目成员", pc)
        self.assertIn("跨项目日报", pc)

    def test_open_remaining_issues_are_grouped_and_empty_issue_sections_are_hidden(self):
        task = self.task("问题关联任务", MONDAY, "testing", START)
        self.db.flush()
        report = DailyReport(project_id=1, task_id=task.id, user_id=1, report_date=MONDAY,
                             summary="已记录问题")
        self.db.add(report)
        self.db.flush()
        self.db.add_all([
            RemainingIssue(project_id=1, report_id=report.id, task_id=task.id,
                           title="登录阻塞", severity="blocker", status="open", owner=1,
                           created_at=START),
            RemainingIssue(project_id=1, task_id=task.id,
                           title="样式问题", description="按钮间距需要调整", severity="minor",
                           status="open", created_at=START + timedelta(days=1)),
            RemainingIssue(project_id=1, task_id=task.id,
                           title="已解决问题", severity="major", status="resolved", created_at=START),
            RemainingIssue(project_id=3, report_id=report.id,
                           title="日报关联问题", severity="major", status="open", created_at=START),
            RemainingIssue(project_id=3, title="不可见问题", severity="blocker", status="open", created_at=START),
        ])
        self.db.commit()
        result = render_week(self.collect())
        self.assertIn("当前有 3 项未关闭遗留问题", result["summary"])
        self.assertIn("遗留问题", result["html"])
        self.assertIn("登录阻塞", result["html"])
        self.assertIn("样式问题", result["html"])
        self.assertIn("日报关联问题", result["html"])
        self.assertIn("本周新增", result["html"])
        self.assertIn("负责人 李", result["html"])
        self.assertNotIn("已解决问题", result["html"])
        self.assertNotIn("不可见问题", result["html"])
        self.assertNotIn("<p></p>", result["html"])
        mobile = result["html"].split('<article id="project-2"', 1)[1].split("</article>", 1)[0]
        self.assertNotIn("遗留问题", mobile)
        self.assertNotIn('<div class="status-bar"></div>', mobile)

    def test_eval_runs_are_not_part_of_weekly_report(self):
        self.db.add(EvalRun(project_id=3, enqueued_by=2, status="running",
                            created_at=NOW.replace(tzinfo=None), updated_at=NOW.replace(tzinfo=None)))
        self.db.commit()
        report = collect_week(self.db, [3], NOW, NOW.replace(tzinfo=None) + timedelta(hours=8))
        result = render_week(report)
        self.assertEqual(result["summary"], "本周暂无发版记录，平台也未记录任务进展。")
        self.assertNotIn("测评", result["html"])

    def request(self, user):
        app = FastAPI()
        app.include_router(stats.router)
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: user
        with TestClient(app) as client:
            return client.post("/api/stats/weekly-report?project_id=3")

    def test_other_admin_with_matching_display_name_cannot_publish(self):
        with patch("app.services.weekly_report_share.publish_digest_html") as upload:
            response = self.request(self.other)
        self.assertEqual(response.status_code, 403)
        upload.assert_not_called()

    def test_only_includes_projects_the_account_can_publish(self):
        for i in range(1, 5):
            self.db.add(ReleaseRecord(project_id=i, release_date=MONDAY, version="1.0"))
        self.db.commit()
        with patch("app.services.weekly_report.current_week",
                   side_effect=lambda db, ids: collect_week(db, ids, NOW, NOW.replace(tzinfo=None))), \
                patch("app.services.weekly_report_share.publish_digest_html", return_value=(WORK, "nami", DIRECT)):
            response = self.request(self.owner)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["share_url"], WORK)
        for name in ["桌面端", "移动端"]:
            self.assertIn(name, data["html"])
        for name in ["无权限项目", "只读项目"]:
            self.assertNotIn(name, data["html"])

    def test_publication_recovery_and_changed_content(self):
        results = [(DIRECT, "nami_pending", None), (DIRECT, "nami_direct", DIRECT),
                   (WORK, "nami", DIRECT), (WORK, "nami", DIRECT), (None, "nami_pending", None)]
        with patch("app.services.weekly_report_share.publish_digest_html", side_effect=results) as upload:
            links = [share_week(self.db, body)["share_url"] for body in ("v1", "v1", "v1", "v1", "v2")]
        self.assertEqual(links, [None, DIRECT, WORK, WORK, None])
        self.assertEqual([call.args for call in upload.call_args_list],
                         [("v1", None, None), ("v1", DIRECT, None), ("v1", DIRECT, DIRECT),
                          ("v1", WORK, DIRECT), ("v2", None, None)])

    def test_archived_project_keeps_this_weeks_delivery_and_excludes_stale_risks(self):
        self.db.get(Project, 1).status = "archived"
        old = START - timedelta(days=4)
        self.task("旧卡点", old.date(), "blocked", old)
        self.task("归档前交付", MONDAY, "online", START, online_at=START)
        self.db.commit()
        result = render_week(self.collect())
        self.assertIn("归档前交付", result["html"])
        self.assertIn("项目已归档", result["html"])
        self.assertNotIn("旧卡点", result["html"])

    def test_platforms_and_cross_project_member_charts(self):
        # Explicit metadata takes precedence over a legacy project name.
        self.db.get(Project, 1).name = "桌面端兼容专项"
        self.db.get(Project, 1).platform_type = "app"
        self.db.get(Project, 2).name = "工作台 PC端"
        first = self.task("验证相册上传", MONDAY, "testing", START, module="附件", progress_note="相册选择已验证")
        second = self.task("验证批量下载", MONDAY, "ready_online", START, module="文件传输")
        second.project_id = 2
        for pid, task, hours in [(1, first, 2.5), (2, second, 4)]:
            self.db.add(DailyReport(project_id=pid, task_id=task.id, user_id=1, report_date=MONDAY, workload_hours=hours))
        self.db.commit()
        result = self.collect()
        by_id = {p.id: p for p in result.projects}
        self.assertEqual((by_id[1].platform, by_id[2].platform), ("app", "pc"))
        self.assertEqual([(by_id[i].people[1].weekly_tasks, by_id[i].people[1].reports) for i in (1, 2)],
                         [(1, 1), (1, 1)])
        page = render_week(result)["html"]
        mobile, pc = page.split('<section class="attribution-region" id="platform-pc"')
        mobile = mobile.split('<section class="attribution-region" id="platform-app"')[1]
        for section, columns in [(mobile, 2), (pc, 2)]:
            table = section.split("<table aria-label=", 1)[1].split("</table>", 1)[0]
            self.assertEqual(table.count('<th scope="col">'), columns + 1)
            self.assertEqual(table.count('<td class="metric '), columns)
            self.assertNotIn("新下发测评", table)
            self.assertIn(f"--workload-columns:{columns}", section)
        self.assertIn("附件", mobile)
        self.assertNotIn("2.5 小时", mobile)
        self.assertNotIn("验证批量下载", mobile)
        self.assertIn("文件传输", pc)
        self.assertNotIn("4 小时", pc)
        self.assertNotIn("2.5 小时", pc)
        self.assertNotIn("验证相册上传", pc)
        self.assertIn((Path(__file__).resolve().parents[1] / "skill_adapters/feature_report.css").read_text(), page)

    def test_disabled_people_cannot_reenter_from_history_or_responsibility_fields(self):
        self.other.name = "离职成员"
        self.other.status = "disabled"
        shared = self.task("扫码登录", MONDAY, "blocked", START, module="登录",
                           next_action="复验扫码", action_owner="离职成员、客户端组")
        shared.assignees = [TaskAssignee(user_id=2)]
        self.db.add(DailyReport(project_id=1, task_id=shared.id, user_id=2, report_date=MONDAY,
                                workload_hours=7, summary="登录页可以打开"))
        self.db.commit()
        report = self.collect()
        desktop = next(p for p in report.projects if p.id == 1)
        self.assertNotIn(2, desktop.people)
        self.assertEqual(desktop.people[1].reports, 0)
        self.assertEqual(desktop.people[1].weekly_tasks, 1)
        result = render_week(report)
        for value in (result["html"], result["summary"]):
            self.assertNotIn("离职成员", value)
            self.assertIn("客户端组", value)
        self.assertIn("登录页可以打开", result["html"])
        self.assertNotIn("7 小时", result["html"])

    def test_chart_scales_two_metrics_without_hours(self):
        a = self.task("共享任务", MONDAY, "testing", START, module="账号")
        a.assignees = [TaskAssignee(user_id=2)]
        b = self.task("另一项任务", MONDAY, "testing", START)
        self.db.add(DailyReport(project_id=1, task_id=b.id, user_id=1, report_date=MONDAY, workload_hours=0))
        self.db.commit()
        page = render_week(self.collect())["html"]
        self.assertIn('aria-label="桌面端成员工作量条形图"', page)
        table = page.split('aria-label="桌面端成员工作量条形图">')[1].split("</table>")[0]
        for member, fill in [("李", "100.00%"), ("lixueyuan", "50.00%")]:
            row = table.split(f'<th scope="row">{member}<small>')[1].split("</tr>")[0]
            task_cell = row.split('<td class="metric weekly_tasks">')[1].split("</td>")[0]
            self.assertIn(f'width:{fill}', task_cell)
            self.assertEqual(row.count('<td class="metric '), 2)
        self.assertNotIn("未填报", table)
        self.assertNotIn("小时", table)
        self.assertNotIn("工时", page)
        self.assertNotIn("周<small>", table)

    def test_unclassified_projects_have_their_own_section(self):
        self.db.get(Project, 2).name = "移动端与桌面端联调"
        self.db.commit()
        result = render_week(self.collect())
        self.assertIn('id="platform-other"', result["html"])
        self.assertNotIn('id="platform-app"', result["html"])
        self.assertIn("未分类项目｜", result["summary"])

    def test_empty_week(self):
        result = render_week(self.collect())
        for line in result["summary"].splitlines():
            self.assertIn("本周暂无发版记录，平台也未记录任务进展。", line)
        self.assertNotIn("测评", result["summary"])
        self.assertIn("本周暂无个人工作记录", result["html"])
