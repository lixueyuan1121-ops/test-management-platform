"""Run from backend with .venv/bin/python -m unittest scripts.test_team_activity."""
from datetime import date, datetime, time, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.sqlite import DATETIME
from sqlalchemy.orm import Session

from app.api.stats import team_activity
from app.core.enums import ProjectRole, UserStatus
from app.db.session import Base
from app.models import EvalRun, EvalTask, Project, ProjectMember, ReleaseRecord, Task, User
from app.models.task import TaskAssignee
from app.services.team_activity import SHANGHAI


class TeamActivityTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.users = [User(id=i, username=f"u{i}", name=f"成员{i}", password_hash="x") for i in range(1, 5)]
        self.db.add_all(self.users)
        for i in (1, 2):
            self.db.add(Project(id=i, name=f"项目{i}", code=f"p{i}"))
        for uid, role in [(1, ProjectRole.admin), (2, ProjectRole.member), (3, ProjectRole.guest)]:
            self.db.add(ProjectMember(project_id=1, user_id=uid, role=role))
        self.db.commit()

    def board(self, uid=3):
        return team_activity(1, self.db, self.users[uid - 1])["data"]

    def test_visibility_roster_and_boundary(self):
        today = datetime.now(SHANGHAI).date()
        boundary = datetime.combine(today - timedelta(days=6), time.min, SHANGHAI)
        utc = boundary.astimezone(timezone.utc).replace(tzinfo=None)
        old = utc - timedelta(seconds=1)
        for i, (pid, owner, state, stamp) in enumerate([
            (1, 1, "testing", old), (1, 2, "closed", utc), (1, 2, "online", old),
            (2, 1, "testing", utc), (1, None, "unassigned", old),
        ], 1):
            self.db.add(Task(id=i, project_id=pid, assigned_by=1, assigned_to=owner,
                             title=f"任务{i}", assigned_date=date(2020, 1, 1), status=state,
                             closed_at=stamp if state == "closed" else None,
                             online_at=stamp if state == "online" else None))
        self.db.add(TaskAssignee(task_id=1, user_id=2))
        self.db.add_all([ReleaseRecord(project_id=pid, version=f"v{i}", release_date=today)
                         for i, pid in enumerate([1, 1, 1, 1, 2])])
        self.db.commit()
        board = self.board()
        rows = {m["user_id"]: m for m in board["members"]}
        self.assertEqual([i["id"] for i in rows[1]["active"]], [1])
        self.assertEqual([i["id"] for i in rows[2]["active"]], [1])
        self.assertEqual([i["id"] for i in rows[2]["recent"]], [2])
        self.assertNotIn(None, rows)
        self.assertTrue(any(i["id"] == 5 and i["unassigned"] for i in board["other_activity"]["active"]))
        self.assertEqual(rows[3]["active"] + rows[3]["recent"], [])
        self.assertEqual([r["version"] for r in board["releases"]], ["v3", "v2", "v1"])
        self.assertEqual(self.board(1), board)
        with self.assertRaises(HTTPException) as denied:
            self.board(4)
        self.assertEqual(denied.exception.status_code, 403)

    def test_only_enabled_members_of_selected_project_appear(self):
        self.users[1].status = UserStatus.disabled
        self.db.add(ProjectMember(project_id=2, user_id=4, role=ProjectRole.member))
        self.db.add_all([
            Task(project_id=1, assigned_by=1, assigned_to=2, title="已禁用人员的任务", assigned_date=date.today()),
            EvalRun(project_id=1, enqueued_by=4, status="running"),
            EvalRun(project_id=2, enqueued_by=4, status="running"),
        ])
        self.db.commit()
        board = self.board()
        self.assertEqual({m["user_id"] for m in board["members"]}, {1, 3})
        self.assertCountEqual([i["kind"] for i in board["other_activity"]["active"]], ["task", "eval"])
        self.assertFalse(any(i["unassigned"] for i in board["other_activity"]["active"]))
        second = team_activity(2, self.db, self.users[3])["data"]
        self.assertEqual([m["user_id"] for m in second["members"]], [4])
        self.assertEqual(len(second["members"][0]["active"]), 1)
        self.assertEqual(second["other_activity"]["active"], [])

    def test_database_returns_text_timestamps(self):
        # Retain the real SQL and grouping but let the DB adapter return its native text.
        utc = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        local = utc + timedelta(hours=8)
        self.db.add_all([
            Task(id=1, project_id=1, assigned_by=2, assigned_to=2, title="进行中",
                 assigned_date=utc.date(), status="testing", updated_at=local),
            Task(id=2, project_id=1, assigned_by=2, assigned_to=2, title="已上线",
                 assigned_date=utc.date(), status="online", online_at=utc),
            EvalRun(project_id=1, enqueued_by=2, status="done", finished_at=local),
        ])
        self.db.commit()
        with patch.object(DATETIME, "result_processor", return_value=None), patch(
            "app.services.team_activity.db_now", return_value=local
        ):
            member = next(m for m in self.board()["members"] if m["user_id"] == 2)
        self.assertEqual([i["title"] for i in member["active"]], ["进行中"])
        self.assertCountEqual([i["kind"] for i in member["recent"]], ["task", "eval"])
        for item in member["active"] + member["recent"]:
            self.assertEqual(item["when"], utc.replace(tzinfo=timezone.utc))

    def test_active_eval_with_legacy_zero_date(self):
        self.db.add(EvalRun(id=1, project_id=1, enqueued_by=2, status="running"))
        self.db.flush()
        self.db.execute(text("UPDATE eval_run SET updated_at='0000-00-00 00:00:00' WHERE id=1"))
        self.db.commit()
        with patch.object(DATETIME, "result_processor", return_value=None):
            member = next(m for m in self.board()["members"] if m["user_id"] == 2)
        self.assertEqual(len(member["active"]), 1)
        self.assertIsNone(member["active"][0]["when"])

    def test_eval_batch_attribution_and_mixed_results(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        old = now - timedelta(days=12)
        self.db.add(EvalTask(id=1, project_id=1, name="多轮对话", created_by=1))
        for batch, state, stamp in [("a", "running", old), ("a", "done", old),
                                    ("b", "failed", now), ("b", "done", old),
                                    (None, "done", now), (None, "cancelled", now),
                                    ("old", "done", old)]:
            self.db.add(EvalRun(batch_id=batch, eval_task_id=1, project_id=1,
                                enqueued_by=2, status=state, updated_at=stamp,
                                finished_at=None if state == "running" else stamp))
        self.db.commit()
        member = next(m for m in self.board()["members"] if m["user_id"] == 2)
        self.assertEqual(len(member["active"]), 1)
        self.assertIn("1/2 项", member["active"][0]["note"])
        self.assertEqual(member["active"][0]["title"], "多轮对话")
        self.assertEqual(len(member["recent"]), 3)
        mixed = next(i for i in member["recent"] if i["batch_id"] == "b")
        self.assertIn("失败 1 项", mixed["note"])
        self.assertEqual(mixed["status"], "已结束")
