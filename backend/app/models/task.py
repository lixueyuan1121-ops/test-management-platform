from datetime import date, datetime

from sqlalchemy import BigInteger, LargeBinary, String, Text, Date, DateTime, Enum, ForeignKey, Numeric, Boolean, func
from sqlalchemy.dialects.mysql import LONGBLOB, MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import TaskStatus, TaskPriority
from app.db.session import Base


class Task(Base):
    """每日工作任务分配（管理员下发）。P0 建表预留，业务在 P1 使用。"""

    __tablename__ = "task"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"), index=True)
    team_id: Mapped[int | None] = mapped_column(
        ForeignKey("team.id", ondelete="SET NULL"), nullable=True
    )
    assigned_by: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=True, index=True)
    # 机器人提测的来源键；同一来源消息重试只录入一次，人工任务保留 NULL。
    ingest_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    source_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    assignment_revision: Mapped[int] = mapped_column(default=0, server_default="0")
    # 20000 个字符可能超过 MySQL TEXT 的 64 KiB（例如四字节字符）。
    title: Mapped[str] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"))
    description: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    feature_description: Mapped[str | None] = mapped_column(Text)
    feature_html_name: Mapped[str | None] = mapped_column(String(160))
    feature_html_hash: Mapped[str | None] = mapped_column(String(64))
    feature_html: Mapped[bytes | None] = mapped_column(LargeBinary().with_variant(LONGBLOB(), "mysql"), deferred=True)
    module: Mapped[str | None] = mapped_column(String(128), nullable=True)  # 被测项目/模块
    requirement_file_name: Mapped[str | None] = mapped_column(String(160))
    requirement_file: Mapped[bytes | None] = mapped_column(LargeBinary().with_variant(LONGBLOB(), "mysql"), deferred=True)
    requirement_url: Mapped[str | None] = mapped_column(String(512), nullable=True)  # 需求地址
    developer: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 开发
    priority: Mapped[TaskPriority] = mapped_column(
        Enum(TaskPriority, length=8), default=TaskPriority.p2, server_default="p2"
    )
    assigned_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, length=16), default=TaskStatus.pending, server_default="pending"
    )
    # 状态是否已被人工接管：人工（登录用户）改过 status 即置 True，
    # 此后派单同步（agent 的 PATCH）不再覆盖 status，只更新其它元信息。
    status_locked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # 终态时间戳：每次状态「变为」online/closed 时刷新为最新时刻（非首次固定）。
    # 供任务详情显示上线时间，并作为「完成当天」列表带出的依据（见 tasks.list_tasks）。
    online_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 关闭备注：关闭任务时填写的说明，任务详情可见。
    close_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 提测台账扩展：旧任务保留 NULL，不把未评估误判为低风险。
    risk_level: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sub_product: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    progress_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_completion: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    action_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    feedback_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    affects_release: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    conclusion: Mapped[str | None] = mapped_column(Text, nullable=True)
    release_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("release_record.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # Keep the legacy primary assignee; additional assignees live in a join table.
    assignees: Mapped[list["TaskAssignee"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="TaskAssignee.user_id"
    )

    product_releases: Mapped[list["TaskProductRelease"]] = relationship(
        cascade="all, delete-orphan", order_by="TaskProductRelease.product"
    )

    @property
    def assigned_to_ids(self) -> list[int]:
        return list(dict.fromkeys(uid for uid in [self.assigned_to, *(a.user_id for a in self.assignees)] if uid is not None))


class TaskEvent(Base):
    """只在任务创建、负责人或状态变化时追加，时间按 UTC 存储。"""
    __tablename__ = "task_event"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str | None] = mapped_column(String(255))
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str | None] = mapped_column(String(16))
    from_owners: Mapped[str | None] = mapped_column(Text)
    to_owners: Mapped[str | None] = mapped_column(Text)


class TaskProductRelease(Base):
    """同一任务可以分别归档至不同产品，需求数按任务和产品去重。"""
    __tablename__ = "task_product_release"

    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"), primary_key=True)
    product: Mapped[str] = mapped_column(String(32), primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("release_record.id", ondelete="CASCADE"), index=True)


class TaskAssignee(Base):
    __tablename__ = "task_assignee"
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, index=True)


class TaskSourceReceipt(Base):
    """Consumed source keys outlive the ingested or copied task."""
    __tablename__ = "task_source_receipt"

    source_key: Mapped[str] = mapped_column(String(96), primary_key=True)
    copy_source_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
