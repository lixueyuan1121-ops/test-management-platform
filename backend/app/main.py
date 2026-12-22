import logging
import logging.handlers
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import FileResponse

from app.api.router import api_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.security import hash_password
from app.db.session import Base, engine, SessionLocal
from app.db.migrate import ensure_exec_run_kind, ensure_exec_run_report_columns, ensure_exec_run_release_column, ensure_exec_run_retry_columns, ensure_testcase_requirement_column, ensure_issue_columns, ensure_perf_indexes, ensure_perf_run_columns, ensure_perf_set_thresholds_column, ensure_project_columns, ensure_release_columns, ensure_task_columns, ensure_testcase_columns, migrate_task_status, ensure_ai_provider_columns, ensure_selector_tables, ensure_selector_page_column, ensure_selector_frame_width, ensure_probe_screenshot_column, ensure_probe_result_longtext, ensure_api_env_table, ensure_eval_query_dimension, ensure_eval_run_target_engine, ensure_eval_run_payload, ensure_eval_run_target_device, ensure_eval_run_raw_message_column, ensure_eval_task_tables, ensure_platform_columns, ensure_runner_device_capabilities, ensure_runner_device_runner_kind, ensure_fail_cluster_table, ensure_rts_recommendation_table, ensure_eval_run_history_table, ensure_eval_task_status_enum, ensure_eval_run_status_enum, ensure_eval_task_target_engines, ensure_runner_device_eval_engine, ensure_testcase_precondition_column, ensure_record_session_table, ensure_selector_scan_column, ensure_module_entry_table, ensure_test_case_link_table
from app.models import User  # noqa: F401  (触发模型注册)

