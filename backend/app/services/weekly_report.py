"""Build the team weekly from dated platform records and the current task ledger."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.core.enums import EvalRunStatus, ProjectStatus, TaskStatus, UserStatus
from app.db.clock import db_now
from app.models import DailyReport, EvalQuery, EvalRun, EvalTask, Project, ProjectMember, ReleaseRecord, Task, User
from app.services.team_activity import SHANGHAI


@dataclass
class PersonWork:
    name: str = ""
    weekly_tasks: int = 0
    assigned: int = 0
    ongoing: int = 0
    eval_runs: int = 0
    hours: Decimal = Decimal(0)
    reports: int = 0
    highlights: list[str] = field(default_factory=list)


@dataclass
class TaskWork:
    task: Task
    owners: str
    weekly: bool
    went_online: bool
    archived: bool
    reports: list

    @property
    def open(self):
        return not self.archived and self.task.status not in (TaskStatus.online, TaskStatus.closed)

    @property
    def risk(self):
        t = self.task
        return self.open and (t.status in (TaskStatus.at_risk, TaskStatus.blocked)
                              or t.risk_level in ("red", "yellow") or t.affects_release is True)


@dataclass
class ProjectWork:
    name: str
    archived: bool
    tasks: list[TaskWork] = field(default_factory=list)
    evaluations: dict = field(default_factory=dict)
    releases: list[ReleaseRecord] = field(default_factory=list)
    eval_runs: int = 0


@dataclass
class WeeklyReport:
    start: date
    end: date
    projects: list[ProjectWork]
    people: list[PersonWork]
    assigned_by_day: Counter


def collect_week(db: Session, project_ids: list[int], now: datetime, database_now: datetime) -> WeeklyReport:
    today = now.astimezone(SHANGHAI).date()
    monday = today - timedelta(days=today.weekday())
    start = datetime.combine(monday, time.min, SHANGHAI).astimezone(timezone.utc).replace(tzinfo=None)
    end = now.astimezone(timezone.utc).replace(tzinfo=None)
    # Terminal task times are UTC. Database-generated timestamps use the DB session timezone.
    offset = timedelta(minutes=round((database_now - end).total_seconds() / 60))
    db_start, db_end = start + offset, end + offset

    projects = {p.id: ProjectWork(p.name, p.status == ProjectStatus.archived) for p in db.query(Project).filter(
        Project.id.in_(project_ids)).order_by(Project.name, Project.id)}
    people = defaultdict(PersonWork)
    members = db.query(User.id, User.name).join(ProjectMember).join(
        Project, Project.id == ProjectMember.project_id).filter(
        ProjectMember.project_id.in_(project_ids), Project.status == ProjectStatus.active,
        User.status == UserStatus.active).distinct()
    for uid, name in members:
        people[uid].name = name

    reports = defaultdict(list)
    for row in db.query(DailyReport).filter(DailyReport.project_id.in_(project_ids),
            DailyReport.report_date.between(monday, today)).order_by(DailyReport.report_date, DailyReport.id):
        reports[row.task_id].append(row)
        person = people[row.user_id]
        person.hours += row.workload_hours or 0
        person.reports += 1

    for release in db.query(ReleaseRecord).filter(ReleaseRecord.project_id.in_(project_ids),
            ReleaseRecord.release_date.between(monday, today)).order_by(
                ReleaseRecord.release_date.desc(), ReleaseRecord.id.desc()):
        projects[release.project_id].releases.append(release)

    active_ids = [pid for pid, p in projects.items() if not p.archived]

    # Group in SQL without loading run payloads, transcripts or attachments.
    new_run = EvalRun.created_at.between(db_start, db_end)
    active_states = (EvalRunStatus.pending, EvalRunStatus.running, EvalRunStatus.judging)
    title = func.coalesce(EvalTask.name, EvalQuery.title, "未命名测评")
    evaluations = (db.query(EvalRun.project_id, EvalRun.enqueued_by, title.label("title"), EvalRun.status,
                            func.count().label("total"), func.sum(case((new_run, 1), else_=0)).label("dispatched"))
                   .outerjoin(EvalTask, EvalTask.id == EvalRun.eval_task_id)
                   .outerjoin(EvalQuery, EvalQuery.id == EvalRun.eval_query_id)
                   .filter(EvalRun.project_id.in_(project_ids), EvalRun.created_at <= db_end,
                           or_(new_run, EvalRun.project_id.in_(active_ids) & EvalRun.status.in_(active_states),
                               func.coalesce(EvalRun.finished_at, EvalRun.updated_at).between(db_start, db_end)))
                   .group_by(EvalRun.project_id, EvalRun.enqueued_by, title, EvalRun.status)
                   .order_by(EvalRun.project_id, title, EvalRun.enqueued_by, EvalRun.status))
    for pid, uid, name, state, total, new in evaluations:
        project = projects[pid]
        project.eval_runs += int(new)
        project.evaluations.setdefault(name, Counter())[state.value] += total
        person = people[uid]
        person.eval_runs += int(new)
        if name not in person.highlights and len(person.highlights) < 2:
            person.highlights.append(name)

    terminal = (TaskStatus.online, TaskStatus.closed)
    # Use a subquery instead of a bound parameter per report for large teams.
    reported_ids = db.query(DailyReport.task_id).filter(DailyReport.project_id.in_(project_ids),
                                                       DailyReport.report_date.between(monday, today))
    tasks = db.query(Task).filter(Task.project_id.in_(project_ids), Task.assigned_date <= today, or_(
        Task.project_id.in_(active_ids) & Task.status.notin_(terminal), Task.assigned_date >= monday, Task.updated_at.between(db_start, db_end),
        Task.online_at.between(start, end), Task.closed_at.between(start, end), Task.id.in_(reported_ids),
    )).order_by(Task.project_id, Task.id).all()
    ids = set(people)
    for task in tasks:
        ids.update(task.assigned_to_ids)
    ids.discard(None)
    names = dict(db.query(User.id, User.name).filter(User.id.in_(ids)).all())
    daily = Counter()
    for task in tasks:
        assigned = monday <= task.assigned_date
        events = [t for t in (task.online_at, task.closed_at) if isinstance(t, datetime)]
        weekly = bool(assigned or reports[task.id] or any(start <= t <= end for t in events)
                      or (isinstance(task.updated_at, datetime) and db_start <= task.updated_at <= db_end))
        owner_ids = task.assigned_to_ids
        went_online = isinstance(task.online_at, datetime) and start <= task.online_at <= end
        work = TaskWork(task, "、".join(names[uid] for uid in owner_ids) or "待分配",
                        weekly, went_online, projects[task.project_id].archived, reports[task.id])
        projects[task.project_id].tasks.append(work)
        if assigned:
            daily[task.assigned_date] += 1
        for uid in owner_ids or [None]:
            person = people[uid]
            if weekly and len(person.highlights) < 2:
                person.highlights.append(task.title)
            person.weekly_tasks += int(weekly)
            person.assigned += int(assigned)
            person.ongoing += int(work.open)
    for uid, person in people.items():
        person.name = names.get(uid) or "未指定负责人"
    return WeeklyReport(monday, today, list(projects.values()),
                        [people[uid] for uid in sorted(people, key=lambda k: (k is None, people[k].name, k))], daily)


def current_week(db, project_ids):
    now = datetime.now(timezone.utc)
    return collect_week(db, project_ids, now, db_now(db))
