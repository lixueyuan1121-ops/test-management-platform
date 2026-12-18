"""轻量增量迁移：对已存在的库补列，避免丢数据。

生产建议改用 alembic；P1 这里只做"启动时检测 + ALTER ADD COLUMN"，
覆盖 P0→P1 task 表新增 requirement_url / developer 两列的场景。
"""
from sqlalchemy import inspect, text

from app.db.session import engine


def _columns(table: str) -> set[str]:
    insp = inspect(engine)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def ensure_signcheck_columns() -> None:
    columns = _columns("sign_check")
    if not columns:
        return
    additions = {
        "platform": "VARCHAR(12) NOT NULL DEFAULT 'windows'",
        "team_id": "VARCHAR(10) NULL",
        "mac_output": "LONGTEXT NULL" if engine.dialect.name == "mysql" else "TEXT NULL",
        "heartbeat_at": "DATETIME NULL",
    }
    with engine.begin() as conn:
        for name, ddl in additions.items():
            if name not in columns:
                conn.execute(text(f"ALTER TABLE sign_check ADD COLUMN {name} {ddl}"))


def ensure_eval_multica_columns() -> None:
    columns = _columns("eval_run")
    if not columns:
        return
    with engine.begin() as conn:
        if "multica_pushed_at" not in columns:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN multica_pushed_at DATETIME NULL"))
        if "multica_retest_source_id" not in columns:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN multica_retest_source_id INTEGER NULL"))
        indexes = {i["name"] for i in inspect(conn).get_indexes("eval_run")}
        if "ix_eval_run_multica_retest_source_id" not in indexes:
            conn.execute(text("CREATE INDEX ix_eval_run_multica_retest_source_id ON eval_run (multica_retest_source_id)"))


def ensure_selector_reliability_columns() -> None:
    """保留存量记录；老的无设备绑定会话不交给任意同名设备。"""
    additions = {
        "record_session": {"runner_device_id": "INTEGER NULL", "saved_case_id": "INTEGER NULL", "consumer_id": "VARCHAR(64) NULL"},
        "probe_request": {"runner_device_id": "INTEGER NULL"},
        "test_case": {"sub_product": "VARCHAR(32) NOT NULL DEFAULT ''"},
    }
    for table, fields in additions.items():
        columns = _columns(table)
        if not columns:
            continue
        with engine.begin() as conn:
            for name, ddl in fields.items():
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        if table in ("record_session", "probe_request"):
            index_name = f"ix_{table}_runner_device_id"
            if index_name not in _indexes(table):
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE INDEX {index_name} ON {table} (runner_device_id)"))
    if engine.dialect.name == "mysql" and _columns("exec_run"):
        column = next(c for c in inspect(engine).get_columns("exec_run") if c["name"] == "payload")
        if str(column["type"]).upper() != "LONGTEXT":
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE exec_run MODIFY COLUMN payload LONGTEXT NOT NULL"))


def _indexes(table: str) -> set[str]:
    insp = inspect(engine)
    if table not in insp.get_table_names():
        return set()
    return {ix["name"] for ix in insp.get_indexes(table)}


def _ensure_index(table: str, name: str, cols: str) -> None:
    """幂等建索引:不存在才建(MySQL/SQLite 通用 CREATE INDEX)。"""
    if not _columns(table) or name in _indexes(table):
        return
    with engine.begin() as conn:
        conn.execute(text(f"CREATE INDEX {name} ON {table} ({cols})"))


def ensure_perf_indexes() -> None:
    """性能索引(高频筛选列):test_case 按项目+采纳态/按 reviewed_at(统计趋势)。"""
    _ensure_index("test_case", "idx_testcase_proj_review", "project_id, review_status")
    _ensure_index("test_case", "idx_testcase_reviewed", "reviewed_at")


def ensure_digest_direct_url() -> None:
    columns = _columns("task_digest_deployment")
    if columns and "verified_direct_url" not in columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE task_digest_deployment ADD COLUMN verified_direct_url TEXT NULL"))


def ensure_task_columns() -> None:
    """task 表补列 requirement_url / developer（如缺失）。"""
    cols = _columns("task")
    if not cols:
        return  # 表尚未建，交给 create_all
    ensure_task_text_capacity()
    if engine.dialect.name == "mysql":
        owner_column = next(c for c in inspect(engine).get_columns("task") if c["name"] == "assigned_to")
        if not owner_column["nullable"]:
            owner_type = owner_column["type"].compile(dialect=engine.dialect)
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE task MODIFY COLUMN assigned_to {owner_type} NULL"))
    with engine.begin() as conn:
        if "requirement_url" not in cols:
            conn.execute(text("ALTER TABLE task ADD COLUMN requirement_url VARCHAR(512)"))
        if "developer" not in cols:
            conn.execute(text("ALTER TABLE task ADD COLUMN developer VARCHAR(64)"))
        if "status_locked" not in cols:
            conn.execute(text(
                "ALTER TABLE task ADD COLUMN status_locked TINYINT(1) NOT NULL DEFAULT 0"
            ))
        # 终态时间戳 + 关闭备注（P2 任务分配调整）：变为 online/closed 时刷新，供详情显示与「完成当天」列表口径。
        if "online_at" not in cols:
            conn.execute(text("ALTER TABLE task ADD COLUMN online_at DATETIME NULL"))
        if "closed_at" not in cols:
            conn.execute(text("ALTER TABLE task ADD COLUMN closed_at DATETIME NULL"))
        if "close_note" not in cols:
            conn.execute(text("ALTER TABLE task ADD COLUMN close_note TEXT NULL"))
        ledger_columns = {
            "requirement_file_name": "VARCHAR(160)",
            "requirement_file": "LONGBLOB" if engine.dialect.name == "mysql" else "BLOB",
            "feature_description": "TEXT", "feature_html_name": "VARCHAR(160)",
            "feature_html_hash": "VARCHAR(64)", "feature_html": "LONGBLOB" if engine.dialect.name == "mysql" else "BLOB",
            "risk_level": "VARCHAR(8)", "sub_product": "VARCHAR(32)",
            "target_version": "VARCHAR(64)", "progress_note": "TEXT",
            "expected_completion": "DATE", "next_action": "TEXT",
            "action_owner": "VARCHAR(128)", "feedback_due_at": "DATETIME",
            "affects_release": "BOOLEAN", "conclusion": "TEXT",
            "release_record_id": "BIGINT",
        }
        for name, sql_type in ledger_columns.items():
            if name not in cols:
                conn.execute(text(f"ALTER TABLE task ADD COLUMN {name} {sql_type} NULL"))
    _ensure_index("task", "idx_task_release_record", "release_record_id")
    ensure_task_ingest_columns()


