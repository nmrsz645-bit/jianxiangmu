"""Offline retention, reconciliation and compatibility tests for the cleanup history page."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import cleanup_history as history
from app import project_cleanup as cleanup
from app import project_monitor as monitor


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.logs = self.base / "logs"
        self.logs.mkdir()
        self.now = datetime(2026, 10, 4, 12, 0, 0)
        self.epoch = self.now.timestamp()

    def write(self, when, event, account="71", **details):
        path = self.logs / f"project_cleanup_{when:%Y%m%d}.jsonl"
        row = dict(event=event, account=account, time=when.strftime(history.TIME_FORMAT), **details)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return path

    def start(self, when, account="71", **overrides):
        batch = dict(time=when.strftime(history.TIME_FORMAT), source_project_id=30, new_name="模拟目标_2",
                     projects=[dict(project_id=n, name=f"模拟项目{n}") for n in (1, 2)], project_ids=[1, 2])
        batch.update(overrides)
        return self.write(when, "准备清理", account, batch=batch)

    def read(self):
        return history.read(self.base, now=self.epoch)

    def test_legacy_midnight_same_suffix_interleaved_and_manual_release(self):
        prior = self.now.replace(hour=0) - timedelta(seconds=4)
        first, second = "81000000000011", "82000000000011"
        self.start(prior, first)
        self.start(prior + timedelta(seconds=1), second)
        self.write(self.now, "清理后复查", first, missing=[1], count=29, code=0)
        self.write(self.now, "清理后复查", second, missing=[], count=30, code=0)
        self.write(self.now, "目标项目已确认", first, new_name="模拟目标_2")
        self.write(self.now, "人工核对后解除保护", second, batch=dict(time=(prior + timedelta(seconds=1)).strftime(history.TIME_FORMAT)))
        rows, incomplete = self.read()
        self.assertFalse(incomplete)
        self.assertEqual([r.account for r in rows], [second, first])
        self.assertEqual(rows[0].summary, "已移除 0 / 2")
        self.assertEqual(rows[0].outcome, "人工解除保护")
        self.assertEqual(rows[1].outcome, "新项目已确认")
        self.assertEqual([rows[1].result(p) for p in rows[1].projects], ["已移除", "仍在列表"])

    def test_exact_cutoff_mixed_day_expiration_by_start_not_last_event_or_mtime(self):
        cutoff = self.now - timedelta(hours=72)
        earlier = cutoff - timedelta(seconds=1)
        path = self.start(earlier)
        self.write(cutoff, "清理后复查", missing=[1, 2], started_at=earlier.strftime(history.TIME_FORMAT))
        self.start(cutoff, account="72")
        self.start(cutoff + timedelta(seconds=1), account="73")
        os.utime(path, (1, 1))
        expected = path.read_bytes().splitlines(keepends=True)[2:]
        self.assertEqual([b.account for b in self.read()[0]], ["73", "72"])
        self.assertEqual(monitor.cleanup_old_logs(self.base, now=self.epoch), 0)
        self.assertEqual(path.read_bytes(), b"".join(expected))
        self.assertEqual(history.prune(self.base, self.epoch + 2), 1)
        self.assertFalse(path.exists())

    def test_all_expired_files_removed_even_if_recently_copied(self):
        path = self.start(self.now - timedelta(days=10))
        other = self.logs / "project_cleanup_custom.jsonl"
        other.write_text("preserve", encoding="utf-8")
        with patch.object(history.time, "time", return_value=self.epoch):
            self.assertTrue(history.has_expired(self.base))
            cleanup.expire_idle_history(self.base)
            self.assertFalse(history.has_expired(self.base))
        self.assertFalse(path.exists())
        self.assertEqual(other.read_text(), "preserve")

    def test_guard_survives_expiration_and_late_ack_never_recreates_history(self):
        when = datetime.now() - timedelta(hours=75)
        path = self.start(when)
        batch = json.loads(path.read_bytes())["batch"]
        guard = self.base / "data" / "project_cleanup_pending.json"
        cleanup.write_atomic(guard, {"71": batch})
        original = guard.read_bytes()
        with cleanup.scan_lock(self.base):
            cleanup.expire_idle_history(self.base)
            self.assertTrue(path.is_file())
        cleanup.expire_idle_history(self.base)
        self.assertFalse(path.exists())
        self.assertEqual(guard.read_bytes(), original)
        self.assertEqual(cleanup.pending_batches(self.base)["71"], batch)
        cleanup.acknowledge_batch(self.base, "71", batch)
        self.assertEqual(history.read(self.base), ([], False))
        self.assertFalse(list(self.logs.iterdir()))

    def test_damaged_record_cannot_join_unrelated_preparation_or_report_success(self):
        path = self.start(self.now)
        with path.open("ab") as stream:
            stream.write(b'{bad json\n\xff\n')
        self.write(self.now, "清理后复查", missing=[1, 2])
        self.start(self.now, "72", projects=[], project_ids=[])
        self.start(self.now, "73", batch_id="a")
        self.write(self.now, "清理后复查", "73", missing=[1, 2], batch_id="b")
        self.write(self.now, "清理后复查", "73", missing=[999], batch_id="a")
        self.write(self.now, "清理后复查", "73", missing=[1, 2])
        rows, incomplete = self.read()
        self.assertTrue(incomplete)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(b.removed is None for b in rows))

    def test_future_rows_and_unreadable_files_do_not_hide_past_success(self):
        self.start(self.now - timedelta(hours=1))
        self.write(self.now, "清理后复查", missing=[2])
        self.start(self.now + timedelta(seconds=1))
        rows, incomplete = self.read()
        self.assertTrue(incomplete)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].removed, {"2"})
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertEqual(self.read(), ([], True))

    def test_failed_atomic_rewrite_keeps_original_and_still_hides_old_lines(self):
        path = self.start(self.now - timedelta(hours=73))
        self.start(self.now - timedelta(hours=71), "72")
        original = path.read_bytes()
        with patch.object(history.os, "replace", side_effect=PermissionError), self.assertLogs(level="WARNING"):
            self.assertEqual(history.prune(self.base, self.epoch), 0)
        self.assertEqual(list(self.logs.iterdir()), [path])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual([b.account for b in self.read()[0]], ["72"])

    def test_identical_time_new_batch_does_not_inherit_old_result_or_double_count(self):
        self.start(self.now, batch_id="first")
        self.write(self.now, "清理后复查", missing=[1], batch_id="first")
        self.start(self.now, batch_id="second")
        self.write(self.now, "后续复查", missing=[1, 2], batch_id="first")
        self.write(self.now, "复查失败", batch_id="second")
        rows, incomplete = self.read()
        self.assertTrue(incomplete)
        self.assertEqual([r.summary for r in rows], ["复查失败 · 待核对", "已移除 1 / 2"])
        self.assertEqual(rows[0].result(rows[0].projects[0]), "待复查")

    def test_no_files_no_mutation_or_synthetic_results(self):
        self.assertEqual(history.read(self.base), ([], False))
        cleanup.expire_idle_history(self.base)
        self.assertFalse((self.base / "data").exists())
        self.assertFalse(list(self.logs.iterdir()))
