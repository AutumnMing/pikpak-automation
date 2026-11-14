"""CloudTaskService 单元测试."""

import unittest
from typing import Any
from unittest.mock import MagicMock, call

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import PikPakTask, TaskPage
from pikpak_automation.services.cloud_task_service import CloudTaskService


class CloudTaskServiceTests(unittest.TestCase):
    def setUp(self):
        self.client: Any = MagicMock(spec=PikPakClient)
        self.service = CloudTaskService(self.client)

    def test_add_delegates(self):
        self.client.add_cloud_task.return_value = {"task_id": "t1", "file_name": "x"}

        result = self.service.add("magnet:?xt=abc", parent_id="p1")

        self.assertEqual(result["task_id"], "t1")
        self.client.add_cloud_task.assert_called_once_with("magnet:?xt=abc", parent_id="p1")

    def test_list_delegates(self):
        page = TaskPage(tasks=[PikPakTask(id="t1")])
        self.client.list_tasks.return_value = page

        result = self.service.list_tasks(
            status="running",
            limit=5,
            token="tok",
            task_type="offline",
        )

        self.assertIs(result, page)
        self.client.list_tasks.assert_called_once_with(
            status="running",
            limit=5,
            token="tok",
            task_type="offline",
        )

    def test_iter_tasks_follows_pagination(self):
        self.client.list_tasks.side_effect = [
            TaskPage(tasks=[PikPakTask(id="t1")], next_page_token="n"),
            TaskPage(tasks=[PikPakTask(id="t2")]),
        ]

        tasks = list(self.service.iter_tasks(status="complete", page_size=5))

        self.assertEqual([task.id for task in tasks], ["t1", "t2"])
        self.assertEqual(
            self.client.list_tasks.call_args_list,
            [
                call(status="complete", limit=5, token=None, task_type="offline"),
                call(status="complete", limit=5, token="n", task_type="offline"),
            ],
        )

    def test_get_delete_and_watch_delegate(self):
        self.client.get_task.return_value = PikPakTask(id="t1")
        self.client.delete_tasks.return_value = {"status": "ok"}
        stream = object()
        self.client.watch_task.return_value = stream

        self.assertEqual(self.service.get("t1").id, "t1")
        self.assertEqual(
            self.service.delete(["t1", "t2"], delete_files=True),
            {"status": "ok"},
        )
        self.assertIs(self.service.watch("t1"), stream)
        self.client.get_task.assert_called_once_with("t1")
        self.client.delete_tasks.assert_called_once_with(["t1", "t2"], delete_files=True)
        self.client.watch_task.assert_called_once_with("t1")


if __name__ == "__main__":
    unittest.main()