def ensure_task_text_capacity() -> None:
    """只扩大 MySQL 文本容量；不改写历史任务，也不重建 SQLite 关联表。"""
    if engine.dialect.name != 'mysql':
        return
    columns = {c['name']: c for c in inspect(engine).get_columns('task')}
    for name in ('title', 'description'):
        column = columns.get(name)
        if column and str(column['type']).upper() not in ('MEDIUMTEXT', 'LONGTEXT'):
            nullable = 'NULL' if column['nullable'] else 'NOT NULL'
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE task MODIFY COLUMN {name} MEDIUMTEXT {nullable}'))


def ensure_task_ingest_columns() -> None:
    """保留历史任务及其关联，让机器人提测可在负责人未定时入库。"""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    columns = {c['name']: c for c in inspect(engine).get_columns('task')}
    owner = columns.get('assigned_to')
    if owner and not owner['nullable']:
        with engine.connect() as conn:
            # SQLite 重建表时必须临时关闭 FK，避免 DROP 旧表级联删除日报/验收项。
            fk_enabled = conn.exec_driver_sql('PRAGMA foreign_keys').scalar() if engine.dialect.name == 'sqlite' else None
            conn.commit()
            try:
                if fk_enabled:
                    conn.exec_driver_sql('PRAGMA foreign_keys=OFF')
                    conn.commit()
                with conn.begin():
                    op = Operations(MigrationContext.configure(conn))
                    with op.batch_alter_table('task') as batch:
                        batch.alter_column('assigned_to', existing_type=owner['type'], nullable=True)
            finally:
                if fk_enabled:
                    conn.exec_driver_sql('PRAGMA foreign_keys=ON')
                    conn.commit()
    additions = {'ingest_key': 'VARCHAR(64) NULL', 'source_group_id': 'VARCHAR(64) NULL',
                 'source_message_id': 'VARCHAR(128) NULL', 'assignment_revision': 'INTEGER NOT NULL DEFAULT 0'}
    with engine.begin() as conn:
        for name, ddl in additions.items():
            if name not in columns:
                conn.execute(text(f'ALTER TABLE task ADD COLUMN {name} {ddl}'))
    inspector = inspect(engine)
    unique_columns = [tuple(i['column_names']) for i in inspector.get_unique_constraints('task')]
    unique_columns += [tuple(i['column_names']) for i in inspector.get_indexes('task') if i.get('unique')]
    if ('ingest_key',) not in unique_columns:
        with engine.begin() as conn:
            conn.execute(text('CREATE UNIQUE INDEX uq_task_ingest_key ON task (ingest_key)'))


def ensure_testcase_precondition_column() -> None:
    """test_case 表补列 precondition（前置条件:起始位置 + 手写前置步骤，自由文本）。

    老库补列后存量行 precondition=NULL（未设）；新库由 create_all 依模型建表即含。幂等:ADD 前先探列。
    """
    cols = _columns("test_case")
    if not cols:
        return  # 表尚未建，交给 create_all
    if "precondition" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE test_case ADD COLUMN precondition TEXT NULL"))


def ensure_testcase_columns() -> None:
    """test_case 表补列 review_status / reviewed_at（如缺失），并回填老数据。

    三态评审字段（供「AI 战绩墙」统计采纳率）。回填规则：老库里已 adopted=1
    的行视为「已采纳」——review_status='adopted'、reviewed_at=created_at；其余保持
    pending。ADD COLUMN 的 DEFAULT 'pending' 保证新库/存量行都有初值。
    幂等：ADD 前先探列；回填 UPDATE 带 review_status='pending' 条件，改过的行
    （已是 adopted）不再命中，重复执行不改变数值。
    """
    cols = _columns("test_case")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "review_status" not in cols:
            conn.execute(text(
                "ALTER TABLE test_case ADD COLUMN review_status VARCHAR(16) "
                "NOT NULL DEFAULT 'pending'"
            ))
        if "reviewed_at" not in cols:
            conn.execute(text("ALTER TABLE test_case ADD COLUMN reviewed_at DATETIME NULL"))
        if "exec_kind" not in cols:
            # 自动化执行类型 gui/api/cli；老行缺省 gui（下发时回落到 GUI 用例）。
            conn.execute(text(
                "ALTER TABLE test_case ADD COLUMN exec_kind VARCHAR(8) "
                "NOT NULL DEFAULT 'gui'"
            ))
        if "kind_reason" not in cols:
            conn.execute(text("ALTER TABLE test_case ADD COLUMN kind_reason TEXT NULL"))
        if "script" not in cols:
            conn.execute(text("ALTER TABLE test_case ADD COLUMN script TEXT NULL"))
        if "last_gen_error" not in cols:
            # 上次「重生 script」失败原因（成功清空），供事后回看逐条修复。
            conn.execute(text("ALTER TABLE test_case ADD COLUMN last_gen_error TEXT NULL"))
        if "page" not in cols:
            # 关联的选择器页面（逗号分隔多页），供生成收窄 key + 用例库按页维护。
            conn.execute(text("ALTER TABLE test_case ADD COLUMN page VARCHAR(255) NULL"))
        if "is_regression" not in cols:
            # 是否纳入回归用例库（按页面勾选直接执行，不依赖任务/采纳）。
            conn.execute(text("ALTER TABLE test_case ADD COLUMN is_regression TINYINT(1) NOT NULL DEFAULT 0"))
        # 回填：仅把仍为 pending 且 adopted=1 的老行标记为已采纳（幂等）。
        conn.execute(text(
            "UPDATE test_case SET review_status='adopted', reviewed_at=created_at "
            "WHERE adopted=1 AND review_status='pending'"
        ))
    # 回归筛选高频列索引（在事务块外单独建，避免嵌套 engine.begin 死锁；_ensure_index 幂等）。
    _ensure_index("test_case", "idx_testcase_regression", "project_id, is_regression")


