"""提测台账的日报快照与发版归档。原逐任务日报和验收关系不变。"""
import json
import hashlib
import secrets
import re

from app.models.task_digest import TaskDigestPublication, TaskDigestGeneration, TaskDigestDeployment, TaskDigestManual, TaskDigestReleaseEdition

from fastapi.responses import RedirectResponse
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.deps import assert_project_role, get_current_user
from app.core.enums import ProjectRole, TaskStatus
from app.db.session import get_db
from app.models import Project, ReleaseRecord, Task, TaskDigest, User
from app.schemas.common import ok
from app.schemas.task_ledger import AppReleaseSave, AppReleaseSelection, DigestGenerate, DigestSave, TaskReleaseCreate
from app.services.app_task_releases import is_app_release_project, release_context, save_app_releases
from sqlalchemy.exc import IntegrityError
from app.services.nami_deploy import is_short_url, is_uploaded_html_url
from app.services.nami_file_share import canonical_work_share_url

router = APIRouter(prefix="/api/task-ledger", tags=["task-ledger"])
public_router = APIRouter(tags=["task-ledger"])
READ_ROLES = (ProjectRole.admin, ProjectRole.member, ProjectRole.guest)
WRITE_ROLES = (ProjectRole.admin, ProjectRole.member)
STATUS = {"pending": "待跟进", "testing": "测试中", "ready_online": "测试完成",
          "unassigned": "待分配", "waiting_fix": "待开发修复", "regressing": "回归中", "at_risk": "有风险", "paused": "暂停",
          "blocked": "阻塞", "online": "已上线", "closed": "已关闭"}


def selected_tasks(db, project_id, task_ids, lock=False):
    ids = list(dict.fromkeys(task_ids))
    q = db.query(Task).filter(Task.project_id == project_id, Task.id.in_(ids)).order_by(Task.id)
    if lock:
        q = q.with_for_update()
    rows = q.all()
    if len(rows) != len(ids):
        raise HTTPException(400, detail="所选任务已删除或不属于当前项目，请刷新后重试")
    by_id = {t.id: t for t in rows}
    return [by_id[tid] for tid in ids]


def source_hash(row):
    value = json.dumps([row.title, row.content, str(row.report_date)], ensure_ascii=False)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _public_html_target(deployment):
    if not deployment or deployment.hosting not in ('nami', 'nami_direct'):
        return None
    if is_uploaded_html_url(deployment.verified_direct_url):
        return deployment.verified_direct_url
    if deployment.hosting == 'nami_direct' and is_uploaded_html_url(deployment.url):
        return deployment.url
    return None


@public_router.api_route("/s/{code}", methods=["GET", "HEAD"], include_in_schema=False)
def public_digest_link(code: str, db: Session = Depends(get_db)):
    deployment = None
    if re.fullmatch(r'[A-Za-z0-9_-]{16}', code):
        deployment = (db.query(TaskDigestDeployment).join(TaskDigestPublication)
                      .filter(TaskDigestPublication.code == code).one_or_none())
    target = _public_html_target(deployment)
    if not target:
        raise HTTPException(404, detail="日报公开链接不可用")
    return RedirectResponse(target, status_code=302, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    })


def digest_out(row, db=None):
    author = db.get(User, row.author_id) if db else None
    publication = (db.query(TaskDigestPublication).filter_by(digest_id=row.id, source_sha256=source_hash(row))
                   .order_by(TaskDigestPublication.id.desc()).first()) if db else None
    deployment = db.get(TaskDigestDeployment, publication.id) if db and publication else None
    manual = db.get(TaskDigestManual, publication.id) if publication else None
    highlights = (db.query(TaskDigestReleaseEdition.highlights).filter_by(
        digest_id=row.id, source_sha256=publication.source_sha256).scalar()) if publication else None
    manual_share = canonical_work_share_url(manual.short_url) if manual else None
    short_url = deployment.url if deployment and deployment.hosting == 'nami' and is_short_url(deployment.url) else None
    direct_url = deployment.url if deployment and deployment.hosting == 'nami_direct' and is_uploaded_html_url(deployment.url) else None
    work_share = canonical_work_share_url(deployment.url) if deployment and deployment.hosting == 'nami' else None
    share_url = work_share or short_url or direct_url
    target = _public_html_target(deployment)
    return {"id": row.id, "project_id": row.project_id, "report_date": str(row.report_date),
            "author_id": row.author_id, "author_name": author.name if author else '',
            "title": row.title, "content": row.content, "task_ids": json.loads(row.task_ids),
            "filter_summary": row.filter_summary, "updated_at": row.updated_at,
            "share_path": share_url,
            "public_short_path": f"/s/{publication.code}" if target else None,
            "verified_direct_url": target,
            "project_html_path": f"/d/{publication.code}" if publication else None,
            "manual_url": (manual_share or manual.short_url) if manual else None,
            "manual_status": ("ready" if manual_share else "failed" if manual.error else "pending") if manual else "none",
            "manual_error": manual.error if manual else None,
            "release_highlights": highlights,
            "share_hosting": "nami" if share_url else None,
            "share_link_type": "work_share" if work_share else "short" if short_url else "direct" if direct_url else "pending" if publication else "none"}


