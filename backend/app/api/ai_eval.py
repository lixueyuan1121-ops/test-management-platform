"""对话测评 query 生成路由(SSE 流式 + 落库 eval_query)。

独立于 api/ai.py 的功能测试点生成(隔离,避免改动互相波及)。SSE 骨架与 gen_testcases
同构(双 session、心跳/delta/error 转发、指标写入),但落 EvalQuery、支持多轮分组。
流式落库同坑:生成器在 get_db 关闭后才迭代,故函数体内建 running 记录,生成器内另开 SessionLocal。
"""
import json
import logging
import re
import secrets
from pathlib import Path
from urllib.parse import quote, urlsplit
from datetime import date
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from app.core.deps import assert_project_role, get_current_user
from app.core.config import settings
from app.core.enums import AiTaskStatus, EvalRunStatus, ProjectRole
from app.db.session import get_db
from app.models import AiTask, EvalQuery, Project, User
from app.models.ai_eval import EvalRun, EvalTask
from app.schemas.ai import EvalQueryGenIn
from app.schemas.common import ok
from app.services import claude_runner, extractors, feishu, generators
from app.services.eval_import import parse_eval_template

logger = logging.getLogger("test_platform")
router = APIRouter(prefix="/api/ai", tags=["ai-eval"])

_WRITE_ROLES = (ProjectRole.admin, ProjectRole.member)


def _to_query_out(q: EvalQuery) -> dict:
    rs = q.review_status
    return {
        "id": q.id,
        "ai_task_id": q.ai_task_id,
        "project_id": q.project_id,
        "task_id": q.task_id,
        "title": q.title,
        "prompt": q.prompt,
        "dimension": q.dimension,
        "expected": q.expected,
        "dialog_options": json.loads(q.dialog_options) if q.dialog_options else {},
        "verification_rules": json.loads(q.verification_rules) if q.verification_rules else [],
        "attachments": json.loads(q.attachments) if q.attachments else [],
        "conversation_group": q.conversation_group,
        "turn_index": q.turn_index,
        "review_status": getattr(rs, "value", rs),
        "created_at": q.created_at.isoformat() if q.created_at else None,
    }


@router.post("/eval-queries")
def gen_eval_queries(
    body: EvalQueryGenIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """流式生成对话测评 query 并落库。SSE 事件:delta / error / done(含 queries)。
    传 eval_task_id 时生成结果自动追加进该测评任务用例集(挂任务到点即享)。"""
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    if not db.get(Project, body.project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="项目不存在")
    if body.eval_task_id is not None:
        et = db.get(EvalTask, body.eval_task_id)
        if not et or et.project_id != body.project_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="测评任务不存在或不属于该项目")
    provider_id = generators.normalize_provider(body.provider)
    engine = generators.get_provider(provider_id)
    if not engine.is_available():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"生成引擎「{provider_id}」未启用或不可用")

    at = AiTask(
        project_id=body.project_id,
        task_id=body.task_id,
        user_id=user.id,
        kind="eval_query_gen",
        provider=provider_id,
        input_type=body.input_type,
        input_ref=body.requirement[:20000],
        status=AiTaskStatus.running,
    )
    db.add(at)
    db.commit()
    db.refresh(at)

    ai_task_id = at.id
    from app.services import ai_jobs
    job = ai_jobs.enqueue(
        db, "eval_query_gen", provider=provider_id, project_id=body.project_id, user_id=user.id,
        input={"ai_task_id": ai_task_id, "project_id": body.project_id, "task_id": body.task_id,
               "eval_task_id": body.eval_task_id, "requirement": body.requirement,
               "dimensions": body.dimensions, "provider": provider_id},
        ref_kind="ai_task", ref_id=ai_task_id,
    )
    return ok({"job_id": job.id, "ai_task_id": ai_task_id})


