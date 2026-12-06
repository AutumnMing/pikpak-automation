"""零依赖交互式云端网盘浏览器。"""

from __future__ import annotations

import shlex
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import typer

from ..adapters.pikpak.client import PikPakError
from ..adapters.pikpak.executor import CommandExecutorError
from ..adapters.pikpak.models import FilePage, PikPakFile
from ..services.file_service import FileKind, FileService
from ..services.transfer_service import TransferService

_HELP_HINT = (
    "[编号]打开/详情  [n/回车]下一页  [p]上一页  [..]上级  "
    "[f 词]过滤  [d 编号/范围]下载  [out 目录]保存路径  [r]刷新  [q]退出"
)


@dataclass
class _DirectoryFrame:
    """目录浏览栈中的单层状态与页缓存。"""

    folder_id: str
    display_path: str
    pages: list[FilePage] = field(default_factory=list)
    page_index: int = 0
    filter_query: str | None = None
    filtered_items: list[PikPakFile] | None = None

    @property
    def current_page(self) -> FilePage | None:
        if 0 <= self.page_index < len(self.pages):
            return self.pages[self.page_index]
        return None

    @property
    def current_items(self) -> list[PikPakFile]:
        if self.filtered_items is not None:
            return self.filtered_items
        page = self.current_page
        return page.files if page is not None else []

    @property
    def is_filtered(self) -> bool:
        return self.filtered_items is not None


