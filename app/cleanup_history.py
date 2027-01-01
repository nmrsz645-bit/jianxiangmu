"""Read local cleanup audits. Only a checked platform list can confirm removal."""

import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


HOURS = 72
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
AUDIT_FILE = re.compile(r"project_cleanup_[0-9]{8}\.jsonl")
REVIEW_EVENTS = {"清理后复查", "后续复查"}


def timestamp(value):
    try:
        return datetime.strptime(value, TIME_FORMAT).timestamp()
    except (ValueError, OverflowError, TypeError, OSError):
        return None


def _paths(base_dir):
    folder = Path(base_dir) / "logs"
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        return []
    return sorted(p for p in folder.glob("project_cleanup_*.jsonl")
                  if AUDIT_FILE.fullmatch(p.name) and p.is_file() and not p.is_symlink())


def _events(path, now):
    """Keep original bytes when pruning, including a damaged line from a recent day."""
    cutoff = now - HOURS * 3600
    day_end = timestamp(f"{path.stem[-8:-4]}-{path.stem[-4:-2]}-{path.stem[-2:]} 23:59:59")
    with path.open("rb") as stream:
        for raw in stream:
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                row = None
            at = timestamp(row.get("time")) if isinstance(row, dict) else None
            if at is None:
                yield raw, None, day_end is not None and day_end < cutoff
                continue
            batch = row.get("batch")
            started = (batch.get("time") if isinstance(batch, dict) else None) or row.get("started_at")
            start = timestamp(started) if started else at
            expired = at < cutoff or (start is not None and start < cutoff)
            yield raw, row if start is not None and start <= at <= now else None, expired


def _replace(path, lines):
    if not lines:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.writelines(lines)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, path)
        finally:
            temp.close()
            Path(temp.name).unlink(missing_ok=True)


def has_expired(base_dir):
    now = time.time()
    return any(expired for path in _paths(base_dir) for _, _, expired in _events(path, now))


def prune(base_dir, now=None):
    """Caller holds project_scan.lock, the same lock used for every audit append."""
    now = time.time() if now is None else now
    removed_files = 0
    try:
        paths = _paths(base_dir)
    except OSError:
        logging.warning("暂时无法读取清理记录目录")
        return 0
    for path in paths:
        try:
            keep = []
            changed = False
            for raw, _, expired in _events(path, now):
                if expired:
                    changed = True
                else:
                    keep.append(raw)
            if changed:
                _replace(path, keep)
                removed_files += int(not keep)
        except OSError:
            logging.warning("清理记录暂时无法整理，将在下一次重试")
    return removed_files


@dataclass
class Batch:
    key: str
    account: str
    started: str
    target: str
    projects: list
    batch_id: str | None = None
    removed: set | None = None
    checked: str = ""
    review_failed: bool = False
    outcome: str = ""

    def result(self, project):
        if self.removed is None:
            return "待复查"
        return "已移除" if str(project["project_id"]) in self.removed else "仍在列表"

    @property
    def summary(self):
        if self.removed is None:
            return "复查失败 · 待核对" if self.review_failed else "待复查"
        return f"已移除 {len(self.removed)} / {len(self.projects)}"


def _batch(row, account, index):
    data = row["batch"]
    if not isinstance(data, dict) or timestamp(data.get("time")) is None:
        raise ValueError("无效的批次时间")
    projects = data["projects"]
    ids = [str(pid) for pid in data["project_ids"]]
    if (not isinstance(projects, list) or not isinstance(data["project_ids"], list)
            or not 1 <= len(ids) <= 6 or len(ids) != len(set(ids))
            or not all(re.fullmatch("[1-9][0-9]*", pid) for pid in ids)
            or [str(p["project_id"]) for p in projects] != ids
            or not all(isinstance(p.get("name"), str) and p["name"] for p in projects)
            or not all(isinstance(p.get(key), (str, type(None))) for p in projects
                       for key in ("project_create_time", "status", "status_first"))
            or not isinstance(data["new_name"], str)):
        raise ValueError("清理记录不完整")
    # Before 2.0.8 there was one serialized in-flight batch per account, with no ID.
    batch_id = data.get("batch_id")
    if batch_id is not None and (not isinstance(batch_id, str) or not re.fullmatch("[A-Za-z0-9_-]+", batch_id)):
        raise ValueError("无效的清理批次")
    ident = batch_id or f"legacy/{row['time']}/{ids[0]}/{index}"
    if row.get("batch_id") and row["batch_id"] != batch_id:
        raise ValueError("清理批次不一致")
    return Batch(f"{account}/{ident}", account, data["time"], data["new_name"], projects, batch_id)


def _apply(batch, row):
    event = row["event"]
    if event in REVIEW_EVENTS:
        missing = row["missing"]
        ids = {str(p["project_id"]) for p in batch.projects}
        removed = {str(pid) for pid in missing}
        if not isinstance(missing, list) or len(removed) != len(missing) or not removed <= ids:
            raise ValueError("复查名单不一致")
        batch.removed, batch.checked = removed, row["time"]
        batch.review_failed = False
    elif event == "复查失败":
        batch.review_failed = True
    elif event == "目标项目已确认" and row.get("new_name") == batch.target:
        batch.outcome = "新项目已确认"
    elif event == "人工核对后解除保护" and row["batch"].get("time") == batch.started:
        batch.outcome = "人工解除保护"


def read(base_dir, now=None):
    """Return newest batches first and flag gaps. Never read credentials or contact the API."""
    now = time.time() if now is None else now
    active, batches, keys = {}, [], set()
    incomplete = False
    try:
        for path in _paths(base_dir):
            for _, row, expired in _events(path, now):
                if expired:
                    continue
                if row is None:
                    incomplete = True
                    # Legacy rows lack IDs. A later row may refer to a different batch.
                    active = {a: b for a, b in active.items() if b.batch_id}
                    continue
                try:
                    account = str(row["account"])
                    if not re.fullmatch("[1-9][0-9]*", account):
                        raise ValueError("账户标识无效")
                    if row["event"] == "准备清理":
                        active.pop(account, None)
                        batch = _batch(row, account, len(batches))
                        if batch.key in keys:
                            raise ValueError("重复的清理批次")
                        keys.add(batch.key)
                        active[account] = batch
                        batches.append(batch)
                        continue
                    batch = active.get(account)
                    if batch is None:
                        continue  # An old preparation can already have expired.
                    if row.get("batch_id") != batch.batch_id:
                        incomplete = True
                        continue
                    if (row["time"] < batch.started or (row.get("started_at") and row["started_at"] != batch.started)
                            or (batch.checked and row["time"] < batch.checked)):
                        incomplete = True
                        continue
                    _apply(batch, row)
                    if batch.outcome:
                        del active[account]
                except (KeyError, ValueError, TypeError, AttributeError):
                    incomplete = True
    except OSError:
        incomplete = True
    return sorted(reversed(batches), key=lambda b: b.started, reverse=True), incomplete