def migrate_task_status() -> None:
    """任务状态枚举改版：doing/done → testing/online 语义映射。

    旧枚举 pending/doing/done → 新枚举 pending/testing/ready_online/blocked/online/closed。
    映射：doing→testing、done→online、pending 不变。
    注意：closed 现在是**独立状态**（已关闭：不再跟进/取消/合并），不再归并到 online。
    - MySQL：ENUM 列须先放宽定义（含新旧全部值）再 UPDATE，最后收紧为新定义。
    - SQLite：status 实际存为 TEXT，直接 UPDATE 即可。
    幂等：无旧值时 UPDATE 影响 0 行；重复执行安全。
    """
    if not _columns("task"):
        return  # 表尚未建
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "mysql":
            # 放宽为新旧并集，避免 UPDATE 时旧值/新值任一不在定义内而报错
            conn.execute(text(
                "ALTER TABLE task MODIFY COLUMN `status` "
                "ENUM('pending','doing','done','closed','testing','ready_online','blocked','online','unassigned','waiting_fix','regressing','at_risk','paused') "
                "NOT NULL DEFAULT 'pending'"
            ))
        conn.execute(text("UPDATE task SET status='testing' WHERE status='doing'"))
        conn.execute(text("UPDATE task SET status='online'  WHERE status='done'"))
        if dialect == "mysql":
            # 收紧为最终新定义（含 closed 独立态）
            conn.execute(text(
                "ALTER TABLE task MODIFY COLUMN `status` "
                "ENUM('pending','testing','ready_online','blocked','online','closed','unassigned','waiting_fix','regressing','at_risk','paused') "
                "NOT NULL DEFAULT 'pending'"
            ))


def ensure_exec_run_kind() -> None:
    """exec_run.kind/status 的 MySQL 原生 ENUM 放宽到新枚举值(P1 加了 e2e/manual)。

    根因:kind 原为 ENUM('gui','api','cli'),加 e2e/manual 后未同步 MySQL 列定义。
    MySQL 原生 ENUM 遇范围外值**静默存成空串 ''**(不报错)→ runner GET 读回空串,
    `r.kind.value` 抛 'str' object has no attribute 'value' → 整个轮询 500。
    - MySQL:MODIFY 放宽 kind/status 为含新值的定义;并把已被写坏的 '' 行修回默认值。
    - SQLite:非原生 ENUM,存的就是原字符串,无需 DDL;坏行修复同样执行(幂等)。
    """
    if not _columns("exec_run"):
        return  # 表尚未建，交给 create_all
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "mysql":
            conn.execute(text(
                "ALTER TABLE exec_run MODIFY COLUMN `kind` "
                "ENUM('gui','api','cli','e2e','manual') NOT NULL DEFAULT 'gui'"
            ))
            # status 加 blocked(L2:选择器/环境阻塞)。原生 ENUM 遇范围外值静默存 ''(同 kind 的坑),
            # 故上线 L2 前必须放宽此列,否则 runner 回写的 blocked 会被写坏成空串。
            conn.execute(text(
                "ALTER TABLE exec_run MODIFY COLUMN `status` "
                "ENUM('pending','running','passed','failed','blocked') NOT NULL DEFAULT 'pending'"
            ))
        # 修复:此前 e2e/manual 被静默写成 '' 的坏行 → 归回 manual(不可自动化,不误派)。
        # 两方言都执行(幂等:无坏行则 0 行受影响)。
        conn.execute(text("UPDATE exec_run SET kind='manual' WHERE kind='' OR kind IS NULL"))


def ensure_exec_run_report_columns() -> None:
    """exec_run 补列 batch_id / report / fail_kind(执行结果批次汇总 + 逐步截图报告 + L2 失败分类)。

    batch_id：一次 enqueue 生成一个,该批所有 run 共享,供结果页按批分组现算汇总(老行 NULL=未分批)。
    report：runner 回写的逐步执行报告 JSON(每步 action/desc/ok/截图 URL + 结论),截图本身走 uploads/。
    fail_kind(L2)：selector=选择器/环境阻塞(不计功能失败率)/business=功能失败;老行 NULL(旧数据不分类)。
    幂等：ADD 前先探列;索引单独幂等建。
    """
    cols = _columns("exec_run")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "batch_id" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN batch_id VARCHAR(32) NULL"))
        if "report" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN report TEXT NULL"))
        if "fail_kind" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN fail_kind VARCHAR(16) NULL"))
    _ensure_index("exec_run", "idx_execrun_batch", "batch_id")


def ensure_exec_run_release_column() -> None:
    """exec_run 补列 release_id(发版实体关联,老行 NULL=未关联走时间窗口径)。

    两方言通用 ADD COLUMN;不补 FK(MySQL 老库在线加 FK 有锁表风险,应用层已校验存在性,
    新库由 create_all/schema.sql 建全约束)。幂等:ADD 前先探列。
    """
    cols = _columns("exec_run")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "release_id" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN release_id BIGINT NULL"))
    _ensure_index("exec_run", "idx_execrun_release", "release_id")


