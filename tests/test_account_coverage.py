"""Saved account comparisons use synthetic IDs, not a real account list."""
import json
import tempfile
import unittest
from pathlib import Path

from app import status_panel as panel


class CoverageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (self.base / "data").mkdir()
        self.ids = [f"99{i:010}1010" for i in range(1, 23)]  # Every suffix is identical.
        self.missing = [self.ids[i - 1] for i in (4, 7, 8)]
        self.saved = self.base / "账户ID.txt"
        self.saved.write_text("\n".join(self.ids), encoding="utf-8-sig")
        self.rows = [dict(advertiser_id=int(aid), project_count=n % 11)
                     for n, aid in enumerate(self.ids) if aid not in self.missing]
        self.scan = {"generated_at": "2026-10-04T12:00:00", "accounts": self.rows,
                     "account_errors": {aid: "无查询权限" for aid in self.missing}}

    def save(self, failures=None):
        for name, content in [("last_project_monitor_scan.json", self.scan), ("failure_queue.json", failures or [])]:
            (self.base / "data" / name).write_text(json.dumps(content), encoding="utf-8")

    def test_full_ids_saved_order_and_zero_projects_in_a_22_account_scan(self):
        self.save()
        dashboard = panel.collect_status(self.base, process_rows=[])
        status = panel.collect_account_status(self.base)
        result = status["coverage"]
        self.assertEqual(dashboard["coverage"], result)
        self.assertTrue(result["manual"])
        self.assertEqual(len(result["rows"]), 22)
        self.assertEqual(result["detected"], 19)
        self.assertEqual([item["position"] for item in result["missing"]], [4, 7, 8])
        self.assertEqual([item["account"] for item in result["missing"]], self.missing)
        self.assertTrue(all(item["count"] is None for item in result["missing"]))
        self.assertEqual(result["rows"][0]["state"], "ok")
        self.assertEqual(result["rows"][0]["count"], 0)
        rendered = panel.render_account_status(status)
        for aid in self.missing:
            self.assertIn(aid, rendered)
        self.assertIn("无查询权限", rendered)

    def test_pending_before_first_scan_and_newly_saved_id_is_not_a_failure(self):
        pending = panel.collect_account_status(self.base)["coverage"]
        self.assertEqual((pending["detected"], pending["pending"], pending["missing"]), (0, 22, []))
        del self.scan["account_errors"][self.missing[0]]
        self.save()
        state = panel.collect_account_status(self.base)["coverage"]
        self.assertEqual(state["pending"], 1)
        self.assertEqual(len(state["missing"]), 2)

    def test_legacy_queue_permission_only_for_query_and_partial_is_still_detected(self):
        del self.scan["account_errors"]
        self.save([
            {"stage": "scan_account", "advertiser_id": self.missing[0], "last_error": "No permission for test"},
            {"stage": "create_project_and_promotion", "advertiser_id": self.missing[1], "last_error": "permission"},
            {"stage": "scan_account", "advertiser_id": self.missing[2], "last_error": "timed out"},
            {"stage": "scan_account", "advertiser_id": self.ids[1], "last_error": "unit count failed"},
        ])
        result = panel.collect_account_status(self.base)["coverage"]
        self.assertEqual([r["reason"] for r in result["missing"]], ["无查询权限", "本轮未返回结果", "网络异常"])
        self.assertEqual(result["rows"][1]["state"], "partial")
        self.assertEqual(result["detected"], 19)
        self.assertNotIn("No permission for test", str(result))

    def test_new_scan_wins_over_stale_queue_and_recovery_clears_old_red_mark(self):
        self.rows.extend(dict(advertiser_id=aid, project_count=0) for aid in self.missing)
        self.scan["account_errors"] = {}
        self.rows[0]["incomplete_units"] = True
        self.save([{"stage": "scan_account", "advertiser_id": self.missing[0], "last_error": "permission"}])
        result = panel.collect_account_status(self.base)["coverage"]
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["detected"], 22)
        self.assertEqual(result["rows"][0]["state"], "partial")
        self.assertEqual(result["rows"][3]["state"], "ok")

    def test_duplicates_and_removed_accounts_dont_inflate_counts(self):
        self.saved.write_text("\n".join([self.ids[0], self.ids[0], self.missing[2]]))
        state = panel.account_coverage(self.base, self.scan)
        self.assertEqual(len(state["rows"]), 2)
        self.assertEqual(state["detected"], 1)
        self.assertEqual(state["missing"][0]["account"], self.missing[2])

    def test_discovery_mode_includes_only_actual_scan_results(self):
        self.saved.unlink()
        coverage = panel.account_coverage(self.base, self.scan)
        self.assertFalse(coverage["manual"])
        self.assertEqual(len(coverage["rows"]), 22)
        self.assertEqual(coverage["detected"], 19)
        self.assertEqual(len(coverage["missing"]), 3)

    def test_no_access_token_or_exception_message_in_reasons(self):
        for error, expected in [("access_token invalid: private data", "授权异常"),
                                ("project list failed: advertiser has no permission", "无查询权限"),
                                ("未授权该账户", "无查询权限"), ("connection reset", "网络异常"),
                                ("unknown error, do not reuse text", "查询失败")]:
            with self.subTest(error=error):
                self.assertEqual(panel.account_error_reason(error), expected)
