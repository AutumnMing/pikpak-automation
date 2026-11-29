"""PikPak 网盘适配层客户端，封装官方 CLI 的 JSON 输出。"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from .executor import CommandExecutor, CommandExecutorError, CommandResult, CommandStream
from .models import (
    AccountInfo,
    FilePage,
    PikPakFile,
    PikPakTask,
    RestoreResult,
    ShareHistoryPage,
    ShareInfo,
    SharePage,
    TaskPage,
    UploadResult,
)
from .progress import _ANSI_RE

_AUTH_ERROR_CODES = frozenset(
    {"UNAUTHENTICATED", "UNAUTHORIZED", "TOKEN_EXPIRED", "TOKEN_REFRESH_FAILED"}
)


class PikPakError(CommandExecutorError):
    """PikPak CLI 返回的业务错误。"""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        reason: str | None = None,
        hint: str | None = None,
        request_id: str | None = None,
        status: int | None = None,
        returncode: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.hint = hint
        self.request_id = request_id
        self.status = status
        self.returncode = returncode

    def __str__(self) -> str:
        lines = [super().__str__()]
        if self.code:
            lines.append(f"Code: {self.code}")
        if self.reason and self.reason != super().__str__():
            lines.append(f"Reason: {self.reason}")
        if self.hint:
            lines.append(f"Hint: {self.hint}")
        if self.request_id:
            lines.append(f"Request ID: {self.request_id}")
        return "\n  ".join(lines)


class PikPakAuthenticationError(PikPakError):
    """未登录、登录失效或令牌刷新失败。"""


class PikPakClient:
    """基于官方 CLI 的 PikPak 网盘客户端。"""

    def __init__(
        self,
        executor: CommandExecutor | None = None,
        *,
        timeout: float | None = 60.0,
    ) -> None:
        self._executor = executor or CommandExecutor()
        self.timeout = timeout

    @property
    def executor(self) -> CommandExecutor:
        """底层命令执行器，可用于终止流式任务。"""
        return self._executor

    # ---------- 认证与版本 ----------

    def version(self) -> str:
        """返回本机 CLI 版本号。"""
        return self._executor.check_version()

    def auth_status(self) -> AccountInfo:
        """查询登录状态、账号与容量信息。"""
        return AccountInfo.model_validate(self._json(["auth", "status"], timeout=self.timeout))

    def ensure_authenticated(self) -> AccountInfo:
        """确认已登录，未登录时抛出 PikPakAuthenticationError。"""
        info = self.auth_status()
        if not info.logged_in:
            raise PikPakAuthenticationError(
                "未登录 PikPak，请先运行 'pikpak auth login'",
                code="UNAUTHENTICATED",
                hint="Run 'pikpak auth login' to authenticate again.",
            )
        return info

    def start_device_login(
        self,
        *,
        label: str | None = None,
        scope: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """发起 Device Flow 登录，返回 device_code 等信息。"""
        args = ["auth", "login", "-m", "device"]
        if label:
            args.extend(["-l", label])
        if scope:
            args.extend(["--scope", ",".join(scope)])
        return self._json(args, timeout=self.timeout)

    def poll_device_login(self, device_code: str) -> dict[str, Any]:
        """轮询一次 Device Flow 登录状态。"""
        return self._json(
            ["auth", "login", "--continue", _require_id(device_code, "device_code")],
            timeout=self.timeout,
        )

    def logout(self) -> CommandResult:
        """清除本地登录凭证。"""
        return self._run(["auth", "logout"], timeout=self.timeout)

    # ---------- 文件浏览 ----------

    def list_files(
        self,
        parent_id: str = "",
        *,
        limit: int = 100,
        token: str | None = None,
        kind: Literal["file", "folder"] | None = None,
        raw: bool = False,
    ) -> FilePage:
        """列出目录内容，parent_id 为空表示根目录。"""
        args = ["ls"]
        if parent_id:
            args.append(parent_id)
        args.extend(["-l", str(limit)])
        if token:
            args.extend(["-t", token])
        if kind is not None:
            if kind not in ("file", "folder"):
                raise ValueError("kind 只能是 'file' 或 'folder'")
            args.extend(["--type", kind])
        if raw:
            args.append("--raw")
        return FilePage.model_validate(self._json(args, timeout=self.timeout))

    def get_file(
        self,
        file_id: str,
        *,
        url_type: Literal["download", "play", "all"] | None = None,
        raw: bool = False,
    ) -> PikPakFile:
        """获取文件或文件夹详情，可按需附带下载、播放地址或原始 API JSON。"""
        args = ["get", _require_id(file_id)]
        if raw:
            args.append("--raw")
        elif url_type is not None:
            if url_type not in ("download", "play", "all"):
                raise ValueError("url_type 只能是 'download'、'play' 或 'all'")
            args.extend(["--url-type", url_type])
        return PikPakFile.model_validate(self._json(args, timeout=self.timeout))

    # ---------- 文件操作 ----------

    def create_folder(self, name: str, *, parent_id: str = "") -> dict[str, Any]:
        """在指定目录下创建文件夹。"""
        args = ["mkdir", _require_id(name, "文件夹名称")]
        if parent_id:
            args.extend(["-p", parent_id])
        return self._mutation(args, timeout=self.timeout)

    def move(self, file_ids: str | Sequence[str], target_folder_id: str = "") -> dict[str, Any]:
        """移动文件或文件夹，目标为空表示根目录。"""
        return self._mutation(
            ["mv", *_as_id_list(file_ids), target_folder_id], timeout=self.timeout
        )

    def copy(self, file_ids: str | Sequence[str], target_folder_id: str = "") -> dict[str, Any]:
        """复制文件或文件夹，目标为空表示根目录。"""
        return self._mutation(
            ["cp", *_as_id_list(file_ids), target_folder_id], timeout=self.timeout
        )

    def rename(self, file_id: str, new_name: str) -> dict[str, Any]:
        """重命名文件或文件夹。"""
        args = ["rename", _require_id(file_id), _require_id(new_name, "新名称")]
        return self._mutation(args, timeout=self.timeout)

    def delete(self, file_ids: str | Sequence[str]) -> dict[str, Any]:
        """把文件或文件夹移入回收站。"""
        return self._mutation(["rm", *_as_id_list(file_ids)], timeout=self.timeout)

    def star(self, file_id: str) -> dict[str, Any]:
        """收藏文件。"""
        return self._mutation(["star", _require_id(file_id)], timeout=self.timeout)

    def unstar(self, file_id: str) -> dict[str, Any]:
        """取消收藏。"""
        return self._mutation(["unstar", _require_id(file_id)], timeout=self.timeout)

    # ---------- 上传与下载 ----------

    def upload(
        self,
        path: str | os.PathLike[str],
        *,
        parent_id: str = "",
        name: str | None = None,
        wait: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
        timeout: float | None = None,
    ) -> UploadResult:
        """上传本地文件或目录，timeout 为 None 表示不限制。"""
        args = self._upload_args(
            path,
            parent_id=parent_id,
            name=name,
            wait=wait,
            parallel=parallel,
            part_size=part_size,
        )
        return UploadResult.model_validate(self._json(args, timeout=timeout))

    def upload_stream(
        self,
        path: str | os.PathLike[str],
        *,
        parent_id: str = "",
        name: str | None = None,
        wait: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
    ) -> CommandStream:
        """流式上传：stdout 输出最终 JSON，stderr 输出进度条。"""
        args = self._upload_args(
            path,
            parent_id=parent_id,
            name=name,
            wait=wait,
            parallel=parallel,
            part_size=part_size,
        )
        return self._executor.execute_stream([*args, "-F", "json"], pty=True)

    def download(
        self,
        file_ids: str | Sequence[str],
        *,
        output: str | os.PathLike[str] | None = None,
        parallel: int = 8,
        timeout: float | None = None,
    ) -> list[Path]:
        """下载文件到本地，返回保存路径；timeout 为 None 表示不限制。"""
        ids = _as_id_list(file_ids)
        args = self._download_args(ids, output=output, parallel=parallel)
        self._run(args, timeout=timeout)

        if output is not None:
            return [Path(output)]
        base = self._executor.cwd or Path.cwd()
        return [base / self.get_file(file_id).name for file_id in ids]

    def download_stream(
        self,
        file_ids: str | Sequence[str],
        *,
        output: str | os.PathLike[str] | None = None,
        parallel: int = 8,
    ) -> CommandStream:
        """流式下载：stderr 输出进度条，stdout 为阶段提示。"""
        ids = _as_id_list(file_ids)
        args = self._download_args(ids, output=output, parallel=parallel)
        return self._executor.execute_stream(args, pty=True)

    def parse_upload_result(self, text: str) -> UploadResult:
        """解析流式上传输出的最终 JSON."""
        cleaned = _strip_ansi(text)
        payload = _load_json(cleaned)
        if payload is None:
            # 进度条可能混在输出中, 从后往前找最后一段合法 JSON（兼容单行与多行 JSON）
            for line in reversed(cleaned.splitlines()):
                payload = _load_json(line)
                if payload is not None:
                    break
        if payload is None:
            payload = _extract_last_json_object(cleaned)
        if payload is None:
            raise PikPakError(
                f"无法解析上传结果: {_snippet(cleaned)}",
                code="INVALID_RESPONSE",
            )
        error = payload.get("error")
        if isinstance(error, dict):
            raise _error_from_payload(error, 0)
        return UploadResult.model_validate(payload)

    def error_from_output(
        self,
        stdout: str,
        stderr: str,
        returncode: int,
    ) -> PikPakError:
        """根据流式命令的输出构造业务错误."""
        return _error_from_result(
            CommandResult(
                returncode=returncode,
                stdout=_strip_ansi(stdout),
                stderr=_strip_ansi(stderr),
            )
        )

    def download_urls(
        self,
        file_ids: str | Sequence[str],
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """只获取下载直链，不下载文件。"""
        ids = _as_id_list(file_ids)
        result = self._run(["download", *ids, "--url-only"], timeout=timeout)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def play_url(self, file_id: str) -> str:
        """获取文件的流媒体播放地址。"""
        result = self._run(["play", _require_id(file_id), "--url-only"], timeout=self.timeout)
        urls = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not urls:
            raise PikPakError(
                "未获取到播放地址",
                code="INVALID_RESPONSE",
                returncode=result.returncode,
            )
        return urls[0]

    # ---------- 离线下载任务 ----------

    def add_cloud_task(self, url: str, *, parent_id: str = "") -> dict[str, Any]:
        """添加磁力或 HTTP 链接离线下载任务。"""
        args = ["task", "add", _require_id(url, "下载链接")]
        if parent_id:
            args.extend(["-p", parent_id])
        return self._json(args, timeout=self.timeout)

    def list_tasks(
        self,
        *,
        status: str | None = None,
        limit: int = 20,
        token: str | None = None,
        task_type: str = "offline",
    ) -> TaskPage:
        """列出任务，status 支持逗号分隔的 pending/running/error/complete。"""
        args = ["task", "ls", "-l", str(limit), "--type", task_type]
        if status:
            args.extend(["-s", status])
        if token:
            args.extend(["--token", token])
        return TaskPage.model_validate(self._json(args, timeout=self.timeout))

    def get_task(self, task_id: str) -> PikPakTask:
        """获取任务详情。"""
        return PikPakTask.model_validate(
            self._json(["task", "get", _require_id(task_id, "任务 ID")], timeout=self.timeout)
        )

    def delete_tasks(
        self,
        task_ids: str | Sequence[str],
        *,
        delete_files: bool = False,
    ) -> dict[str, Any]:
        """删除任务，可选同时删除关联文件。"""
        args = ["task", "rm", *_as_id_list(task_ids, "任务 ID")]
        if delete_files:
            args.append("--delete-files")
        return self._mutation(args, timeout=self.timeout)

    def watch_task(self, task_id: str) -> CommandStream:
        """实时监听任务状态，返回可迭代的命令流。"""
        return self._executor.execute_stream(["task", "watch", _require_id(task_id, "任务 ID")])

    # ---------- 回收站 ----------

    def list_trash(self, *, limit: int = 100, token: str | None = None) -> FilePage:
        """分页列出回收站内容。"""
        args = ["trash", "ls", "-l", str(limit)]
        if token:
            args.extend(["-t", token])
        return FilePage.model_validate(self._json(args, timeout=self.timeout))

    def restore_trash(self, file_ids: str | Sequence[str]) -> RestoreResult:
        """申请从回收站恢复文件或文件夹。"""
        return RestoreResult.model_validate(
            self._json(["trash", "restore", *_as_id_list(file_ids)], timeout=self.timeout)
        )

    # ---------- 分享 ----------

    def create_share(
        self,
        file_ids: str | Sequence[str],
        *,
        title: str | None = None,
        expiration: int = -1,
        password: str | None = None,
        random_password: bool = False,
        restore_limit: int = -1,
    ) -> ShareInfo:
        """创建分享链接，expiration 与 restore_limit 的 -1 表示不限制。"""
        if password and random_password:
            raise ValueError("password 与 random_password 不能同时指定")
        args = [
            "share",
            "create",
            *_as_id_list(file_ids),
            "-e",
            str(expiration),
            "-r",
            str(restore_limit),
        ]
        if title:
            args.extend(["-t", title])
        if password:
            args.extend(["-p", password])
        elif random_password:
            args.append("-P")
        return ShareInfo.model_validate(self._json(args, timeout=self.timeout))

    def list_shares(self, *, limit: int = 20, token: str | None = None) -> SharePage:
        """分页列出我的分享。"""
        args = ["share", "ls", "-l", str(limit)]
        if token:
            args.extend(["--token", token])
        return SharePage.model_validate(self._json(args, timeout=self.timeout))

    def get_share(
        self,
        share_id: str,
        *,
        password: str | None = None,
        parent_id: str | None = None,
        limit: int = 100,
        token: str | None = None,
    ) -> ShareInfo:
        """查看分享详情，可浏览子目录。"""
        args = ["share", "get", _require_id(share_id), "-l", str(limit)]
        if password:
            args.extend(["-p", password])
        if parent_id:
            args.extend(["--parent", parent_id])
        if token:
            args.extend(["--token", token])
        return ShareInfo.model_validate(self._json(args, timeout=self.timeout))

    def restore_share(
        self,
        share_id: str,
        *,
        password: str | None = None,
        parent_id: str | None = None,
        file_ids: str | Sequence[str] | None = None,
    ) -> RestoreResult:
        """把分享文件保存到自己的网盘。"""
        args = ["share", "restore", _require_id(share_id)]
        if password:
            args.extend(["-p", password])
        if parent_id:
            args.extend(["--parent", parent_id])
        if file_ids is not None:
            args.extend(["-f", ",".join(_as_id_list(file_ids))])
        return RestoreResult.model_validate(self._json(args, timeout=self.timeout))

    def delete_shares(self, share_ids: str | Sequence[str]) -> dict[str, Any]:
        """删除一个或多个分享。"""
        return self._mutation(
            ["share", "rm", *_as_id_list(share_ids, "分享 ID")], timeout=self.timeout
        )

    def share_history(
        self,
        *,
        limit: int = 20,
        token: str | None = None,
    ) -> ShareHistoryPage:
        """分页列出分享保存记录。"""
        args = ["share", "history", "-l", str(limit)]
        if token:
            args.extend(["--token", token])
        return ShareHistoryPage.model_validate(self._json(args, timeout=self.timeout))

    # ---------- 内部命令封装 ----------

    @staticmethod
    def _upload_args(
        path: str | os.PathLike[str],
        *,
        parent_id: str,
        name: str | None,
        wait: bool,
        parallel: int,
        part_size: str | None,
    ) -> list[str]:
        local_path = Path(path).expanduser()
        if not local_path.exists():
            raise FileNotFoundError(f"本地路径不存在: {local_path}")
        if parallel < 1:
            raise ValueError("parallel 必须大于 0")

        args = ["upload", str(local_path)]
        if parent_id:
            args.extend(["-p", parent_id])
        if name:
            args.extend(["-n", name])
        if wait:
            args.append("-w")
        args.extend(["--parallel", str(parallel)])
        if part_size:
            args.extend(["--part-size", part_size])
        return args

    @staticmethod
    def _download_args(
        ids: Sequence[str],
        *,
        output: str | os.PathLike[str] | None,
        parallel: int,
    ) -> list[str]:
        if output is not None and len(ids) != 1:
            raise ValueError("指定 output 时只能下载一个文件")
        if not 1 <= parallel <= 8:
            raise ValueError("parallel 必须在 1-8 之间")

        args = ["download", *ids, "--parallel", str(parallel)]
        if output is not None:
            args.extend(["-o", os.fspath(output)])
        return args

    def _json(self, args: Sequence[str], *, timeout: float | None) -> dict[str, Any]:
        result = self._executor.execute([*args, "-F", "json"], timeout=timeout)
        if not result.ok:
            raise _error_from_result(result)
        payload = _load_json(result.stdout)
        if payload is None:
            raise PikPakError(
                f"无法解析 PikPak CLI 的 JSON 输出: {_snippet(result.stdout)}",
                code="INVALID_RESPONSE",
                returncode=result.returncode,
            )
        error = payload.get("error")
        if isinstance(error, dict):
            raise _error_from_payload(error, result.returncode)
        return payload

    def _mutation(self, args: Sequence[str], *, timeout: float | None) -> dict[str, Any]:
        """执行变更命令，兼容 JSON 与纯文本两种输出。"""
        result = self._executor.execute([*args, "-F", "json"], timeout=timeout)
        if not result.ok:
            raise _error_from_result(result)
        payload = _load_json(result.stdout)
        if payload is not None:
            error = payload.get("error")
            if isinstance(error, dict):
                raise _error_from_payload(error, result.returncode)
            return payload
        text = (result.stdout or result.stderr).strip()
        return {"status": "ok", "message": text} if text else {"status": "ok"}

    def _run(self, args: Sequence[str], *, timeout: float | None) -> CommandResult:
        result = self._executor.execute(args, timeout=timeout)
        if not result.ok:
            raise _error_from_result(result)
        return result


def _require_id(value: str, label: str = "文件 ID") -> str:
    if not value:
        raise ValueError(f"{label} 不能为空")
    return value


def _as_id_list(value: str | Sequence[str], label: str = "文件 ID") -> list[str]:
    items = [value] if isinstance(value, str) else list(value)
    if not items or any(not item for item in items):
        raise ValueError(f"至少需要一个非空的{label}")
    return items


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _extract_last_json_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    pos = len(text)
    while True:
        idx = text.rfind("{", 0, pos)
        if idx < 0:
            return None
        try:
            obj, _ = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            pos = idx
            continue
        if isinstance(obj, dict):
            return obj
        pos = idx


def _load_json(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _error_from_result(result: CommandResult) -> PikPakError:
    for text in (result.stderr, result.stdout):
        payload = _load_json(text)
        if payload is not None and isinstance(payload.get("error"), dict):
            return _error_from_payload(payload["error"], result.returncode)
    detail = (result.stderr or result.stdout).strip()
    message = detail or f"pikpak 命令执行失败（退出码 {result.returncode}）"
    return PikPakError(message, returncode=result.returncode)


def _error_from_payload(payload: dict[str, Any], returncode: int) -> PikPakError:
    code = _str_or_none(payload.get("code"))
    code = code.upper() if code else None
    reason = _str_or_none(payload.get("reason"))
    message = _str_or_none(payload.get("message")) or reason or "pikpak 命令执行失败"
    status = payload.get("status")
    error_cls = PikPakAuthenticationError if code in _AUTH_ERROR_CODES else PikPakError
    return error_cls(
        message,
        code=code,
        reason=reason,
        hint=_str_or_none(payload.get("hint")),
        request_id=_str_or_none(payload.get("request_id")),
        status=status if isinstance(status, int) else None,
        returncode=returncode,
    )


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _snippet(text: str, limit: int = 500) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."