@router.post("/digests/generate")
def generate_digest(body: DigestGenerate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, WRITE_ROLES)
    rows = selected_tasks(db, body.project_id, body.task_ids)
    from app.services import ai_jobs, generators
    # Product, version, status and test owner are local layout inputs; AI receives titles only.
    owner_ids = {uid for task in rows for uid in task.assigned_to_ids}
    owner_names = dict(db.query(User.id, User.name).filter(User.id.in_(owner_ids)).all()) if owner_ids else {}
    def owner_name(task):
        return '、'.join(name for uid in task.assigned_to_ids
                        if (name := (owner_names.get(uid) or '').strip()))
    payload = {'product_name': db.get(Project, body.project_id).name, 'tasks': [dict(
        id=task.id, title=task.title, target_version=task.target_version, status=task.status.value,
        owner=owner_name(task)) for task in rows]}
    provider = generators.DEFAULT_PROVIDER
    if not generators.get_provider(provider).is_available():
        raise HTTPException(503, detail='平台 AI 服务不可用，暂时无法总结日报')
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded.encode('utf-8')) > 2_000_000:
        raise HTTPException(422, detail='所选任务内容过多，请缩小筛选范围后生成日报')
    generation = TaskDigestGeneration(project_id=body.project_id, author_id=user.id, input=encoded)
    db.add(generation); db.flush()
    job = ai_jobs.enqueue(db, 'task_digest', provider=provider, project_id=body.project_id,
                         user_id=user.id, input={'generation_id': generation.id},
                         ref_kind='task_digest', ref_id=generation.id)
    return ok({'job_id': job.id, 'generation_id': generation.id})


