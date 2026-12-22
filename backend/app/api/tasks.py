import base64
import hashlib
from datetime import date, timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import insert, literal, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.deps import assert_project_role, get_current_user
from app.core.enums import ProjectRole, TaskStatus
from app.db.session import get_db
from app.models import ChecklistItem, Project, ProjectMember, ReleaseRecord, Task, TaskAssignee, User
from app.schemas.common import ok
from app.schemas.task_ledger import DuplicateTasks
from app.schemas.task import MAX_REQUIREMENT_BYTES, FeatureHtmlUpload, RequirementFileUpload, TaskCreate, TaskLedgerFields, TaskUpdate
from app.models.task import TaskEvent, TaskSourceReceipt
from app.services.task_history import record_change, record_creation, task_history
from app.services.task_replay import claim_task_source
from app.services.task_dates import filter_task_dates

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def _user_name(db: Session, uid: int | None) -> str:
    if uid is None:
        return ""
    u = db.get(User, uid)
    return u.name if u else ""


def _name_map(db: Session, uids) -> dict[int, str]:
    """批量取用户名 → {id: name},消除列表里逐行查库的 N+1。"""
    ids = {u for u in uids if u}
    if not ids:
        return {}
    return dict(db.query(User.id, User.name).filter(User.id.in_(ids)).all())


