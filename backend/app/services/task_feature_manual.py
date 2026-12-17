"""Merge the selected tasks' HTML attachments and publish a verified manual."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import requests
from sqlalchemy import func

from app.core.config import settings
from app.models.task import Task
from app.models.task_digest import TaskDigestManual, TaskDigestPublication
from app.services import nami_deploy, nami_file_share

BACKEND = Path(__file__).resolve().parents[2]
MAX_TOTAL_MIB = 60
MAX_TOTAL = MAX_TOTAL_MIB * 1024 * 1024


class ManualError(Exception):
    pass


@dataclass
class ManualJob:
    publication_id: int
    source_hash: str
    sources: list
    upload_url: str | None
    html_hash: str | None


def saved_upload(record):
    return record.upload_url if record.html_hash and nami_deploy.is_uploaded_html_url(record.upload_url) else None


def prepare_manual(db, publication, digest):
    ids = json.loads(digest.task_ids)
    query = db.query(Task).filter(Task.project_id == digest.project_id, Task.id.in_(ids), Task.feature_html_name.isnot(None))
    metadata = {row.id: row for row in query.with_entities(
        Task.id, Task.feature_html_name, Task.feature_html_hash, func.length(Task.feature_html).label("size")).all()}
    ordered = [metadata[i] for i in ids if i in metadata]
    record = db.get(TaskDigestManual, publication.id, with_for_update=True)
    if not ordered:
        if record:
            db.delete(record)
        return None
    signature = hashlib.sha256(json.dumps([list(row) for row in ordered], ensure_ascii=False).encode()).hexdigest()
    if record is None:
        record = TaskDigestManual(publication_id=publication.id)
        previous = (db.query(TaskDigestManual).join(TaskDigestPublication)
                    .filter(TaskDigestPublication.digest_id == digest.id, TaskDigestManual.source_hash == signature,
                            TaskDigestManual.short_url.isnot(None))
                    .order_by(TaskDigestPublication.id.desc()).first())
        if previous and nami_file_share.canonical_work_share_url(previous.short_url) and saved_upload(previous):
            record.source_hash = signature
            record.upload_url, record.html_hash, record.short_url = previous.upload_url, previous.html_hash, previous.short_url
        db.add(record)
    if record.source_hash != signature:
        record.source_hash = signature
        record.short_url = record.upload_url = record.html_hash = None
    if nami_file_share.canonical_work_share_url(record.short_url):
        return None
    if sum(row.size for row in ordered) > MAX_TOTAL:
        record.error = f"所选功能说明附件合计超过 {MAX_TOTAL_MIB} MiB，请缩小日报范围或压缩内嵌图片"
        return None
    sources = []
    direct = saved_upload(record)
    if not direct:
        files = dict(query.with_entities(Task.id, Task.feature_html).all())
        for row in ordered:
            data = files.get(row.id)
            if data is None or hashlib.sha256(data).hexdigest() != row.feature_html_hash:
                record.error = "附件刚被修改，请重新发布"
                return None
            sources.append((row.feature_html_name, data))
    record.error = None
    return ManualJob(publication.id, signature, sources, direct, record.html_hash)


def merge_manual(sources):
    skill = Path(os.environ.get("TASK_REPORT_SUITE_DIR") or BACKEND / ".skills/tuitui-report-suite").resolve()
    if not all((skill / f).is_file() for f in ("scripts/merge_reports.py", "scripts/clean_merged_html.py", "assets/manual.css")):
        raise ManualError("服务端尚未完整安装 tuitui-report-suite")
    with tempfile.TemporaryDirectory() as staging:
        root = Path(staging)
        paths = []
        for i, (name, data) in enumerate(sources):
            directory = root / str(i)
            directory.mkdir()
            # A Unicode upload name can exceed the server filesystem byte limit.
            stem = Path(name).stem.encode("utf-8")[:220].decode("utf-8", errors="ignore")
            path = directory / ((stem or "功能说明") + ".html")
            path.write_bytes(data)
            paths.append(str(path))
        manifest = root / "sources.json"
        manifest.write_text(json.dumps(paths), encoding="utf-8")
        env = {"PATH": os.defpath, "PYTHONUTF8": "1"}
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        result = subprocess.run([sys.executable, "-I", "-X", "utf8", str(BACKEND / "skill_adapters/task_feature_manual.py"),
                                 str(skill), str(manifest)], cwd=root, env=env, capture_output=True,
                                encoding="utf-8", timeout=60)
        if result.returncode == 2:
            raise ManualError(result.stderr.strip()[:240] or "功能说明格式无效")
        if result.returncode:
            raise ManualError("功能说明合并失败，请检查附件是否为完整的 HTML 文档")
        return (root / "manual.html").read_text(encoding="utf-8")


def publish_manual(db, job):
    direct, checksum, short_url, error = job.upload_url, job.html_hash, None, None
    try:
        if not direct:
            html = merge_manual(job.sources)
            checksum = hashlib.sha256(html.encode("utf-8")).hexdigest()
        if not settings.NAMI_DEPLOY_ENABLED or not nami_deploy.is_configured():
            raise ManualError("服务端 HTML 发布服务未配置，请联系管理员后重试")
        if not direct:
            direct = nami_deploy.deploy_html(html, prefer_shortlink=False)
        nami_deploy.verify_public_html(direct, checksum, MAX_TOTAL + 5 * 1024 * 1024)
        share = nami_file_share.create_share(direct)
        nami_file_share.verify_share(share, direct)
        short_url = share
    except nami_deploy.NamiMissingReport:
        direct = checksum = None
        error = "已上传的手册缺失或内容不匹配，请重试生成手册"
    except ManualError as exc:
        error = str(exc)
    except subprocess.TimeoutExpired:
        error = "功能说明合并超时，请缩小附件后重试"
    except (OSError, ValueError, nami_deploy.NamiDeployError, requests.RequestException):
        error = "手册短链发布或访问校验失败，请稍后重试"
    record = db.get(TaskDigestManual, job.publication_id, populate_existing=True, with_for_update=True)
    if record and record.source_hash == job.source_hash and not nami_file_share.canonical_work_share_url(record.short_url):
        if short_url or saved_upload(record) == job.upload_url:
            record.upload_url, record.html_hash = direct, checksum
            record.error = error
            if short_url:
                record.short_url = short_url
    db.commit()
