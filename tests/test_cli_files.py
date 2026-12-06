"""P8 交互式网盘浏览器与 `pk file ls` 翻页增强单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import FilePage, PikPakFile
from pikpak_automation.cli.browser import InteractiveBrowser, truncate_name
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings
from pikpak_automation.services.file_service import FileService
from pikpak_automation.services.transfer_service import TransferService

runner = CliRunner()


def _invoke_client(args: Sequence[str], client: PikPakClient):
    with (
        patch("pikpak_automation.cli.common.get_settings", return_value=Settings()),
        patch("pikpak_automation.cli.common.build_client", return_value=client),
    ):
        return runner.invoke(app, list(args))


class InteractiveBrowserTests(unittest.TestCase):
    """覆盖 InteractiveBrowser 核心导航、缓存、过滤与下载逻辑。"""

    def test_truncate_name_preserves_extension(self) -> None:
        self.assertEqual(truncate_name("short.mp4", 20), "short.mp4")
        long_name = "Very_Long_Video_Title_For_Testing_Purposes_1080p.mp4"
        truncated = truncate_name(long_name, 26)
        self.assertLessEqual(len(truncated), 26)
        self.assertIn("...", truncated)
        self.assertTrue(truncated.endswith(".mp4"))
        self.assertEqual(truncate_name("abcdef", 3), "abc")
        self.assertEqual(truncate_name("abcdef", 0), "abcdef")

    def test_navigation_and_directory_stack(self) -> None:
        client = MagicMock(spec=PikPakClient)
        root_dir = PikPakFile(id="d1", name="Movies", kind="folder")
        sub_dir = PikPakFile(id="d2", name="SciFi", kind="folder")
        dup_dir = PikPakFile(id="d3", name="Series", kind="folder")
        movie = PikPakFile(id="f1", name="dune.mp4", kind="file", size="2 GB")

        def list_side_effect(parent_id: str = "", **kwargs: object) -> FilePage:
            if parent_id == "":
                return FilePage(files=[root_dir])
            if parent_id == "d1":
                return FilePage(files=[sub_dir, dup_dir])
            if parent_id == "d2":
                return FilePage(files=[movie])
            return FilePage(files=[])

        client.list_files.side_effect = list_side_effect
        outputs: list[str] = []
        commands = iter(["1", "cd S", "cd Sc", "..", "b", "1", "cd Sc", "/", "q"])

        browser = InteractiveBrowser(
            FileService(client),
            TransferService(client),
            input_fn=lambda _: next(commands),
            output_fn=outputs.append,
            terminal_width_fn=lambda: 100,
        )
        browser.run("")

        rendered = "\n".join(outputs)
        self.assertIn("当前位置: /Movies", rendered)
        self.assertIn("当前位置: /Movies/SciFi", rendered)
        self.assertIn("匹配到多个目录", rendered)
        self.assertEqual(browser.current_frame.display_path, "/")

    def test_pagination_cache_and_refresh(self) -> None:
        client = MagicMock(spec=PikPakClient)
        page1 = FilePage(
            files=[PikPakFile(id="f1", name="p1.mp4", kind="file", size="1 MB")],
            next_page_token="tok2",
        )
        page2 = FilePage(
            files=[PikPakFile(id="f2", name="p2.mp4", kind="file", size="2 MB")],
            next_page_token=None,
        )
        client.list_files.side_effect = [page1, page2, page1]

        outputs: list[str] = []
        commands = iter(["n", "p", "", "n", "r", "q"])
        browser = InteractiveBrowser(
            FileService(client),
            TransferService(client),
            limit=20,
            input_fn=lambda _: next(commands),
            output_fn=outputs.append,
        )
        browser.run("")

        # 初始第1页(1) + n第2页(2) + p缓存 + 回车缓存 + 末页提示 + r刷新(3) = 3次调用
        self.assertEqual(client.list_files.call_count, 3)
        rendered = "\n".join(outputs)
        self.assertIn("p2.mp4", rendered)
        self.assertIn("已是最后一页", rendered)

    def test_filter_and_clear(self) -> None:
        client = MagicMock(spec=PikPakClient)
        f1 = PikPakFile(id="f1", name="alpha.mp4", kind="file", size="1 MB")
        f2 = PikPakFile(id="f2", name="beta.mkv", kind="file", size="2 MB")
        f3 = PikPakFile(id="f3", name="alpha_bonus.mp4", kind="file", size="3 MB")
        client.list_files.side_effect = [
            FilePage(files=[f1, f2], next_page_token="tok"),
            FilePage(files=[f1, f2], next_page_token="tok"),
            FilePage(files=[f3], next_page_token=None),
        ]

        outputs: list[str] = []
        commands = iter(["f alpha", "n", "f", "q"])
        browser = InteractiveBrowser(
            FileService(client),
            TransferService(client),
            input_fn=lambda _: next(commands),
            output_fn=outputs.append,
        )
        browser.run("")

        rendered = "\n".join(outputs)
        self.assertIn("过滤: 'alpha', 共 2 项", rendered)
        self.assertIn("alpha_bonus.mp4", rendered)
        self.assertIn("过滤视图不支持翻页", rendered)
        self.assertFalse(browser.current_frame.is_filtered)

    def test_file_detail_shows_urls(self) -> None:
        client = MagicMock(spec=PikPakClient)
        f1 = PikPakFile(id="f1", name="demo.mp4", kind="file", size="10 MB")
        client.list_files.return_value = FilePage(files=[f1])
        client.get_file.return_value = PikPakFile(
            id="f1",
            name="demo_full_long_name.mp4",
            kind="file",
            size="10 MB",
            modified="2026-12-06",
            download_url="https://dl.example/demo.mp4",
            play_url="https://play.example/demo.m3u8",
            play_resolution="1080p",
        )

        outputs: list[str] = []
        commands = iter(["1", "q"])
        browser = InteractiveBrowser(
            FileService(client),
            TransferService(client),
            input_fn=lambda _: next(commands),
            output_fn=outputs.append,
        )
        browser.run("")

        client.get_file.assert_called_once_with("f1", url_type="all", raw=False)
        rendered = "\n".join(outputs)
        self.assertIn("demo_full_long_name.mp4", rendered)
        self.assertIn("https://dl.example/demo.mp4", rendered)
        self.assertIn("播放地址 (1080p)：https://play.example/demo.m3u8", rendered)

    def test_batch_download_and_windows_output_dir(self) -> None:
        client = MagicMock(spec=PikPakClient)
        d1 = PikPakFile(id="d1", name="Sub", kind="folder")
        f1 = PikPakFile(id="f2", name="one.mp4", kind="file", size="1 MB")
        f2 = PikPakFile(id="f3", name="two.mp4", kind="file", size="2 MB")
        client.list_files.return_value = FilePage(files=[d1, f1, f2])
        client.download.side_effect = lambda ids, **kw: [Path(str(kw.get("output") or ids))]

        with tempfile.TemporaryDirectory() as tmp:
            win_sub = f"{tmp}\\downloads"
            quoted_sub = f'"{tmp}\\My Downloads"'
            outputs: list[str] = []
            commands = iter(["out", f"out {win_sub}", "d 1-2", "d all", f"out {quoted_sub}", "q"])
            browser = InteractiveBrowser(
                FileService(client),
                TransferService(client),
                input_fn=lambda _: next(commands),
                output_fn=outputs.append,
            )
            browser.run("")

            rendered = "\n".join(outputs)
            self.assertIn("当前保存目录：.", rendered)
            self.assertIn("已忽略 1 个文件夹", rendered)
            self.assertTrue(Path(win_sub).exists())
            self.assertEqual(browser._output_dir, Path(f"{tmp}\\My Downloads"))
            self.assertEqual(client.download.call_count, 3)

    def test_invalid_inputs_and_eof_exit(self) -> None:
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[PikPakFile(id="f1", name="a.mp4", kind="file")]
        )
        outputs: list[str] = []
        commands = iter(["99", "d 2-1", 'cd "unclosed', "unknown_cmd"])

        def next_cmd(_prompt: str) -> str:
            try:
                return next(commands)
            except StopIteration as exc:
                raise EOFError from exc

        browser = InteractiveBrowser(
            FileService(client),
            TransferService(client),
            input_fn=next_cmd,
            output_fn=outputs.append,
        )
        browser.run("")

        rendered = "\n".join(outputs)
        self.assertIn("无效编号：99", rendered)
        self.assertIn("范围超出有效编号", rendered)
        self.assertIn("指令格式错误", rendered)
        self.assertIn("未知指令：unknown_cmd", rendered)
        self.assertIn("已退出浏览器", rendered)


class FileCommandPhase2Tests(unittest.TestCase):
    """覆盖 `pk file browse` 与 `pk file ls` 翻页增强。"""

    def test_ls_all_combines_pages_and_formats(self) -> None:
        client = MagicMock(spec=PikPakClient)
        p1 = FilePage(
            files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="1 MB")],
            next_page_token="tok2",
        )
        p2 = FilePage(
            files=[PikPakFile(id="f2", name="b.mp4", kind="file", size="2 MB")],
            next_page_token=None,
        )
        client.list_files.side_effect = [p1, p2]
        res_json = _invoke_client(["file", "ls", "--all", "--json"], client)
        self.assertEqual(res_json.exit_code, 0, res_json.output)
        payload = json.loads(res_json.output)
        self.assertEqual([item["id"] for item in payload["files"]], ["f1", "f2"])
        self.assertIsNone(payload["next_page_token"])

        client.list_files.side_effect = [p1, p2]
        res_id = _invoke_client(["file", "ls", "-a", "--id-only", "--type", "file"], client)
        self.assertEqual(res_id.exit_code, 0, res_id.output)
        self.assertEqual(res_id.output.strip().splitlines(), ["f1", "f2"])

    def test_ls_mutual_exclusions(self) -> None:
        client = MagicMock(spec=PikPakClient)
        for args in (
            ["file", "ls", "--all", "--token", "t1"],
            ["file", "ls", "-i", "--all"],
            ["file", "ls", "-i", "--json"],
        ):
            res = _invoke_client(args, client)
            self.assertEqual(res.exit_code, 1, args)
            self.assertIn("不能同时使用", res.output)

    def test_ls_next_page_prompt_uses_resolved_id(self) -> None:
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="dir_123", name="Action", kind="folder")]),
            FilePage(
                files=[PikPakFile(id="f1", name="clip.mp4", kind="file", size="5 MB")],
                next_page_token="next_tok",
            ),
        ]

        res = _invoke_client(
            ["file", "ls", "/Action", "-l", "25", "--type", "file", "--short"],
            client,
        )
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn(
            '下一页命令：pk file ls dir_123 -t "next_tok" -l 25 --type file --short',
            res.output,
        )
        self.assertIn("-i", res.output)
        self.assertIn("-a", res.output)

    def test_ls_next_page_prompt_omits_root_and_suppressed_in_id_only(self) -> None:
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[PikPakFile(id="f1", name="root.mp4", kind="file", size="1 MB")],
            next_page_token="root_tok",
        )
        res = _invoke_client(["file", "ls"], client)
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn('下一页命令：pk file ls -t "root_tok"', res.output)

        res_id = _invoke_client(["file", "ls", "--id-only"], client)
        self.assertEqual(res_id.exit_code, 0, res_id.output)
        self.assertNotIn("下一页命令", res_id.output)

    def test_browse_and_ls_interactive_default_limit(self) -> None:
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(files=[])

        with patch("builtins.input", return_value="q"):
            res_browse = _invoke_client(["file", "browse"], client)
            self.assertEqual(res_browse.exit_code, 0, res_browse.output)
            client.list_files.assert_called_with("", limit=20, token=None, kind=None)

            client.list_files.reset_mock()
            res_ls_i = _invoke_client(["file", "ls", "-i"], client)
            self.assertEqual(res_ls_i.exit_code, 0, res_ls_i.output)
            client.list_files.assert_called_with("", limit=20, token=None, kind=None)