def _to_out(db: Session, t: Task, on_date: date | None = None, names: dict | None = None) -> dict:
    # names 提供时走批量映射(列表用);否则逐个查(单条端点用)
    def nm(uid):
        if names is not None:
            return names.get(uid, "")
        return _user_name(db, uid)
    return {
        "id": t.id,
        "project_id": t.project_id,
        "assigned_by": t.assigned_by,
        "assigned_by_name": nm(t.assigned_by),
        "assigned_to": t.assigned_to,
        "assigned_to_name": "、".join(nm(uid) for uid in t.assigned_to_ids),
        "assigned_to_ids": t.assigned_to_ids,
        "is_ingested": bool(t.ingest_key),
        "source_group_id": t.source_group_id,
        "source_message_id": t.source_message_id,
        "title": t.title,
        "description": t.description,
        "feature_html_name": t.feature_html_name,
        "module": t.module,
        "requirement_url": t.requirement_url,
        "requirement_file_name": t.requirement_file_name,
        "developer": t.developer,
        "priority": t.priority.value,
        "assigned_date": str(t.assigned_date),
        "status": t.status.value,
        "status_locked": bool(t.status_locked),
        # 顺延标记：派单日早于查询日即为顺延（仅 list 传 on_date 时有意义）
        "is_carried": on_date is not None and t.assigned_date < on_date,
        # 终态时间戳（详情显示上线时间/关闭时间）+ 关闭备注
        "online_at": t.online_at.isoformat() if t.online_at else None,
        "closed_at": t.closed_at.isoformat() if t.closed_at else None,
        "close_note": t.close_note,
        **{field: getattr(t, field) for field in TaskLedgerFields.model_fields},
        "release_record_id": t.release_record_id,
        "product_releases": [{"product": link.product, "release_id": link.release_id} for link in t.product_releases],
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


def validate_task_product(db: Session, project: Project, product: str | None) -> None:
    if not product:
        return
    from app.api.release import _project_products
    from app.services.app_task_releases import is_app_release_project
    if not project or (project.platform_type != "app" and not is_app_release_project(project)):
        raise HTTPException(400, detail="仅 APP 项目支持任务子产品")
    if product not in _project_products(db, project):
        raise HTTPException(400, detail="请选择当前项目发版记录中的子产品")


def _set_requirement_file(task: Task, upload: RequirementFileUpload | None):
    if upload is None:
        task.requirement_file_name = task.requirement_file = None
        return
    if len(upload.content_base64) > 4 * ((MAX_REQUIREMENT_BYTES + 2) // 3):
        raise HTTPException(422, detail="需求文档最大为 30 MiB")
    try:
        data = base64.b64decode(upload.content_base64, validate=True)
    except ValueError as exc:
        raise HTTPException(422, detail="需求文档内容无效，请重新选择文件") from exc
    if not data or len(data) > MAX_REQUIREMENT_BYTES:
        raise HTTPException(422, detail="需求文档须为 30 MiB 以内的非空文件")
    task.requirement_file_name, task.requirement_file = upload.name, data


def _set_feature_html(task, upload):
    data = upload.content.encode('utf-8') if upload else None
    task.feature_html = data
    task.feature_html_name = upload.name if upload else None
    task.feature_html_hash = hashlib.sha256(data).hexdigest() if data else None


def _assignee_ids(db: Session, body):
    supplied = body.assigned_to_ids
    if supplied is None and body.assigned_to is None:
        return None
    ids = list(dict.fromkeys(supplied if supplied is not None else [body.assigned_to]))
    if any(type(uid) is not int or uid <= 0 for uid in ids):
        raise HTTPException(422, detail="指派用户无效")
    if supplied is not None and body.assigned_to is not None and (not ids or body.assigned_to != ids[0]):
        raise HTTPException(422, detail="单人指派字段与多人指派字段不一致")
    existing = {uid for (uid,) in db.query(User.id).filter(User.id.in_(ids)).all()}
    if set(ids) != existing:
        raise HTTPException(404, detail="指派用户不存在")
    return ids


def _set_assignees(task: Task, ids):
    task.assigned_to = ids[0] if ids else None
    existing = {a.user_id: a for a in task.assignees}
    task.assignees = [existing.get(uid) or TaskAssignee(user_id=uid) for uid in ids[1:]]


@router.get("")
def list_tasks(
    project_id: int = Query(...),
    date: date | None = None,
    mine: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    dates: Annotated[list[date] | None, Query()] = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """查项目任务。start_date/end_date 严格过滤分配日期（含首尾）；兼容 date/dates。

    传 date 时，某天列表带出以下三类，使任务在「派单当天」与「实际完成当天」都可见：
    1. 当天派单的任务（assigned_date == date）；
    2. 更早派单但仍未完成（status ∉ {online, closed}）的顺延任务——每天带出直到做完；
    3. 在当天「变为完成」的任务：online_at 或 closed_at 落在 date 当天。
       故一个昨天派单、今天上线/关闭的顺延任务会出现在今天（完成当天），符合按完成日归集。
    """
    # Preserve legacy day queries; no date parameters means all dates.
    selected = sorted(set(dates or []) | ({date} if date else set()))
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    q = db.query(Task).options(selectinload(Task.product_releases)).filter(Task.project_id == project_id)
    q = filter_task_dates(q, selected, start_date, end_date)
    if mine and not user.is_platform_admin:
        q = q.filter(or_(Task.assigned_to == user.id, Task.assignees.any(TaskAssignee.user_id == user.id)))
    rows = q.order_by(Task.assigned_date.desc(), Task.id.desc()).all()
    names = _name_map(db, [uid for t in rows for uid in (t.assigned_by, *t.assigned_to_ids)])
    last_date = end_date or (max(selected) if selected else None)
    def in_selection(task):
        return start_date <= task.assigned_date <= end_date if start_date else task.assigned_date in selected
    return ok([_to_out(db, t, on_date=None if in_selection(t) else last_date, names=names) for t in rows])


@router.get("/versions")
def list_task_versions(
    project_id: int = Query(...),
    with_archive_status: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """归属版本选项来自项目全部任务，避免历史版本被日期范围隐藏。"""
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    query = db.query(Task.target_version).filter(
        Task.project_id == project_id, Task.target_version.isnot(None), Task.target_version != '',
    )
    if with_archive_status:
        archived = db.query(ReleaseRecord.id).filter(
            ReleaseRecord.project_id == project_id, ReleaseRecord.version == Task.target_version,
        ).exists()
        rows = query.add_columns(archived).distinct().order_by(Task.target_version).all()
        return ok([{'version': version, 'archived': bool(is_archived)} for version, is_archived in rows])
    return ok([version for (version,) in query.distinct().order_by(Task.target_version)])


# Match numeric IDs at routing time, so later routers can serve static task paths
# such as /api/tasks/checklist-summary instead of validating them as IDs.
@router.get("/{tid:int}")
def get_task(tid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """按任务 ID 核对报告归属；不返回附件正文。"""
    task = db.get(Task, tid)
    if not task:
        raise HTTPException(404, detail="任务不存在")
    member = assert_project_role(db, user, task.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    return ok({**_to_out(db, task), "history": task_history(db, task),
               "can_upload_feature_report": member.role in (ProjectRole.admin, ProjectRole.member)})


@router.put("/{tid}/feature-report")
def upload_feature_report(
    tid: int, body: FeatureHtmlUpload,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """上传功能报告到编辑任务的「上传本地 HTML」附件槽，仅更新该附件。

    使用普通用户 Bearer token，权限与编辑任务一致。同名同内容重试不重复写入；
    不改变任务状态、负责人、功能说明文字，也不触发派单通知。
    """
    task = db.get(Task, tid, with_for_update=True, populate_existing=True)
    if not task:
        raise HTTPException(404, detail="任务不存在")
    assert_project_role(db, user, task.project_id, (ProjectRole.admin, ProjectRole.member))
    data = body.content.encode("utf-8")
    checksum = hashlib.sha256(data).hexdigest()
    unchanged = task.feature_html_name == body.name and task.feature_html_hash == checksum
    if not unchanged:
        _set_feature_html(task, body)
    db.commit()
    return ok({
        "task_id": task.id, "task_title": task.title, "project_id": task.project_id,
        "filename": task.feature_html_name, "sha256": task.feature_html_hash,
        "size_bytes": len(data), "unchanged": unchanged,
    })


@router.get("/{tid}/feature-report")
def download_feature_report(tid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    task = db.get(Task, tid)
    if not task:
        raise HTTPException(404, detail="任务不存在")
    assert_project_role(db, user, task.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    if not task.feature_html_name or not task.feature_html:
        raise HTTPException(404, detail="任务尚未上传功能报告")
    return Response(task.feature_html, media_type="text/html; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(task.feature_html_name, safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    })


@router.get("/{tid}/requirement-file")
def download_requirement_file(
    tid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    task = db.get(Task, tid)
    if not task:
        raise HTTPException(404, detail="任务不存在")
    assert_project_role(db, user, task.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    if not task.requirement_file_name or not task.requirement_file:
        raise HTTPException(404, detail="需求文档已移除，请刷新任务")
    return Response(task.requirement_file, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(task.requirement_file_name, safe=""),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("")
def create_task(
    body: TaskCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    background_tasks: BackgroundTasks = None,
):
    # 任务分配已放开到成员：admin/member 均可把任务指派给项目内任意人（不再限本人）。
    assert_project_role(db, user, body.project_id, (ProjectRole.admin, ProjectRole.member))
    project = db.get(Project, body.project_id)
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="项目不存在")
    validate_task_product(db, project, body.sub_product)
    ids = _assignee_ids(db, body) or []
    t = Task(
        project_id=body.project_id,
        assigned_by=user.id,
        assigned_to=ids[0] if ids else None,
        title=body.title,
        description=body.description,
        module=body.module,
        requirement_url=body.requirement_url,
        developer=body.developer,
        priority=body.priority,
        assigned_date=body.assigned_date,
        status=TaskStatus.pending,
        **{field: getattr(body, field) for field in TaskLedgerFields.model_fields},
    )
    _set_requirement_file(t, body.requirement_file)
    _set_feature_html(t, body.feature_html)
    _set_assignees(t, ids)
    db.add(t)
    record_creation(db, t, user)
    if ids:
        from app.services.task_assignment import queue_assignment
        t.assignment_revision = 1
        db.flush()
        queue_assignment(db, t, user)
    db.commit()
    db.refresh(t)
    if ids and background_tasks is not None:
        from app.services.task_assignment import dispatch_assignment_notices
        background_tasks.add_task(dispatch_assignment_notices, t.id)
    return ok({**_to_out(db, t), 'assignment_notification_queued': bool(ids)})


@router.patch("/{tid}")
def update_task(
    tid: int,
    body: TaskUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    background_tasks: BackgroundTasks = None,
):
    # Lock and refresh before checking the client's snapshot, so concurrent saves
    # cannot both validate an old status and then silently overwrite each other.
    t = db.get(Task, tid, with_for_update=True, populate_existing=True)
    if not t:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="任务不存在")
    assert_project_role(db, user, t.project_id, (ProjectRole.admin, ProjectRole.member))
    if body.sub_product and body.sub_product != t.sub_product:
        validate_task_product(db, db.get(Project, t.project_id), body.sub_product)
    if body.status is not None and body.expected_status is not None and body.expected_status != t.status:
        raise HTTPException(409, detail='任务状态已更新，请刷新列表并重新打开编辑后重试')
    if (t.status == TaskStatus.ready_online and body.status in (TaskStatus.pending, TaskStatus.testing)
            and body.expected_status is None):
        raise HTTPException(409, detail="任务已测试完成，请刷新后从当前状态重新操作")
    ids = _assignee_ids(db, body)
    # Existing forms may resend the primary owner without the additional owners.
    if 'assigned_to' in body.model_fields_set and body.assigned_to is None and body.assigned_to_ids is None:
        ids = []
    requested = ids is not None and (body.assigned_to_ids is not None or body.assigned_to != t.assigned_to)
    previous_owners = t.assigned_to_ids
    previous_status = t.status
    assignment_changed = requested and set(ids) != set(previous_owners)
    if t.ingest_key and assignment_changed:
        assert_project_role(db, user, t.project_id, (ProjectRole.admin,))
        for uid in ids:
            owner = db.get(User, uid)
            member = db.query(ProjectMember).filter_by(project_id=t.project_id, user_id=uid).first()
            if not owner or owner.status.value != 'active' or not member or member.role == ProjectRole.guest:
                raise HTTPException(400, detail='测试负责人必须是当前项目的有效管理员或成员')
    # 普通录入和提测录入共用通知版本，负责人是否变更不依赖来源标记。
    if assignment_changed:
        previous_revision = t.assignment_revision
        changed = db.query(Task).filter(Task.id == tid, Task.assignment_revision == previous_revision).update(
            {Task.assignment_revision: previous_revision + 1}, synchronize_session=False)
        if not changed:
            db.rollback()
            raise HTTPException(409, detail='任务负责人已被其他管理员更新，请刷新后重试')
        t.assignment_revision = previous_revision + 1
    if "target_version" in body.model_fields_set and (t.release_record_id or t.product_releases):
        if (body.target_version or "").strip() != (t.target_version or "").strip():
            raise HTTPException(400, detail="任务已填写发版记录，不能修改归属版本")
    if body.assigned_to is not None and not db.get(User, body.assigned_to):
        raise HTTPException(404, detail="指派用户不存在")
    if "requirement_file" in body.model_fields_set:
        _set_requirement_file(t, body.requirement_file)
    if "feature_html" in body.model_fields_set:
        _set_feature_html(t, body.feature_html)
    # 扩展字段显式传 null 表示清空；旧客户端不传时保留原值。
    for field in TaskLedgerFields.model_fields:
        if field in body.model_fields_set:
            value = getattr(body, field)
            setattr(t, field, value.strip() or None if isinstance(value, str) else value)
    # Old forms resend the unchanged scalar assignee while editing other fields.
    # Preserve co-assignees unless the assignment is actually changed.
    if requested:
        _set_assignees(t, ids)
    # 非 status 字段照常更新（派单同步与人工都可写）
    for f in ("title", "description", "module", "requirement_url", "developer",
              "priority", "assigned_date"):
        v = getattr(body, f, None)
        if v is not None:
            setattr(t, f, v)
    # 关闭备注：可与 status→closed 一起提交，也可单独更新（传了才写，空串按清空处理）。
    if body.close_note is not None:
        t.close_note = body.close_note.strip() or None
    new_status = getattr(body, "status", None)
    if t.ingest_key and assignment_changed:
        if t.assigned_to is not None and t.status == TaskStatus.unassigned and new_status in (None, TaskStatus.unassigned):
            new_status = TaskStatus.pending
        elif t.assigned_to is None:
            new_status = TaskStatus.unassigned
    # 人工端点：管理员可随时改状态（本端点仅前端 UI 调用，agent 走 /sync）。
    # 人工真正改变 status 即置锁，标记已被人工接管——此后 agent 的 /sync 不再覆盖，
    # 人工自己仍可继续经本端点修改。只编辑备注的客户端不应传 status。
    if new_status is not None and new_status != t.status:
        t.status = new_status
        t.status_locked = True  # 人工接管标记
    record_change(db, t, user, "manual", previous_status, previous_owners)
    if assignment_changed:
        from app.services.task_assignment import queue_assignment
        queue_assignment(db, t, user)
    db.commit()
    queued = bool(assignment_changed and t.assigned_to is not None)
    if queued and background_tasks is not None:
        from app.services.task_assignment import dispatch_assignment_notices
        background_tasks.add_task(dispatch_assignment_notices, t.id)
    return ok({**_to_out(db, t), 'assignment_notification_queued': queued})


@router.patch("/{tid}/sync")
def sync_task_status(
    tid: int,
    body: TaskUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """派单 agent 专用状态同步端点。语义：自动同步，绝不覆盖人工接管过的状态。

    人机同账号，无法靠身份区分，故按端点区分：人工走 PATCH /api/tasks/{id}（会置锁），
    agent 走本端点。若 status_locked 为真（已被人工接管），忽略传入 status，保留现状；
    未锁时才写入 status，且不置锁（自动同步不算人工接管，人工随后仍可接管）。
    """
    t = db.get(Task, tid, with_for_update=True, populate_existing=True)
    if not t:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="任务不存在")
    assert_project_role(db, user, t.project_id, (ProjectRole.admin,))
    new_status = getattr(body, "status", None)
    if new_status is not None:
        # 校验和写入放在同一条 UPDATE 内，避免读取后被人工接管又遭旧快照覆盖。
        candidate = db.query(Task).filter(Task.id == tid, Task.status_locked.is_(False), Task.status != new_status)
        if body.expected_status is not None:
            candidate = candidate.filter(Task.status == body.expected_status)
        if new_status in (TaskStatus.testing, TaskStatus.pending):
            candidate = candidate.filter(Task.status != TaskStatus.ready_online)
        previous_status = t.status
        if candidate.filter(Task.status == previous_status).update({Task.status: new_status}, synchronize_session="evaluate"):
            record_change(db, t, user, "sync", previous_status)
    db.commit()
    db.refresh(t)
    return ok(_to_out(db, t))


@router.delete("/{tid}")
def delete_task(
    tid: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    t = db.get(Task, tid, with_for_update=True)
    if not t:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="任务不存在")
    assert_project_role(db, user, t.project_id, (ProjectRole.admin, ProjectRole.member))
    if t.ingest_key:
        # Covers messages ingested before source receipts were introduced.
        claim_task_source(db, t.ingest_key)
    # The source itself can no longer be copied. Release its copy keys so a
    # new unrelated source can safely reuse a SQLite integer task ID.
    db.query(TaskSourceReceipt).filter_by(copy_source_id=tid).delete(synchronize_session=False)
    # SQLite 缺省不启用外键级联，防止复用任务编号时串入旧记录。
    db.query(TaskEvent).filter_by(task_id=tid).delete(synchronize_session=False)
    db.delete(t)
    db.commit()
    return ok({"deleted": tid})


def _copy_task(source, assigned_by, target_date, status):
    task = Task(
        project_id=source.project_id,
        assigned_by=assigned_by,
        assigned_to=source.assigned_to,
        title=source.title,
        description=source.description,
        module=source.module,
        requirement_url=source.requirement_url,
        developer=source.developer,
        priority=source.priority,
        assigned_date=target_date,
        status=status,
        **{field: getattr(source, field) for field in TaskLedgerFields.model_fields},
    )
    if source.requirement_file_name:
        task.requirement_file_name = source.requirement_file_name
        task.requirement_file = source.requirement_file
    if source.feature_html_name:
        task.feature_html_name = source.feature_html_name
        task.feature_html_hash = source.feature_html_hash
        task.feature_html = source.feature_html
    _set_assignees(task, source.assigned_to_ids)
    return task


@router.post("/duplicate")
def duplicate_tasks(body: DuplicateTasks, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.api.task_ledger import selected_tasks

    assert_project_role(db, user, body.project_id, (ProjectRole.admin, ProjectRole.member))
    sources = selected_tasks(db, body.project_id, body.task_ids, lock=True)
    created_ids = []
    for source in sources:
        key = f"duplicate:{user.id}:{body.request_id.hex}:{source.id}"
        if not claim_task_source(db, key, copy_source_id=source.id):
            continue
        task = _copy_task(source, user.id, source.assigned_date, source.status)
        task.team_id = source.team_id
        task.close_note = source.close_note
        task.online_at = source.online_at if source.status == TaskStatus.online else None
        task.closed_at = source.closed_at if source.status == TaskStatus.closed else None
        task.status_locked = source.status_locked
        db.add(task)
        record_creation(db, task, user, "duplicate")
        # 同一测试点在新任务下有独立的执行状态和执行记录。
        db.execute(insert(ChecklistItem).from_select(
            ["task_id", "project_id", "test_case_id"],
            select(literal(task.id), literal(task.project_id), ChecklistItem.test_case_id)
            .where(ChecklistItem.task_id == source.id)
        ))
        created_ids.append(task.id)
        db.expire(source, ["feature_html", "requirement_file"])
    db.commit()
    return ok({"created_ids": created_ids})


@router.post("/copy")
def copy_yesterday(
    project_id: int = Query(...),
    target_date: date = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """把昨天的任务复制到 target_date（同项目同指派人同标题）。"""
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member))
    yesterday = target_date - timedelta(days=1)
    src = db.query(Task).filter(
        Task.project_id == project_id, Task.assigned_date == yesterday, Task.assigned_to.isnot(None),
    ).order_by(Task.id).with_for_update().all()
    created = 0
    for s in src:
        key = f"copy:{project_id}:{s.id}:{target_date.isoformat()}"
        if not claim_task_source(db, key, copy_source_id=s.id):
            continue
        t = _copy_task(s, user.id, target_date, TaskStatus.pending)
        db.add(t)
        record_creation(db, t, user, "copy")
        db.expire(s, ["feature_html", "requirement_file"])
        created += 1
    db.commit()
    return ok({"copied": created, "target_date": str(target_date)})
