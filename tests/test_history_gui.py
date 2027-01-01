"""Display-only Tk exercise. All paths point at an empty temporary installation."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import cleanup_history as history
from app import manager_gui as gui


class HistoryWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for folder in ("data", "logs"):
            (self.base / folder).mkdir()
        self.ids = [f"99{n:010}1010" for n in range(1, 23)]
        self.missing = [self.ids[n - 1] for n in (4, 7, 8)]
        gui.save_account_ids(self.base, "\n".join(self.ids))
        self.scan_path = self.base / "data" / "last_project_monitor_scan.json"
        self.write_scan(self.missing)
        for guard in (patch("subprocess.check_output", return_value=""),
                      patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network")),
                      patch.object(gui.project_monitor, "QianchuanClient", side_effect=AssertionError("unexpected client"))):
            guard.start()
            self.addCleanup(guard.stop)
        try:
            self.ui = gui.ManagerApp(self.base)
        except gui.tk.TclError as exc:
            if "display" in str(exc).lower():
                self.skipTest("Tk requires an available display")
            raise
        self.addCleanup(self.ui.destroy)
        self.ui.withdraw()
        self.ui.update_idletasks()

    def write_scan(self, missing):
        self.scan_path.write_text(json.dumps({
            "generated_at": "2026-09-15T15:00:00",
            "accounts": [{"advertiser_id": aid, "project_count": 0} for aid in self.ids if aid not in missing],
            "account_errors": {aid: "无查询权限" for aid in missing},
        }), encoding="utf-8")

    def test_account_markers_filter_selection_clear_and_dont_change_inputs(self):
        ui = self.ui
        self.assertEqual(ui.metric_vars["accounts"].get(), "19 / 22")
        self.assertTrue(all(a in ui.account_alert.cget("text") for a in self.missing))
        ui.account_alert.invoke()
        self.assertEqual(list(ui.check_tree.get_children())[:3], self.missing)
        self.assertEqual(len(ui.account_text.tag_ranges("missing")), 6)
        ui.only_missing.set(True)
        ui.refresh_accounts()
        self.assertEqual(list(ui.check_tree.get_children()), self.missing)
        ui.check_tree.selection_set(self.missing[-1])
        ui.locate_account(None)
        self.assertEqual(ui.account_text.index("insert"), "8.0")
        ui.show_page("cleanup")
        self.assertIn(self.ids[0], ui.cleanup_account.get())
        self.write_scan([])
        ui.account_text.delete("1.0", "end")
        ui.refresh_all()
        self.assertEqual(ui.metric_vars["accounts"].get(), "22 / 22")
        self.assertFalse(ui.account_alert.winfo_manager())
        self.assertFalse(ui.check_tree.get_children())
        self.assertFalse(ui.account_text.tag_ranges("missing"))
        self.assertFalse(ui.account_text.get("1.0", "end").strip())
        self.assertEqual(gui.load_account_ids(self.base), self.ids)

    def test_history_filter_and_expiry_clear_details_without_touching_guard(self):
        ui = self.ui
        now = datetime.now()
        past = now - timedelta(hours=1)
        path = self.base / "logs" / f"project_cleanup_{past:%Y%m%d}.jsonl"
        guard = self.base / "data" / "project_cleanup_pending.json"
        guard.write_bytes(b"{}")
        ui.show_page("history")
        self.assertIn("没有清理记录", ui.history_hint.cget("text"))
        with path.open("w", encoding="utf-8") as stream:
            for idx, aid in enumerate(self.ids[:2]):
                stamp = (past + timedelta(seconds=idx)).strftime(history.TIME_FORMAT)
                batch = dict(time=stamp, new_name="模拟目标", project_ids=[1, 2],
                             projects=[dict(project_id=i, name=f"模拟项目{i}") for i in (1, 2)])
                for event in [dict(event="准备清理", batch=batch), dict(event="清理后复查", missing=[1])]:
                    stream.write(json.dumps(dict(time=stamp, account=aid, **event)) + "\n")
        original = path.read_bytes()
        ui.refresh_history()
        self.assertEqual(len(ui.history_tree.get_children()), 2)
        self.assertIn("已移除 2 个", ui.history_stats.cget("text"))
        ui.history_account.set(self.ids[0])
        ui.refresh_history()
        self.assertEqual(len(ui.history_tree.get_children()), 1)
        self.assertIn("已移除 1 个", ui.history_stats.cget("text"))
        self.assertEqual(ui.history_projects.set("1", "result"), "仍在列表")
        ui.history_projects.selection_set("0")
        with patch.object(gui.messagebox, "showinfo") as info:
            ui.history_project_info(None)
            self.assertIn(self.ids[0], info.call_args.args[1])
        with patch.object(history.time, "time", return_value=now.timestamp() + 72 * 3600):
            ui.refresh_history()
        self.assertFalse(ui.history_tree.get_children())
        self.assertFalse(ui.history_projects.get_children())
        self.assertEqual(ui.history_account.get(), "全部账户")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(guard.read_bytes(), b"{}")
        self.assertFalse((self.base / "config").exists())