def run_eval_query_gen_job(db: Session, job) -> dict:
    """AI 任务队列的对话 query 生成 handler(方案2 P3b):引擎→解析→落 EvalQuery→更新 AiTask→挂测评任务。

    job.input = {ai_task_id, project_id, task_id, eval_task_id, requirement, dimensions, provider}
    (AiTask 已由端点建为 running)。无有效 query → AiTask=failed+commit 后抛错(job failed)。
    """
    import time as _time
    from app.services.ai_jobs import _persist_with_retry
    inp = json.loads(job.input or "{}")
    ai_task_id = inp["ai_task_id"]
    project_id = inp["project_id"]
    task_id = inp.get("task_id")
    eval_task_id = inp.get("eval_task_id")
    requirement = inp.get("requirement") or ""
    dimensions = inp.get("dimensions")
    provider_id = generators.normalize_provider(inp.get("provider"))
    engine = generators.get_provider(provider_id)

    at = db.get(AiTask, ai_task_id)
    if at is None:
        raise ValueError("生成任务记录丢失")
    # P1(诊断文档):读完输入快照即 commit 释放 DB 连接——生成的几十秒里不持有连接,免其空闲被
    # 中间层/wait_timeout 掐断致写库 2013(972105f4 已为 testcase_gen 立此范式,本 handler 补齐)。
    db.commit()

    raw = ""
    meta = None
    err = None
    t0 = _time.monotonic()
    for evt in engine.stream_generate(
        requirement, project_id=project_id,
        prompt_builder=lambda: claude_runner.build_eval_query_prompt(requirement, dimensions),
        system_prompt=claude_runner.EVAL_SYSTEM_PROMPT,
    ):
        et = evt.get("type")
        if et == "delta":
            raw += evt.get("text") or ""
        elif et == "result":
            meta = evt
            if evt.get("text"):
                raw = evt["text"]
        elif et == "error":
            err = evt.get("msg")
    duration_ms = (meta.get("duration_ms") if meta else None) or int((_time.monotonic() - t0) * 1000)
    cost_usd = meta.get("cost_usd") if meta else None
    output_tokens = meta.get("output_tokens") if meta else None

    queries = claude_runner.parse_eval_queries(raw)

    # ---- 写库(P1:此处才重取连接;P2:短重试兜偶发断连,不丢已生成结果)----
    box: dict = {"attached": 0, "queries": []}

    def _persist(s):
        """在全新 session 上落库(整段一个事务,断连重试时整体重放)。重放幂等:先清本 ai_task 半成品。"""
        at2 = s.get(AiTask, ai_task_id)
        if at2 is None:
            raise ValueError("生成任务记录丢失")
        if meta:
            at2.duration_ms = duration_ms
            at2.cost_usd = cost_usd
            at2.output_tokens = output_tokens
        at2.output_raw = raw or None
        if not queries:
            at2.status = AiTaskStatus.failed
            detail = err or ("未生成有效 query:引擎无任何输出(可能被网关/超时切断)" if not raw
                             else f"未生成有效 query:输出 {len(raw)} 字但未解析出 query 数组(尾部:…{raw[-200:]})")
            at2.error = detail[:2000]
            s.commit()
            return [], detail
        # 半成功重放幂等:首次 commit 若服务端已落、客户端才断连,重放前须清掉本 ai_task 已插入的 query
        s.query(EvalQuery).filter_by(ai_task_id=ai_task_id).delete()
        objs = []
        for i, c in enumerate(queries):
            cg = c["conversation_group"] or f"g{ai_task_id}_{i}"
            q = EvalQuery(
                ai_task_id=ai_task_id, provider=provider_id, project_id=project_id, task_id=task_id,
                title=c["title"], prompt=c["prompt"], dimension=c.get("dimension"),
                expected=c.get("expected"),
                attachments=json.dumps(c["attachments"], ensure_ascii=False) if c.get("attachments") else None,
                conversation_group=cg, turn_index=c.get("turn_index") or 0,
            )
            s.add(q); objs.append(q)
        at2.status = AiTaskStatus.done
        at2.case_count = len(queries)
        # 挂测评任务(与 query 同一事务,一并幂等重放)。挂载异常不拖垮主结果:吞掉、query 仍落库。
        if eval_task_id is not None:
            try:
                et2 = s.get(EvalTask, eval_task_id)
                if et2 is not None:
                    s.flush()   # 取新 query 的 id
                    qids = json.loads(et2.query_ids) if et2.query_ids else []
                    merged = list(dict.fromkeys(qids + [q.id for q in objs]))
                    et2.query_ids = json.dumps(merged, ensure_ascii=False)
                    box["attached"] = len(merged) - len(qids)
            except Exception:  # noqa: BLE001
                logger.exception("挂载测评任务失败 eval_task_id=%s", eval_task_id)
        s.commit()
        for q in objs:
            s.refresh(q)
        box["queries"] = [_to_query_out(q) for q in objs]
        return objs, None

    objs, fail_detail = _persist_with_retry(
        _persist, sessionmaker(bind=db.get_bind(), autoflush=False, autocommit=False))
    if fail_detail is not None:   # 无有效 query:已落 AiTask=failed,抛错让 run_job 置 job failed
        raise ValueError(fail_detail)

    return {"ai_task_id": ai_task_id, "status": "done", "eval_task_id": eval_task_id,
            "attached": box["attached"], "case_count": len(queries),
            "queries": box["queries"]}


