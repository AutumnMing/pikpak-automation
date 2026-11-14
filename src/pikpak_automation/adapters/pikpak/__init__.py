"""PikPak 网盘适配层。"""

from .client import PikPakAuthenticationError, PikPakClient, PikPakError
from .executor import (
    CliNotFoundError,
    CommandExecutor,
    CommandExecutorError,
    CommandResult,
    CommandStream,
    CommandTimeoutError,
    StreamEvent,
)
from .models import (
    AccountInfo,
    FilePage,
    PikPakFile,
    PikPakTask,
    RestoreResult,
    ShareFile,
    ShareInfo,
    SharePage,
    TaskPage,
    UploadResult,
)
from .progress import ProgressUpdate, parse_progress_line

__all__ = [
    "AccountInfo",
    "CliNotFoundError",
    "CommandExecutor",
    "CommandExecutorError",
    "CommandResult",
    "CommandStream",
    "CommandTimeoutError",
    "FilePage",
    "PikPakAuthenticationError",
    "PikPakClient",
    "PikPakError",
    "PikPakFile",
    "PikPakTask",
    "ProgressUpdate",
    "RestoreResult",
    "ShareFile",
    "ShareInfo",
    "SharePage",
    "StreamEvent",
    "TaskPage",
    "UploadResult",
    "parse_progress_line",
]
