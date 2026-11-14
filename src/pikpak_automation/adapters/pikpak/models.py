"""PikPak 适配层的数据模型。"""

from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class PikPakModel(BaseModel):
    """适配层模型基类，保留 CLI 返回的未声明字段。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class PikPakFile(PikPakModel):
    """文件或文件夹元数据，兼容 ls 与 get 两种字段命名。"""

    id: str
    name: str
    parent_id: str | None = None
    kind: str | None = Field(
        default=None,
        validation_alias=AliasChoices("kind", "type"),
    )
    size: str | None = None
    mime_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices("mime_type", "mime"),
    )
    file_category: str | None = None
    modified: str | None = None
    created: str | None = None
    hash: str | None = None
    phase: str | None = None
    download_url: str | None = None
    play_url: str | None = None
    play_resolution: str | None = None
    delete_time: str | None = None

    @property
    def is_folder(self) -> bool:
        """是否为文件夹。"""
        return self.kind == "folder"

    @property
    def is_file(self) -> bool:
        """是否为文件。"""
        return self.kind == "file"


class FilePage(PikPakModel):
    """文件列表的一页，回收站列表复用同一结构。"""

    files: list[PikPakFile] = Field(default_factory=list)
    next_page_token: str | None = None


class PikPakTask(PikPakModel):
    """离线下载任务。"""

    id: str
    name: str | None = None
    type: str | None = None
    status: str | None = None
    progress: float | int | str | None = None
    size: str | None = None
    created: str | None = None
    updated: str | None = None
    file_id: str | None = None
    file_name: str | None = None
    file_size: str | None = None
    message: str | None = None
    subtasks: list[dict[str, Any]] = Field(default_factory=list)


class TaskPage(PikPakModel):
    """任务列表的一页。"""

    tasks: list[PikPakTask] = Field(default_factory=list)
    next_page_token: str | None = None


class AccountInfo(PikPakModel):
    """账号状态与容量信息。"""

    logged_in: bool = False
    user_id: str | None = None
    name: str | None = None
    email: str | None = None
    status: str | None = None
    created: str | None = None
    vip: Any = None
    storage: Any = None
    additional_quotas: Any = None


class UploadResult(PikPakModel):
    """上传结果，单文件与目录上传的字段都保留。"""

    file_id: str | None = None
    name: str | None = None
    phase: str | None = None
    instant_upload: bool | None = None
    task_id: str | None = None
    root_folder_id: str | None = None
    total: int | None = None
    succeeded: int | None = None
    failed: int | None = None
    files: list[dict[str, Any]] = Field(default_factory=list)


class ShareFile(PikPakModel):
    """分享中的文件条目。"""

    id: str
    name: str
    kind: str | None = None
    size: str | None = None


class ShareInfo(PikPakModel):
    """分享详情或创建结果。"""

    share_id: str | None = None
    share_url: str | None = None
    pass_code: str | None = None
    share_text: str | None = None
    title: str | None = None
    status: str | None = None
    files: Any = None
    views: int | str | None = None
    expiration: Any = None
    created: str | None = None
    restore_count_left: Any = None
    shared_by: Any = None
    file_list: list[ShareFile] = Field(default_factory=list)
    next_page_token: str | None = None


class SharePage(PikPakModel):
    """分享列表的一页。"""

    shares: list[ShareInfo] = Field(default_factory=list)
    next_page_token: str | None = None


class ShareHistoryRecord(PikPakModel):
    """分享保存记录。"""

    id: str
    share_id: str | None = None
    title: str | None = None
    created: str | None = None


class ShareHistoryPage(PikPakModel):
    """分享保存记录的一页。"""

    records: list[ShareHistoryRecord] = Field(default_factory=list)
    next_page_token: str | None = None


class RestoreResult(PikPakModel):
    """回收站恢复或分享保存的受理结果。"""

    status: str | None = None
    ids: list[str] = Field(default_factory=list)
    restore_status: str | None = None
    file_id: str | None = None
    restore_task_id: str | None = None