from app.services import ai_jobs as _ai_jobs_reg  # noqa: E402
_ai_jobs_reg.register_handler("eval_query_gen", run_eval_query_gen_job)


@router.get("/eval-dimensions")
def list_eval_dimensions(user: User = Depends(get_current_user)):
    """对话测评维度注册表(key/中文标签/说明)。前端各测评页从这里取,免两端硬编码漂移。"""
    dims = [
        {"key": k, "label": claude_runner.EVAL_DIM_LABELS.get(k, k), "desc": v}
        for k, v in claude_runner.EVAL_DIMENSIONS.items()
    ]
    return ok({"dimensions": dims})


@router.get("/eval-engines")
def list_eval_engines(user: User = Depends(get_current_user)):
    """被测产品(引擎)注册表,供前端任务编辑时勾选测哪些产品。仿 eval-dimensions。"""
    from app.services.eval_engines import EVAL_ENGINES
    return ok([{"engine": k, **v} for k, v in EVAL_ENGINES.items()])


from app.services.eval_artifacts import ArtifactRule, rules_json


class EvalQueryManualIn(BaseModel):
    """手工录入/编辑一条测评用例(测评任务的「定制用例」入口;ai_task_id 为空区别于 AI 生成)。"""
    project_id: int
    title: str = Field(..., min_length=1, max_length=512)
    prompt: str = Field(..., min_length=1)
    dimension: str | None = None
    expected: str | None = None
    verification_rules: list[ArtifactRule] | None = Field(None, max_length=20)
    conversation_group: str | None = Field(None, max_length=64)
    turn_index: int = 0


class EvalQueryUpdateIn(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=512)
    prompt: str | None = Field(None, min_length=1)
    dimension: str | None = None
    expected: str | None = None
    verification_rules: list[ArtifactRule] | None = Field(None, max_length=20)
    conversation_group: str | None = Field(None, max_length=64)
    turn_index: int | None = None


def _norm_dimension(dim: str | None) -> str | None:
    return dim if dim in claude_runner.EVAL_DIMENSIONS else None