def ensure_exec_run_retry_columns() -> None:
    """exec_run 补列 retry_of / attempt / flaky(失败自动重试链 + flaky 标记)。

    retry_of 纯 int 软指(不建自引用 FK);attempt 缺省 1(存量行都是首试);
    flaky 缺省 0。两方言通用 ADD COLUMN,幂等:ADD 前先探列。
    """
    cols = _columns("exec_run")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "retry_of" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN retry_of BIGINT NULL"))
        if "attempt" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN attempt INT NOT NULL DEFAULT 1"))
        if "flaky" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN flaky TINYINT(1) NOT NULL DEFAULT 0"
                              if engine.dialect.name == "mysql" else
                              "ALTER TABLE exec_run ADD COLUMN flaky BOOLEAN NOT NULL DEFAULT 0"))
        if "triage_kind" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN triage_kind VARCHAR(16) NULL"))
        if "triage" not in cols:
            conn.execute(text("ALTER TABLE exec_run ADD COLUMN triage TEXT NULL"))
    _ensure_index("exec_run", "idx_execrun_retryof", "retry_of")


def ensure_testcase_requirement_column() -> None:
    """test_case 补列 requirement_id(需求追溯软链;老行 NULL=未挂需求)。

    两方言通用 ADD COLUMN;不在线加 FK(同 release_id 取舍)。幂等:ADD 前先探列。
    """
    cols = _columns("test_case")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "requirement_id" not in cols:
            conn.execute(text("ALTER TABLE test_case ADD COLUMN requirement_id BIGINT NULL"))
    _ensure_index("test_case", "idx_testcase_requirement", "requirement_id")


def ensure_perf_set_thresholds_column() -> None:
    """perf_report_set 补列 thresholds_json(性能红线;老行 NULL=未设不告警)。幂等。"""
    cols = _columns("perf_report_set")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "thresholds_json" not in cols:
            conn.execute(text("ALTER TABLE perf_report_set ADD COLUMN thresholds_json TEXT NULL"))



def ensure_perf_run_columns() -> None:
    """perf_run 表补列 report_set_id / prompt / signal_seq（如缺失）。

    report_set_id：报告集拆分功能；prompt/signal_seq：交互采集的平台控制功能。
    老库启动时补上。两方言通用 ADD COLUMN，幂等：ADD 前先探列。
    """
    cols = _columns("perf_run")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "report_set_id" not in cols:
            conn.execute(text("ALTER TABLE perf_run ADD COLUMN report_set_id BIGINT NULL"))
        if "prompt" not in cols:
            conn.execute(text("ALTER TABLE perf_run ADD COLUMN prompt TEXT NULL"))
        if "signal_seq" not in cols:
            conn.execute(text("ALTER TABLE perf_run ADD COLUMN signal_seq INT NOT NULL DEFAULT 0"))


def ensure_issue_columns() -> None:
    """remaining_issue 表补列 task_id / checklist_item_id / exec_run_id / eval_run_id（如缺失），并放宽 report_id 可空。

    放宽 report_id：SQLite 列约束宽松，NOT NULL 不阻塞新路径的 NULL 插入无需 DDL；
    MySQL 需 MODIFY COLUMN 去掉 NOT NULL。加列/放宽都幂等：ADD 前探列，MODIFY 重复执行安全。
    """
    cols = _columns("remaining_issue")
    if not cols:
        return  # 表尚未建，交给 create_all
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if "task_id" not in cols:
            conn.execute(text("ALTER TABLE remaining_issue ADD COLUMN task_id BIGINT NULL"))
        if "checklist_item_id" not in cols:
            conn.execute(text("ALTER TABLE remaining_issue ADD COLUMN checklist_item_id BIGINT NULL"))
        if "exec_run_id" not in cols:
            # 自动建缺陷草稿的来源执行追溯列(不在线加 FK,同 release_id 的取舍)
            conn.execute(text("ALTER TABLE remaining_issue ADD COLUMN exec_run_id BIGINT NULL"))
        if "eval_run_id" not in cols:
            # AI 测评一条龙 fail/abnormal 自动建草稿的来源追溯列(同 exec_run_id,不在线加 FK)
            conn.execute(text("ALTER TABLE remaining_issue ADD COLUMN eval_run_id BIGINT NULL"))
        if dialect == "mysql":
            # report_id 放宽为可空。MySQL 不允许直接 MODIFY 被 FK 引用的列（errno 1832
            # "Cannot change column ... used in a foreign key constraint"），需先 drop 该 FK
            # → MODIFY → 重建 FK。FK 名不硬编码：用 inspector 按 constrained_columns 查其真实名
            # （老库多为自动命名 remaining_issue_ibfk_1）。幂等：report_id 已可空则整段跳过；
            # 重建统一命名为 fk_issue_report（与 schema.sql 对齐），后续 startup 再跑时因已可空跳过。
            insp = inspect(engine)
            rid = next((c for c in insp.get_columns("remaining_issue")
                        if c["name"] == "report_id"), None)
            if rid is not None and rid["nullable"] is False:
                fk_name = next(
                    (fk["name"] for fk in insp.get_foreign_keys("remaining_issue")
                     if fk.get("constrained_columns") == ["report_id"] and fk.get("name")),
                    None,
                )
                if fk_name:
                    conn.execute(text(f"ALTER TABLE remaining_issue DROP FOREIGN KEY `{fk_name}`"))
                conn.execute(text("ALTER TABLE remaining_issue MODIFY COLUMN `report_id` BIGINT NULL"))
                if fk_name:
                    conn.execute(text(
                        "ALTER TABLE remaining_issue ADD CONSTRAINT `fk_issue_report` "
                        "FOREIGN KEY (`report_id`) REFERENCES `daily_report`(`id`) ON DELETE CASCADE"
                    ))


def ensure_project_columns() -> None:
    """project 表补列 platform_type / geelib_sub_id（如缺失）。

    platform_type：pc/app，控制发版页子产品枚举与渠道列；NULL=未分类。
    geelib_sub_id：极库云项目 ID，缺陷上报映射用；NULL=未映射(回退 GEELIB_SUB_MAP)。
    """
    cols = _columns("project")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "platform_type" not in cols:
            conn.execute(text("ALTER TABLE project ADD COLUMN platform_type VARCHAR(16) NULL"))
        if "geelib_sub_id" not in cols:
            conn.execute(text("ALTER TABLE project ADD COLUMN geelib_sub_id BIGINT NULL"))


