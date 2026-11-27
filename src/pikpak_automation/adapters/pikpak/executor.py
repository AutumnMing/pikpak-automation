"""pikpak 官方 CLI 的子进程执行器。"""

from __future__ import annotations

import codecs
import contextlib
import logging
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal

logger = logging.getLogger(__name__)

StreamName = Literal["stdout", "stderr"]

_VERSION_RE = re.compile(r"v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?)")


class CommandExecutorError(RuntimeError):
    """执行器相关错误的基类。"""


class CliNotFoundError(CommandExecutorError):
    """未找到 pikpak 可执行文件。"""


class CommandTimeoutError(CommandExecutorError):
    """命令在指定时间内未完成。"""

    def __init__(self, message: str, result: CommandResult) -> None:
        super().__init__(message)
        self.result = result


@dataclass(frozen=True, slots=True)
class CommandResult:
    """非流式命令的执行结果。"""

    args: tuple[str, ...] = ()
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    duration: float = 0.0

    @property
    def ok(self) -> bool:
        """退出码为 0 时表示命令执行成功。"""
        return self.returncode == 0


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """流式输出的一行,stream 标明来自 stdout 还是 stderr。"""

    stream: StreamName
    text: str


class _LineSplitter:
    """按 \\r 与 \\n 分行并推送到队列."""

    def __init__(
        self,
        stream_name: StreamName,
        out_queue: queue.Queue[tuple[StreamName, str | None]],
    ) -> None:
        self._stream_name = stream_name
        self._queue = out_queue
        self._buffer: list[str] = []

    def feed(self, text: str) -> None:
        for char in text:
            if char in ("\r", "\n"):
                self.flush()
            else:
                self._buffer.append(char)

    def flush(self) -> None:
        text = "".join(self._buffer)
        self._buffer.clear()
        if text.strip():
            self._queue.put((self._stream_name, text))