@router.get('/digests/generations/{generation_id}')
def generated_digest(generation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.get(TaskDigestGeneration, generation_id)
    if row is None or row.author_id != user.id:
        raise HTTPException(404, detail='日报生成记录不存在')
    assert_project_role(db, user, row.project_id, WRITE_ROLES)
    if not row.result:
        raise HTTPException(409, detail='日报仍在总结中')
    return ok(json.loads(row.result))


@router.get("/digests")
def list_digests(project_id: int = Query(...), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, project_id, READ_ROLES)
    rows = db.query(TaskDigest).filter_by(project_id=project_id).order_by(TaskDigest.id.desc()).all()
    return ok([digest_out(r, db) for r in rows])


def _editable_digest(body, db, user):
    membership = assert_project_role(db, user, body.project_id, WRITE_ROLES)
    row = db.query(TaskDigest).filter_by(id=body.id).with_for_update().first() if body.id else None
    if body.id and (not row or row.project_id != body.project_id or
                    (row.author_id != user.id and membership.role != ProjectRole.admin)):
        raise HTTPException(404, detail="日报不存在或无编辑权限")
    return row


def _save_digest(body, db, user):
    row = _editable_digest(body, db, user)
    if row is None:
        selected_tasks(db, body.project_id, body.task_ids)
        row = TaskDigest(project_id=body.project_id, author_id=user.id,
                         task_ids=json.dumps(list(dict.fromkeys(body.task_ids))), filter_summary=body.filter_summary)
        db.add(row)
    # 保存已有快照不重新读取任务，任务后续删除不影响历史日报。
    row.report_date, row.title, row.content = body.report_date, body.title, body.content
    db.flush()
    return row


@router.post("/digests")
def save_digest(body: DigestSave, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = _save_digest(body, db, user)
    db.commit()
    db.refresh(row)
    return ok(digest_out(row, db))


@router.post("/digests/publish")
def publish_digest(body: DigestSave, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                   defer_release: bool = False, prepared_hash: str | None = None):
    from app.services.task_digest_skill import render_task_digest_html
    from app.services.task_release_copy import release_items, format_release_copy
    from app.services.task_release_edition import detailed_content, prepare_edition, queue_edition
    from app.models.task_digest import TaskDigestReleaseCopy
    if prepared_hash:
        row = _editable_digest(body, db, user)
        if not row or source_hash(row) != prepared_hash:
            raise HTTPException(409, detail='日报已被修改，请重新打开后发布')
    else:
        row = _save_digest(body, db, user)
    content, signature = row.content, source_hash(row)
    items = release_items(content)
    if items:
        edition = db.get(TaskDigestReleaseEdition, (row.id, signature))
        if not edition and defer_release:
            return ok(queue_edition(db, row, signature, user.id))
        edition = edition or prepare_edition(db, row, signature)
        texts = {int(k): v for k, v in json.loads(edition.item_texts).items()}
        content = detailed_content(content, texts)
    html = render_task_digest_html({'title': row.title, 'content': content, 'report_date': str(row.report_date)})
    html_hash = hashlib.sha256(html.encode('utf-8')).hexdigest()
    publication = db.query(TaskDigestPublication).filter_by(
        digest_id=row.id, source_sha256=source_hash(row), html_sha256=html_hash).first()
    if publication is None:
        publication = TaskDigestPublication(digest_id=row.id, code=secrets.token_urlsafe(12),
            source_sha256=source_hash(row), html_sha256=html_hash, html=html)
        db.add(publication)
    db.flush()
    if items and not db.get(TaskDigestReleaseCopy, publication.id):
        db.add(TaskDigestReleaseCopy(publication_id=publication.id, body=format_release_copy(row.title, items, texts)))
    publication_id, digest_id = publication.id, row.id
    deployed = db.get(TaskDigestDeployment, publication_id)
    previous = (deployed.url, deployed.hosting, deployed.verified_direct_url) if deployed else None
    backup = deployed.verified_direct_url if deployed else None
    existing_url = deployed.url if deployed and deployed.hosting in ('nami', 'nami_direct', 'nami_pending') else None
    from app.services.task_feature_manual import prepare_manual, publish_manual
    manual_job = prepare_manual(db, publication, row)
    db.commit()  # Upload and verify outside the database transaction.
    from app.services.report_publishing import publish_digest_html
    url, hosting, verified_direct = publish_digest_html(html, existing_url, backup)
    if url:
        db.get(TaskDigestPublication, publication_id, with_for_update=True, populate_existing=True)
        deployed = db.get(TaskDigestDeployment, publication_id, with_for_update=True, populate_existing=True)
        if deployed is None:
            db.add(TaskDigestDeployment(publication_id=publication_id, url=url, hosting=hosting, verified_direct_url=verified_direct))
        elif (deployed.url, deployed.hosting, deployed.verified_direct_url) == previous or (
            hosting == 'nami' and canonical_work_share_url(url) and not (deployed.hosting == 'nami' and canonical_work_share_url(deployed.url))
        ) or (hosting == 'nami_direct' and (deployed.hosting == 'nami_pending' or
                                          (deployed.hosting == 'nami' and is_uploaded_html_url(deployed.url)))):
            deployed.url, deployed.hosting, deployed.verified_direct_url = url, hosting, verified_direct
        db.commit()
    if manual_job:
        publish_manual(db, manual_job)
    return ok(digest_out(db.get(TaskDigest, digest_id), db))


@router.post("/digests/shared/{code}/release-copy")
def release_copy(code: str, db: Session = Depends(get_db), user: User = Depends(get_current_user), compact: bool = False):
    from app.models import AiJob
    from app.models.task_digest import TaskDigestReleaseCopy
    from app.services import ai_jobs, generators
    from app.services.task_release_copy import release_items, format_release_copy
    publication = db.query(TaskDigestPublication).filter_by(code=code).with_for_update().one_or_none()
    if not publication:
        raise HTTPException(404, detail='日报不存在')
    digest = db.get(TaskDigest, publication.digest_id)
    assert_project_role(db, user, digest.project_id, READ_ROLES)
    if compact:
        edition = db.get(TaskDigestReleaseEdition, (digest.id, publication.source_sha256))
        if edition:
            return ok({'highlights': edition.highlights})
        if source_hash(digest) != publication.source_sha256:
            raise HTTPException(409, detail='日报已更新，请重新打开')
        if not release_items(digest.content):
            return ok({'highlights': ''})
        from app.services.task_release_edition import queue_edition
        return ok(queue_edition(db, digest, publication.source_sha256, user.id))
    cached = db.get(TaskDigestReleaseCopy, publication.id)
    if cached:
        # The original formatter cached one numbered explanation per item.
        if source_hash(digest) == publication.source_sha256 and not any(
                line.startswith('   ') for line in cached.body.splitlines()):
            items = release_items(digest.content)
            old = re.findall(r'^\d+\. (.+)$', cached.body, re.MULTILINE)
            if items and len(items) == len(old):
                explanations = {item['id']: line for item, line in zip(items, old)}
                cached.body = format_release_copy(digest.title, items, explanations)
                db.commit()
        return ok({'body': cached.body})
    if source_hash(digest) != publication.source_sha256:
        raise HTTPException(409, detail='日报已更新，请重新打开')
    if not release_items(digest.content):
        return ok({'body': ''})
    pending = db.query(AiJob).filter(AiJob.kind == 'task_release_copy', AiJob.ref_id == publication.id,
                                     AiJob.status.in_(['pending', 'running'])).first()
    if pending:
        return ok({'job_id': pending.id})
    provider = generators.DEFAULT_PROVIDER
    if not generators.get_provider(provider).is_available():
        raise HTTPException(503, detail='发布文案改写服务暂不可用')
    job = ai_jobs.enqueue(db, 'task_release_copy', provider=provider, project_id=digest.project_id,
                          user_id=user.id, ref_kind='digest_publication', ref_id=publication.id)
    return ok({'job_id': job.id})


@router.get("/digests/shared/{code}")
def shared_digest(code: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not re.fullmatch(r'[A-Za-z0-9_-]{16}', code):
        raise HTTPException(404, detail="日报链接不存在")
    publication = db.query(TaskDigestPublication).filter_by(code=code).first()
    if publication is None:
        raise HTTPException(404, detail="日报链接不存在")
    row = db.get(TaskDigest, publication.digest_id)
    assert_project_role(db, user, row.project_id, READ_ROLES)
    return ok({'html': publication.html})


@router.post("/app-releases/preview")
def preview_app_release(body: AppReleaseSelection, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, WRITE_ROLES)
    products, sections = release_context(db, body)
    records = (db.query(ReleaseRecord).filter_by(project_id=body.project_id, version=body.version.strip())
               .order_by(ReleaseRecord.release_date.desc(), ReleaseRecord.id.desc()).all())
    return ok({"products": products, "sections": sections,
               "records": [{"id": r.id, "product": r.sub_product, "date": str(r.release_date),
                            "content": r.content} for r in records if r.sub_product in products]})


@router.post("/app-releases")
def fill_app_releases(body: AppReleaseSave, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, WRITE_ROLES)
    try:
        return ok(save_app_releases(db, body, user))
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="任务归档状态已变动，请重新预览后再保存")


@router.post("/releases")
def fill_release(body: TaskReleaseCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.api.release import _norm_channel, _norm_sub_product, _to_out
    assert_project_role(db, user, body.project_id, WRITE_ROLES)
    project = db.get(Project, body.project_id)
    if not project:
        raise HTTPException(404, detail="项目不存在")
    if is_app_release_project(project):
        raise HTTPException(409, detail="请按发版产品分别确认 APP 端的上线内容")
    # 同项目归档串行；同时锁任务和目标记录，重复点击不重复累加。
    db.query(Project).filter_by(id=body.project_id).with_for_update().one()
    tasks = selected_tasks(db, body.project_id, body.task_ids, lock=True)
    version = body.version.strip()
    if not version or any(t.status != TaskStatus.online or (t.target_version or '').strip() != version for t in tasks):
        raise HTTPException(400, detail="仅可填写已上线且归属版本一致、非空的任务")
    if not body.content.strip():
        raise HTTPException(400, detail="上线内容不能为空")
    rel = None
    if body.release_id:
        rel = db.query(ReleaseRecord).filter_by(id=body.release_id).with_for_update().first()
        if not rel or rel.project_id != body.project_id or rel.version != version:
            raise HTTPException(400, detail="发版记录必须属于同一项目和归属版本")
    linked_ids = {t.release_record_id for t in tasks if t.release_record_id}
    if linked_ids:
        if len(linked_ids) == 1 and all(t.release_record_id for t in tasks) and (not rel or rel.id in linked_ids):
            existing = db.get(ReleaseRecord, next(iter(linked_ids)))
            if existing:
                return ok({"release": _to_out(db, existing), "added": 0})
        # 不允许混入已归档任务，否则手工编写的内容可能重复。
        raise HTTPException(409, detail="所选任务含已填写发版记录的内容，请刷新后仅选择未填写任务")
    if not rel:
        sub = _norm_sub_product(body.sub_product, project.platform_type, db=db, project_id=project.id)
        duplicate = db.query(ReleaseRecord).filter_by(project_id=body.project_id, version=version,
            sub_product=sub, release_date=body.release_date).first()
        if duplicate:
            raise HTTPException(409, detail="该版本和日期已有发版记录，请选择追加到已有记录")
        rel = ReleaseRecord(project_id=body.project_id, version=version, release_date=body.release_date,
            sub_product=sub, channel=_norm_channel(body.channel, project.platform_type),
            req_count=0, created_by=user.id, memo=body.memo)
        db.add(rel)
        db.flush()
    content = "\n\n".join(filter(None, [rel.content, body.content.strip()]))
    if len(content.encode('utf-8')) > 65000:
        raise HTTPException(400, detail="追加后上线内容超出容量，请精简本次内容后重试")
    rel.content = content
    rel.req_count = (rel.req_count or 0) + len(tasks)
    for task in tasks:
        task.release_record_id = rel.id
    db.commit()
    return ok({"release": _to_out(db, rel), "added": len(tasks)})
