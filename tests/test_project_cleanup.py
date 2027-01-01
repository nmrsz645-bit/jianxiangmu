"""Synthetic accounts only. No network or installed client data is used."""
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from app import cleanup_history as history
from app import project_cleanup as cleanup
from app import project_monitor as monitor


def project(n, *, account=12, name=None, units=1):
    return {
        "project_id": n, "advertiser_id": account, "name": name or f"组{n}_1",
        "project_create_time": (datetime(2026, 1, 1) + timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S"),
        "status": "PROJECT_STATUS_ENABLE", "status_first": "PROJECT_STATUS_ENABLE",
        "opt_status": "ENABLE", "unit_count": units,
    }


def inventory(count=30):
    rows = [project(n) for n in range(1, count + 1)]
    rows[-1].update(name="本次重建_8", unit_count=88)
    return rows


def ids(rows):
    return [p["project_id"] for p in rows]


class RuleTests(unittest.TestCase):
    def test_order_by_platform_time_across_groups_not_id_name_or_status(self):
        rows = inventory()
        rows[0].update(name="2099-12-31_99", project_create_time="2026-06-01 00:00:00")
        rows[1].update(status_first="PROJECT_STATUS_DISABLE", opt_status="DISABLE")
        rows[6].update(project_create_time="2025-12-31 00:00:00")
        rows[7].update(project_create_time=rows[5]["project_create_time"])
        plan = cleanup.oldest_projects("12", list(reversed(rows)), {30})
        self.assertEqual(ids(plan), [7, 2, 3, 4, 5, 6])

    def test_exclude_deleted_protected_and_unknown_dates_never_guess(self):
        rows = inventory()
        rows[0]["status_first"] = "PROJECT_STATUS_DELETE"
        rows[1].pop("project_create_time")
        rows[2]["project_create_time"] = "2026-02-30 00:00:00"
        rows[3]["project_create_time"] = "2026-02-02"
        self.assertEqual(ids(cleanup.oldest_projects("12", rows, set(range(7, 31)))), [5, 6])

    def test_do_not_combine_accounts_or_accept_duplicate_ids(self):
        for update in [{"advertiser_id": 99}, {"project_id": 2}, {"project_id": 0},
                       {"advertiser_id": None}, {"project_id": 1.5}]:
            with self.subTest(update=update):
                rows = inventory()
                rows[0].update(update)
                with self.assertRaises(cleanup.CleanupError):
                    cleanup.oldest_projects("12", rows, {30})

    def test_default_and_invalid_settings_never_enable_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(cleanup.is_enabled(temp))
            cleanup.set_enabled(temp, True)
            self.assertTrue(cleanup.is_enabled(temp))
            path = Path(temp, "config", "project_cleanup.json")
            for text in ("{", "null", "[]", '{"enabled":"true"}', '{"enabled":1}'):
                path.write_text(text, encoding="utf-8")
                self.assertFalse(cleanup.is_enabled(temp))
            cleanup.set_enabled(temp, False)
            self.assertFalse(cleanup.is_enabled(temp))


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.deleted = []
        self.created = []
        self.copied = []
        self.events = []
        self.delete_limit = 6
        self.lose_response = False
        self.fail_create = False
        self.fail_copy = False
        self.fail_units = set()
        self.no_source = False

    def list_projects(self, account):
        self.events.append("list")
        return [dict(p) for p in self.rows if str(p["advertiser_id"]) == account]

    def count_units(self, account, pid):
        if pid in self.fail_units:
            raise RuntimeError("unit query failed")
        return next(p["unit_count"] for p in self.rows if p["project_id"] == pid)

    def list_promotions(self, account, pid):
        if self.no_source:
            return []
        return [{"advertiser_id": int(account), "project_id": pid, "promotion_id": 1000 + i,
                 "promotion_create_time": str(i)} for i in range(self.count_units(account, pid))]

    def delete_projects(self, account, project_ids):
        self.events.append("delete")
        self.deleted.append((account, list(project_ids)))
        success = list(project_ids)[:self.delete_limit]
        self.rows = [p for p in self.rows if p["project_id"] not in success]
        if self.lose_response:
            raise TimeoutError("status unknown")
        return {"code": 0, "data": {"project_ids": success, "errors": [
            {"project_id": p} for p in project_ids if p not in success
        ]}}

    def create_project(self, source, name):
        self.events.append("create")
        if self.fail_create:
            raise RuntimeError("create failed")
        new_id = max(ids(self.rows)) + 1
        self.rows.append(project(new_id, account=source["advertiser_id"], name=name, units=0))
        self.created.append(name)
        return {"data": {"project_id": new_id}}

    def create_promotion_from_latest(self, account, source, target):
        self.events.append("copy")
        if self.fail_copy:
            raise RuntimeError("copy failed")
        self.copied.append((account, source, target))
        next(p for p in self.rows if p["project_id"] == target)["unit_count"] = 1
        return {"data": {"promotion_id": 901}}


class ScanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.client = FakeClient(inventory())
        cleanup.set_enabled(self.base, True)
        network = patch("urllib.request.urlopen", side_effect=AssertionError("offline only"))
        network.start()
        self.addCleanup(network.stop)

    def scan(self, *, dry_run=False, accounts=None):
        with patch.object(monitor, "QianchuanClient", return_value=self.client):
            return monitor.run_once(self.base, root_account=accounts or ["12"], dry_run=dry_run)

    def due(self):
        pending = monitor.load_failure_queue(self.base)
        for task in pending:
            task["next_retry_at"] = 1
        monitor.save_failure_queue(self.base, pending)

    def test_full_delete_six_verify_vacancy_then_create_and_copy(self):
        self.scan()
        self.assertEqual(self.client.deleted, [("12", [1, 2, 3, 4, 5, 6])])
        self.assertEqual(self.client.created, ["本次重建_9"])
        self.assertEqual(self.client.copied, [("12", 30, 31)])
        self.assertEqual(len(self.client.rows), 25)
        events = self.client.events
        self.assertIn("list", events[events.index("delete") + 1:events.index("create")])
        self.assertEqual(monitor.load_failure_queue(self.base), [])

    def test_no_rebuild_no_cleanup_even_at_capacity(self):
        self.client.rows[-1]["unit_count"] = 87
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_below_capacity_and_deleted_project_do_not_trigger(self):
        self.client.rows[0]["status"] = "PROJECT_STATUS_DELETE"
        self.scan()
        self.assertFalse(self.client.deleted)
        self.assertEqual(self.client.created, ["本次重建_9"])

    def test_29_then_two_rebuilds_only_second_frees_space(self):
        self.client.rows = inventory(29)
        self.client.rows[27]["unit_count"] = 88
        self.scan()
        self.assertEqual(len(self.client.created), 2)
        self.assertEqual(len(self.client.deleted), 1)
        self.assertLess(self.client.events.index("create"), self.client.events.index("delete"))
        self.assertEqual(len(self.client.rows), 25)

    def test_dry_run_preview_without_remote_changes(self):
        result = self.scan(dry_run=True)
        self.assertFalse(self.client.deleted or self.client.created or self.client.copied)
        self.assertEqual(ids(result[0]["cleanup_preview"]), [1, 2, 3, 4, 5, 6])
        self.assertFalse(cleanup.pending_batches(self.base))
        self.assertEqual(history.read(self.base), ([], False))

    def test_disabled_never_deletes(self):
        cleanup.set_enabled(self.base, False)
        self.scan()
        self.assertFalse(self.client.deleted)

    def test_protect_every_rebuilding_source_even_if_oldest(self):
        self.client.rows[0]["unit_count"] = 88
        self.client.rows[2]["unit_count"] = 88
        self.scan()
        self.assertEqual(self.client.deleted, [("12", [2, 4, 5, 6, 7, 8])])
        self.assertEqual(len(self.client.copied), 3)

    def test_partial_deletion_makes_room_without_top_up(self):
        self.client.delete_limit = 2
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.rows), 29)
        rows, incomplete = history.read(self.base)
        self.assertFalse(incomplete)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].summary, "已移除 2 / 6")
        self.assertEqual(rows[0].outcome, "新项目已确认")
        self.assertEqual([rows[0].result(p) for p in rows[0].projects], ["已移除"] * 2 + ["仍在列表"] * 4)

    def test_history_can_recover_list_error_later_without_resending_delete(self):
        original = self.client.list_projects
        def listed(account):
            if self.client.deleted:
                raise TimeoutError("private response text")
            return original(account)
        self.client.list_projects = listed
        self.scan()
        before = history.read(self.base)[0][0]
        self.assertIsNone(before.removed)
        self.assertTrue(before.review_failed)
        self.assertNotIn("private response text", next((self.base / "logs").glob("*.jsonl")).read_text(encoding="utf-8"))
        self.client.list_projects = original
        self.due()
        self.scan()
        after, incomplete = history.read(self.base)
        self.assertFalse(incomplete)
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0].key, before.key)
        self.assertEqual(after[0].summary, "已移除 6 / 6")
        self.assertEqual(after[0].outcome, "新项目已确认")
        self.assertFalse(after[0].review_failed)
        self.assertEqual(len(self.client.deleted), 1)

    def test_timeout_no_repeat_across_new_scan_queue_and_restart(self):
        self.client.delete_limit = 0
        self.client.lose_response = True
        self.scan()
        self.assertEqual(len(cleanup.pending_batches(self.base)), 1)
        self.due()
        self.scan()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertFalse(self.client.created)
        self.client.rows = self.client.rows[1:]
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertFalse(cleanup.pending_batches(self.base))
        rows, incomplete = history.read(self.base)
        self.assertFalse(incomplete)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].removed, {"1"})

    def test_no_cleanup_on_incomplete_units_or_empty_source(self):
        self.client.fail_units = {5}
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)
        self.client.fail_units.clear()
        self.client.no_source = True
        self.due()
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_retry_create_after_successful_deletion_does_not_delete_again(self):
        self.client.fail_create = True
        self.scan()
        self.client.fail_create = False
        self.client.rows.extend(project(k) for k in range(41, 47))
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertFalse(self.client.created)
        self.client.rows.pop()
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(self.client.created, ["本次重建_9"])

    def test_copy_failure_only_retries_unit_not_project_or_cleanup(self):
        self.client.fail_copy = True
        self.scan()
        self.client.fail_copy = False
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.copied), 1)

    def test_no_mixing_between_accounts(self):
        self.client.rows += [project(i, account=34, units=88 if i == 60 else 1) for i in range(31, 61)]
        self.scan(accounts=["12", "34"])
        self.assertEqual(self.client.deleted, [("12", [1, 2, 3, 4, 5, 6]), ("34", [31, 32, 33, 34, 35, 36])])

    def test_preview_shows_oldest_below_limit_with_no_worker_side_effects(self):
        self.client.rows = inventory(24)
        self.client.rows[0]["unit_count"] = 92
        with patch.object(monitor, "QianchuanClient", return_value=self.client) as make, patch.object(
            monitor, "read_account_id_file", return_value=["12"]
        ):
            preview = monitor.preview_cleanup(self.base, "12")
        make.assert_called_once_with(self.base, read_only=True)
        self.assertEqual(preview["count"], 24)
        self.assertEqual(preview["rebuilds"], 2)
        self.assertEqual(ids(preview["projects"]), [2, 3, 4, 5, 6, 7])
        self.assertFalse(self.client.deleted or self.client.created or self.client.copied)
        self.assertFalse((self.base / "data").exists())

    def test_preview_cannot_query_an_account_outside_manual_scope(self):
        with patch.object(monitor, "QianchuanClient", return_value=self.client), patch.object(
            monitor, "read_account_id_file", return_value=["12"]
        ), self.assertRaises(cleanup.CleanupError):
            monitor.preview_cleanup(self.base, "34")
        self.assertEqual(self.client.events, [])

    def test_preview_skips_sources_and_targets_waiting_for_unit_retry(self):
        monitor.save_failure_queue(self.base, [{"stage": "create_project_and_promotion",
            "advertiser_id": "12", "source_project_id": 1, "new_project_id": 2, "new_name": "组2_1"}])
        with patch.object(monitor, "QianchuanClient", return_value=self.client), patch.object(
            monitor, "read_account_id_file", return_value=["12"]
        ):
            preview = monitor.preview_cleanup(self.base, "12")
        self.assertEqual(ids(preview["projects"]), [3, 4, 5, 6, 7, 8])
        self.assertEqual(len(monitor.load_failure_queue(self.base)), 1)

    def test_old_failed_creation_goes_through_current_full_scan_once(self):
        monitor.save_failure_queue(self.base, [{"stage": "create_project_and_promotion",
            "advertiser_id": "12", "source_project_id": 30, "new_name": "本次重建_9"}])
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(monitor.load_failure_queue(self.base), [])

    def test_stale_failure_and_threshold_change_do_not_delete(self):
        self.client.rows[-1]["unit_count"] = 45
        monitor.save_failure_queue(self.base, [{"stage": "create_project_and_promotion",
            "advertiser_id": "12", "source_project_id": 30, "new_name": "本次重建_9"}])
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)
        self.assertFalse(monitor.load_failure_queue(self.base))

    def test_fewer_than_six_eligible_still_rebuild(self):
        for row in self.client.rows[2:-1]:
            row.pop("project_create_time")
        self.scan()
        self.assertEqual(self.client.deleted, [("12", [1, 2])])
        self.assertEqual(len(self.client.rows), 29)

    def test_no_valid_dates_do_not_create_or_delete(self):
        for row in self.client.rows:
            row.pop("project_create_time")
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)
        self.assertFalse(cleanup.pending_batches(self.base))

    def test_pending_record_manual_recovery_requires_same_batch_and_idle_worker(self):
        self.client.delete_limit = 0
        self.scan()
        batch = cleanup.pending_batches(self.base)["12"]
        with self.assertRaises(cleanup.CleanupError):
            cleanup.acknowledge_batch(self.base, "12", {"new_name": "outdated"})
        with cleanup.scan_lock(self.base), self.assertRaises(cleanup.CleanupError):
            cleanup.acknowledge_batch(self.base, "12", batch)
        cleanup.acknowledge_batch(self.base, "12", batch)
        self.assertFalse(cleanup.pending_batches(self.base))
        self.assertEqual(len(self.client.deleted), 1)

    def test_conflicting_scan_cannot_start(self):
        with cleanup.scan_lock(self.base), self.assertRaises(cleanup.CleanupError):
            self.scan()
        self.assertFalse(self.client.events)

    def test_stop_during_scan_and_corrupt_guard_do_not_allow_deletion(self):
        (self.base / "data").mkdir()
        monitor.stop_file_path(self.base).write_text("stop", encoding="utf-8")
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)
        monitor.stop_file_path(self.base).unlink()
        (self.base / "data" / "project_cleanup_pending.json").write_text("{", encoding="utf-8")
        self.due()
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_new_target_appearing_during_scan_prevents_deletion(self):
        real = self.client.list_projects
        def changed(account):
            if self.client.events:
                self.client.rows.append(project(45, name="本次重建_9"))
            return real(account)
        self.client.list_projects = changed
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_account_rechecked_after_timeout_can_continue_when_space_exists(self):
        self.client.lose_response = True
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(self.client.created, ["本次重建_9"])
        self.assertFalse(cleanup.pending_batches(self.base))

    def test_account_change_during_final_unit_check_aborts_before_delete(self):
        active = ["12"]
        lookup = self.client.list_promotions
        def changed(account, pid):
            active[:] = ["34"]
            return lookup(account, pid)
        self.client.list_promotions = changed
        with patch.object(monitor, "QianchuanClient", return_value=self.client), patch.object(
            monitor, "read_account_id_file", side_effect=lambda _: list(active)
        ):
            monitor.run_once(self.base)
        self.assertFalse(self.client.deleted or self.client.created)

    def test_target_appears_during_last_unit_check_aborts_before_delete(self):
        lookup = self.client.list_promotions
        def changed(account, pid):
            self.client.rows.append(project(45, name="本次重建_9"))
            return lookup(account, pid)
        self.client.list_promotions = changed
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_missing_confirmation_even_when_success_response_never_deletes_again(self):
        def stale_response(account, project_ids):
            self.client.deleted.append((account, project_ids))
            return {"code": 0, "data": {"project_ids": project_ids}}
        self.client.delete_projects = stale_response
        self.scan()
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertFalse(self.client.created)
        self.assertIn("12", cleanup.pending_batches(self.base))
        rows, incomplete = history.read(self.base)
        self.assertFalse(incomplete)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].summary, "已移除 0 / 6")

    def test_duplicate_unit_rows_cannot_trigger_cleanup(self):
        self.client.list_promotions = lambda account, pid: [
            {"project_id": pid, "advertiser_id": int(account), "promotion_id": 100}
        ] * 88
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_no_repeat_after_process_interrupted_before_confirmation(self):
        def interrupt(account, project_ids):
            self.client.deleted.append((account, project_ids))
            raise KeyboardInterrupt
        self.client.delete_projects = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.scan()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertFalse(self.client.created)

    def test_successful_copy_updates_dashboard_to_reflect_actual_result(self):
        self.scan()
        summary = monitor.read_json(self.base / "data" / "last_project_monitor_scan.json")["accounts"][0]
        self.assertEqual(summary["project_count"], 25)
        self.assertFalse(set(ids(summary["projects"])) & set(range(1, 7)))
        self.assertIn("本次重建_9", [row["highest_name"] for row in summary["groups"]])

    def test_new_account_never_uses_old_batch(self):
        self.client.delete_limit = 0
        self.client.rows.extend(project(i, account=34, units=88 if i == 60 else 1) for i in range(31, 61))
        self.scan()
        self.client.delete_limit = 6
        self.scan(accounts=["34"])
        self.assertEqual([account for account, _ in self.client.deleted], ["12", "34"])
        self.assertIn("12", cleanup.pending_batches(self.base))
        self.assertNotIn("34", cleanup.pending_batches(self.base))

    def test_setting_disabled_during_last_get_cancels_delete(self):
        lookup = self.client.list_promotions
        def switched_off(account, pid):
            cleanup.set_enabled(self.base, False)
            return lookup(account, pid)
        self.client.list_promotions = switched_off
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_pending_target_is_protected_even_if_waiting_for_retry(self):
        monitor.save_failure_queue(self.base, [{"stage": "create_project_and_promotion",
            "advertiser_id": "12", "source_project_id": 1, "new_project_id": 2, "new_name": "组2_1",
            "next_retry_at": 9_999_999_999}])
        self.scan()
        self.assertEqual(self.client.deleted, [("12", [3, 4, 5, 6, 7, 8])])

    def test_stale_full_list_after_success_must_not_trigger_second_batch_or_duplicate(self):
        old_rows = [dict(row) for row in self.client.rows]
        original = self.client.list_projects
        self.client.list_projects = lambda account: old_rows if self.client.created else original(account)
        self.scan()
        self.assertIn("12", cleanup.pending_batches(self.base))
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.client.list_projects = original
        self.due()
        self.scan()
        self.assertFalse(cleanup.pending_batches(self.base))
        self.assertEqual(len(self.client.copied), 1)

    def test_new_project_id_missing_from_fresh_below_limit_list_not_created_twice(self):
        original = self.client.list_projects
        def delayed(account):
            return [row for row in original(account) if row["name"] != "本次重建_9"]
        self.client.list_projects = delayed
        self.scan()
        self.scan()
        self.assertEqual(self.client.created, ["本次重建_9"])
        self.assertIn("12", cleanup.pending_batches(self.base))

    def test_different_task_must_not_start_another_batch_after_timeout(self):
        self.client.delete_limit = 0
        self.client.lose_response = True
        self.client.rows[8]["unit_count"] = 88
        self.scan()
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertFalse(self.client.created)

    def test_lost_target_creation_response_recognizes_existing_target(self):
        create = self.client.create_project
        def timeout(source, name):
            create(source, name)
            raise TimeoutError("response lost")
        self.client.create_project = timeout
        self.scan()
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.copied), 1)
        self.assertFalse(cleanup.pending_batches(self.base))

    def test_preview_while_queue_is_corrupt_does_not_repair_or_write(self):
        (self.base / "data").mkdir()
        path = self.base / "data" / "failure_queue.json"
        path.write_text("{", encoding="utf-8")
        with patch.object(monitor, "QianchuanClient", return_value=self.client), patch.object(
            monitor, "read_account_id_file", return_value=["12"]
        ), self.assertRaises(cleanup.CleanupError):
            monitor.preview_cleanup(self.base, "12")
        self.assertEqual(path.read_text(encoding="utf-8"), "{")
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_corrupt_queue_cannot_discard_source_protection_before_real_scan(self):
        (self.base / "data").mkdir()
        path = self.base / "data" / "failure_queue.json"
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(cleanup.CleanupError):
            self.scan()
        self.assertEqual(path.read_text(encoding="utf-8"), "{")
        self.assertFalse(self.client.deleted or self.client.created)

    def test_failed_creation_after_deletion_and_restart_retries_without_more_deletes(self):
        self.client.fail_create = True
        self.scan()
        self.client.fail_create = False
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.copied), 1)
        self.assertFalse(cleanup.pending_batches(self.base))

    def test_guard_survives_queue_loss_after_creation_until_verified(self):
        original = self.client.create_promotion_from_latest
        def interrupt(*args):
            raise KeyboardInterrupt
        self.client.create_promotion_from_latest = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.scan()
        self.assertIn("12", cleanup.pending_batches(self.base))
        self.assertFalse(monitor.load_failure_queue(self.base))
        self.client.create_promotion_from_latest = original
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertEqual(len(self.client.copied), 1)
        self.assertFalse(cleanup.pending_batches(self.base))

    def test_at_most_one_batch_per_account_per_scan(self):
        for p in self.client.rows[16:]:
            p["unit_count"] = 88
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 6)
        self.assertEqual(len(self.client.rows), 30)

    def test_wrong_source_unit_account_never_frees_space(self):
        rows = self.client.list_promotions("12", 30)
        rows[0]["advertiser_id"] = 999
        self.client.list_promotions = lambda account, pid: rows
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_failure_before_guard_write_does_not_send_request(self):
        write = cleanup.write_atomic
        def fail_pending(path, value):
            if path.name == "project_cleanup_pending.json":
                raise OSError("no space")
            return write(path, value)
        with patch.object(cleanup, "write_atomic", side_effect=fail_pending):
            self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_check_inventory_after_partial_failure_before_any_retry(self):
        self.client.delete_limit = 0
        self.scan()
        self.assertTrue(cleanup.pending_batches(self.base))
        self.assertFalse(self.client.created)
        self.due()
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)

    def test_deleted_project_is_never_source(self):
        self.client.rows[-1]["status_first"] = "PROJECT_STATUS_DELETE"
        self.scan()
        self.assertFalse(self.client.deleted or self.client.created)

    def test_same_source_has_no_second_cleanup_when_copy_retry_waits(self):
        self.client.fail_copy = True
        self.scan()
        self.assertIn("12", cleanup.pending_batches(self.base))
        self.client.rows.extend(project(i) for i in range(34, 39))
        self.client.rows[-1]["unit_count"] = 88
        self.scan()
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(len(self.client.created), 1)
        self.assertFalse(self.client.copied)

    def test_preview_bypasses_invalid_timestamp_and_protects_pending_batch_source(self):
        self.client.delete_limit = 0
        self.client.rows[0]["unit_count"] = 88
        self.scan()
        self.client.rows[0]["unit_count"] = 1
        monitor.save_failure_queue(self.base, [])
        self.client.rows[1].pop("project_create_time")
        with patch.object(monitor, "QianchuanClient", return_value=self.client), patch.object(
            monitor, "read_account_id_file", return_value=["12"]
        ):
            preview = monitor.preview_cleanup(self.base, "12")
        self.assertEqual(ids(preview["projects"]), [3, 4, 5, 6, 7, 8])

    def test_failing_one_of_many_accounts_does_not_affect_other_accounts(self):
        accounts = [str(n) for n in range(10, 32)]
        self.client.rows = []
        for n in range(10, 32):
            group = inventory(30 if n % 2 else 29)
            for row in group:
                row["project_id"] += n * 100
                row["advertiser_id"] = n
            self.client.rows.extend(group)
        original = self.client.list_projects
        def listed(account):
            if account in ("10", "11", "12"):
                raise RuntimeError("permissions denied")
            return original(account)
        self.client.list_projects = listed
        self.scan(accounts=accounts)
        self.assertEqual(len(self.client.created), 19)
        self.assertEqual(len(self.client.deleted), 10)
        self.assertEqual(len(self.client.copied), 19)
        for account, batch in self.client.deleted:
            self.assertEqual(batch, [int(account)*100 + i for i in range(1, 7)])
            self.assertEqual(len(original(account)), 25)
        self.assertEqual(len(monitor.load_failure_queue(self.base)), 3)
        scan = monitor.read_json(self.base / "data" / "last_project_monitor_scan.json")
        self.assertEqual(scan["account_errors"], {str(i): "无查询权限" for i in (10, 11, 12)})
        self.assertEqual(len(scan["accounts"]), 19)
        self.assertEqual(len(history.read(self.base)[0]), 10)


