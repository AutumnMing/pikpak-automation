"""CommandExecutor 单元测试。"""

import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pikpak_automation.adapters.pikpak.executor import (
    CliNotFoundError,
    CommandExecutor,
    CommandExecutorError,
    CommandResult,
    CommandTimeoutError,
)


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.executor = CommandExecutor(executable=sys.executable, default_timeout=10)

    def test_execute_returns_stdout(self):
        result = self.executor.execute(["-c", "print('hello')"])
        self.assertTrue(result.ok)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "hello")
        self.assertGreaterEqual(result.duration, 0)

    def test_execute_returns_nonzero_without_raising(self):
        result = self.executor.execute(
            ["-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(3)"]
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, 3)
        self.assertIn("boom", result.stderr)

    def test_execute_timeout_raises_with_partial_output(self):
        with self.assertRaises(CommandTimeoutError) as ctx:
            self.executor.execute(
                ["-c", "import sys; print('partial', flush=True); import time; time.sleep(10)"],
                timeout=0.5,
            )
        self.assertIn("超时", str(ctx.exception))
        self.assertIn("partial", ctx.exception.result.stdout)

    def test_execute_rejects_plain_string_args(self):
        with self.assertRaises(TypeError):
            self.executor.execute("ls")

    def test_execute_applies_env_overrides(self):
        executor = CommandExecutor(
            executable=sys.executable,
            env={"PIKPAK_TOKEN": "test-token"},
        )
        result = executor.execute(["-c", "import os; print(os.environ.get('PIKPAK_TOKEN', ''))"])
        self.assertEqual(result.stdout.strip(), "test-token")

    def test_missing_explicit_executable_raises(self):
        executor = CommandExecutor(executable="definitely-not-a-real-pikpak-cli")
        with self.assertRaises(CliNotFoundError):
            executor.execute(["version"])


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.executor = CommandExecutor(executable=sys.executable)

    def test_stream_collects_stdout_and_stderr(self):
        stream = self.executor.execute_stream(
            [
                "-c",
                "import sys; print('out-1', flush=True); "
                "print('err-1', file=sys.stderr, flush=True); print('out-2')",
            ]
        )
        events = list(stream)
        self.assertEqual(stream.wait(timeout=10), 0)
        stdout = [event.text for event in events if event.stream == "stdout"]
        stderr = [event.text for event in events if event.stream == "stderr"]
        self.assertEqual(stdout, ["out-1", "out-2"])
        self.assertEqual(stderr, ["err-1"])

    def test_stream_yields_before_process_exits(self):
        stream = self.executor.execute_stream(
            ["-c", "import time; print('first', flush=True); time.sleep(30)"]
        )
        try:
            event = next(stream)
            self.assertEqual(event.text, "first")
            self.assertIsNone(stream.process.poll())
        finally:
            stream.close()

    def test_wait_without_consuming_events_does_not_deadlock(self):
        stream = self.executor.execute_stream(["-c", "print('buffered')"])
        self.assertEqual(stream.wait(timeout=10), 0)

    def test_stream_splits_carriage_returns(self):
        stream = self.executor.execute_stream(
            [
                "-c",
                "import sys; "
                "sys.stdout.write('10%\\r'); sys.stdout.flush(); "
                "sys.stdout.write('20%\\r'); sys.stdout.flush(); "
                "sys.stdout.write('30%\\n'); sys.stdout.flush()",
            ]
        )
        events = list(stream)
        self.assertEqual(stream.wait(timeout=10), 0)
        self.assertEqual([event.text for event in events], ["10%", "20%", "30%"])

    def test_read_event_times_out_without_ending_stream(self):
        stream = self.executor.execute_stream(["-c", "import time; time.sleep(30)"])
        try:
            self.assertIsNone(stream.read_event(timeout=0.2))
            self.assertFalse(stream.ended)
        finally:
            stream.close()
        self.assertTrue(stream.ended)

    def test_terminate_stops_running_process(self):
        stream = self.executor.execute_stream(["-c", "import time; time.sleep(30)"])
        try:
            started = time.monotonic()
            self.executor.terminate(stream.process)
            self.assertLess(time.monotonic() - started, 10)
            self.assertIsNotNone(stream.process.poll())
        finally:
            stream.close()

    def test_terminate_on_finished_process_is_noop(self):
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=10)
        self.executor.terminate(process)

    def test_stream_pty_reports_tty_and_splits_progress(self):
        stream = self.executor.execute_stream(
            [
                "-c",
                "import sys; "
                "print('tty=' + str(sys.stderr.isatty()), flush=True); "
                "sys.stderr.write('10%\\r20%\\n'); sys.stderr.flush()",
            ],
            pty=True,
        )
        events = list(stream)
        self.assertEqual(stream.wait(timeout=10), 0)
        joined = "\n".join(event.text for event in events)
        self.assertIn("tty=True", joined)
        self.assertIn("10%", joined)
        self.assertIn("20%", joined)

    def test_stream_pty_close_terminates_process(self):
        stream = self.executor.execute_stream(
            ["-c", "import time; print('ready', flush=True); time.sleep(30)"],
            pty=True,
        )
        try:
            event = stream.read_event(timeout=5)
            self.assertIsNotNone(event)
        finally:
            started = time.monotonic()
            stream.close()
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(stream.ended)


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.executor = CommandExecutor(executable=sys.executable)

    def test_check_version_parses_output(self):
        fake = CommandResult(stdout="pikpak version v1.2.3\n")
        with patch.object(self.executor, "execute", return_value=fake) as mocked:
            self.assertEqual(self.executor.check_version(), "1.2.3")
        mocked.assert_called_once_with(["version"])

    def test_check_version_raises_on_failure(self):
        fake = CommandResult(returncode=1, stderr="boom")
        with (
            patch.object(self.executor, "execute", return_value=fake),
            self.assertRaises(CommandExecutorError),
        ):
            self.executor.check_version()

    def test_check_version_raises_on_unparsable_output(self):
        fake = CommandResult(stdout="no version here\n")
        with (
            patch.object(self.executor, "execute", return_value=fake),
            self.assertRaises(CommandExecutorError),
        ):
            self.executor.check_version()


def _find_real_cli() -> str | None:
    found = shutil.which("pikpak")
    if found:
        return found
    executable = Path.home() / ".pikpak" / "pikpak.exe"
    return str(executable) if executable.is_file() else None


@unittest.skipUnless(_find_real_cli(), "本机未安装 pikpak CLI")
class RealCliTests(unittest.TestCase):
    def test_check_version_against_installed_cli(self):
        version = CommandExecutor().check_version()
        self.assertRegex(version, r"^\d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
