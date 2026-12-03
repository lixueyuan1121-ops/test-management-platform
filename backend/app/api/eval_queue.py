"""对话测评执行队列:下发 eval_query → 执行器拉取/认领/回写 eval_run → trace 上传。

独立于 exec_queue(功能测试点执行)。沿用 {code,msg,data} 信封、手写 _to_out、
require_runner_ctx 双通道鉴权(设备 token 锁 runner_id / 共享 token 兜底)。
trace(会话轨迹)大、走独立 multipart 端点存磁盘,eval_run.trace 存 URL(避 MySQL5.6 TEXT 截断)。
"""
import json
import os
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.deps import assert_project_role, get_current_user, RunnerCtx, require_runner_ctx
from app.core.enums import EvalDeviceKind, EvalRunStatus, EvalTaskStatus, ProjectRole
from app.db.session import get_db
from app.models import EvalQuery, EvalRun, User
from app.models.ai_eval import EvalRunHistory, EvalTask
from app.schemas.common import ok
from app.schemas.eval_queue import EvalEnqueueIn, EvalReportIn, EvalRetryFailedIn

router = APIRouter(prefix="/api/eval-queue", tags=["eval-queue"])
_WRITE_ROLES = (ProjectRole.admin, ProjectRole.member)


def _new_batch_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


_DIALOG_OPTION_KEYS = ("model", "chatMode", "thinkingDepth")