logger = logging.getLogger("test_platform")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# 日志落盘:线上 uvicorn 裸跑、控制台日志不持久(cmd 窗口关即丢,远程也取不到),落文件便于事后
# 排查(轮转防膨胀)。写到 backend/logs/backend.log,失败不影响启动(仍有控制台输出)。
_LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
try:
    os.makedirs(_LOG_DIR, exist_ok=True)
    from app.services.generation_trace import configure
    configure(_LOG_DIR)
    _fh = logging.handlers.RotatingFileHandler(
        os.path.join(_LOG_DIR, "backend.log"), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(_fh)
except OSError:
    logger.warning("日志落盘初始化失败(仅控制台输出)", exc_info=True)


def init_db() -> None:
    """建表 + 种子平台管理员。P0 用 create_all；生产建议用 alembic 迁移。

    P3 集成层三张占位表（integration/api_token/integration_event）含 JSON 列，
    MySQL 5.6 不支持原生 JSON，且这三张表尚无任何业务代码——建表时排除，
    等真正实现 P3 时再单独处理（届时可把 JSON 降级为 Text 或升级 DB）。
    """
    _SKIP_TABLES = {"integration", "api_token", "integration_event"}
    tables = [t for t in Base.metadata.sorted_tables if t.name not in _SKIP_TABLES]
    # 旧版建库脚本用 BIGINT，ORM 建库用 INT。新表外键必须与实际任务主键一致。
    if engine.dialect.name == "mysql":
        from sqlalchemy import inspect
        inspector = inspect(engine)
        if inspector.has_table("task") and not inspector.has_table("task_event"):
            columns = inspector.get_columns("task")
            Base.metadata.tables["task_event"].c.task_id.type = next(c["type"] for c in columns if c["name"] == "id")
    Base.metadata.create_all(bind=engine, tables=tables)
    from app.db.migrate import ensure_digest_direct_url, ensure_signcheck_columns
    ensure_digest_direct_url()
    ensure_signcheck_columns()
    ensure_testcase_precondition_column()
    ensure_record_session_table()
    from app.db.migrate import ensure_selector_reliability_columns
    ensure_selector_reliability_columns()
    ensure_selector_scan_column()
    ensure_module_entry_table()
    ensure_test_case_link_table()
    ensure_task_columns()
    ensure_testcase_columns()
    migrate_task_status()
    ensure_issue_columns()
    ensure_exec_run_kind()
    ensure_exec_run_report_columns()
    ensure_exec_run_release_column()
    ensure_exec_run_retry_columns()
    ensure_testcase_requirement_column()
    ensure_release_columns()
    ensure_project_columns()
    ensure_ai_provider_columns()
    ensure_selector_tables()
    ensure_selector_page_column()
    from app.db.migrate import ensure_selector_change_status_column
    ensure_selector_change_status_column()
    ensure_selector_frame_width()
    ensure_probe_screenshot_column()
    ensure_probe_result_longtext()
    ensure_api_env_table()
    ensure_fail_cluster_table()
    ensure_rts_recommendation_table()
    ensure_eval_run_history_table()
    ensure_eval_task_status_enum()
    ensure_eval_run_status_enum()
    ensure_perf_indexes()
    ensure_perf_run_columns()
    ensure_eval_query_dimension()
    ensure_eval_run_target_engine()
    ensure_eval_task_target_engines()
    ensure_eval_run_payload()
    ensure_eval_run_target_device()
    ensure_eval_run_raw_message_column()
    from app.db.migrate import ensure_eval_multica_columns
    ensure_eval_multica_columns()
    from app.db.migrate import ensure_eval_run_scheduling_columns
    ensure_eval_run_scheduling_columns()
    from app.db.migrate import ensure_run_tracking_columns
    ensure_run_tracking_columns()
    ensure_eval_task_tables()
    ensure_perf_set_thresholds_column()
    ensure_platform_columns()
    ensure_runner_device_capabilities()
    ensure_runner_device_runner_kind()
    ensure_runner_device_eval_engine()
    db = SessionLocal()
    try:
        admin = db.query(User).filter_by(username=settings.SEED_ADMIN_USERNAME).first()
        if not admin:
            admin = User(
                username=settings.SEED_ADMIN_USERNAME,
                password_hash=hash_password(settings.SEED_ADMIN_PASSWORD),
                name=settings.SEED_ADMIN_NAME,
                is_platform_admin=True,
            )
            db.add(admin)
            db.commit()
            logger.info("已创建种子管理员: %s", settings.SEED_ADMIN_USERNAME)
        # 反馈用例归属的固定专用项目（幂等，机器人 ingest 无需知道 project_id）
        from app.models import Project
        fb = db.query(Project).filter_by(code=settings.FEEDBACK_PROJECT_CODE).first()
        if not fb:
            db.add(Project(
                name=settings.FEEDBACK_PROJECT_NAME,
                code=settings.FEEDBACK_PROJECT_CODE,
                description="机器人反馈用例自动导入的专用项目",
            ))
            db.commit()
            logger.info("已创建反馈测试专用项目: %s", settings.FEEDBACK_PROJECT_CODE)
    finally:
        db.close()


def create_app() -> FastAPI:
    app = FastAPI(title="测试管理平台 API", version="0.1.0")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(app)
    app.include_router(api_router)

    @app.on_event("shutdown")
    def stop_selector_audit():
        from app.services import selector_audit
        selector_audit.stop()

    @app.get("/api/health", tags=["meta"])
    def health():
        return {"code": 0, "msg": "ok", "data": {"status": "up", "version": "0.1.0"}}

    @app.on_event("startup")
    def _startup():
        init_db()
        from app.services import selector_audit
        selector_audit.start()
        from app.services import verified_import_jobs
        verified_import_jobs.start()
        from app.services.mac_static import jobs as static_checks
        static_checks.start()
        # 收口僵尸 running:重启会打断内存里的综合评价/一条龙线程,库里残留的 running 再没人落
        # 终态,前端遂永久「生成中」——启动时统一收口为 failed(可重生成/换批重跑)。不影响主服务。
        try:
            from app.services.eval_pipeline import reap_stale_running_on_startup
            db = SessionLocal()
            try:
                reap_stale_running_on_startup(db)
                from app.services.eval_judge import recover_interrupted_judgments
                recovered = recover_interrupted_judgments(db)
                logger.info("启动恢复中断判定 count=%s", recovered)
            finally:
                db.close()
        except Exception:
            logger.exception("启动收口僵尸综合评价/一条龙状态失败（不影响主服务）")
        # 签名校验：结论口径变更后，把历史记录的结论按新口径重算（幂等）
        try:
            from app.services.signcheck import resync_verdicts
            db = SessionLocal()
            try:
                n = resync_verdicts(db)
                if n:
                    logger.info("签名校验历史结论按新口径重算 count=%s", n)
            finally:
                db.close()
        except Exception:
            logger.exception("重算签名校验历史结论失败（不影响主服务）")
        # 反馈定时回归调度器（APScheduler）：建表后启动 + 从 DB enabled 集重建 job
        try:
            from app.services.scheduler import start_scheduler
            start_scheduler()
        except Exception:
            logger.exception("启动反馈定时调度器失败（不影响主服务）")
        # AI 任务队列(方案2):收口重启残留的 running job + 启动 worker 池(异步消费 pending)。
        # 失败不影响主服务(队列只是增强;未迁移的 AI 调用仍走旧同步路径)。
        try:
            from app.services import ai_jobs
            db2 = SessionLocal()
            try:
                ai_jobs.reap_stale_ai_jobs_on_startup(db2)
            finally:
                db2.close()
            # ai_task 启动收口:须在 ai_job 收口之后——重启残留的 running ai_task,其对应 job 此时
            # 要么刚被收成 failed(上一步)、要么仍 pending(将被 worker 重跑自愈)。max_age=0 立即收,
            # 但「无活跃 job」判据保证只收真僵尸、放过 pending 的自愈任务(补全库唯独 ai_task 无 reap)。
            from app.services.scheduler import reap_stale_ai_tasks
            reap_stale_ai_tasks(max_age_minutes=0)
            ai_jobs.start_pool()
            from app.services import test_missions
            test_missions.start()
        except Exception:
            logger.exception("启动 AI 任务队列/worker 池失败（不影响主服务）")

    @app.on_event("shutdown")
    def _shutdown():
        from app.services import verified_import_jobs
        verified_import_jobs.stop()
        from app.services.mac_static import jobs as static_checks
        static_checks.stop()
        from app.services import test_missions
        test_missions.stop()
        try:
            from app.services.scheduler import shutdown_scheduler
            shutdown_scheduler()
        except Exception:
            logger.exception("关闭反馈定时调度器失败")
        try:
            from app.services import ai_jobs
            ai_jobs.stop_pool()
        except Exception:
            logger.exception("关闭 AI worker 池失败")

    _mount_uploads(app)
    _mount_frontend(app)
    return app


def _mount_uploads(app: FastAPI) -> None:
    """托管运行时上传文件（探测截图 uploads/probes/<id>.png 等）。

    与 /assets 同款静态托管，但目录是运行时数据（不入 git，见 .gitignore）。目录不存在
    先建，避免 StaticFiles 因缺目录启动报错。必须在 SPA catch-all 之前挂载
    （create_app 里先于 _mount_frontend 调用），否则 /uploads/* 会被前端路由吞掉。
    """
    uploads_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads",
    )
    os.makedirs(uploads_dir, exist_ok=True)
    app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")


