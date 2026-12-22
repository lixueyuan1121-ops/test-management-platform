"""任务变更与任务本身在同一事务中提交。列表不加载时间线。"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.enums import TaskStatus
from app.models import Task, TaskAssignmentNotice, User
from app.models.task import TaskEvent

BEIJING = timezone(timedelta(hours=8))


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _names(db, ids):
    if not ids:
        return None
    names = dict(db.query(User.id, User.name).filter(User.id.in_(ids)).all())
    return "、".join(names.get(uid) or f"#{uid}" for uid in ids)


def record_creation(db: Session, task: Task, actor: User, source="manual"):
    if task.id is None:
        db.flush()
    db.add(TaskEvent(
        task_id=task.id, occurred_at=_now(), kind="created", source=source,
        actor=getattr(actor, "name", None), to_status=task.status.value,
        to_owners=_names(db, task.assigned_to_ids),
    ))


def _legacy_events(db, task):
    # created_at 由数据库生成；online_at / closed_at 由应用以 UTC 写入。
    offset = timedelta()
    if db.get_bind().dialect.name == "mysql":
        offset = timedelta(seconds=db.scalar(text("SELECT TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), NOW())")))
    created = task.created_at - offset
    events = [TaskEvent(task_id=task.id, occurred_at=created, kind="created", source="legacy")]
    # 只读取旧派单通知的入队时间，不把发送、重试时间或现在的负责人当作历史指派。
    notices = db.query(TaskAssignmentNotice.created_at).filter_by(task_id=task.id).order_by(TaskAssignmentNotice.revision)
    for (stamp,) in notices:
        if stamp and stamp - offset >= created:
            events.append(TaskEvent(task_id=task.id, occurred_at=stamp - offset, kind="assignment", source="legacy"))
    for status, stamp in ((TaskStatus.online, task.online_at), (TaskStatus.closed, task.closed_at)):
        # 历史复制任务可能携带早于自身创建时间的源任务时间戳。
        if stamp and stamp >= created:
            events.append(TaskEvent(task_id=task.id, occurred_at=stamp, kind="change",
                                    source="legacy", to_status=status.value))
    return sorted(events, key=lambda e: e.occurred_at)


def record_change(db: Session, task: Task, actor: User, source: str, previous_status: TaskStatus,
                  previous_owners: list[int] | None = None):
    status_changed = task.status != previous_status
    reassigned = previous_owners is not None and set(previous_owners) != set(task.assigned_to_ids)
    if not status_changed and not reassigned:
        return
    with db.no_autoflush:
        # 首次更改旧任务时，在刷新终态时间、生成新通知之前保存仍可核实的历史。
        if not db.query(TaskEvent.id).filter_by(task_id=task.id).with_for_update().first():
            db.add_all(_legacy_events(db, task))
        now = _now()
        if status_changed:
            if task.status == TaskStatus.online:
                task.online_at = now
            elif task.status == TaskStatus.closed:
                task.closed_at = now
        db.add(TaskEvent(
            task_id=task.id, occurred_at=now, kind="change", source=source,
            actor=getattr(actor, "name", None),
            from_status=previous_status.value if status_changed else None,
            to_status=task.status.value if status_changed else None,
            from_owners=_names(db, previous_owners) if reassigned else None,
            to_owners=_names(db, task.assigned_to_ids) if reassigned else None,
        ))


def task_history(db: Session, task: Task):
    events = db.query(TaskEvent).filter_by(task_id=task.id).order_by(TaskEvent.id).all()
    if not events:
        events = _legacy_events(db, task)
    return [{
        "time": e.occurred_at.replace(tzinfo=timezone.utc).astimezone(BEIJING).isoformat(timespec="seconds"),
        "kind": e.kind, "source": e.source, "actor": e.actor,
        "from_status": e.from_status, "to_status": e.to_status,
        "from_owners": e.from_owners, "to_owners": e.to_owners,
    } for e in events]
