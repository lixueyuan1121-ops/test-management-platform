from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import PurePath
from typing import Literal
from urllib.parse import unquote

from pydantic import BaseModel, Field, field_validator

from app.core.enums import TaskPriority, TaskStatus


MAX_FEATURE_HTML_MIB = 30
MAX_FEATURE_HTML = MAX_FEATURE_HTML_MIB * 1024 * 1024


MAX_REQUIREMENT_BYTES = 30 * 1024 * 1024
REQUIREMENT_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".rtf",
    ".md", ".txt", ".html", ".htm", ".png", ".jpg", ".jpeg", ".webp",
}


class RequirementFileUpload(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    content_base64: str

    @field_validator('name')
    @classmethod
    def document_filename(cls, value):
        if (PurePath(value).suffix.lower() not in REQUIREMENT_EXTENSIONS or
                any(not c.isprintable() or c in '/\\:*?"<>|' for c in value)):
            raise ValueError('需求文档的文件名或格式不支持')
        return value


class _DocumentCheck(HTMLParser):
    found = False

    def handle_starttag(self, tag, attrs):
        if tag in ('html', 'body', 'main', 'article'):
            self.found = True


class _EmbeddedImageCheck(HTMLParser):
    """Collect image sources so reports remain usable as standalone HTML files."""

    def __init__(self):
        super().__init__()
        self.images: list[str | None] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != 'img':
            return
        attributes = {key.lower(): value for key, value in attrs}
        self.images.append(attributes.get('src'))


def _image_embedding_error(value: str) -> str | None:
    """Return a human-readable reason when an image is not embedded in the HTML."""
    if not value:
        return '缺少 src 属性'
    src = value.strip()
    if not src:
        return 'src 为空'
    # A report is copied as one file.  Only base64 image data keeps that promise;
    # local files, file:// URLs and remote URLs would break when it is moved.
    lowered = src.lower()
    if not lowered.startswith('data:image/'):
        return f'src 不是内嵌图片：{src}'
    header, separator, payload = src.partition(',')
    if not separator or ';base64' not in header.lower() or not payload.strip():
        return f'src 不是 base64 内嵌图片：{src}'
    # Reject an encoded local/reference URL hidden in a data URI as well.  This
    # also gives a useful message for malformed values without decoding the image.
    if unquote(payload).lstrip().startswith(('file:', './', '../', '/', '\\')):
        return f'src 包含本地路径：{src}'
    return None


class FeatureHtmlUpload(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=MAX_FEATURE_HTML)

    @field_validator('name')
    @classmethod
    def html_filename(cls, value):
        if (not value.lower().endswith(('.html', '.htm'))
                or any(ord(c) < 32 or c in '/\\:*?"<>|' for c in value)):
            raise ValueError('请选择本地 .html 或 .htm 文件')
        return value

    @field_validator('content')
    @classmethod
    def html_document(cls, value):
        if len(value.encode('utf-8')) > MAX_FEATURE_HTML or '\0' in value:
            raise ValueError(f'功能说明须为 {MAX_FEATURE_HTML_MIB} MiB 以内的 UTF-8 HTML 文件')
        parser = _DocumentCheck()
        try:
            parser.feed(value)
            parser.close()
        except (AssertionError, ValueError):
            raise ValueError('HTML 文件格式无效') from None
        if not parser.found:
            raise ValueError('文件缺少 HTML 文档正文')
        image_parser = _EmbeddedImageCheck()
        try:
            image_parser.feed(value)
            image_parser.close()
        except (AssertionError, ValueError):
            raise ValueError('HTML 文件格式无效') from None
        image_errors = [
            f'第 {index} 张图片：{reason}'
            for index, src in enumerate(image_parser.images, 1)
            if (reason := _image_embedding_error(src))
        ]
        if image_errors:
            raise ValueError('图片必须以内嵌 data:image/...;base64 形式存在；' + '；'.join(image_errors))
        return value


class TaskLedgerFields(BaseModel):
    feature_description: str | None = Field(default=None, max_length=10000)
    risk_level: Literal['green', 'yellow', 'red'] | None = None
    sub_product: str | None = Field(default=None, max_length=32)
    target_version: str | None = Field(default=None, max_length=64)
    progress_note: str | None = Field(default=None, max_length=10000)
    expected_completion: date | None = None
    next_action: str | None = Field(default=None, max_length=10000)
    action_owner: str | None = Field(default=None, max_length=128)
    feedback_due_at: datetime | None = None
    affects_release: bool | None = None
    conclusion: str | None = Field(default=None, max_length=10000)

    @field_validator('feature_description', 'sub_product', 'target_version', 'progress_note', 'next_action', 'action_owner', 'conclusion', mode='before')
    @classmethod
    def trim_optional_text(cls, value):
        return value.strip() or None if isinstance(value, str) else value


class TaskCreate(TaskLedgerFields):
    requirement_file: RequirementFileUpload | None = None
    feature_html: FeatureHtmlUpload | None = None
    project_id: int
    title: str = Field(min_length=1, max_length=20000)
    description: str | None = None
    module: str | None = None
    requirement_url: str | None = None
    developer: str | None = None
    priority: TaskPriority = TaskPriority.p2
    assigned_to: int | None = Field(default=None, gt=0)
    assigned_to_ids: list[int] | None = Field(default=None, max_length=100)
    assigned_date: date


class TaskUpdate(TaskLedgerFields):
    requirement_file: RequirementFileUpload | None = None
    feature_html: FeatureHtmlUpload | None = None
    title: str | None = Field(default=None, min_length=1, max_length=20000)
    description: str | None = None
    module: str | None = None
    requirement_url: str | None = None
    developer: str | None = None
    priority: TaskPriority | None = None
    assigned_to: int | None = Field(default=None, gt=0)
    assigned_to_ids: list[int] | None = Field(default=None, max_length=100)
    assigned_date: date | None = None
    status: TaskStatus | None = None
    expected_status: TaskStatus | None = None  # 用户打开编辑器/状态菜单时看到的状态
    close_note: str | None = None   # 关闭任务时的备注（通常与 status='closed' 一起提交）


class TaskProductReleaseOut(BaseModel):
    product: str
    release_id: int


class TaskOut(TaskLedgerFields):
    requirement_file_name: str | None = None
    feature_html_name: str | None = None
    id: int
    project_id: int
    assigned_by: int
    assigned_by_name: str
    assigned_to: int | None
    assigned_to_name: str
    assigned_to_ids: list[int] = Field(default_factory=list)
    title: str
    description: str | None = None
    module: str | None = None
    requirement_url: str | None = None
    developer: str | None = None
    priority: str
    assigned_date: date
    status: str
    online_at: datetime | None = None
    closed_at: datetime | None = None
    close_note: str | None = None
    release_record_id: int | None = None
    product_releases: list[TaskProductReleaseOut] = Field(default_factory=list)
    created_at: datetime

    source_group_id: str | None = None
    source_message_id: str | None = None
    is_ingested: bool = False

    class Config:
        from_attributes = True


class TaskIngest(BaseModel):
    """转发机器人提交已收集的提测信息；不接受负责人或工作流状态。"""
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    project_id: int = Field(gt=0)
    source_group_id: Literal['7652669649127481'] = '7652669649127481'
    source_message_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=20000)
    description: str = Field(min_length=1, max_length=20000)
    module: str | None = Field(default=None, max_length=128)
    requirement_url: str | None = Field(default=None, max_length=512)
    developer: str | None = Field(default=None, max_length=64)
    priority: TaskPriority = TaskPriority.p2
    assigned_date: date | None = None
    sub_product: str | None = Field(default=None, max_length=32)
    target_version: str | None = Field(default=None, max_length=64)
    expected_completion: date | None = None

    @field_validator('requirement_url')
    @classmethod
    def validate_requirement_url(cls, value):
        from urllib.parse import urlsplit
        if not value:
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError('需求地址必须为 http/https 链接')
        return value