def ensure_release_columns() -> None:
    """release_record 表补列 sub_product / channel（如缺失）。

    sub_product：按项目平台类型分两套固定枚举，老库补列后老记录 NULL=未指定。
    channel：仅 APP 端项目用，多渠道逗号分隔存储(MySQL5.6 无 JSON)。
    """
    cols = _columns("release_record")
    if not cols:
        return  # 表尚未建，交给 create_all
    with engine.begin() as conn:
        if "sub_product" not in cols:
            conn.execute(text("ALTER TABLE release_record ADD COLUMN sub_product VARCHAR(32) NULL"))
        if "channel" not in cols:
            conn.execute(text("ALTER TABLE release_record ADD COLUMN channel VARCHAR(255) NULL"))


def ensure_ai_provider_columns() -> None:
    """ai_task / test_case 补列 provider（生成引擎：claude/deepseek/...）。

    老库补列后存量行默认 'claude'（历史用例都由 claude 生成，语义正确）。
    DEFAULT 'claude' 保证新库/存量行都有初值；索引便于战绩墙按引擎分组聚合。
    """
    at_cols = _columns("ai_task")
    if at_cols and "provider" not in at_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE ai_task ADD COLUMN provider VARCHAR(16) NOT NULL DEFAULT 'claude'"
            ))
        _ensure_index("ai_task", "idx_aitask_provider", "provider")
    tc_cols = _columns("test_case")
    if tc_cols and "provider" not in tc_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE test_case ADD COLUMN provider VARCHAR(16) NOT NULL DEFAULT 'claude'"
            ))
        _ensure_index("test_case", "idx_testcase_provider", "provider")


def ensure_selector_change_status_column() -> None:
    """Independent management status; legacy records remain unmarked."""
    cols = _columns("selector_key")
    if cols and "change_status" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE selector_key ADD COLUMN change_status VARCHAR(16) NOT NULL DEFAULT ''"))


    for column, length in (("screenshot_path", 512), ("screenshot_source", 16)):
        if cols and column not in cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE selector_key ADD COLUMN {column} VARCHAR({length}) NOT NULL DEFAULT ''"))


def ensure_selector_page_column() -> None:
    """selector_key 表补列 page（页面分组维度，纯组织用，不参与定位）。

    老库补列后存量行 page=''（未分类）；新库由 ensure_selector_tables 依模型建表即含 page。
    幂等：ADD 前先探列。
    """
    cols = _columns("selector_key")
    if not cols:
        return  # 表尚未建，交给 ensure_selector_tables
    if "page" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE selector_key ADD COLUMN page VARCHAR(64) NOT NULL DEFAULT ''"))


def ensure_selector_scan_column() -> None:
    """selector_scope 表补列 scan_branch（主动探测:本地脚本按此分支拉代码扫 testid）。

    老库补列后存量行 scan_branch=''（未配置）；新库由 ensure_selector_tables 依模型建表即含。
    幂等：ADD 前先探列。
    """
    cols = _columns("selector_scope")
    if not cols:
        return  # 表尚未建，交给 ensure_selector_tables
    if "scan_branch" not in cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE selector_scope ADD COLUMN scan_branch VARCHAR(128) NOT NULL DEFAULT ''"
            ))


def ensure_selector_frame_width() -> None:
    """selector_key.frame 列宽放宽到 2048（容纳深层 frame 的 URL 路径）。

    老库 frame 原为 VARCHAR(8)（仅存 shell/vm/auto）。MySQL 需 MODIFY 放宽；SQLite 声明长度
    不强制、写入不截断，无需 DDL（仅 MySQL 执行）。幂等：重复 MODIFY 安全。
    """
    if not _columns("selector_key"):
        return  # 表尚未建
    if engine.dialect.name == "mysql":
        frame = next(c for c in inspect(engine).get_columns("selector_key") if c["name"] == "frame")
        if (getattr(frame["type"], "length", 0) or 0) < 2048:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE selector_key MODIFY COLUMN `frame` VARCHAR(2048) NOT NULL DEFAULT 'auto'"))


def ensure_probe_screenshot_column() -> None:
    """probe_request 补列 screenshot_path（探测整页截图的相对路径，存 uploads/ 下）。

    截图走独立文件通道（不进 result TEXT，MySQL 5.6 TEXT 上限 64KB 会截断 base64）。
    幂等：ADD 前先探列。
    """
    cols = _columns("probe_request")
    if not cols:
        return  # 表尚未建
    if "screenshot_path" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE probe_request ADD COLUMN screenshot_path VARCHAR(255) NULL"))


def ensure_probe_result_longtext() -> None:
    """probe_request.result 放宽 TEXT→LONGTEXT。

    真实复杂页面(如 namiclaw 业务 iframe)单帧可交互元素达数百个，探测结果 JSON
    (groups×elements×candidates)常 200KB+，超 MySQL TEXT 的 64KB 上限会截断成坏 JSON，
    前端解析失败→空白。SQLite TEXT 无长度限制，仅 MySQL 需 MODIFY。幂等：重复 MODIFY 安全。
    """
    cols = _columns("probe_request")
    if not cols or "result" not in cols:
        return  # 表尚未建
    if engine.dialect.name == "mysql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE probe_request MODIFY COLUMN `result` LONGTEXT NULL"))


def ensure_selector_tables(engine=None) -> None:
    """建 selector_key / selector_scope(幂等)。

    create_all 已能建新表；此处显式 CREATE(checkfirst) 保证老库无需依赖模型 import
    时机也能补出这两张表。engine 缺省用模块级 engine（与其它 ensure_* 一致），
    显式传入便于脚本/冒烟测试复用。
    """
    from app.db.session import engine as _default_engine
    from app.models.selector import SelectorKey, SelectorScope, ProbeRequest
    eng = engine if engine is not None else _default_engine
    SelectorKey.__table__.create(bind=eng, checkfirst=True)
    SelectorScope.__table__.create(bind=eng, checkfirst=True)
    ProbeRequest.__table__.create(bind=eng, checkfirst=True)


