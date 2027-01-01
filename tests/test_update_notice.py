import json
import queue
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from app import manager_gui as gui
from app import update_notice as notice


class UpdateNoticeTests(unittest.TestCase):
    def request(self, version, current="2.0.7", url=notice.MANIFEST_URL, raw=None):
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.geturl.return_value = url
        reply.read.return_value = raw if raw is not None else json.dumps({"version": version}).encode()
        with patch.object(notice, "urlopen", return_value=reply) as send:
            result = notice.newer_version(current)
            req = send.call_args.args[0]
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.full_url, notice.MANIFEST_URL)
            self.assertIsNone(req.data)
            self.assertEqual(set(req.headers), {"Accept", "Cache-control"})
            return result

    def test_numeric_and_four_part_versions(self):
        self.assertEqual(self.request("2.0.10"), "2.0.10")
        self.assertEqual(self.request("2.0.7.1"), "2.0.7.1")
        self.assertEqual(self.request("2.0.7", current="2.0.5"), "2.0.7")
        for v in ("2.0.5", "2.0.7", "2.0.7.0"):
            self.assertIsNone(self.request(v))

    def test_invalid_response_is_not_an_installer(self):
        for v in (None, 7, "v2.0.9", "../2.0.9", "0.1", "2.0.7\n", "2.0.7.1.1"):
            with self.assertRaises(ValueError):
                self.request(v)
        for bad in (b"\xff", b"{}", b"[1]", b"x" * (notice.MAX_BYTES + 1)):
            with self.assertRaises(ValueError):
                self.request(None, raw=bad)
        with self.assertRaises(ValueError):
            self.request("2.0.9", url="https://example.invalid/latest.json")

    def test_enabled_only_for_opted_in_installation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = root / "app"
            app.mkdir()
            self.assertFalse(notice.enabled(app))
            self.assertIn("手动", notice.instructions(app, "2.0.8"))
            (root / "updater").mkdir()
            for name in ("Start.cmd", "updater/UpdateAgent.exe", "updater/updater-config.json"):
                (root / name).touch()
            self.assertFalse(notice.enabled(app))
            self.assertIn("已关闭", notice.instructions(app, "2.0.8"))
            (root / "updater/enabled.flag").touch()
            self.assertTrue(notice.enabled(app))
            self.assertIn("安全停止", notice.instructions(app, "2.0.8"))
            self.assertFalse(notice.enabled(root / "app.previous"))

    def test_check_failure_does_not_block_future_checks(self):
        form = SimpleNamespace(version="2.0.7", update_results=queue.Queue(), update_button=Mock(),
                               update_busy=True, update_available=None)
        with patch.object(notice, "newer_version", side_effect=IncompleteRead(b"")):
            gui.ManagerApp._fetch_update(form)
        with patch.object(gui.messagebox, "showwarning") as alert:
            gui.ManagerApp._show_update(form, False)
            alert.assert_not_called()
        self.assertFalse(form.update_busy)
        form.update_results.put((True, "2.0.8"))
        with patch.object(gui.messagebox, "showinfo") as alert:
            gui.ManagerApp._show_update(form, False)
            alert.assert_not_called()
        self.assertEqual(form.update_available, "2.0.8")
        self.assertIn("2.0.8", form.update_button.config.call_args.kwargs["text"])
