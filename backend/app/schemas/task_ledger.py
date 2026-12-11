from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class TaskSelection(BaseModel):
    project_id: int
    task_ids: list[int] = Field(min_length=1, max_length=5000)


class DuplicateTasks(TaskSelection):
    request_id: UUID


class DigestGenerate(TaskSelection):
    report_date: date
    filter_summary: str = Field(default="", max_length=2000)


class DigestSave(DigestGenerate):
    id: int | None = None
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=60000)

    @field_validator("title", "content")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("标题和正文不能为空")
        return value


class TaskReleaseCreate(TaskSelection):
    release_id: int | None = None
    version: str = Field(min_length=1, max_length=64)
    release_date: date
    sub_product: str | None = None
    channel: list[str] | None = None
    content: str = Field(min_length=1, max_length=50000)
    memo: str | None = Field(default=None, max_length=10000)


class AppReleaseSelection(TaskSelection):
    version: str = Field(min_length=1, max_length=64)


class AppProductDraft(BaseModel):
    product: str = Field(min_length=1, max_length=32)
    release_id: int | None = None
    content: str = Field(min_length=1, max_length=50000)
    channel: list[str] = Field(default_factory=list)
    memo: str | None = Field(default=None, max_length=10000)


class AppReleaseSave(AppReleaseSelection):
    release_date: date
    products: list[AppProductDraft] = Field(min_length=1)
    # 包括自动匹配和人工确认的归属；键随原文变动，防止覆盖过期预览。
    assignments: dict[str, list[str]]