def _mount_frontend(app: FastAPI) -> None:
    """托管前端构建产物（frontend/dist）。

    前端在开发机用 `npm run build` 生成 dist 并提交入库；服务器无需 Node，
    uvicorn 单进程即可同源服务页面(`/`)与接口(`/api`)。dist 不存在时静默跳过
    （纯本地后端开发仍可用 vite dev + 代理）。
    """
    # app/main.py -> app -> backend -> 仓库根 -> frontend/dist
    dist_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "frontend", "dist",
    )
    index_file = os.path.join(dist_dir, "index.html")
    if not os.path.isfile(index_file):
        logger.warning("未找到前端产物 %s，跳过静态托管（请在开发机 npm run build）", index_file)
        return

    # /assets 等带哈希的静态资源交给 StaticFiles
    app.mount("/assets", StaticFiles(directory=os.path.join(dist_dir, "assets")), name="assets")

    @app.get("/", include_in_schema=False)
    def _index():
        return FileResponse(index_file, headers={"Cache-Control": "no-store"})

    # SPA 回退：非 /api、非已知静态文件的路径都返回 index.html，交给前端路由。
    # 防目录穿越：先 realpath 解析（含符号链接），再确认仍在 dist 内，
    # 否则 ../ 或软链可越权读任意文件（如 .env、/etc/passwd）。
    dist_real = os.path.realpath(dist_dir)

    @app.get("/{full_path:path}", include_in_schema=False)
    def _spa(full_path: str):
        candidate = os.path.realpath(os.path.join(dist_real, full_path))
        if (
            full_path
            and (candidate == dist_real or candidate.startswith(dist_real + os.sep))
            and os.path.isfile(candidate)
        ):
            return FileResponse(candidate, headers={"Cache-Control": "no-store"} if candidate == os.path.realpath(index_file) else None)
        return FileResponse(index_file, headers={"Cache-Control": "no-store"})


app = create_app()