@router.post("/eval-queries/manual")
def create_eval_query_manual(body: EvalQueryManualIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    if not db.get(Project, body.project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="项目不存在")
    q = EvalQuery(
        project_id=body.project_id,
        title=body.title.strip(),
        prompt=body.prompt.strip(),
        dimension=_norm_dimension(body.dimension),
        expected=(body.expected or "").strip() or None,
        verification_rules=rules_json(body.verification_rules),
        conversation_group=(body.conversation_group or "").strip() or None,
        turn_index=max(0, body.turn_index or 0),
        provider="manual",
    )
    db.add(q); db.commit(); db.refresh(q)
    # 手工单轮题补唯一组名(与 AI 生成落库口径一致,避免与别的题混组)
    if not q.conversation_group:
        q.conversation_group = f"m{q.id}"
        db.commit(); db.refresh(q)
    return ok(_to_query_out(q))


class EvalQueryImportIn(BaseModel):
    """模板导入(本地 CSV/TSV 文本 或 飞书文档链接)。text 与 feishu_url 二选一。"""
    project_id: int
    text: str | None = None
    feishu_url: str | None = None
    eval_task_id: int | None = None
    dry_run: bool = False
    uploaded_files: dict[str, str] = Field(default_factory=dict, max_length=100)


_INPUT_ROOT = Path(__file__).resolve().parents[2] / "uploads" / "eval_inputs"
_MAX_INPUT_BYTES = 20 * 1024 * 1024


class EvalCaseExportIn(BaseModel):
    project_id: int
    query_ids: list[int] = Field(min_length=1)


@router.post("/eval-queries/export")
def export_eval_queries(body: EvalCaseExportIn, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    from app.services import eval_case_export as exporter
    assert_project_role(db, user, body.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    ids = list(dict.fromkeys(body.query_ids))
    by_id = {}
    for offset in range(0, len(ids), 500):
        cases = db.query(EvalQuery).filter(EvalQuery.project_id == body.project_id,
                                           EvalQuery.id.in_(ids[offset:offset + 500])).all()
        by_id.update((case.id, _to_query_out(case)) for case in cases)
    if len(by_id) != len(ids):
        raise HTTPException(404, detail='部分用例已删除或不属于当前项目，请刷新后重新选择')
    project = db.get(Project, body.project_id)
    if project is None:
        raise HTTPException(404, detail='项目不存在')
    name = project.name
    rows = [by_id[i] for i in ids]
    db.rollback()  # Release the read connection before fetching attachment bytes.
    with_files = any(row['attachments'] for row in rows)
    ext = 'zip' if with_files else 'md'
    download_name = exporter.filename(name) + '-对话测评用例-' + date.today().isoformat() + '.' + ext
    headers = {'Content-Disposition': "attachment; filename*=UTF-8''" + quote(download_name, safe='')}
    if not with_files:
        return Response(exporter.markdown(rows, name), media_type='text/markdown', headers=headers)
    origins = {urlsplit(url).netloc.lower() for url in (str(request.base_url), settings.PLATFORM_BASE_URL) if url}
    try:
        bundle = exporter.archive(rows, body.project_id, name, _INPUT_ROOT, origins)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    headers['Content-Length'] = str(bundle.seek(0, 2))
    bundle.seek(0)
    return StreamingResponse(iter(lambda: bundle.read(128 * 1024), b''), media_type='application/zip',
                             headers=headers, background=BackgroundTask(bundle.close))


@router.post("/eval-queries/import-attachment")
async def upload_import_attachment(request: Request, project_id: int,
                                   file: UploadFile = File(...), db: Session = Depends(get_db),
                                   user: User = Depends(get_current_user)):
    assert_project_role(db, user, project_id, _WRITE_ROLES)
    if not db.get(Project, project_id):
        raise HTTPException(404, detail="项目不存在")
    name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        raise HTTPException(400, detail="附件文件名不能为空")
    data = await file.read(_MAX_INPUT_BYTES + 1)
    if len(data) > _MAX_INPUT_BYTES:
        raise HTTPException(400, detail="单个附件不能超过 20MB")
    # 随机地址与已有上传文件同样供执行机下载；使用 .bin 避免主动内容在平台域内执行。
    folder = _INPUT_ROOT / str(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(24) + ".bin"
    (folder / key).write_bytes(data)
    base_url = (settings.PLATFORM_BASE_URL or str(request.base_url)).rstrip("/")
    url = base_url + f"/uploads/eval_inputs/{project_id}/{key}"
    return ok({"name": name, "url": url, "size": len(data)})


@router.post("/eval-queries/import")
def import_eval_queries(body: EvalQueryImportIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """按模板(CSV/TSV)批量导入对话测评用例。

    text=本地粘贴/上传的模板文本;feishu_url=飞书电子表格/文档链接(走 extractors 取文,
    自动路由飞书 sheets/docx)。二选一。dry_run=True 仅解析预览、不落库。
    可选 eval_task_id:导入的同时追加进该测评任务用例集(有序去重,与生成侧同口径)。
    """
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    if not db.get(Project, body.project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="项目不存在")
    et = None
    if body.eval_task_id is not None:
        et = db.get(EvalTask, body.eval_task_id)
        if not et or et.project_id != body.project_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="测评任务不存在或不属于该项目")

    text = (body.text or "").strip()
    if not text:
        url = (body.feishu_url or "").strip()
        if not url:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="请粘贴模板文本或提供飞书文档链接")
        # 仅放行飞书文档链接:飞书分支只用 URL 里的 token 调飞书 OpenAPI(固定 open.feishu.cn),
        # 从不直接请求用户给的主机 → 本端点无 SSRF 面(不做通用 URL 抓取,与"飞书导入"语义一致)。
        if not feishu.is_feishu_url(url):
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                detail="仅支持飞书文档链接(docx/wiki/sheets/base)")
        try:
            _, text = extractors.extract_from_url(url)
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))

    try:
        rows, skipped = parse_eval_template(text, body.uploaded_files)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))

    if body.dry_run:
        return ok({"dry_run": True, "count": len(rows), "skipped": skipped, "preview": rows})

    objs = []
    for r in rows:
        q = EvalQuery(
            project_id=body.project_id,
            title=r["title"],
            prompt=r["prompt"],
            dimension=r["dimension"],
            expected=r["expected"],
            attachments=json.dumps(r["attachments"], ensure_ascii=False) if r["attachments"] else None,
            conversation_group=r["conversation_group"],
            turn_index=r["turn_index"],
            provider="import",
        )
        db.add(q); db.flush()
        # 单轮无对话组补唯一组名(与手工录入/生成落库口径一致,避免与别题混组)
        if not q.conversation_group:
            q.conversation_group = f"i{q.id}"
        objs.append(q)

    attached = 0
    if et is not None:
        qids = json.loads(et.query_ids) if et.query_ids else []
        merged = list(dict.fromkeys(qids + [q.id for q in objs]))
        et.query_ids = json.dumps(merged, ensure_ascii=False)
        attached = len(merged) - len(qids)
    db.commit()
    for q in objs:
        db.refresh(q)
    return ok({
        "dry_run": False,
        "count": len(objs),
        "skipped": skipped,
        "attached": attached,
        "queries": [_to_query_out(q) for q in objs],
    })