def _clean_dialog_options(raw: dict | None) -> dict:
    """清洗下发时指定的对话选项:只留三个已知键、值须为非空字符串(截 64 字符防超长)。

    chatMode/thinkingDepth 的值必须与被测客户端页面下拉选项文案一致(执行器按文本匹配点选,
    见 qalab-runner eval config: 智能模式/计划模式/目标模式;低/中/标准/高/超高),此处不枚举校验,
    客户端选项改文案时免于两头同步；执行前必须切换并读回验证。
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k in _DIALOG_OPTION_KEYS:
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:64]
    return out


def _payload_of(q: EvalQuery, dialog_options: dict | None = None) -> dict:
    """下发 payload 快照:执行器驱动对话要用的字段(避免执行时配置漂移)。
    dimension 一并快照:执行器不用,但结果页/判定按下发那一刻的维度展示与聚焦。
    dialog_options:下发时用户指定的优先(整份替换),否则用题面存量(生成侧刻意留空,通常为 {})。"""
    return {
        "eval_query_id": q.id,
        "title": q.title,
        "prompt": q.prompt,
        "dimension": q.dimension,
        "expected": q.expected,
        "verification_rules": json.loads(q.verification_rules) if q.verification_rules else [],
        "attachments": json.loads(q.attachments) if q.attachments else [],
        "dialog_options": dialog_options if dialog_options is not None
        else (json.loads(q.dialog_options) if q.dialog_options else {}),
        "conversation_group": q.conversation_group,
        "turn_index": q.turn_index,
    }


def _dispatch_conversation_groups(queries: list[EvalQuery]) -> dict[int, str | None]:
    """隔离生成批次；全为首轮的同名组是独立单轮，不能按名称串联。"""
    groups = {}
    for q in queries:
        group = (q.conversation_group or "").strip()
        groups.setdefault((q.project_id, q.ai_task_id, group), []).append(q)
    result = {}
    for (_, source, group), rows in groups.items():
        turns = [q.turn_index or 0 for q in rows]
        if not group or all(turn == 0 for turn in turns):
            result.update({q.id: None for q in rows})
            continue
        if len(turns) != len(set(turns)):
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                detail=f"对话组 {group} 存在重复轮次，请修正分组后再下发，避免不同对话串联")
        # JSON 元组避免模型生成的组名恰好撞到拼接前缀。
        key = json.dumps(["ai", source, group], ensure_ascii=False) if source is not None else group
        result.update({q.id: key for q in rows})
    return result


def _conv_group(r: EvalRun) -> str | None:
    """从 run 的 payload 快照里读多轮会话分组键;单轮(空/无)返回 None。"""
    try:
        p = json.loads(r.payload) if r.payload else {}
    except (ValueError, TypeError):
        return None
    g = p.get("conversation_group") if isinstance(p, dict) else None
    return g or None  # 空串归一为 None(单轮)


def _take_whole_groups(rows: list[EvalRun], limit: int) -> list[EvalRun]:
    """从按 id 升序的 pending rows 中取约 limit 条,但绝不切分多轮会话组。

    多轮会话(conversation_group 相同)的各轮必须整组下发给同一执行机、同一轮询批次:否则
    轮次0所在对话在上批结束(pool.close)时已关,轮次1接不上上下文。故一旦纳入某组的任一轮,
    就纳入该组全部轮(可超 limit);单轮 run 各自独立计数。达到 limit 后不再纳入下一组。
    """
    groups = {}
    for r in rows:
        groups.setdefault(_group_key(r), []).append(r)
    selected: list[EvalRun] = []
    for group in groups.values():
        if len(selected) >= limit:
            break
        selected.extend(group)
    return selected


def _group_key(r: EvalRun) -> tuple:
    g = _conv_group(r)
    try:
        p = json.loads(r.payload or "{}")
    except (TypeError, ValueError):
        p = {}
    if not isinstance(p, dict):
        p = {}
    return (r.project_id, r.batch_id, r.target_engine, r.target_device,
            p.get("compare_group"), g) if g else ("single", r.id)


def _group_rows(db: Session, r: EvalRun) -> list[EvalRun]:
    if not _conv_group(r):
        return [r]
    rows = db.query(EvalRun).filter(
        EvalRun.project_id == r.project_id, EvalRun.batch_id == r.batch_id,
        EvalRun.target_engine == r.target_engine,
        EvalRun.target_device == r.target_device).order_by(EvalRun.id).all()
    return [x for x in rows if _group_key(x) == _group_key(r)]


def _can_take(r: EvalRun, runner: str, engine: str | None) -> bool:
    from app.services.eval_engines import runner_supported_engines
    # engine 是能力声明；workbuddy 额外支持 WorkBuddy，同时仍可执行纳米Work。
    if (r.target_engine or "namiwork") not in runner_supported_engines(engine):
        return False
    if r.runner == runner:
        return True
    # A pinned VM may not be accessible from another desktop. Do not migrate it.
    if r.target_device or not engine:
        return False
    return runner in json.loads(r.eligible_runners or "[]")


def _assert_execution(r: EvalRun, runner: str, token: str | None) -> None:
    if r.runner != runner:
        raise HTTPException(403, detail="该执行项未派给此执行机")
    if r.status != EvalRunStatus.running or r.claim_token != token:
        raise HTTPException(409, detail="执行已结束或认领凭证已失效")


def _to_out(r: EvalRun) -> dict:
    return {
        "run_id": r.id,
        "eval_query_id": r.eval_query_id,
        "project_id": r.project_id,
        "batch_id": r.batch_id,
        "eval_task_id": r.eval_task_id,
        "runner": r.runner,
        "target_engine": r.target_engine,
        "target_device": r.target_device,
        "device_kind": getattr(r.device_kind, "value", r.device_kind),
        "status": getattr(r.status, "value", r.status),
        "payload": json.loads(r.payload) if r.payload else {},
        "session_id": r.session_id,
        "share_link": r.share_link,
        "artifact_share_link": r.artifact_share_link,
        "answer": r.answer,
        "trace": r.trace,
        "raw_message": r.raw_message,
        "reported_duration": r.reported_duration,
        "bean_cost": r.bean_cost,
        "tokens": r.tokens,
        "reason": r.reason,
        "duration_ms": r.duration_ms,
        # 判定三维/总判定（历史页需在加载时即展示已判过的结果，故一并序列化；判定由 eval_judge 落库）
        "verdict": r.verdict,
        "score": r.score,
        "verdict_dims": json.loads(r.verdict_dims) if r.verdict_dims else None,
        "verdict_reason": r.verdict_reason,
        "judged_by": r.judged_by, "judgment_id": r.judgment_id,
        "review_mark": r.review_mark,
        "review_note": r.review_note,
        "is_abnormal": bool(r.is_abnormal),
        "pushed_multica": bool(r.pushed_multica),
        "multica_ref": r.multica_ref,
        "multica_pushed_at": r.multica_pushed_at.isoformat() if r.multica_pushed_at else None,
        "multica_retest_source_id": r.multica_retest_source_id,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


@router.post("/enqueue")
def enqueue(body: EvalEnqueueIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    from app.services.eval_engines import is_valid_engine
    if not is_valid_engine(body.target_engine):
        raise HTTPException(400, detail="不支持的被测产品，请重新选择")
    if body.target_device and body.target_engine != "namiwork":
        raise HTTPException(400, detail="仅纳米Work支持指定目标设备")
    ids = list(dict.fromkeys(body.eval_query_ids))
    qs = db.query(EvalQuery).filter(EvalQuery.id.in_(ids)).all()
    found = {q.id: q for q in qs}
    for qid in ids:
        q = found.get(qid)
        if q is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"测评题 {qid} 不存在")
        if q.project_id != body.project_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"测评题 {qid} 不属于该项目")
    created = []
    batch_id = _new_batch_id()
    opts = _clean_dialog_options(body.dialog_options) if body.dialog_options is not None else None
    from app.services.eval_engines import validate_dialog_options
    try:
        for q in qs:
            validate_dialog_options(body.target_engine, _payload_of(q, opts)["dialog_options"])
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    conversation_groups = _dispatch_conversation_groups(qs)
    task = None
    if body.task_name is not None:
        task = EvalTask(
            project_id=body.project_id, name=body.task_name,
            query_ids=json.dumps(ids), target_engines=json.dumps([body.target_engine]),
            dialog_options=json.dumps({**(opts or {}), "trial_count": body.trial_count}, ensure_ascii=False),
            status=EvalTaskStatus.running, last_batch_id=batch_id, created_by=user.id,
        )
        db.add(task)
        db.flush()
    for qid, trial in [(qid, trial) for qid in ids for trial in range(1, body.trial_count + 1)]:
        q = found[qid]
        payload = _payload_of(q, opts)
        payload["conversation_group"] = conversation_groups[qid]
        payload["source_conversation_group"] = conversation_groups[qid]
        payload["trial_index"], payload["trial_count"] = trial, body.trial_count
        if body.trial_count > 1 and payload["conversation_group"]:
            payload["conversation_group"] = json.dumps(["trial", trial, payload["conversation_group"]], ensure_ascii=False)
        row = EvalRun(
            eval_query_id=q.id, project_id=q.project_id, batch_id=batch_id,
            eval_task_id=task.id if task else None,
            runner=body.runner, target_engine=body.target_engine,
            target_device=body.target_device,
            device_kind=EvalDeviceKind.desktop,
            status=EvalRunStatus.pending, payload=json.dumps(payload, ensure_ascii=False),
            enqueued_by=user.id,
        )
        db.add(row); db.flush(); created.append(row.id)
    from app.services.eval_experiment import freeze
    freeze(db, body.project_id, batch_id, qs, created, body.trial_count)
    db.commit()
    return ok({"run_ids": created, "batch_id": batch_id,
               "eval_task_id": task.id if task else None, "task_name": task.name if task else None})


@router.post("/{run_id}/stop")
def stop_run(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """停止指定批次的一段对话，保留已完成轮次；也支持没有关联任务的历史执行。"""
    run = db.get(EvalRun, run_id)
    if run is None:
        raise HTTPException(404, detail="执行项不存在")
    assert_project_role(db, user, run.project_id, _WRITE_ROLES)
    ids = [r.id for r in _group_rows(db, run)]
    # 按固定顺序锁住整组，和认领/回写串行，避免迟到回写覆盖取消状态。
    rows = (db.query(EvalRun).filter(EvalRun.id.in_(ids)).order_by(EvalRun.id)
            .with_for_update().populate_existing().all())
    cancelled = []
    for row in rows:
        if row.status in (EvalRunStatus.pending, EvalRunStatus.running):
            row.status = EvalRunStatus.cancelled
            row.reason = f"用户 {user.id} 停止测评对话"
            row.finished_at = func.now()
            row.claim_token = None
            cancelled.append(row.id)
    db.flush()
    task = db.get(EvalTask, run.eval_task_id) if run.eval_task_id else None
    if cancelled and task and task.last_batch_id == run.batch_id:
        batch = db.query(EvalRun).filter(EvalRun.eval_task_id == task.id, EvalRun.batch_id == run.batch_id)
        if not batch.filter(EvalRun.status.in_([EvalRunStatus.pending, EvalRunStatus.running])).count():
            task.status = EvalTaskStatus.stopped if not batch.filter(
                EvalRun.status != EvalRunStatus.cancelled).count() else EvalTaskStatus.done
    db.commit()
    return ok({"cancelled_count": len(cancelled), "run_ids": cancelled,
               "runs": [_to_out(r) for r in rows]})


@router.get("")
def list_pending(runner: str = Query("mac-01"), limit: int = Query(5, le=20),
                 engine: str | None = Query(None),
                 dynamic: bool = Query(False),
                 db: Session = Depends(get_db), ctx: RunnerCtx = Depends(require_runner_ctx)):
    # 本端点被测评 runner(run-eval.sh)轮询 → 刷 last_eval_at 记「该机当前在跑测评 runner」(运行时类型感知)。
    # engine 是额外能力声明：默认纳米Work，workbuddy 表示同时支持两种产品。
    if ctx.device is not None:
        runner = ctx.device.runner_id
        now = datetime.utcnow()
        ctx.device.last_seen_at = now
        ctx.device.last_eval_at = now
        from app.services.runner_presence import touch_eval_engine
        touch_eval_engine(db, ctx.device, engine, now)
        db.commit()
    else:
        from app.services.dispatcher import touch_runner_heartbeat
        touch_runner_heartbeat(db, runner, kind="eval", engine=engine)
    # 多轮会话各轮必须同批下发(见 _take_whole_groups),故不能用 SQL .limit() 硬切(会拦腰截断某组)。
    ownership = EvalRun.runner == runner
    if dynamic:
        ownership = or_(ownership, EvalRun.eligible_runners.contains(json.dumps(runner), autoescape=True))
    rows = (db.query(EvalRun)
            .filter(EvalRun.status == EvalRunStatus.pending, ownership)
            .order_by(EvalRun.id).all())
    from app.services.eval_engines import runner_supported_engines
    supported = runner_supported_engines(engine)
    rows = [r for r in rows if (r.target_engine or "namiwork") in supported]
    if dynamic:
        rows = [r for r in rows if _can_take(r, runner, engine)]
        # Prefer our initial shard, then help other selected machines. Only
        # entirely unstarted groups may move; a completed first turn pins context.
        rows.sort(key=lambda r: (r.runner != runner, r.id))
        batches = {r.batch_id for r in rows}
        group_members = {}
        if batches:
            batch_filter = EvalRun.batch_id.in_([b for b in batches if b is not None])
            if None in batches:
                batch_filter = or_(batch_filter, EvalRun.batch_id.is_(None))
            for member in db.query(EvalRun).filter(batch_filter).all():
                group_members.setdefault(_group_key(member), []).append(member)
        checked = {}
        eligible = []
        for r in rows:
            key = _group_key(r)
            if key not in checked:
                group = group_members[_group_key(r)]
                checked[key] = all(x.status == EvalRunStatus.pending and
                                   x.started_at is None and _can_take(x, runner, engine)
                                   for x in group)
            if checked[key]:
                eligible.append(r)
        rows = eligible
    return ok([_to_out(r) for r in _take_whole_groups(rows, limit)])


@router.post("/{run_id}/claim")
def claim(run_id: int, runner: str = Query(...), db: Session = Depends(get_db),
          whole_group: bool = Query(False), engine: str | None = Query(None),
          ctx: RunnerCtx = Depends(require_runner_ctx)):
    if ctx.device is not None:
        runner = ctx.device.runner_id
    from app.services.selector_device import lock_runner_device, assert_idle
    device = lock_runner_device(db, ctx, runner)
    if device:
        assert_idle(db, device.id)
    r = db.get(EvalRun, run_id)
    if not r or r.status != EvalRunStatus.pending:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="该执行项不可认领")
    if not whole_group and r.runner != runner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="该执行项未派给此执行机")
    group = _group_rows(db, r) if whole_group else [r]
    if any(x.status != EvalRunStatus.pending or not _can_take(x, runner, engine) for x in group):
        raise HTTPException(409, detail="会话已被认领或不在此机器的执行范围内")
    ids = [x.id for x in group]
    token = secrets.token_hex(24) if whole_group else None
    # Conditional update works on MySQL 5.6 as well as SQLite. A partial win
    # rolls back the entire group, including races with legacy single claims.
    changed = db.query(EvalRun).filter(
        EvalRun.id.in_(ids), EvalRun.status == EvalRunStatus.pending,
        EvalRun.runner.in_({x.runner for x in group}),
    ).update({EvalRun.status: EvalRunStatus.running, EvalRun.runner: runner,
              EvalRun.started_at: func.now(), EvalRun.heartbeat_at: func.now(),
              EvalRun.runner_device_id: ctx.device.id if ctx.device else None,
              EvalRun.claim_token: token}, synchronize_session=False)
    if changed != len(ids):
        db.rollback()
        raise HTTPException(409, detail="会话已被其他执行器认领")
    db.commit()
    db.expire_all()
    if whole_group:
        return ok({"run_ids": ids, "claim_token": token})
    return ok(_to_out(db.get(EvalRun, run_id)))


@router.post("/{run_id}/heartbeat")
def heartbeat(run_id: int, runner: str = Query(...), claim_token: str = Query(...),
              db: Session = Depends(get_db), ctx: RunnerCtx = Depends(require_runner_ctx),
              engine: str | None = Query(None)):
    if ctx.device is not None:
        runner = ctx.device.runner_id
    query = db.query(EvalRun).filter(
        EvalRun.id == run_id, EvalRun.runner == runner,
        EvalRun.claim_token == claim_token, EvalRun.status == EvalRunStatus.running,
    )
    run = query.first()
    if run is None:
        raise HTTPException(409, detail="认领已失效")
    from app.services.eval_engines import runner_supported_engines
    if engine is not None and (run.target_engine or "namiwork") not in runner_supported_engines(engine):
        raise HTTPException(409, detail="执行引擎不在此 runner 声明的能力范围内")
    changed = query.update({EvalRun.heartbeat_at: func.now()}, synchronize_session=False)
    if not changed:
        db.rollback()
        raise HTTPException(409, detail="认领已失效")
    # 续期 runner 的能力，而不是把正在执行的一条纳米任务误当成“只支持纳米”。
    # 旧客户端不带 engine，沿用最近轮询声明；已认领 WorkBuddy 任务亦能证明该能力。
    from app.models import RunnerDevice
    from app.services.runner_presence import touch_eval_engine
    devices = [ctx.device] if ctx.device is not None else db.query(RunnerDevice).filter_by(runner_id=runner).all()
    now = datetime.utcnow()
    for device in devices:
        declaration = engine or (run.target_engine if run.target_engine in ("workbuddy", "qwork") else device.eval_engine) or "namiwork"
        device.last_seen_at = device.last_eval_at = now
        touch_eval_engine(db, device, declaration, now)
    db.commit()
    return ok({"alive": True})


@router.patch("/{run_id}")
def report(run_id: int, body: EvalReportIn, runner: str = Query(...),
           claim_token: str | None = Query(None),
           db: Session = Depends(get_db), ctx: RunnerCtx = Depends(require_runner_ctx)):
    if ctx.device is not None:
        runner = ctx.device.runner_id
    r = db.query(EvalRun).filter(EvalRun.id == run_id).with_for_update().populate_existing().first()
    if not r:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="执行项不存在")
    if r.runner != runner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="该执行项未派给此执行机")
    # 终态保护:任务被停止时该 run 已置 cancelled(终态)。执行机若把「停止前已在跑的那条」跑完再回写,
    # 必须拒绝,否则会把 cancelled 冲回 done/failed,让作废的结果混入判定/综合评价。
    if getattr(r.status, "value", r.status) == EvalRunStatus.cancelled.value:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="该执行项已被停止(测评任务已停止),回写作废")
    _assert_execution(r, runner, claim_token)
    r.status = EvalRunStatus.done if body.status == "done" else EvalRunStatus.failed
    r.share_link = body.share_link
    r.artifact_share_link = body.artifact_share_link
    r.answer = body.answer
    r.raw_message = body.raw_message
    r.reported_duration = body.reported_duration
    r.bean_cost = body.bean_cost
    r.tokens = body.tokens
    r.session_id = body.session_id
    r.reason = body.reason
    r.duration_ms = body.duration_ms
    r.finished_at = func.now()
    _backfill_conversation_share(db, r)
    _backfill_qwork_conversation_share(db, r)
    if r.claim_token:
        remaining = db.query(EvalRun).filter(
            EvalRun.claim_token == r.claim_token, EvalRun.status == EvalRunStatus.running,
            EvalRun.id != r.id).all()
        if remaining:
            def turn_index(row):
                try:
                    return (int(json.loads(row.payload or "{}").get("turn_index") or 0), row.id)
                except (ValueError, TypeError, AttributeError):
                    return (0, row.id)
            min(remaining, key=turn_index).started_at = func.now()
    db.commit(); db.refresh(r)
    # 批次钩子同步任务执行状态；开启 auto_pipeline 时再启动判定、评价与通知。
    if r.eval_task_id and r.batch_id:
        try:
            from app.services.eval_pipeline import on_batch_maybe_done
            on_batch_maybe_done(db, r.batch_id)
        except Exception:
            pass  # 一条龙触发失败绝不影响 runner 回写
    return ok(_to_out(r))


def _backfill_qwork_conversation_share(db: Session, source: EvalRun) -> int:
    """QWork 分享是各轮快照；最新全选链接同步到同次执行、同会话的前序结果。"""
    if (source.target_engine != "qwork" or not source.share_link or not source.session_id
            or not source.claim_token or not source.batch_id):
        return 0
    try:
        url = urlsplit(source.share_link)
        if (url.scheme != "https" or url.hostname != "qwork.360.cn" or url.username or url.password
                or not url.path.startswith("/share/") or not url.path[7:]):
            return 0
        payload = json.loads(source.payload or "{}")
        group, turn = payload.get("conversation_group"), int(payload.get("turn_index") or 0)
        if not group:
            return 0
    except (ValueError, TypeError, AttributeError):
        return 0
    candidates = db.query(EvalRun).filter(
        EvalRun.id != source.id, EvalRun.project_id == source.project_id,
        EvalRun.batch_id == source.batch_id, EvalRun.eval_task_id == source.eval_task_id,
        EvalRun.target_engine == "qwork", EvalRun.runner == source.runner,
        EvalRun.claim_token == source.claim_token, EvalRun.session_id == source.session_id,
        EvalRun.status.in_([EvalRunStatus.done, EvalRunStatus.judged, EvalRunStatus.judging]),
    ).with_for_update().all()
    filled = 0
    for target in candidates:
        try:
            other = json.loads(target.payload or "{}")
            if (other.get("conversation_group") != group or other.get("compare_group") != payload.get("compare_group")
                    or int(other.get("turn_index") or 0) >= turn):
                continue
        except (ValueError, TypeError, AttributeError):
            continue
        target.share_link = source.share_link
        filled += 1
    return filled


def _backfill_conversation_share(db: Session, source: EvalRun) -> int:
    """末轮分享覆盖整个对话，仅补同次认领中已完成各轮的空链接。"""
    if source.target_engine != "namiwork" or not source.share_link or not source.claim_token or not source.batch_id:
        return 0
    try:
        url = urlsplit(source.share_link)
        if url.scheme not in ("http", "https") or not url.hostname or not url.path.startswith("/share/") or not url.path[7:]:
            return 0
        payload = json.loads(source.payload or "{}")
        group = payload.get("conversation_group")
        if not group:
            return 0
    except (ValueError, TypeError, AttributeError):
        return 0
    candidates = db.query(EvalRun).filter(
        EvalRun.id != source.id,
        EvalRun.project_id == source.project_id,
        EvalRun.batch_id == source.batch_id,
        EvalRun.eval_task_id == source.eval_task_id,
        EvalRun.target_engine == source.target_engine,
        EvalRun.runner == source.runner,
        EvalRun.claim_token == source.claim_token,
        EvalRun.status.in_([EvalRunStatus.done, EvalRunStatus.judged, EvalRunStatus.judging]),
        or_(EvalRun.share_link.is_(None), EvalRun.share_link == ""),
    ).with_for_update().all()
    filled = 0
    for target in candidates:
        try:
            other = json.loads(target.payload or "{}")
            if other.get("conversation_group") != group or other.get("compare_group") != payload.get("compare_group"):
                continue
        except (ValueError, TypeError, AttributeError):
            continue
        target.share_link = source.share_link
        filled += 1
    return filled


_UPLOADS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "uploads")
_TRACE_ROOT = os.path.join(_UPLOADS_DIR, "eval_traces")
_MAX_TRACE_BYTES = 20 * 1024 * 1024


@router.post("/{run_id}/artifacts")
async def upload_artifact(run_id: int, file: UploadFile = File(...), runner: str = Query("mac-01"),
                          claim_token: str | None = Query(None), db: Session = Depends(get_db),
                          ctx: RunnerCtx = Depends(require_runner_ctx)):
    import hashlib
    from app.services.eval_artifacts import ARTIFACT_ROOT, MAX_BYTES
    from app.services.eval_judgment_store import attempt_of
    from app.models.ai_eval import EvalArtifact
    if ctx.device is not None:
        runner = ctx.device.runner_id
    run = db.query(EvalRun).filter_by(id=run_id).with_for_update().populate_existing().first()
    if not run:
        raise HTTPException(404, detail="执行项不存在")
    _assert_execution(run, runner, claim_token)
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(400, detail="产物超过20MB核验上限")
    name = (file.filename or 'artifact').replace('\\', '/').split('/')[-1][:255]
    digest = hashlib.sha256(data).hexdigest()
    attempt = attempt_of(db, run)
    existing = db.query(EvalArtifact).filter_by(eval_run_id=run_id, attempt=attempt, name=name, sha256=digest).first()
    if existing:
        return ok({"artifact_id": existing.id, "name": name, "sha256": digest, "size_bytes": existing.size_bytes})
    if db.query(EvalArtifact).filter_by(eval_run_id=run_id, attempt=attempt).count() >= 20:
        raise HTTPException(400, detail="每次执行最多采集20个产物")
    key = secrets.token_hex(24) + '.bin'
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
    path = ARTIFACT_ROOT / key
    try:
        path.write_bytes(data)
        row = EvalArtifact(eval_run_id=run_id, attempt=attempt, name=name, storage_key=key,
                           sha256=digest, size_bytes=len(data))
        db.add(row)
        db.commit()
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
    return ok({"artifact_id": row.id, "name": name, "sha256": digest, "size_bytes": len(data)})


@router.get("/{run_id}/artifacts/{artifact_id}")
def download_artifact(run_id: int, artifact_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from fastapi.responses import FileResponse
    from app.models.ai_eval import EvalArtifact
    from app.services.eval_artifacts import ARTIFACT_ROOT
    run = db.get(EvalRun, run_id)
    if not run:
        raise HTTPException(404, detail="执行项不存在")
    assert_project_role(db, user, run.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    artifact = db.query(EvalArtifact).filter_by(id=artifact_id, eval_run_id=run_id).first()
    if not artifact or not (ARTIFACT_ROOT / artifact.storage_key).is_file():
        raise HTTPException(404, detail="产物不存在")
    return FileResponse(ARTIFACT_ROOT / artifact.storage_key, filename=artifact.name, media_type='application/octet-stream')


@router.post("/{run_id}/trace")
async def upload_trace(run_id: int, file: UploadFile = File(...), runner: str = Query("mac-01"),
                       claim_token: str | None = Query(None),
                       db: Session = Depends(get_db), ctx: RunnerCtx = Depends(require_runner_ctx)):
    """执行器上传会话轨迹 JSON。存 uploads/eval_traces/{run_id}-<hex>.json,回写 eval_run.trace=URL。

    文件名加随机后缀防枚举(/uploads 无鉴权静态挂载)。同 run 重传(重跑)前先删旧 trace 避堆积。
    """
    if ctx.device is not None:
        runner = ctx.device.runner_id
    r = db.query(EvalRun).filter(EvalRun.id == run_id).with_for_update().populate_existing().first()
    if not r:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="执行项不存在")
    if r.runner != runner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="该执行项未派给此执行机")
    _assert_execution(r, runner, claim_token)
    data = await file.read()
    if len(data) > _MAX_TRACE_BYTES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"轨迹过大(>{_MAX_TRACE_BYTES//1024//1024}MB)")
    try:
        json.loads(data)  # 校验是合法 JSON
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="轨迹须为合法 JSON")
    os.makedirs(_TRACE_ROOT, exist_ok=True)
    # 只清理未被历史快照引用的文件，重跑后仍能查阅旧证据。
    archived = {os.path.basename(urlsplit(h.trace).path) for h in
                db.query(EvalRunHistory.trace).filter(EvalRunHistory.eval_run_id == run_id).all()
                if h.trace and h.trace.startswith("/uploads/eval_traces/")}
    try:
        for name in os.listdir(_TRACE_ROOT):
            if name.startswith(f"{run_id}-") and name not in archived:
                try:
                    os.remove(os.path.join(_TRACE_ROOT, name))
                except OSError:
                    pass
    except OSError:
        pass
    rel = f"eval_traces/{run_id}-{secrets.token_hex(8)}.json"
    with open(os.path.join(_UPLOADS_DIR, rel), "wb") as f:
        f.write(data)
    r.trace = f"/uploads/{rel}"; db.commit()
    return ok({"trace_url": f"/uploads/{rel}"})


def reset_run_for_retry(r: EvalRun) -> None:
    """failed run 原地复位回 pending(重跑公共逻辑,任务端点与通用端点共用):
    清空全部回填与判定字段,payload 快照保留——仍按下发那一刻的配置重跑。调用方负责 commit。
    调用前由 reset_conversation_for_retry 归档结果并使综合评价失效。"""
    r.status = EvalRunStatus.pending
    r.started_at = None; r.heartbeat_at = None; r.claim_token = None
    r.finished_at = None; r.runner_device_id = None
    r.reason = None
    r.session_id = None; r.share_link = None; r.artifact_share_link = None
    r.answer = None; r.trace = None; r.raw_message = None
    r.reported_duration = None; r.bean_cost = None; r.tokens = None; r.duration_ms = None
    r.verdict = None; r.score = None; r.verdict_dims = None; r.verdict_reason = None
    r.judged_by = None; r.judgment_id = None; r.is_abnormal = False
    r.review_mark = None; r.review_note = None


def reset_conversation_for_retry(db: Session, r: EvalRun) -> list[EvalRun]:
    # 与流水线抢占/综合评价写回采用相同的任务锁顺序。
    task = db.query(EvalTask).filter_by(id=r.eval_task_id).with_for_update().populate_existing().first() if r.eval_task_id else None
    if task and task.last_batch_id == r.batch_id and task.pipeline_status == "running":
        raise HTTPException(409, detail="本批次仍在自动判定或生成评价，请完成后重试")
    group = _group_rows(db, r)
    group = db.query(EvalRun).filter(EvalRun.id.in_([x.id for x in group])).order_by(
        EvalRun.id).with_for_update().populate_existing().all()
    if not any(x.status == EvalRunStatus.failed for x in group):
        raise HTTPException(409, detail="会话已被重试或状态已变化，请刷新后重试")
    if any(x.status in (EvalRunStatus.running, EvalRunStatus.cancelled, EvalRunStatus.judging) for x in group):
        raise HTTPException(409, detail="会话仍在执行或已停止,不能重试其中一轮")
    # A failed later turn cannot resume context in a fresh desktop session.
    # Retry the complete conversation, including previously completed turns.
    changed = db.query(EvalRun).filter(
        EvalRun.id.in_([x.id for x in group]),
        EvalRun.status.in_([EvalRunStatus.pending, EvalRunStatus.done, EvalRunStatus.failed, EvalRunStatus.judged]),
    ).update({EvalRun.status: EvalRunStatus.pending}, synchronize_session=False)
    if changed != len(group):
        db.rollback()
        raise HTTPException(409, detail="会话状态已变化,请刷新后重试")
    for member in group:
        if member.status != EvalRunStatus.pending:
            attempt = (db.query(func.max(EvalRunHistory.attempt)).filter_by(eval_run_id=member.id).scalar() or 0) + 1
            fields = {c.name: getattr(member, c.name) for c in EvalRunHistory.__table__.columns
                      if c.name not in ("id", "eval_run_id", "attempt", "archived_at")}
            fields["status"] = getattr(member.status, "value", member.status)
            db.add(EvalRunHistory(eval_run_id=member.id, attempt=attempt, **fields))
        reset_run_for_retry(member)
    if task:
        from app.services.eval_summary_store import invalidate_summary
        invalidate_summary(db, task, r.batch_id)
        if task.last_batch_id == r.batch_id:
            task.status = EvalTaskStatus.running
            task.pipeline_status = None
            task.pipeline_at = None
    return group


@router.post("/retry-failed")
def retry_failed_batch(body: EvalRetryFailedIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """批量重跑失败(promptfoo retry-all-failed 同款):范围内全部 failed run 原地复位回 pending。"""
    assert_project_role(db, user, body.project_id, _WRITE_ROLES)
    q = db.query(EvalRun).filter(EvalRun.project_id == body.project_id,
                                 EvalRun.status == EvalRunStatus.failed)
    if body.run_ids:
        q = q.filter(EvalRun.id.in_(body.run_ids))
    elif body.batch_id:
        q = q.filter(EvalRun.batch_id == body.batch_id)
    rows = q.all()
    retried = {}
    for r in rows:
        if r.id in retried:
            continue
        for member in reset_conversation_for_retry(db, r):
            retried[member.id] = member
    db.commit()
    return ok({"retried": len(retried), "run_ids": list(retried)})


@router.post("/{run_id}/retry")
def retry_run_any(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """通用单条重跑(用户鉴权,区别于同前缀下 runner 鉴权的 claim/trace):
    普通题库下发的 failed run 此前无重跑入口(任务重跑端点要求 run 属于任务),补齐对称性。"""
    r = db.get(EvalRun, run_id)
    if not r:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="执行项不存在")
    assert_project_role(db, user, r.project_id, _WRITE_ROLES)
    if getattr(r.status, "value", r.status) != "failed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="仅执行失败(failed)的可重跑")
    reset_conversation_for_retry(db, r)
    db.commit(); db.refresh(r)
    return ok(_to_out(r))


@router.get("/{run_id}/attempts")
def run_attempts(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """重试前的完整结果快照，按最近一次归档优先返回。"""
    run = db.get(EvalRun, run_id)
    if not run:
        raise HTTPException(404, detail="执行项不存在")
    assert_project_role(db, user, run.project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    rows = db.query(EvalRunHistory).filter_by(eval_run_id=run_id).order_by(EvalRunHistory.attempt.desc()).all()
    return ok([{c.name: (getattr(row, c.name).isoformat() if isinstance(getattr(row, c.name), datetime)
                         else getattr(row, c.name)) for c in EvalRunHistory.__table__.columns} for row in rows])


@router.get("/trend")
def batch_trend(project_id: int = Query(...), limit: int = Query(30, le=100),
                db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """按批次聚合的测评趋势:每批次一个点(通过率/均分/判定数),时序回答「模型比上次强吗」。

    对齐主流评测平台的历史曲线(OpenCompass 榜单趋势/W&B Weave eval 历史)。
    现算聚合不建统计表(与 /stats 口径一致);取最近 limit 批,返回按时间升序。
    """
    from sqlalchemy import case, func

    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    rows = (db.query(
        EvalRun.batch_id,
        func.min(EvalRun.created_at).label("t0"),
        func.max(EvalRun.eval_task_id).label("task_id"),
        func.count(EvalRun.id).label("total"),
        func.sum(case((EvalRun.verdict == "pass", 1), else_=0)).label("passed"),
        func.sum(case((EvalRun.verdict == "fail", 1), else_=0)).label("failed"),
        func.avg(EvalRun.score).label("avg_score"),
    ).filter(EvalRun.project_id == project_id, EvalRun.batch_id.isnot(None))
     .group_by(EvalRun.batch_id)
     .order_by(func.min(EvalRun.created_at).desc())
     .limit(limit).all())

    # 任务名批量取(一批次至多一个任务;普通题库下发无任务名)
    task_ids = {r.task_id for r in rows if r.task_id}
    name_map = {}
    if task_ids:
        from app.models.ai_eval import EvalTask
        for tid, name in db.query(EvalTask.id, EvalTask.name).filter(EvalTask.id.in_(task_ids)).all():
            name_map[tid] = name

    # 每批各产品拆线(同批多产品横评):按 (batch_id, target_engine) 二次聚合各产品通过率/均分。
    batch_ids = [r.batch_id for r in rows]
    from app.services.eval_metrics import outcome_metrics
    from app.services.eval_experiment import samples_by_batches, trial_metrics
    by_batch, manifests = samples_by_batches(db, batch_ids, project_id)
    out = []
    for r in reversed(rows):
        batch = by_batch.get(r.batch_id, [])
        engines = sorted({s.target_engine for s in batch if s.target_engine})
        out.append({"batch_id": r.batch_id, "date": r.t0.isoformat() if r.t0 else None,
            "task_name": name_map.get(r.task_id), **outcome_metrics(batch),
            "dataset_hash": (manifests[r.batch_id] or {}).get("dataset_hash"),
            "trial_count": (manifests[r.batch_id] or {}).get("trial_count", 1),
            "trial_metrics": trial_metrics(batch),
            "by_engine": {eng: outcome_metrics(s for s in batch if s.target_engine == eng) for eng in engines}})

    return ok({"batches": out})


@router.get("/history")
def list_history(project_id: int = Query(...), limit: int = Query(100, le=500),
                 batch_id: str | None = Query(None),
                 db: Session = Depends(get_db), user: User = Depends(get_current_user),
                 run_id: int | None = None):
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    q = db.query(EvalRun).filter(EvalRun.project_id == project_id)
    if run_id is not None:
        q = q.filter(EvalRun.id == run_id)
    if batch_id:
        q = q.filter(EvalRun.batch_id == batch_id)
    rows = q.order_by(EvalRun.id.desc()).limit(limit).all()
    # 维度:优先 payload 快照(下发那一刻);老 run 的快照没有 dimension → 批量回查 eval_query 补上
    out = [_to_out(r) for r in rows]
    need = [(i, rows[i].eval_query_id) for i, d in enumerate(out)
            if "dimension" not in (d.get("payload") or {}) and rows[i].eval_query_id]
    dim_map = {}
    if need:
        ids = list({qid for _, qid in need})
        for qid, dim in db.query(EvalQuery.id, EvalQuery.dimension).filter(EvalQuery.id.in_(ids)).all():
            dim_map[qid] = dim
    for d in out:
        d["dimension"] = (d.get("payload") or {}).get("dimension")
    for i, qid in need:
        out[i]["dimension"] = dim_map.get(qid)
    return ok(out)


@router.get("/batches/{batch_id}/experiment")
def get_experiment(batch_id: str, project_id: int = Query(...), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.services.eval_experiment import samples_with_missing, trial_metrics
    from app.services.eval_metrics import outcome_metrics
    assert_project_role(db, user, project_id, (ProjectRole.admin, ProjectRole.member, ProjectRole.guest))
    rows, manifest = samples_with_missing(db, batch_id, project_id)
    if not rows and not manifest:
        raise HTTPException(404, detail="批次不存在")
    return ok({"batch_id": batch_id, "manifest": manifest, "metrics": outcome_metrics(rows),
               "trial_metrics": trial_metrics(rows)})
