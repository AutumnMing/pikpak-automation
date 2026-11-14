"""ShareService 单元测试."""

import unittest
from typing import Any
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import (
    RestoreResult,
    ShareHistoryPage,
    ShareHistoryRecord,
    ShareInfo,
    SharePage,
)
from pikpak_automation.services.share_service import ShareService


class ShareServiceTests(unittest.TestCase):
    def setUp(self):
        self.client: Any = MagicMock(spec=PikPakClient)
        self.service = ShareService(self.client)

    def test_create_delegates(self):
        self.client.create_share.return_value = ShareInfo(share_id="s1")

        result = self.service.create(
            ["f1", "f2"],
            title="T",
            expiration=7,
            password="pw",
            restore_limit=10,
        )

        self.assertEqual(result.share_id, "s1")
        self.client.create_share.assert_called_once_with(
            ["f1", "f2"],
            title="T",
            expiration=7,
            password="pw",
            random_password=False,
            restore_limit=10,
        )

    def test_list_get_restore_delete_and_history_delegate(self):
        self.client.list_shares.return_value = SharePage()
        self.client.get_share.return_value = ShareInfo(title="T")
        self.client.restore_share.return_value = RestoreResult(restore_status="accepted")
        self.client.delete_shares.return_value = {"status": "ok"}
        self.client.share_history.return_value = ShareHistoryPage(
            records=[ShareHistoryRecord(id="r1")]
        )

        self.assertIsInstance(self.service.list_shares(limit=5, token="tok"), SharePage)
        self.assertEqual(
            self.service.get("s1", password="pw", parent_id="p1").title,
            "T",
        )
        self.assertEqual(
            self.service.restore("s1", file_ids="f1,f2").restore_status,
            "accepted",
        )
        self.assertEqual(self.service.delete(["s1", "s2"]), {"status": "ok"})
        self.assertEqual(
            self.service.history(limit=5, token="tok").records[0].id,
            "r1",
        )

        self.client.list_shares.assert_called_once_with(limit=5, token="tok")
        self.client.get_share.assert_called_once_with(
            "s1",
            password="pw",
            parent_id="p1",
            limit=100,
            token=None,
        )
        self.client.restore_share.assert_called_once_with(
            "s1",
            password=None,
            parent_id=None,
            file_ids="f1,f2",
        )
        self.client.delete_shares.assert_called_once_with(["s1", "s2"])
        self.client.share_history.assert_called_once_with(limit=5, token="tok")


if __name__ == "__main__":
    unittest.main()