class EvalQueryExpandIn(BaseModel):
    """占位符模板展开(promptfoo 式参数化):title/prompt/expected 里写 {{变量}},
    variables 给每个变量的取值列表,笛卡尔积批量生成变体题——同一考点稳定产出 N 个变体。

    template 覆盖(AI 参数化路径):给了就展开这份模板文本,base 提供 project_id/dimension/attachments、
    其具体题原文**不被改写**;不给则读 base 自身的 title/prompt/expected(向后兼容老行为)。"""
    base_query_id: int
    variables: dict[str, list[str]]
    template: dict | None = None   # {title, prompt, expected};None=读 base 原文


_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_一-鿿]+)\s*\}\}")
_EXPAND_MAX = 50  # 单次展开上限(笛卡尔积爆炸保护)


def _expand_template_texts(texts: dict, variables: dict) -> list[dict]:
    """把 {title,prompt,expected} 模板 × variables 笛卡尔积展开成一批具体题 dict(不落库)。
    校验:必须有 {{占位符}};每个占位符须给非空取值;组合数不超上限。抛 HTTPException 报错。"""
    placeholders = sorted({m for t in texts.values() for m in _VAR_RE.findall(t or "")})
    if not placeholders:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="标题/提问/期望里没有 {{占位符}},先加入如 {{城市}} 再展开")
    values: list[tuple[str, list[str]]] = []
    for name in placeholders:
        vs = [str(v).strip() for v in (variables.get(name) or []) if str(v).strip()]
        if not vs:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"占位符 {{{{{name}}}}} 未提供取值")
        values.append((name, vs))
    total = 1
    for _, vs in values:
        total *= len(vs)
    if total > _EXPAND_MAX:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail=f"组合数 {total} 超上限 {_EXPAND_MAX},请减少取值")
    import itertools
    out = []
    for combo in itertools.product(*(vs for _, vs in values)):
        mapping = {name: combo[i] for i, (name, _) in enumerate(values)}
        def subst(s: str) -> str:
            return _VAR_RE.sub(lambda m: mapping.get(m.group(1), m.group(0)), s or "")
        out.append({"title": subst(texts.get("title"))[:512],
                    "prompt": subst(texts.get("prompt")),
                    "expected": subst(texts.get("expected")) or None})
    return out