def truncate_name(name: str, max_width: int) -> str:
    """按给定宽度智能截断过长文件名，保留开头与末尾扩展名。"""
    if max_width <= 0 or len(name) <= max_width:
        return name
    if max_width <= 3:
        return name[:max_width]

    ellipsis = "..."
    budget = max_width - len(ellipsis)
    dot_index = name.rfind(".")
    ext_len = len(name) - dot_index if dot_index > 0 and len(name) - dot_index <= 12 else 0
    tail_len = min(max(ext_len + 4, budget // 3), max(1, budget - 4))
    head_len = budget - tail_len
    if head_len <= 0:
        return name[:max_width]
    return f"{name[:head_len]}{ellipsis}{name[-tail_len:]}"


def _normalize_initial_path(target: str, resolved_id: str) -> str:
    if not target or target == "/":
        return "/"
    if target.startswith("/"):
        cleaned = "/".join(part for part in target.split("/") if part)
        return f"/{cleaned}" if cleaned else "/"
    return f"/{resolved_id or target}"


def _join_display_path(base_path: str, name: str) -> str:
    if base_path == "/":
        return f"/{name}"
    return f"{base_path.rstrip('/')}/{name}"


def _parse_selection_tokens(tokens: list[str], max_index: int) -> tuple[list[int], list[str]]:
    """解析下载编号参数（支持单个编号、a-b 范围与 all）。"""
    if any(token.lower() == "all" for token in tokens):
        return list(range(1, max_index + 1)), []

    selected: list[int] = []
    errors: list[str] = []
    for token in tokens:
        if "-" in token:
            parts = token.split("-", 1)
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                start, end = int(parts[0]), int(parts[1])
                if 1 <= start <= end <= max_index:
                    selected.extend(range(start, end + 1))
                else:
                    errors.append(f"范围超出有效编号 1-{max_index}: {token}")
                continue
            errors.append(f"无效范围: {token}")
            continue

        if token.isdigit():
            idx = int(token)
            if 1 <= idx <= max_index:
                selected.append(idx)
            else:
                errors.append(f"编号超出范围 1-{max_index}: {token}")
            continue

        errors.append(f"无效编号: {token}")

    return list(dict.fromkeys(selected)), errors


class InteractiveBrowser:
    """基于纯标准库的编号式交互网盘浏览器。"""

    def __init__(
        self,
        file_service: FileService,
        transfer_service: TransferService,
        *,
        output_dir: Path | None = None,
        limit: int = 20,
        kind: FileKind | None = None,
        input_fn: Callable[[str], str] | None = None,
        output_fn: Callable[[str], None] | None = None,
        terminal_width_fn: Callable[[], int] | None = None,
    ) -> None:
        if limit < 1:
            raise ValueError("limit 必须大于 0")
        self._file_service = file_service
        self._transfer_service = transfer_service
        self._output_dir = output_dir
        self._limit = limit
        self._kind = kind
        self._input = input_fn or input
        self._output = output_fn or typer.echo
        self._terminal_width = terminal_width_fn or (
            lambda: shutil.get_terminal_size((100, 24)).columns
        )
        self._stack: list[_DirectoryFrame] = []

    @property
    def current_frame(self) -> _DirectoryFrame:
        """返回当前目录栈顶帧。"""
        if not self._stack:
            raise RuntimeError("浏览器尚未初始化")
        return self._stack[-1]

    def run(self, target: str = "") -> None:
        """启动交互式浏览循环。"""
        resolved_id = self._file_service.resolve_target(target, kind="folder")
        display_path = _normalize_initial_path(target, resolved_id)
        root_frame = _DirectoryFrame(folder_id=resolved_id, display_path=display_path)
        self._load_first_page(root_frame)
        self._stack = [root_frame]

        while True:
            self._render()
            try:
                raw_cmd = self._input("指令> ")
            except (EOFError, KeyboardInterrupt):
                self._output("\n已退出浏览器")
                break
            if not self.handle_command(raw_cmd):
                break

    def handle_command(self, raw_cmd: str) -> bool:
        """处理单条用户指令，返回 False 表示退出浏览循环。"""
        cmd = raw_cmd.strip()
        if not cmd:
            self._safe_action(self._next_page)
            return True

        lower = cmd.lower()
        if lower in {"q", "quit", "exit"}:
            self._output("已退出浏览器")
            return False
        if lower in {"?", "help"}:
            self._output(_HELP_HINT)
            return True
        if lower == "n":
            self._safe_action(self._next_page)
            return True
        if lower == "p":
            self._prev_page()
            return True
        if lower == "r":
            self._safe_action(self._refresh_current)
            return True
        if cmd in {"..", "b"} or lower == "b":
            self._go_parent()
            return True
        if cmd == "/":
            self._safe_action(self._go_root)
            return True
        if cmd.isdigit():
            self._safe_action(lambda: self._open_index(int(cmd)))
            return True
        if lower == "out" or lower.startswith("out "):
            raw_dir = cmd[3:].strip()
            if len(raw_dir) >= 2 and raw_dir[0] == raw_dir[-1] and raw_dir[0] in {'"', "'"}:
                raw_dir = raw_dir[1:-1]
            self._handle_output_dir(raw_dir or None)
            return True

        try:
            parts = shlex.split(cmd)
        except ValueError as exc:
            self._output(f"指令格式错误：{exc}")
            return True

        verb = parts[0].lower()
        args = parts[1:]
        if verb == "cd":
            if not args:
                self._output("用法：cd <子文件夹名称>")
            else:
                self._safe_action(lambda: self._change_dir(" ".join(args)))
            return True
        if verb == "f":
            keyword = " ".join(args).strip()
            self._safe_action(lambda: self._apply_filter(keyword or None))
            return True
        if verb == "d":
            if not args:
                self._output("用法：d <编号/范围/all>，例如 d 1 3 或 d 1-5")
            else:
                self._safe_action(lambda: self._download_selection(args))
            return True

        self._output(f"未知指令：{cmd}（输入 ? 查看帮助）")
        return True

    def _safe_action(self, action: Callable[[], None]) -> None:
        try:
            action()
        except (PikPakError, CommandExecutorError, OSError, ValueError) as exc:
            self._output(f"错误：{exc}")

    def _load_first_page(self, frame: _DirectoryFrame) -> None:
        page = self._file_service.list_files(
            frame.folder_id,
            limit=self._limit,
            kind=self._kind,
        )
        frame.pages = [page]
        frame.page_index = 0
        frame.filter_query = None
        frame.filtered_items = None

    def _render(self) -> None:
        frame = self.current_frame
        save_label = str(self._output_dir) if self._output_dir is not None else "."
        if frame.is_filtered:
            status = f"(过滤: {frame.filter_query!r}, 共 {len(frame.current_items)} 项)"
        else:
            status = f"(第 {frame.page_index + 1} 页)"

        self._output("")
        self._output(f"当前位置: {frame.display_path}  {status}  [保存至: {save_label}]")

        items = frame.current_items
        if not items:
            self._output("  (目录为空)" if not frame.is_filtered else "  (无匹配项)")
        else:
            term_width = max(40, self._terminal_width())
            index_width = len(str(len(items)))
            # 前缀宽度约为: 空格 + [idx] + 类型 + 大小 + 间距
            prefix_width = index_width + 24
            max_name_width = max(16, term_width - prefix_width)
            for idx, item in enumerate(items, start=1):
                kind_label = "[目录]" if item.is_folder else "[文件]"
                size_label = "-" if item.is_folder else (item.size or "-")
                display_name = truncate_name(item.name, max_name_width)
                suffix = "/" if item.is_folder else ""
                self._output(
                    f"  [{idx:>{index_width}}] {kind_label} {size_label:>10}  {display_name}{suffix}"
                )

        if not frame.is_filtered:
            page = frame.current_page
            has_next = bool(page and page.next_page_token) or (
                frame.page_index + 1 < len(frame.pages)
            )
            nav_hint = "有下一页" if has_next else "已到末页"
            self._output(f"  -- {nav_hint} --")
        self._output(_HELP_HINT)

    def _next_page(self) -> None:
        frame = self.current_frame
        if frame.is_filtered:
            self._output("过滤视图不支持翻页，输入 f 清空过滤")
            return
        if frame.page_index + 1 < len(frame.pages):
            frame.page_index += 1
            return

        page = frame.current_page
        if page is None or not page.next_page_token:
            self._output("已是最后一页")
            return

        next_page = self._file_service.list_files(
            frame.folder_id,
            limit=self._limit,
            token=page.next_page_token,
            kind=self._kind,
        )
        frame.pages.append(next_page)
        frame.page_index += 1

    def _prev_page(self) -> None:
        frame = self.current_frame
        if frame.is_filtered:
            self._output("过滤视图不支持翻页，输入 f 清空过滤")
            return
        if frame.page_index > 0:
            frame.page_index -= 1
            return
        self._output("已是第一页")

    def _refresh_current(self) -> None:
        frame = self.current_frame
        self._load_first_page(frame)

    def _go_parent(self) -> None:
        if len(self._stack) > 1:
            self._stack.pop()
            return
        self._output("已在顶层目录")

    def _go_root(self) -> None:
        if len(self._stack) > 1 and self._stack[0].folder_id == "":
            del self._stack[1:]
            return
        if len(self._stack) == 1 and self._stack[0].folder_id == "":
            self._output("已在根目录")
            return
        root_frame = _DirectoryFrame(folder_id="", display_path="/")
        self._load_first_page(root_frame)
        self._stack = [root_frame]

    def _enter_folder(self, folder: PikPakFile) -> None:
        next_frame = _DirectoryFrame(
            folder_id=folder.id,
            display_path=_join_display_path(self.current_frame.display_path, folder.name),
        )
        self._load_first_page(next_frame)
        self._stack.append(next_frame)

    def _open_index(self, index: int) -> None:
        items = self.current_frame.current_items
        if index < 1 or index > len(items):
            self._output(f"无效编号：{index}")
            return
        item = items[index - 1]
        if item.is_folder:
            self._enter_folder(item)
            return

        detail = self._file_service.get_file(item.id, url_type="all")
        self._output("")
        self._output(f"名称：{detail.name}")
        self._output(f"ID：{detail.id}")
        self._output(f"类型：{detail.kind or '-'}")
        self._output(f"大小：{detail.size or '-'}")
        self._output(f"修改时间：{detail.modified or '-'}")
        if detail.download_url:
            self._output(f"下载地址：{detail.download_url}")
        if detail.play_url:
            res = f" ({detail.play_resolution})" if detail.play_resolution else ""
            self._output(f"播放地址{res}：{detail.play_url}")

    def _change_dir(self, name: str) -> None:
        folders = [item for item in self.current_frame.current_items if item.is_folder]
        exact = [item for item in folders if item.name == name]
        if len(exact) == 1:
            self._enter_folder(exact[0])
            return

        lowered = name.lower()
        prefix_matches = [item for item in folders if item.name.lower().startswith(lowered)]
        if not prefix_matches:
            self._output(f"未找到子目录：{name}")
            return
        if len(prefix_matches) > 1:
            candidates = ", ".join(item.name for item in prefix_matches[:5])
            self._output(f"匹配到多个目录，请精确输入：{candidates}")
            return
        self._enter_folder(prefix_matches[0])

    def _apply_filter(self, keyword: str | None) -> None:
        frame = self.current_frame
        if not keyword:
            frame.filter_query = None
            frame.filtered_items = None
            return

        lowered = keyword.lower()
        matches = [
            item
            for item in self._file_service.iter_files(frame.folder_id, kind=self._kind)
            if lowered in item.name.lower()
        ]
        frame.filter_query = keyword
        frame.filtered_items = matches

    def _download_selection(self, tokens: list[str]) -> None:
        items = self.current_frame.current_items
        if not items:
            self._output("当前列表为空，无可下载文件")
            return

        indices, errors = _parse_selection_tokens(tokens, len(items))
        for err in errors:
            self._output(err)
        if not indices:
            return

        selected_files: list[PikPakFile] = []
        skipped_folders = 0
        for idx in indices:
            item = items[idx - 1]
            if item.is_folder:
                skipped_folders += 1
            else:
                selected_files.append(item)

        if skipped_folders:
            self._output(f"已忽略 {skipped_folders} 个文件夹")
        if not selected_files:
            self._output("没有可下载的文件")
            return

        saved_paths: list[Path] = []
        if self._output_dir is None:
            saved_paths = self._transfer_service.download([item.id for item in selected_files])
        else:
            self._output_dir.mkdir(parents=True, exist_ok=True)
            for item in selected_files:
                saved_paths.extend(
                    self._transfer_service.download(
                        item.id,
                        output=self._output_dir / item.name,
                    )
                )

        for path in saved_paths:
            self._output(f"已保存：{path}")

    def _handle_output_dir(self, raw_dir: str | None) -> None:
        if raw_dir is None:
            current = str(self._output_dir) if self._output_dir is not None else "."
            self._output(f"当前保存目录：{current}")
            return
        self._output_dir = Path(raw_dir).expanduser()
        self._output(f"已切换保存目录：{self._output_dir}")
