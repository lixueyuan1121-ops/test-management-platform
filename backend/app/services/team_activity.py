"""项目工作台的只读视图。任务按测试负责人，测评按实际下发人归集。"""
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.core.enums import EvalRunStatus, TaskStatus, UserStatus
from app.db.clock import db_now
from app.models import EvalQuery, EvalRun, EvalTask, ProjectMember, ReleaseRecord, Task, User

SHANGHAI = timezone(timedelta(hours=8))


def _utc_stamp(value, offset=timedelta(0)):
    """驱动可能返回日期文本；MySQL 零日期没有可用于排序的时间。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    return (value - offset).replace(tzinfo=timezone.utc)


def _task_items(db, pid, since, db_offset):
    # 上线/关闭时间由应用写 UTC。老任务缺少终态时间时取数据库的最后更新时间。
    terminal_at = case((Task.status == TaskStatus.online, Task.online_at), else_=Task.closed_at)
    terminal = Task.status.in_([TaskStatus.online, TaskStatus.closed])
    rows = db.query(Task).filter(
        Task.project_id == pid,
        or_(~terminal, terminal_at >= since,
            terminal_at.is_(None) & (Task.updated_at >= since + db_offset)),
    )
    for task in rows:
        done = task.status in (TaskStatus.online, TaskStatus.closed)
        stamp = task.online_at if task.status == TaskStatus.online else task.closed_at
        terminal_time = _utc_stamp(stamp) if done else None
        when = terminal_time or _utc_stamp(task.updated_at, db_offset)
        if done and (when is None or when < since.replace(tzinfo=timezone.utc)):
            continue
        item = {
            "kind": "task", "id": task.id, "title": task.title, "status": task.status.value,
            "note": (task.conclusion or task.close_note if done else task.progress_note) or "",
            "estimated_date": done and terminal_time is None,
            "when": when,
        }
        for uid in task.assigned_to_ids or [None]:
            yield uid, done, item


def _eval_items(db, pid, since, db_offset):
    # 普通下发、测评任务批次、没有批次号的历史单条执行都可见。
    run = EvalRun
    single_id = case((run.batch_id.is_(None), run.id))

    def count_state(*states):
        return func.sum(case((run.status.in_(states), 1), else_=0))

    active = count_state(EvalRunStatus.pending, EvalRunStatus.running, EvalRunStatus.judging)
    finished = func.max(func.coalesce(run.finished_at, run.updated_at))
    rows = (db.query(run.enqueued_by, run.batch_id, run.eval_task_id,
                     func.min(run.id).label("id"), func.min(EvalTask.name).label("task_name"),
                     func.min(EvalQuery.title).label("query_name"), func.count().label("total"),
                     active.label("active"), count_state(EvalRunStatus.pending).label("pending"),
                     count_state(EvalRunStatus.failed).label("failed"),
                     count_state(EvalRunStatus.cancelled).label("cancelled"),
                     func.min(run.runner).label("runner"), func.count(func.distinct(run.runner)).label("devices"),
                     finished.label("stamp"))
            .outerjoin(EvalTask, EvalTask.id == run.eval_task_id)
            .outerjoin(EvalQuery, EvalQuery.id == run.eval_query_id)
            .filter(run.project_id == pid)
            .group_by(run.enqueued_by, run.batch_id, run.eval_task_id, single_id)
            .having(or_(active > 0, finished >= since + db_offset)))
    for row in rows:
        when = _utc_stamp(row.stamp, db_offset)
        if not row.active and (when is None or when < since.replace(tzinfo=timezone.utc)):
            continue
        status = "已结束"
        if row.active:
            status = "排队中" if row.pending == row.total else "进行中"
        elif row.cancelled == row.total:
            status = "已取消"
        elif not row.failed and not row.cancelled:
            status = "执行完成"
        note = [f"已结束 {row.total - row.active}/{row.total} 项"]
        if row.failed:
            note.append(f"失败 {row.failed} 项")
        if row.cancelled:
            note.append(f"取消 {row.cancelled} 项")
        if row.devices > 1:
            note.append(f"{row.devices} 台执行机")
        elif row.runner and row.runner != "auto":
            note.append(row.runner)
        title = row.task_name or row.query_name or f"测评执行 #{row.id}"
        if not row.task_name and row.total > 1:
            title = f"{title} 等 {row.total} 项"
        yield row.enqueued_by, not row.active, {
            "kind": "eval", "id": row.id, "task_id": row.eval_task_id, "batch_id": row.batch_id,
            "title": title, "status": status, "note": " · ".join(note),
            "when": when,
        }


def project_activity(db: Session, pid: int):
    now = datetime.now(timezone.utc)
    since_day = now.astimezone(SHANGHAI).date() - timedelta(days=6)
    since = datetime.combine(since_day, time.min, SHANGHAI).astimezone(timezone.utc).replace(tzinfo=None)
    # 生产 MySQL 的数据库时间与 SQLite 的 UTC 时间可能相差一个时区。
    offset_minutes = round((db_now(db) - now.replace(tzinfo=None)).total_seconds() / 60)
    db_offset = timedelta(minutes=offset_minutes)
    roster = db.query(User.id, User.name).join(ProjectMember, ProjectMember.user_id == User.id).filter(
        ProjectMember.project_id == pid, User.status == UserStatus.active
    )
    groups = {uid: {"user_id": uid, "name": name, "active": [], "recent": []} for uid, name in roster}
    # 未分配、已离开项目或已禁用人员的工作仍计入项目图表。
    other = {"active": {}, "recent": {}}
    for source in (_task_items, _eval_items):
        for uid, done, item in source(db, pid, since, db_offset):
            scope = "recent" if done else "active"
            if uid in groups:
                groups[uid][scope].append(item)
            else:
                other[scope][item["kind"], item["id"]] = {**item, "unassigned": uid is None}

    members = list(groups.values())
    for member in members:
        for scope in ("active", "recent"):
            member[scope].sort(key=lambda item: (item["when"] is not None, item["when"], item["kind"], item["id"]),
                               reverse=True)
    members.sort(key=lambda m: (not m["active"], not m["recent"], m["name"], m["user_id"]))
    releases = (db.query(ReleaseRecord.id, ReleaseRecord.version, ReleaseRecord.sub_product,
                         ReleaseRecord.release_date, ReleaseRecord.content)
                .filter(ReleaseRecord.project_id == pid)
                .order_by(ReleaseRecord.release_date.desc(), ReleaseRecord.id.desc()).limit(3))
    return {"members": members, "other_activity": {scope: list(items.values()) for scope, items in other.items()},
            "releases": [dict(row._mapping) for row in releases]}