@router.post("/eval-queries/expand")
def expand_eval_query(body: EvalQueryExpandIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    base = db.get(EvalQuery, body.base_query_id)
    if not base:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="模板题不存在")
    assert_project_role(db, user, base.project_id, _WRITE_ROLES)

    # template 覆盖:展开 AI 挖好的模板文本(base 原文不动);否则读 base 自身原文(向后兼容)。
    if body.template is not None:
        texts = {"title": str(body.template.get("title") or ""),
                 "prompt": str(body.template.get("prompt") or ""),
                 "expected": str(body.template.get("expected") or "")}
    else:
        texts = {"title": base.title or "", "prompt": base.prompt or "", "expected": base.expected or ""}

    created = []
    for row in _expand_template_texts(texts, body.variables):
        q = EvalQuery(
            project_id=base.project_id,
            title=row["title"], prompt=row["prompt"], expected=row["expected"],
            dimension=base.dimension,
            # 附件引用原样继承，不对文件名、URL 或 token 做占位符替换。
            attachments=base.attachments,
            verification_rules=base.verification_rules,
            turn_index=0,  # 变体各自单轮成组(多轮模板展开语义复杂,不支持;组名建完补)
            provider="template",
        )
        db.add(q); db.flush()
        q.conversation_group = f"t{q.id}"
        created.append(q.id)
    db.commit()
    return ok({"created": created, "count": len(created)})


class EvalQueryParameterizeIn(BaseModel):
    """AI 参数化:把一道具体题挖成 {{变量}} 模板 + 建议取值(供变体展开)。base 具体题不落库改动。"""
    base_query_id: int
    provider: str | None = None


@router.post("/eval-queries/parameterize")
def parameterize_eval_query(body: EvalQueryParameterizeIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    base = db.get(EvalQuery, body.base_query_id)
    if not base:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="题不存在")
    assert_project_role(db, user, base.project_id, _WRITE_ROLES)
    provider_id = generators.normalize_provider(body.provider)
    engine = generators.get_provider(provider_id)
    if not engine.is_available():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"AI 引擎「{provider_id}」不可用")

    title, prompt, expected = base.title or "", base.prompt or "", base.expected or ""
    project_id = base.project_id
    db.commit()  # 读完输入即释放连接(AI 调用期间不持有,免空闲断连),与生成 handler 同范式

    raw = ""
    err = None
    for evt in engine.stream_generate(
        prompt, project_id=project_id,
        prompt_builder=lambda: claude_runner.build_eval_parameterize_prompt(title, prompt, expected),
        system_prompt=claude_runner.EVAL_SYSTEM_PROMPT,
    ):
        et = evt.get("type")
        if et == "delta":
            raw += evt.get("text") or ""
        elif et == "result":
            if evt.get("text"):
                raw = evt["text"]
        elif et == "error":
            err = evt.get("msg")
    tpl = claude_runner.parse_eval_parameterize(raw)
    if tpl is None:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                            detail=err or "AI 未能挖出占位符,请重试或手动编辑题目加 {{变量}}")
    return ok(tpl)



