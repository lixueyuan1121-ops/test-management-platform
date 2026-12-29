"""Build the team weekly from dated platform records and the current task ledger."""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.enums import IssueStatus, ProjectStatus, TaskStatus, UserStatus
from app.db.clock import db_now
from app.models import DailyReport, Project, ProjectMember, ReleaseRecord, RemainingIssue, Task, User
from app.services.team_activity import SHANGHAI


@dataclass
class PersonWork:
    name: str = ""
    weekly_tasks: int = 0
    assigned: int = 0
    ongoing: int = 0
    reports: int = 0
    focus_areas: list[str] = field(default_factory=list)


@dataclass
class TaskWork:
    task: Task
    action_owner: str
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
class IssueWork:
    issue: RemainingIssue
    owner_name: str = ""
    new: bool = False


@dataclass
class ProjectWork:
    id: int
    name: str
    platform: str
    archived: bool
    people: dict[int, PersonWork] = field(default_factory=dict)
    assigned_by_day: Counter = field(default_factory=Counter)
    tasks: list[TaskWork] = field(default_factory=list)
    releases: list[ReleaseRecord] = field(default_factory=list)
    issues: list[IssueWork] = field(default_factory=list)


@dataclass
class WeeklyReport:
    start: date
    end: date
    projects: list[ProjectWork]


def _platform(project):
    if project.platform_type in ("app", "pc"):
        return project.platform_type
    # Older projects can have an explicit platform in the name and no platform_type.
    mobile = re.search(r"移动端|手机端|(?:app|ios|android|安卓)端", project.name, re.I)
    desktop = re.search(r"桌面端|电脑端|(?:pc|windows|macos)端", project.name, re.I)
    if bool(mobile) == bool(desktop):
        return ""
    return "app" if mobile else "pc"


