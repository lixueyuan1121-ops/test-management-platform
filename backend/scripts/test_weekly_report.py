"""Regression coverage for team attribution, publication and the private entry point."""
from datetime import date, datetime, timedelta, timezone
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
from app.models import DailyReport, EvalRun, EvalTask, Project, ProjectMember, ReleaseRecord, Task, TaskAssignee, User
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
        people = {p.name: p for p in report.people}
        self.assertEqual((people["李"].assigned, people["李"].weekly_tasks, people["李"].ongoing), (1, 2, 2))
        self.assertEqual((people["lixueyuan"].assigned, people["lixueyuan"].hours), (1, 2.5))
        self.assertEqual((people["李"].hours, people["周"].weekly_tasks), (0, 0))
        self.assertEqual(sum(report.assigned_by_day.values()), 1)
        result = render_week(report)
        for phrase in ["2 项任务", "1 项上线", "移动端 2.4", "发版阻塞", "修复签名后回归"]:
            self.assertIn(phrase, result["summary"])
        for phrase in ["小头像已验证", "跨周待跟进", "2.5 小时", "&lt;script&gt;"]:
            self.assertIn(phrase, result["html"])
        for phrase in ["<script>", "上周结束", "明日安排", "预定版本", "过期版本"]:
            self.assertNotIn(phrase, result["html"])

    def test_monday_midnight_db_timezone_and_evaluations(self):
        self.db.add(EvalTask(id=1, name="多轮对话", project_id=1, created_by=2))
        local_start = START + timedelta(hours=8)
        for delta, state in [(-1, "judged"), (0, "judged"), (-2, "running"), (10, "failed")]:
            stamp = local_start + timedelta(seconds=delta)
            self.db.add(EvalRun(project_id=1, enqueued_by=2, eval_task_id=1, status=state,
                                created_at=stamp, updated_at=stamp))
        self.db.commit()
        report = self.collect(START.replace(tzinfo=timezone.utc), offset=8)
        self.assertEqual((report.start, report.end), (MONDAY, MONDAY))
        project = next(p for p in report.projects if p.name == "桌面端")
        self.assertEqual(project.eval_runs, 1)
        self.assertEqual(project.evaluations["多轮对话"], {"running": 1, "judged": 1})
        self.assertIn("团队还下发了 1 次对话测评", render_week(report)["summary"])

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

    def test_empty_week(self):
        result = render_week(self.collect())
        self.assertIn("本周暂无发版记录", result["summary"])
        self.assertIn("暂无需要跟进的项目", result["html"])