@router.patch("/eval-queries/{query_id}")
def update_eval_query(query_id: int, body: EvalQueryUpdateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    q = db.get(EvalQuery, query_id)
    if not q:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="测评用例不存在")
    assert_project_role(db, user, q.project_id, _WRITE_ROLES)
    if body.title is not None:
        q.title = body.title.strip()
    if body.prompt is not None:
        q.prompt = body.prompt.strip()
    if body.dimension is not None:
        q.dimension = _norm_dimension(body.dimension)
    if body.expected is not None:
        q.expected = body.expected.strip() or None
    if "verification_rules" in body.model_fields_set:
        q.verification_rules = rules_json(body.verification_rules)
    if body.conversation_group is not None:
        q.conversation_group = body.conversation_group.strip() or None
    if body.turn_index is not None:
        q.turn_index = max(0, body.turn_index)
    db.commit(); db.refresh(q)
    return ok(_to_query_out(q))


def _delete_eval_queries(db: Session, queries: list[EvalQuery]):
    query_ids = {q.id for q in queries}
    if db.query(EvalRun.id).filter(
        EvalRun.eval_query_id.in_(query_ids),
        EvalRun.status.in_((EvalRunStatus.pending, EvalRunStatus.running, EvalRunStatus.judging)),
    ).first():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="所选用例有排队、执行或判定中的测评，本次未删除任何用例，请结束后再删除")
    project_ids = {q.project_id for q in queries}
    for task in db.query(EvalTask).filter(EvalTask.project_id.in_(project_ids)).with_for_update().all():
        ids = json.loads(task.query_ids or "[]")
        if query_ids.intersection(ids):
            task.query_ids = json.dumps([qid for qid in ids if qid not in query_ids])
    for q in queries:
        db.delete(q)
    db.commit()


class EvalQueryBatchDeleteIn(BaseModel):
    project_id: int
    query_ids: list[int] = Field(min_length=1, max_length=500)


@router.post("/eval-queries/batch-delete")
def batch_delete_eval_queries(body: EvalQueryBatchDeleteIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    ids = list(dict.fromkeys(body.query_ids))
    queries = db.query(EvalQuery).filter(EvalQuery.project_id == body.project_id, EvalQuery.id.in_(ids)).all()
    if len(queries) != len(ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="部分用例不存在或不属于当前项目，本次未删除任何用例")
    _delete_eval_queries(db, queries)
    return ok({"deleted": ids, "count": len(ids)})


@router.delete("/eval-queries/{query_id}")
def delete_eval_query(query_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    q = db.get(EvalQuery, query_id)
    if not q:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="测评用例不存在")
    assert_project_role(db, user, q.project_id, _WRITE_ROLES)
    _delete_eval_queries(db, [q])
    return ok({"deleted": query_id})


@router.get("/eval-queries")
def list_eval_queries(
    project_id: int = Query(...),
    dimension: str | None = Query(None),
    eval_task_id: int | None = Query(None),
    limit: int = Query(200, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """列出某项目历史生成的对话测评 query(供用例库查看 + 再次下发)。

    可选筛选:dimension=按测评维度、eval_task_id=只看某测评任务用例集内的题(读其 query_ids);
    二者可叠加(AND)。测评任务无用例时返回空列表。
    before_id 按 ID 倒序继续加载较早用例，避免用例库/任务编辑仅能看到最近 200 条。
    """
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    q = db.query(EvalQuery).filter(EvalQuery.project_id == project_id)
    if before_id is not None:
        q = q.filter(EvalQuery.id < before_id)
    if dimension:
        q = q.filter(EvalQuery.dimension == dimension)
    if eval_task_id is not None:
        task = db.get(EvalTask, eval_task_id)
        if not task or task.project_id != project_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="测评任务不存在或不属于该项目")
        qids = json.loads(task.query_ids) if task.query_ids else []
        if not qids:
            return ok([])
        q = q.filter(EvalQuery.id.in_(qids))
    rows = q.order_by(EvalQuery.id.desc()).limit(limit).all()
    return ok([_to_query_out(r) for r in rows])