def ensure_record_session_table(engine=None) -> None:
    """建 record_session 表(幂等)。create_all 已能建;此处显式 CREATE(checkfirst)保证
    老库无需依赖模型 import 时机也能补出该表(与 ensure_selector_tables 一致)。"""
    from app.db.session import engine as _default_engine
    from app.models.record_session import RecordSession
    eng = engine if engine is not None else _default_engine
    RecordSession.__table__.create(bind=eng, checkfirst=True)


def ensure_api_env_table(engine=None) -> None:
    """建 api_env 表(幂等)。create_all 已能建;此处显式 CREATE(checkfirst)保证
    老库无需依赖模型 import 时机也能补出该表(与 ensure_selector_tables 一致)。"""
    from app.db.session import engine as _default_engine
    from app.models.api_env import ApiEnv
    eng = engine if engine is not None else _default_engine
    ApiEnv.__table__.create(bind=eng, checkfirst=True)


def ensure_test_case_link_table(engine=None) -> None:
    """建 test_case_link 表(幂等)。create_all 已能建;此处显式 CREATE(checkfirst)
    保证老库也能补出该表(用例↔用例前置关联)。
    """
    from app.db.session import engine as _default_engine
    from app.models.test_case_link import TestCaseLink
    eng = engine if engine is not None else _default_engine
    TestCaseLink.__table__.create(bind=eng, checkfirst=True)


def ensure_fail_cluster_table(engine=None) -> None:
    """建 fail_cluster 表(幂等)。老库无需依赖模型 import 时机即可补出。"""
    from app.db.session import engine as _default_engine
    from app.models.fail_cluster import FailCluster
    eng = engine if engine is not None else _default_engine
    FailCluster.__table__.create(bind=eng, checkfirst=True)


def ensure_rts_recommendation_table(engine=None) -> None:
    """建 rts_recommendation 表(幂等)。"""
    from app.db.session import engine as _default_engine
    from app.models.rts import RtsRecommendation
    eng = engine if engine is not None else _default_engine
    RtsRecommendation.__table__.create(bind=eng, checkfirst=True)


def ensure_eval_run_history_table(engine=None) -> None:
    """建 eval_run_history 表(幂等):测评 run 重跑前的结果快照,保留历次执行。"""
    from app.db.session import engine as _default_engine
    from app.models.ai_eval import EvalRunHistory
    eng = engine if engine is not None else _default_engine
    EvalRunHistory.__table__.create(bind=eng, checkfirst=True)
    from sqlalchemy import inspect, text
    if "raw_message" not in {c["name"] for c in inspect(eng).get_columns("eval_run_history")}:
        column_type = "LONGTEXT" if eng.dialect.name == "mysql" else "TEXT"
        with eng.begin() as conn:
            conn.execute(text(f"ALTER TABLE eval_run_history ADD COLUMN raw_message {column_type} NULL"))
    from app.models.ai_eval import EvalJudgment, EvalJudgmentReview, EvalExperiment, EvalArtifact
    EvalJudgment.__table__.create(bind=eng, checkfirst=True)
    EvalJudgmentReview.__table__.create(bind=eng, checkfirst=True)
    EvalExperiment.__table__.create(bind=eng, checkfirst=True)
    EvalArtifact.__table__.create(bind=eng, checkfirst=True)
    if "verification_rules" not in {c["name"] for c in inspect(eng).get_columns("eval_query")}:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE eval_query ADD COLUMN verification_rules TEXT NULL"))
    if eng.dialect.name == "mysql":
        for table, name in (("eval_run", "payload"), ("eval_query", "verification_rules")):
            column = next(c for c in inspect(eng).get_columns(table) if c["name"] == name)
            if "LONGTEXT" not in str(column["type"]).upper():
                with eng.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} MODIFY COLUMN {name} LONGTEXT NULL"))
    if "judgment_id" not in {c["name"] for c in inspect(eng).get_columns("eval_run")}:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN judgment_id INTEGER NULL"))


def ensure_eval_task_status_enum() -> None:
    """eval_task.status 放宽 ENUM 含 stopped/archived,并把已被写坏的 '' 行修回。

    根因(同 exec_run kind 的坑):status 原 ENUM 只含建表时的值(draft/running/done),
    后加 stopped/archived 未同步 MySQL 列定义。MySQL 原生 ENUM 遇范围外值**静默存 ''**——
    停止任务(status=stopped)被写成空串 → 列表状态列渲染成空方框(el-tag 空内容)。
    - MySQL:MODIFY 放宽为含全部 5 值;- SQLite:非原生 ENUM 无需 DDL,坏行修复同样执行(幂等)。
    坏行归回 stopped:'' 只可能来自后加的 stopped/archived,archived 无操作路径,故几乎必为 stopped。
    """
    if not _columns("eval_task"):
        return  # 表尚未建,交给 create_all
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "mysql":
            conn.execute(text(
                "ALTER TABLE eval_task MODIFY COLUMN `status` "
                "ENUM('draft','running','done','stopped','archived') NOT NULL DEFAULT 'draft'"
            ))
        conn.execute(text("UPDATE eval_task SET status='stopped' WHERE status='' OR status IS NULL"))


def ensure_eval_run_status_enum() -> None:
    """eval_run.status 放宽 ENUM 含 judging/judged/cancelled,并把已被写坏的 '' 行修回。

    同 eval_task 的坑:原 ENUM 只含建表时的值,后加的 cancelled(停止任务收口)等未同步 MySQL 列定义,
    被静默截成 '' → 详情页「执行」列渲染成空方框。
    - MySQL:MODIFY 放宽为含全部 7 值;- SQLite:非原生 ENUM 无需 DDL,坏行修复同样执行(幂等)。
    坏行按 verdict 精细修:判过(有 verdict)→judged;其余→cancelled(停止收口最常见来源)。
    """
    if not _columns("eval_run"):
        return  # 表尚未建,交给 create_all
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "mysql":
            conn.execute(text(
                "ALTER TABLE eval_run MODIFY COLUMN `status` "
                "ENUM('pending','running','done','judging','judged','failed','cancelled') "
                "NOT NULL DEFAULT 'pending'"
            ))
        conn.execute(text("UPDATE eval_run SET status='judged' "
                          "WHERE (status='' OR status IS NULL) AND verdict IN ('pass','fail','error')"))
        conn.execute(text("UPDATE eval_run SET status='cancelled' WHERE status='' OR status IS NULL"))