class CommandStream(Iterator[StreamEvent]):
    """流式命令句柄：迭代获取实时输出,process 可交给 terminate() 终止。"""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process: Any = process
        self._queue: queue.Queue[tuple[StreamName, str | None]] = queue.Queue()
        self._remaining = 2
        self._stopped = False
        self._ended = False
        self._threads = [
            threading.Thread(target=self._pump, args=("stdout", process.stdout), daemon=True),
            threading.Thread(target=self._pump, args=("stderr", process.stderr), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump(self, name: StreamName, pipe: IO[str] | None) -> None:
        """后台线程读取单个管道,避免 stdout/stderr 相互阻塞。"""
        splitter = _LineSplitter(name, self._queue)

        try:
            if pipe is not None:
                # 逐字符读取, 既按换行分行, 也处理进度条使用的回车刷新
                while True:
                    char = pipe.read(1)
                    if not char:
                        break
                    splitter.feed(char)
                splitter.flush()
        except (OSError, ValueError):
            # 进程被终止或管道被关闭时读取失败,按流结束处理
            pass
        finally:
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
            self._queue.put((name, None))

    def __iter__(self) -> CommandStream:
        return self

    def __next__(self) -> StreamEvent:
        while True:
            event = self.read_event()
            if event is not None:
                return event
            if self.ended:
                raise StopIteration

    @property
    def ended(self) -> bool:
        """stdout 与 stderr 均已结束,或流已被关闭。"""
        return self._ended or self._stopped

    def read_event(self, timeout: float | None = None) -> StreamEvent | None:
        """读取下一行输出;超时或流结束时返回 None。

        调用方可通过超时轮询检查取消标记;流是否真正结束用 ended 判断。
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self._stopped:
                return None
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                name, text = self._queue.get(timeout=remaining)
            except queue.Empty:
                return None
            if text is not None:
                return StreamEvent(stream=name, text=text)
            self._remaining -= 1
            if self._remaining <= 0:
                self._stopped = True
                self._ended = True
                self._join()
                return None

    def wait(self, timeout: float | None = None) -> int:
        """等待命令结束并返回退出码,未消费的输出会被丢弃。"""
        returncode = int(self.process.wait(timeout=timeout))
        self._join()
        self._discard()
        self._ended = True
        return returncode

    def close(self) -> None:
        """终止仍在运行的命令并释放管道。"""
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self._stopped = True
        self._join()
        self._discard()

    def __enter__(self) -> CommandStream:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _join(self) -> None:
        for thread in self._threads:
            thread.join(timeout=1.0)

    def _discard(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return


class _WinPtyStream(CommandStream):
    """基于 Windows ConPTY (pywinpty) 的流式命令句柄."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path | None,
        env: dict[str, str],
    ) -> None:
        from winpty import PTY

        self._pty: Any = PTY(120, 30)
        cmdline = subprocess.list2cmdline(command[1:]) if len(command) > 1 else None
        env_str = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0"
        self._pty.spawn(
            command[0],
            cmdline=cmdline,
            cwd=str(cwd) if cwd is not None else None,
            env=env_str,
        )
        self.process = None
        self._queue: queue.Queue[tuple[StreamName, str | None]] = queue.Queue()
        self._remaining = 1
        self._stopped = False
        self._ended = False
        self._closing = False
        self._returncode: int | None = None
        self._threads = [threading.Thread(target=self._pump_winpty, daemon=True)]
        self._threads[0].start()

    def _pump_winpty(self) -> None:
        splitter = _LineSplitter("stdout", self._queue)
        try:
            while not self._closing:
                try:
                    chunk = self._pty.read(blocking=False)
                except Exception:
                    break
                if chunk:
                    splitter.feed(chunk)
                    continue
                if not self._pty.isalive():
                    break
                time.sleep(0.02)
            with contextlib.suppress(Exception):
                while True:
                    chunk = self._pty.read(blocking=False)
                    if not chunk:
                        break
                    splitter.feed(chunk)
            splitter.flush()
            with contextlib.suppress(Exception):
                status = self._pty.get_exitstatus()
                if status is not None:
                    self._returncode = int(status)
        finally:
            self._queue.put(("stdout", None))

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._pty is not None and self._pty.isalive():
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("pikpak", timeout or 0)
            time.sleep(0.05)
        self._join()
        self._discard()
        self._ended = True
        if self._returncode is None and self._pty is not None:
            with contextlib.suppress(Exception):
                status = self._pty.get_exitstatus()
                if status is not None:
                    self._returncode = int(status)
        return 0 if self._returncode is None else self._returncode

    def close(self) -> None:
        self._closing = True
        if self._pty is not None:
            try:
                if self._pty.isalive() and self._pty.pid:
                    with contextlib.suppress(OSError):
                        os.kill(int(self._pty.pid), signal.SIGTERM)
                    deadline = time.monotonic() + 3.0
                    while self._pty.isalive() and time.monotonic() < deadline:
                        time.sleep(0.05)
            finally:
                self._stopped = True
                self._join()
                self._discard()
                self._pty = None
        else:
            self._stopped = True
            self._join()
            self._discard()


class _UnixPtyStream(CommandStream):
    """基于 Unix pty 的流式命令句柄."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path | None,
        env: dict[str, str],
    ) -> None:
        import pty

        openpty = getattr(pty, "openpty", None)
        if openpty is None:
            raise OSError("当前平台不支持 Unix pty")
        master_fd, slave_fd = openpty()
        try:
            process = subprocess.Popen(
                command,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                start_new_session=True,
                cwd=cwd,
                env=env,
            )
        except Exception:
            os.close(slave_fd)
            os.close(master_fd)
            raise
        os.close(slave_fd)

        self.process = process
        self._master_fd: int | None = master_fd
        self._queue: queue.Queue[tuple[StreamName, str | None]] = queue.Queue()
        self._remaining = 1
        self._stopped = False
        self._ended = False
        self._threads = [threading.Thread(target=self._pump_unix_pty, daemon=True)]
        self._threads[0].start()

    def _pump_unix_pty(self) -> None:
        splitter = _LineSplitter("stdout", self._queue)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = self._master_fd
        try:
            while fd is not None:
                try:
                    raw = os.read(fd, 4096)
                except OSError:
                    break
                if not raw:
                    break
                splitter.feed(decoder.decode(raw))
            tail = decoder.decode(b"", final=True)
            if tail:
                splitter.feed(tail)
            splitter.flush()
        finally:
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
                self._master_fd = None
            self._queue.put(("stdout", None))

    def close(self) -> None:
        super().close()
        if self._master_fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._master_fd)
            self._master_fd = None


class CommandExecutor:
    """封装 pikpak 官方 CLI 的进程调用。"""

    EXECUTABLE_ENV = "PIKPAK_CLI_PATH"

    def __init__(
        self,
        executable: str | os.PathLike[str] | None = None,
        *,
        default_timeout: float | None = None,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._executable = Path(executable).expanduser() if executable is not None else None
        self.default_timeout = default_timeout
        self.cwd = Path(cwd).expanduser() if cwd is not None else None
        self._env_overrides = dict(env or {})
        self._resolved_executable: str | None = None

    @property
    def executable(self) -> str:
        """返回解析后的可执行文件路径。"""
        if self._resolved_executable is None:
            self._resolved_executable = self._resolve_executable()
        return self._resolved_executable

    def execute(
        self,
        args: Sequence[str | os.PathLike[str]],
        timeout: float | None = None,
    ) -> CommandResult:
        """执行一次命令并返回结果,非零退出码不抛异常。"""
        command = self._build_command(args)
        effective_timeout = self.default_timeout if timeout is None else timeout
        started = time.monotonic()
        logger.debug("执行命令: %s", command)

        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
                cwd=self.cwd,
                env=self._build_env(),
                creationflags=self._creation_flags(),
                check=False,
            )
        except FileNotFoundError as exc:
            raise CliNotFoundError(
                f"无法启动 pikpak CLI（可执行文件或工作目录不存在）: {command[0]}"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            # 超时后进程被强制终止,拿不到真实退出码,用 -1 表示
            result = CommandResult(
                args=tuple(command),
                returncode=-1,
                stdout=_to_text(exc.stdout),
                stderr=_to_text(exc.stderr),
                duration=time.monotonic() - started,
            )
            raise CommandTimeoutError(
                f"命令执行超时（{effective_timeout}s）: {' '.join(command)}", result
            ) from exc

        result = CommandResult(
            args=tuple(command),
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            duration=time.monotonic() - started,
        )
        if not result.ok:
            logger.debug("命令退出码 %s: %s", result.returncode, result.stderr.strip())
        return result

    def execute_stream(
        self,
        args: Sequence[str | os.PathLike[str]],
        *,
        pty: bool = False,
    ) -> CommandStream:
        """流式执行命令,逐行读取实时输出; pty=True 时使用伪终端以保留进度条。"""
        command = self._build_command(args)
        logger.debug("流式执行命令(pty=%s): %s", pty, command)
        if pty:
            try:
                if os.name == "nt":
                    return _WinPtyStream(command, cwd=self.cwd, env=self._build_env())
                return _UnixPtyStream(command, cwd=self.cwd, env=self._build_env())
            except FileNotFoundError as exc:
                raise CliNotFoundError(
                    f"无法启动 pikpak CLI（可执行文件或工作目录不存在）: {command[0]}"
                ) from exc
            except OSError as exc:
                # 某些受限环境无法分配 PTY 时回退到普通管道
                logger.warning("分配 PTY 失败, 回退到管道模式: %s", exc)
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=self.cwd,
                env=self._build_env(),
                creationflags=self._creation_flags(),
            )
        except FileNotFoundError as exc:
            raise CliNotFoundError(
                f"无法启动 pikpak CLI（可执行文件或工作目录不存在）: {command[0]}"
            ) from exc
        return CommandStream(process)

    def check_version(self) -> str:
        """检查本机安装的官方 CLI 版本,返回版本号字符串。"""
        result = self.execute(["version"])
        if not result.ok:
            detail = result.stderr.strip() or result.stdout.strip()
            raise CommandExecutorError(
                f"检查 pikpak CLI 版本失败（退出码 {result.returncode}）: {detail}"
            )
        match = _VERSION_RE.search(result.stdout)
        if match is None:
            raise CommandExecutorError(f"无法从版本输出中解析版本号: {result.stdout.strip()!r}")
        return match.group(1)

    def terminate(self, process: subprocess.Popen[Any], timeout: float = 5.0) -> None:
        """终止指定子进程：先 terminate,超时后 kill。"""
        if process.poll() is not None:
            return
        logger.debug("终止子进程 pid=%s", process.pid)
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=timeout)

    def _build_command(self, args: Sequence[str | os.PathLike[str]]) -> list[str]:
        if isinstance(args, (str, bytes, os.PathLike)):
            raise TypeError("args 必须是参数序列,例如 ['ls', '-F', 'json']")
        return [
            self.executable,
            *[os.fspath(arg) if isinstance(arg, os.PathLike) else str(arg) for arg in args],
        ]

    def _resolve_executable(self) -> str:
        if self._executable is not None:
            resolved = self._resolve_one(self._executable)
            if resolved is not None:
                return resolved
            raise CliNotFoundError(f"指定的 pikpak CLI 不存在: {self._executable}")

        candidates: list[Path] = []
        env_value = os.environ.get(self.EXECUTABLE_ENV)
        if env_value:
            candidates.append(Path(env_value).expanduser())
        candidates.extend([Path("pikpak"), Path("pikpak.exe")])
        candidates.append(Path.home() / ".pikpak" / ("pikpak.exe" if os.name == "nt" else "pikpak"))
        for candidate in candidates:
            resolved = self._resolve_one(candidate)
            if resolved is not None:
                return resolved
        raise CliNotFoundError(
            "未找到 pikpak CLI；请先安装并加入 PATH,或通过 executable 参数 / "
            f"{self.EXECUTABLE_ENV} 环境变量指定路径"
        )

    @staticmethod
    def _resolve_one(candidate: Path) -> str | None:
        if candidate.parent == Path("."):
            return shutil.which(candidate.name)
        return str(candidate) if candidate.is_file() else None

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(self._env_overrides)
        return env

    @staticmethod
    def _creation_flags() -> int:
        # 避免在 Windows 上弹出控制台窗口
        if os.name != "nt":
            return 0
        # CREATE_NO_WINDOW 仅存在于 Windows 平台的 subprocess 模块
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _to_text(value: str | bytes | None) -> str:
    """把超时异常里的部分输出统一成字符串。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value