def collect_week(db: Session, project_ids: list[int], now: datetime, database_now: datetime) -> WeeklyReport:
    today = now.astimezone(SHANGHAI).date()
    monday = today - timedelta(days=today.weekday())
    start = datetime.combine(monday, time.min, SHANGHAI).astimezone(timezone.utc).replace(tzinfo=None)
    end = now.astimezone(timezone.utc).replace(tzinfo=None)
    # Terminal task times are UTC. Database-generated timestamps use the DB session timezone.
    offset = timedelta(minutes=round((database_now - end).total_seconds() / 60))
    db_start, db_end = start + offset, end + offset

    projects = {p.id: ProjectWork(p.id, p.name, _platform(p), p.status == ProjectStatus.archived)
                for p in db.query(Project).filter(Project.id.in_(project_ids)).order_by(Project.name, Project.id)}
    roster = (db.query(ProjectMember.project_id, User.id, User.name).join(User, User.id == ProjectMember.user_id)
              .filter(ProjectMember.project_id.in_(project_ids), User.status == UserStatus.active))
    member_ids: dict[int, set[int]] = defaultdict(set)
    for pid, uid, name in roster:
        member_ids[pid].add(uid)
        if not projects[pid].archived:
            projects[pid].people[uid] = PersonWork(name=name)

    reports = defaultdict(list)
    feedback = (db.query(DailyReport, User.name, User.status).join(User, User.id == DailyReport.user_id)
                .join(Task, Task.id == DailyReport.task_id)
                .filter(DailyReport.project_id.in_(project_ids), Task.project_id == DailyReport.project_id,
                        DailyReport.report_date.between(monday, today))
                .order_by(DailyReport.report_date, DailyReport.id))
    for row, name, status in feedback:
        reports[row.task_id].append(row)
        if status == UserStatus.active and row.user_id in member_ids[row.project_id]:
            person = projects[row.project_id].people.setdefault(row.user_id, PersonWork(name=name))
            person.reports += 1

    for release in db.query(ReleaseRecord).filter(ReleaseRecord.project_id.in_(project_ids),
            ReleaseRecord.release_date.between(monday, today)).order_by(
                ReleaseRecord.release_date.desc(), ReleaseRecord.id.desc()):
        projects[release.project_id].releases.append(release)

    issue_ids = {
        iid for (iid,) in db.query(RemainingIssue.id)
        .filter(RemainingIssue.project_id.in_(project_ids), RemainingIssue.status == IssueStatus.open)
        .all()
    }
    task_issue_ids = {
        iid for (iid,) in db.query(RemainingIssue.id).join(Task, Task.id == RemainingIssue.task_id)
        .filter(Task.project_id.in_(project_ids), RemainingIssue.status == IssueStatus.open)
        .all()
    }
    report_issue_ids = {
        iid for (iid,) in db.query(RemainingIssue.id).join(DailyReport, DailyReport.id == RemainingIssue.report_id)
        .filter(DailyReport.project_id.in_(project_ids), RemainingIssue.status == IssueStatus.open)
        .all()
    }
    issue_ids.update(task_issue_ids | report_issue_ids)
    issues = (db.query(RemainingIssue).filter(RemainingIssue.id.in_(issue_ids))
              .order_by(RemainingIssue.created_at.desc(), RemainingIssue.id.desc()).all()) if issue_ids else []
    owner_ids = {issue.owner for issue in issues if issue.owner}
    owner_names = dict(db.query(User.id, User.name).filter(User.id.in_(owner_ids)).all()) if owner_ids else {}
    issue_task_ids = {issue.task_id for issue in issues if issue.task_id}
    issue_report_ids = {issue.report_id for issue in issues if issue.report_id}
    task_project_ids = (dict(db.query(Task.id, Task.project_id).filter(Task.id.in_(issue_task_ids)).all())
                        if issue_task_ids else {})
    report_project_ids = (dict(db.query(DailyReport.id, DailyReport.project_id)
                               .filter(DailyReport.id.in_(issue_report_ids)).all())
                          if issue_report_ids else {})
    for issue in issues:
        project_id = issue.project_id if issue.project_id in projects else (
            task_project_ids.get(issue.task_id) or report_project_ids.get(issue.report_id))
        project = projects.get(project_id)
        if project is None:
            continue
        created = issue.created_at
        project.issues.append(IssueWork(
            issue=issue,
            owner_name=owner_names.get(issue.owner, ""),
            new=isinstance(created, datetime) and db_start <= created <= db_end,
        ))

    active_ids = [pid for pid, p in projects.items() if not p.archived]

    terminal = (TaskStatus.online, TaskStatus.closed)
    # Use a subquery instead of a bound parameter per report for large teams.
    reported_ids = (db.query(DailyReport.task_id).join(Task, Task.id == DailyReport.task_id)
                    .filter(DailyReport.project_id.in_(project_ids), Task.project_id == DailyReport.project_id,
                            DailyReport.report_date.between(monday, today)))
    tasks = db.query(Task).filter(Task.project_id.in_(project_ids), Task.assigned_date <= today, or_(
        Task.project_id.in_(active_ids) & Task.status.notin_(terminal), Task.assigned_date >= monday, Task.updated_at.between(db_start, db_end),
        Task.online_at.between(start, end), Task.closed_at.between(start, end), Task.id.in_(reported_ids),
    )).order_by(Task.project_id, Task.id).all()
    ids = set()
    action_labels = set()
    for task in tasks:
        ids.update(task.assigned_to_ids)
        action_labels.update(label.lstrip("@") for label in _action_labels(task.action_owner))
    # Action owners can be free-text team names. Remove recognized disabled accounts only.
    users = db.query(User.id, User.name, User.username, User.status).filter(or_(
        User.id.in_(ids), User.name.in_(action_labels), User.username.in_(action_labels)))
    names, disabled_labels, active_labels = {}, set(), set()
    for uid, name, username, status in users:
        if status == UserStatus.active:
            names[uid] = name
            active_labels.update((name, username))
        else:
            disabled_labels.update((name, username))
    disabled_labels -= active_labels

    for task in tasks:
        assigned = monday <= task.assigned_date
        events = [t for t in (task.online_at, task.closed_at) if isinstance(t, datetime)]
        weekly = bool(assigned or reports[task.id] or any(start <= t <= end for t in events)
                      or (isinstance(task.updated_at, datetime) and db_start <= task.updated_at <= db_end))
        owner_ids = [uid for uid in task.assigned_to_ids
                     if uid in names and uid in member_ids[task.project_id]]
        action_owner = "、".join(label for label in _action_labels(task.action_owner)
                                if label.lstrip("@") not in disabled_labels)
        went_online = isinstance(task.online_at, datetime) and start <= task.online_at <= end
        project = projects[task.project_id]
        work = TaskWork(task, action_owner, weekly, went_online, project.archived, reports[task.id])
        project.tasks.append(work)
        if assigned:
            project.assigned_by_day[task.assigned_date] += 1
        for uid in owner_ids:
            person = project.people.setdefault(uid, PersonWork(name=names[uid]))
            if weekly:
                area = (task.module or "").strip() or task.title
                if area not in person.focus_areas and len(person.focus_areas) < 2:
                    person.focus_areas.append(area)
            person.weekly_tasks += int(weekly)
            person.assigned += int(assigned)
            person.ongoing += int(work.open)
    return WeeklyReport(monday, today, list(projects.values()))


def _action_labels(value):
    return [label.strip() for label in re.split(r"[,，、;；/\n]", value or "") if label.strip()]


def current_week(db, project_ids):
    now = datetime.now(timezone.utc)
    return collect_week(db, project_ids, now, db_now(db))