def ensure_eval_query_dimension() -> None:
    """eval_query 补 dimension 列(对话测评题主考维度)。老库已建表故走 ALTER;新库 create_all 已含,探到即跳过(幂等)。"""
    if not _columns("eval_query"):
        return  # 表还没建(全新库 create_all 尚未跑到)——create_all 会带上该列,无需 ALTER
    if "dimension" not in _columns("eval_query"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_query ADD COLUMN dimension VARCHAR(16) NULL"))


def ensure_eval_run_target_engine() -> None:
    """eval_run 补 target_engine 列(被测引擎)。老库已建表走 ALTER;新库 create_all 已含,幂等跳过。"""
    if not _columns("eval_run"):
        return
    if "target_engine" not in _columns("eval_run"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN target_engine VARCHAR(32) NULL"))


def ensure_eval_task_target_engines() -> None:
    """eval_task 补 target_engines 列(任务级勾选的被测产品 JSON 数组)。老库 ALTER;新库 create_all 已含,幂等跳过。"""
    if not _columns("eval_task"):
        return
    if "target_engines" not in _columns("eval_task"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN target_engines TEXT NULL"))


def ensure_runner_device_eval_engine() -> None:
    """runner_device 补 eval_engine 列(该机支持哪个被测引擎)。NULL=兼容老机视作 namiwork。"""
    if not _columns("runner_device"):
        return
    if "eval_engine" not in _columns("runner_device"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE runner_device ADD COLUMN eval_engine VARCHAR(32) NULL"))
    _ensure_index("runner_device", "idx_runnerdev_eval_engine", "eval_engine")


def ensure_eval_run_payload() -> None:
    """eval_run 补 payload 列(下发时的题面快照 JSON)。老库已建表走 ALTER;新库 create_all 已含,幂等跳过。"""
    if not _columns("eval_run"):
        return
    if "payload" not in _columns("eval_run"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN payload TEXT NULL"))


def ensure_eval_run_target_device() -> None:
    """eval_run 补 target_device 列(目标设备 vm_id)。老库已建表走 ALTER;新库 create_all 已含,幂等跳过。"""
    if not _columns("eval_run"):
        return
    if "target_device" not in _columns("eval_run"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN target_device VARCHAR(64) NULL"))


def ensure_run_tracking_columns() -> None:
    for table, fields in {
        "exec_run": {"auto_reassign": "BOOLEAN NOT NULL DEFAULT 0",
                     "runner_device_id": "INTEGER NULL", "started_at": "DATETIME NULL",
                     "heartbeat_at": "DATETIME NULL", "finished_at": "DATETIME NULL"},
        "eval_run": {"runner_device_id": "INTEGER NULL", "finished_at": "DATETIME NULL"},
    }.items():
        cols = _columns(table)
        if not cols:
            continue
        for name, ddl in fields.items():
            if name not in cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def ensure_eval_run_scheduling_columns() -> None:
    cols = _columns("eval_run")
    if not cols:
        return
    for name, ddl in {
        "eligible_runners": "TEXT NULL", "started_at": "DATETIME NULL",
        "heartbeat_at": "DATETIME NULL", "claim_token": "VARCHAR(64) NULL",
    }.items():
        if name not in cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE eval_run ADD COLUMN {name} {ddl}"))


def ensure_eval_run_raw_message_column() -> None:
    """eval_run 补 raw_message 列(WorkBuddy「复制 message」原始结构化 JSON)。老库 ALTER;新库 create_all 已含。"""
    if not _columns("eval_run"):
        return
    if "raw_message" not in _columns("eval_run"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN raw_message TEXT NULL"))


def ensure_eval_task_tables() -> None:
    """建 eval_task 表(幂等) + eval_run 补 eval_task_id 列(测评任务子分类)。

    新库 create_all 自带;老库这里显式补表/补列(与 ensure_selector_tables 同款套路)。
    eval_task_id 不加 FK(老库 ALTER 加 FK 在 MySQL 上易因既有数据/引擎设置失败,查询按 id 关联即可)。
    """
    from app.models.ai_eval import EvalTask, EvalBatchSummary, EvalSummaryCheckpoint
    EvalTask.__table__.create(bind=engine, checkfirst=True)
    EvalBatchSummary.__table__.create(bind=engine, checkfirst=True)
    EvalSummaryCheckpoint.__table__.create(bind=engine, checkfirst=True)
    if "summary_progress" not in _columns("eval_batch_summary"):
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_batch_summary ADD COLUMN summary_progress TEXT NULL"))
    cols = _columns("eval_run")
    if cols and "eval_task_id" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN eval_task_id BIGINT NULL"))
        _ensure_index("eval_run", "idx_evalrun_task", "eval_task_id")
    # eval_task 补 dialog_options 列(最近一次执行的对话选项快照;建表早于该字段的老库走 ALTER)
    tcols = _columns("eval_task")
    if tcols and "dialog_options" not in tcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN dialog_options TEXT NULL"))
    # eval_task 补定时执行四列(CI 回归守卫)
    if tcols and "schedule_cron" not in tcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN schedule_cron VARCHAR(64) NULL"))
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN schedule_enabled TINYINT NOT NULL DEFAULT 0"))
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN schedule_runner VARCHAR(64) NULL"))
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN last_auto_run_at DATETIME NULL"))
    # eval_run 补 score 列(判定引擎 1-5 总体评分;NULL=未评/老数据)
    rcols = _columns("eval_run")
    if rcols and "score" not in rcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN score INT NULL"))
    # eval_run 补人工复核两列(失败收敛标注:误报/漏报/认可 + 说明)
    if rcols and "review_mark" not in rcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN review_mark VARCHAR(16) NULL"))
            conn.execute(text("ALTER TABLE eval_run ADD COLUMN review_note TEXT NULL"))
    # eval_task 补一条龙三列(auto_pipeline 开关 + pipeline_status 门闩 + pipeline_at)
    if tcols and "auto_pipeline" not in tcols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN auto_pipeline TINYINT NOT NULL DEFAULT 0"))
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN pipeline_status VARCHAR(16) NULL"))
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN pipeline_at DATETIME NULL"))
    # eval_task 补综合评价在线短链码(对外匿名访问 /r/<code>;一条龙推推推链)。
    # 重读列(上面可能刚补过 auto_pipeline 那批,但 share_code 是后加的独立列)。
    tcols2 = _columns("eval_task")
    if tcols2 and "summary_share_code" not in tcols2:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE eval_task ADD COLUMN summary_share_code VARCHAR(16) NULL"))
        _ensure_index("eval_task", "uq_evaltask_share_code", "summary_share_code")


def ensure_platform_columns() -> None:
    """selector_key / test_case / runner_device 三表补 platform 列（APP 端支持）。

    platform 值域：web(PC端) / android / ios。默认 web 保证所有存量数据语义不变。
    新表由 create_all 自带，老库在此补列（幂等：ADD 前先探列）。
    同步建索引 idx_selkey_platform / idx_testcase_platform / idx_runnerdev_platform
    便于按平台筛选选择器、用例、设备。
    """
    for table, additions in {
        "exec_run": {"native_mobile": "BOOLEAN NOT NULL DEFAULT 0"},
        "test_plan": {"mobile_targets": "TEXT", "mobile_builds": "TEXT"},
        "test_case": {"mobile_scenario": "VARCHAR(24)", "mobile_case_hash": "VARCHAR(64)"},
        "runner_device": {"mobile_device_id": "VARCHAR(64)", "mobile_presence": "TEXT", "mobile_seen_at": "DATETIME"},
    }.items():
        columns = _columns(table)
        with engine.begin() as conn:
            for field, sql_type in additions.items():
                if columns and field not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {field} {sql_type}"))
            if table == "runner_device" and columns:
                inspector = inspect(conn)
                constraints = inspector.get_unique_constraints(table) + inspector.get_indexes(table)
                if not any(item.get("column_names") == ["mobile_device_id"] and item.get("unique", True) for item in constraints):
                    conn.execute(text("CREATE UNIQUE INDEX uq_mobile_device_id ON runner_device (mobile_device_id)"))
    sk_cols = _columns("selector_key")
    if sk_cols and "platform" not in sk_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE selector_key ADD COLUMN platform VARCHAR(16) NOT NULL DEFAULT 'web'"
            ))
        _ensure_index("selector_key", "idx_selkey_platform", "platform")

    tc_cols = _columns("test_case")
    if tc_cols and "platform" not in tc_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE test_case ADD COLUMN platform VARCHAR(16) NOT NULL DEFAULT 'web'"
            ))
        _ensure_index("test_case", "idx_testcase_platform", "platform")

    rd_cols = _columns("runner_device")
    if rd_cols and "platform" not in rd_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE runner_device ADD COLUMN platform VARCHAR(16) NOT NULL DEFAULT 'web'"
            ))
        _ensure_index("runner_device", "idx_runnerdev_platform", "platform")


def ensure_module_entry_table(engine=None) -> None:
    """建 module_entry 表(幂等)。create_all 已能建新表；此处显式 CREATE(checkfirst)
    保证老库无需依赖模型 import 时机也能补出该表(与 ensure_selector_tables/
    ensure_api_env_table 一致)。表含 (project_id, sub_product, page) 唯一约束与
    scope 索引，DDL 由模型元数据按方言生成(SQLite/MySQL 通用)。"""
    from app.db.session import engine as _default_engine
    from app.models.module_entry import ModuleEntry
    eng = engine if engine is not None else _default_engine
    ModuleEntry.__table__.create(bind=eng, checkfirst=True)


def ensure_runner_device_capabilities() -> None:
    """runner_device 补 capabilities 列(设备能力标识：func=功能测试 / eval=对话测评）。

    【已弃用】改为运行时感知(见 ensure_runner_device_runner_kind)后不再据此判断,但保留本迁移
    幂等建列以兼容:①上个版本已建此列的生产库;②新库 create_all 仍带该列(model 保留定义)。
    列存在无害(死列),不删以避免删列迁移风险。DEFAULT 'func,eval' 保持存量行有值。
    """
    rd_cols = _columns("runner_device")
    if rd_cols and "capabilities" not in rd_cols:
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE runner_device ADD COLUMN capabilities VARCHAR(64) "
                "NOT NULL DEFAULT 'func,eval'"
            ))


def ensure_runner_device_runner_kind() -> None:
    """runner_device 补 last_exec_at / last_eval_at 两列(运行时 runner 类型感知)。

    功能 runner 轮询 exec-queue 刷 last_exec_at、测评 runner 轮询 eval-queue 刷 last_eval_at;
    「当前在跑哪类」据这两个时间戳是否在在线窗口内判断,看板/派单/拦截皆用。两方言通用 ADD COLUMN,
    幂等(ADD 前先探列)。NULL 缺省 = 从未以该类 runner 拉取过。新库由 create_all 自带此二列。
    """
    rd_cols = _columns("runner_device")
    if not rd_cols:
        return  # 表尚未建,交给 create_all
    with engine.begin() as conn:
        if "last_exec_at" not in rd_cols:
            conn.execute(text("ALTER TABLE runner_device ADD COLUMN last_exec_at DATETIME NULL"))
        if "last_eval_at" not in rd_cols:
            conn.execute(text("ALTER TABLE runner_device ADD COLUMN last_eval_at DATETIME NULL"))