class ApiTests(unittest.TestCase):
    def test_http_contract_full_flow_and_read_only_preview(self):
        """Exercise the actual client, JSON encoding, paging and both creation endpoints."""
        rows = inventory()
        calls = []
        writes = []

        def transport(request, timeout):
            parts = urlsplit(request.full_url)
            self.assertEqual(parts.netloc, "api.oceanengine.com")
            endpoint = parts.path.removeprefix("/open_api/v3.0/")
            calls.append(endpoint)
            if request.method == "GET":
                query = parse_qs(parts.query)
                self.assertEqual(query["advertiser_id"], ["12"])
                filters = json.loads(query["filtering"][0])
                page, size = int(query["page"][0]), int(query["page_size"][0])
                if endpoint == "project/list/":
                    self.assertEqual(filters, {"status": "PROJECT_STATUS_NOT_DELETE"})
                    items = list(reversed(rows))
                else:
                    self.assertEqual(endpoint, "promotion/list/")
                    pid = filters["project_id"]
                    items = [{"project_id": pid, "advertiser_id": 12, "promotion_id": i + 1,
                              "promotion_name": f"单元{i}", "promotion_create_time": f"2026-02-01 12:{i//60:02}:{i%60:02}"}
                             for i in reversed(range(88 if pid == 30 else 1))]
                data = {"list": items[(page - 1)*size:page*size],
                        "page_info": {"page": page, "total_number": len(items),
                                      "total_page": (len(items) + size - 1) // size}}
            else:
                self.assertEqual(request.method, "POST")
                writes.append(endpoint)
                body = json.loads(request.data)
                self.assertEqual(body["advertiser_id"], 12)
                if endpoint == "project/delete/":
                    self.assertEqual(body, {"advertiser_id": 12, "project_ids": [1, 2, 3, 4, 5, 6]})
                    rows[:] = rows[6:]
                    data = {"project_ids": body["project_ids"], "errors": []}
                elif endpoint == "project/create/":
                    self.assertEqual(len(rows), 24)
                    self.assertEqual(calls[-2], "project/list/")
                    self.assertEqual(body["name"], "本次重建_9")
                    rows.append(project(31, name=body["name"]))
                    data = {"project_id": 31}
                else:
                    self.assertEqual(endpoint, "promotion/create/")
                    self.assertEqual(body["name"], "单元87**1")
                    self.assertEqual(body["project_id"], 31)
                    data = {"promotion_id": 101}
            response = Mock()
            response.read.return_value = json.dumps({"code": 0, "data": data}).encode()
            return unittest.mock.MagicMock(__enter__=Mock(return_value=response))

        with tempfile.TemporaryDirectory() as name, patch("urllib.request.urlopen", side_effect=transport), patch.object(
            monitor.QianchuanClient, "_auth_headers", return_value={}
        ), patch.object(monitor, "read_account_id_file", return_value=["12"]):
            base = Path(name)
            cleanup.set_enabled(base, True)
            (base / "data").mkdir()
            # No auth material: the HTTP transport is entirely in memory.
            monitor.write_json(base / "config" / "qianchuan_config.json", {})
            monitor.write_json(base / "data" / "tokens.json", {})
            preview = monitor.preview_cleanup(base, "12")
            self.assertEqual(ids(preview["projects"]), [1, 2, 3, 4, 5, 6])
            self.assertFalse(writes)
            self.assertFalse((base / "logs").exists())
            report = monitor.run_once(base)
            self.assertEqual(writes, ["project/delete/", "project/create/", "promotion/create/"])
            self.assertEqual(report[0]["promotion_id"], 101)
            self.assertEqual(len(rows), 25)
            audit = next((base / "logs").glob("project_cleanup_*.jsonl"))
            records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(records[0]["batch"]["project_ids"], [1, 2, 3, 4, 5, 6])
            self.assertEqual(records[1]["count"], 24)
            self.assertFalse(cleanup.pending_batches(base))

    def test_promotion_pages_do_not_overcount_duplicate_or_incomplete_rows(self):
        client = monitor.QianchuanClient.__new__(monitor.QianchuanClient)
        rows = [{"promotion_id": i + 1} for i in range(20)]
        for last in ([rows[0]], []):
            client.request = Mock(side_effect=[
                {"code": 0, "data": {"list": rows, "page_info": {"total_number": 21, "page": 1}}},
                {"code": 0, "data": {"list": last, "page_info": {"total_number": 21, "page": 2}}},
            ])
            with self.assertRaises(cleanup.CleanupError):
                client.list_promotions("12", 20)

    def test_preview_client_rejects_writes_even_on_expiry(self):
        client = monitor.QianchuanClient.__new__(monitor.QianchuanClient)
        client.read_only = True
        client.tokens = {"expires_at": 0}
        with patch("urllib.request.urlopen") as transport:
            with self.assertRaises(cleanup.CleanupError):
                client.request("POST", cleanup.DELETE_PATH, body={})
            with self.assertRaises(cleanup.CleanupError):
                client.list_projects("12")
        transport.assert_not_called()

    def test_project_list_requires_consistent_complete_pages(self):
        client = monitor.QianchuanClient.__new__(monitor.QianchuanClient)
        def page(index, row, total=2):
            return {"code": 0, "data": {"list": [project(row)], "page_info": {
                "page": index, "total_page": 2, "total_number": total}}}
        client.request = Mock(side_effect=[page(1, 1), page(2, 2)])
        self.assertEqual(ids(client.list_projects("12")), [1, 2])
        self.assertEqual(json.loads(client.request.call_args.kwargs["params"]["filtering"]),
                         {"status": "PROJECT_STATUS_NOT_DELETE"})
        for second in (page(2, 1), page(2, 2, 3), page(1, 2), {"code": 0, "data": {}}):
            client.request = Mock(side_effect=[page(1, 1), second])
            with self.assertRaises(cleanup.CleanupError):
                client.list_projects("12")

    def test_project_only_delete_body_and_no_automatic_resend_on_timeout(self):
        client = monitor.QianchuanClient.__new__(monitor.QianchuanClient)
        client._auth_headers = Mock(return_value={})
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")) as call:
            with self.assertRaises(urllib.error.URLError):
                client.delete_projects("12", [1, 2, 3])
        self.assertEqual(call.call_count, 1)
        req = call.call_args.args[0]
        self.assertEqual(req.full_url, monitor.API + "/open_api/v3.0/project/delete/")
        self.assertEqual(req.method, "POST")
        self.assertEqual(json.loads(req.data), {"advertiser_id": 12, "project_ids": [1, 2, 3]})

    def test_invalid_delete_batch_is_rejected_before_network(self):
        client = monitor.QianchuanClient.__new__(monitor.QianchuanClient)
        client.request = Mock()
        for bad in ([], [1, 1], [0], [None], ["oops"], [1, 2, 3, 4, 5, 6, 7]):
            with self.subTest(bad=bad), self.assertRaises(cleanup.CleanupError):
                client.delete_projects("12", bad)
        client.request.assert_not_called()
