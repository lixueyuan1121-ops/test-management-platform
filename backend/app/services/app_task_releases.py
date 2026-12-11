"""纳米 Work APP 任务按端别和发版产品归档。"""
import hashlib
import re
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy.orm import selectinload

from app.core.enums import TaskStatus
from app.models import Project, ReleaseRecord, Task
from app.models.task import TaskProductRelease


MARKER = re.compile(r"(?:【\s*(Android|iOS)\s*】|\[\s*(Android|iOS)\s*\])", re.I)


def is_app_release_project(project):
    return project is not None and "".join(project.name.split()).casefold() == "纳米workapp端"


def product_platform(product):
    name = product.casefold()
    android = "android" in name or "安卓" in name
    ios = "ios" in name or "苹果" in name
    if android != ios:
        return "Android" if android else "iOS"
    return None


def task_sections(task):
    sections = []
    start, platform = 0, None
    for marker in MARKER.finditer(task.title):
        sections.append((platform, task.title[start:marker.start()]))
        platform = "Android" if (marker[1] or marker[2]).lower() == "android" else "iOS"
        start = marker.end()
    sections.append((platform, task.title[start:]))
    for i, (platform, raw) in enumerate(sections):
        content = raw.strip()
        if platform:
            content = content.lstrip(":：").strip()
        if content:
            digest = hashlib.sha256(f"{platform}/{content}".encode()).hexdigest()[:24]
            yield {"key": f"{task.id}/{i}/{digest}", "task_id": task.id, "platform": platform, "text": content}


def release_context(db, body, lock=False):
    from app.api.release import _project_products
    query = db.query(Project).filter_by(id=body.project_id)
    project = (query.with_for_update() if lock else query).first()
    if not is_app_release_project(project):
        raise HTTPException(400, detail="此填报方式仅用于纳米Work APP端")
    ids = set(body.task_ids)
    query = (db.query(Task).options(selectinload(Task.product_releases))
             .filter(Task.project_id == project.id, Task.id.in_(ids)).order_by(Task.id))
    tasks = (query.with_for_update() if lock else query).all()
    version = body.version.strip()
    if (len(tasks) != len(ids) or not version or
            any(t.status != TaskStatus.online or (t.target_version or "").strip() != version for t in tasks)):
        raise HTTPException(409, detail="请重新选择本项目已上线且归属版本相同的任务")
    products = {name: product_platform(name) for name in _project_products(db, project)}
    legacy_ids = {t.release_record_id for t in tasks if t.release_record_id}
    legacy = dict(db.query(ReleaseRecord.id, ReleaseRecord.sub_product).filter(ReleaseRecord.id.in_(legacy_ids)).all()) if legacy_ids else {}
    sections = []
    for task in tasks:
        archived = {link.product for link in task.product_releases}
        if task.release_record_id:
            old_product = legacy.get(task.release_record_id)
            # 旧记录没有产品时无法判定已归档范围，保留整项归档语义。
            archived.update([old_product] if old_product else products)
        for section in task_sections(task):
            section["archived"] = sorted(archived)
            sections.append(section)
    return products, sections


def assigned_tasks(products, sections, drafts, assignments):
    selected = [draft.product for draft in drafts]
    if len(set(selected)) != len(selected) or any(p not in products for p in selected):
        raise HTTPException(400, detail="请选择本项目的发版产品，每个产品限选一次")
    pending = set(assignments)
    tasks = defaultdict(set)
    for section in sections:
        platform = section["platform"]
        candidates = {p for p in selected if p not in section["archived"] and
                      (not platform or not products[p] or products[p] == platform)}
        key = section["key"]
        chosen = set(assignments.get(key, []))
        if candidates:
            if not chosen or not chosen <= candidates:
                raise HTTPException(409, detail="请核对每段上线内容的产品归属，已归档内容请重新预览")
            pending.discard(key)
            for product in chosen:
                tasks[product].add(section["task_id"])
    if pending:
        raise HTTPException(409, detail="任务内容或归档状态有变动，请重新预览")
    if any(not tasks[p] for p in selected):
        raise HTTPException(400, detail="每个所选产品都需要至少一段本次上线内容")
    return tasks


def save_app_releases(db, body, user):
    from app.api.release import _norm_channel
    products, sections = release_context(db, body, lock=True)
    task_ids = assigned_tasks(products, sections, body.products, body.assignments)
    version = body.version.strip()
    result = []
    for draft in body.products:
        query = db.query(ReleaseRecord).filter_by(project_id=body.project_id, version=version, sub_product=draft.product)
        if draft.release_id is not None:
            record = query.filter_by(id=draft.release_id).with_for_update().first()
            if not record:
                raise HTTPException(409, detail=f"{draft.product} 的目标记录与当前版本或产品不符")
        else:
            if query.filter_by(release_date=body.release_date).first():
                raise HTTPException(409, detail=f"{draft.product} 当天已有记录，请选择追加")
            record = ReleaseRecord(project_id=body.project_id, version=version, sub_product=draft.product,
                                   release_date=body.release_date, channel=_norm_channel(draft.channel, "app"),
                                   req_count=0, memo=draft.memo, created_by=user.id)
            db.add(record)
        if not draft.content.strip():
            raise HTTPException(400, detail=f"{draft.product} 的上线内容不能为空")
        content = "\n\n".join(filter(None, (record.content, draft.content.strip())))
        if len(content.encode()) > 65000:
            raise HTTPException(400, detail=f"{draft.product} 的上线内容过长，请精简")
        record.content = content
        record.req_count += len(task_ids[draft.product])
        db.flush()
        db.add_all([TaskProductRelease(task_id=tid, product=draft.product, release_id=record.id)
                    for tid in sorted(task_ids[draft.product])])
        result.append({"id": record.id, "product": draft.product, "added": len(task_ids[draft.product])})
    db.commit()
    return result
