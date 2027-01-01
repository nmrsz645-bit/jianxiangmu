"""Project capacity rules and local, crash-safe deletion reservations."""

import json
import logging
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app import cleanup_history as history


LIMIT = 30
BATCH_SIZE = 6
DELETE_PATH = "/open_api/v3.0/project/delete/"
TIME_FORMAT = history.TIME_FORMAT


class CleanupError(RuntimeError):
    pass


def write_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
        try:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            if not f.closed:
                f.close()
            Path(f.name).unlink(missing_ok=True)


def is_enabled(base_dir):
    path = Path(base_dir) / "config" / "project_cleanup.json"
    try:
        options = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(options, dict) and options.get("enabled") is True


def set_enabled(base_dir, enabled):
    write_atomic(Path(base_dir) / "config" / "project_cleanup.json", {"enabled": enabled is True})


@contextmanager
def scan_lock(base_dir):
    """Serialize background scans, one-shot scans and manual reconciliation.

    A kernel lock is released on process death. A stale lock file is harmless.
    """
    path = Path(base_dir) / "data" / "project_scan.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CleanupError("已有扫描正在进行，请等本轮扫描结束。") from exc
        yield


def _pending_path(base_dir):
    return Path(base_dir) / "data" / "project_cleanup_pending.json"


def expire_idle_history(base_dir):
    """When the worker is stopped, keep the same retention rule without racing a scan."""
    try:
        if not history.has_expired(base_dir):
            return
        with scan_lock(base_dir):
            history.prune(base_dir)
    except (CleanupError, OSError):
        return  # A busy scan also performs retention. Otherwise retry on the next refresh.


def pending_batches(base_dir):
    try:
        data = json.loads(_pending_path(base_dir).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise CleanupError("清理记录无法读取，已阻止再次删除。") from exc
    if not isinstance(data, dict) or any(
        not isinstance(batch, dict) or not batch.get("project_ids") or not batch.get("new_name")
        or not batch.get("source_project_id") for batch in data.values()
    ):
        raise CleanupError("清理记录不完整，已阻止再次删除。")
    for account, batch in data.items():
        _positive_id(batch["source_project_id"])
        if "new_project_id" in batch:
            _positive_id(batch["new_project_id"])
        if (not isinstance(batch["project_ids"], list) or not isinstance(batch.get("projects"), list)
                or not isinstance(batch.get("new_name"), str)
                or not all(isinstance(p, dict) and isinstance(p.get("name"), str) for p in batch["projects"])
                or [p.get("project_id") for p in batch["projects"]] != batch["project_ids"]):
            raise CleanupError("清理记录不完整，已阻止再次删除。")
        deletion_body(account, batch["project_ids"])
    return data


def _positive_id(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise CleanupError("账户或项目 ID 无效，已停止清理。")
    return int(value)


def deletion_body(account, project_ids):
    ids = [_positive_id(pid) for pid in project_ids]
    if not 1 <= len(ids) <= BATCH_SIZE or len(set(ids)) != len(ids):
        raise CleanupError("清理名单为空、重复或超过 6 个项目。")
    return {"advertiser_id": _positive_id(account), "project_ids": ids}


def not_deleted(row):
    return "PROJECT_STATUS_DELETE" not in (row.get("status"), row.get("status_first"))


def checked_projects(account, rows):
    active = []
    seen = set()
    for row in rows:
        if not not_deleted(row):
            continue
        pid = _positive_id(row.get("project_id"))
        if (str(row.get("advertiser_id")) != str(account) or pid in seen or not row.get("name")
                or not (row.get("status_first") or row.get("status"))):
            raise CleanupError("项目归属、状态或列表不完整，已停止清理。")
        active.append(row)
        seen.add(pid)
    return active


def oldest_projects(account, rows, protected):
    """Only real platform timestamps are sortable. Never infer age from names."""
    skip = {int(p) for p in protected}
    dated = []
    for row in checked_projects(account, rows):
        pid = int(row["project_id"])
        value = row.get("project_create_time")
        if pid in skip or not isinstance(value, str):
            continue
        try:
            created = datetime.strptime(value, TIME_FORMAT)
        except ValueError:
            continue
        if created.strftime(TIME_FORMAT) != value:
            continue
        dated.append((created, pid, row))
    return [row for _, _, row in sorted(dated)[:BATCH_SIZE]]


def display_rows(rows):
    return [{key: row.get(key) for key in ("project_id", "name", "project_create_time", "status_first", "status", "opt_status")}
            for row in rows]


def _audit(base_dir, account, event, batch, **details):
    now = datetime.now()
    started = history.timestamp(batch.get("time"))
    if event != "准备清理" and started is not None and started < now.timestamp() - history.HOURS * 3600:
        # A late confirmation can retire the guard but must not recreate expired history.
        return
    path = Path(base_dir) / "logs" / f"project_cleanup_{now:%Y%m%d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"time": now.strftime(TIME_FORMAT), "account": str(account), "event": event,
              "batch_id": batch.get("batch_id"), "started_at": batch.get("time"), **details}
    if event in ("准备清理", "人工核对后解除保护"):
        record["batch"] = batch
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    logging.info("项目清理 %s，详情见清理记录", event)


def missing_ids(batch, checked_rows):
    remaining = {int(p["project_id"]) for p in checked_rows}
    return [pid for pid in batch["project_ids"] if int(pid) not in remaining]


def review_pending(base_dir, account, batch, checked_rows):
    """Use an existing, validated scan to resolve a failed or delayed first review."""
    if not batch:
        return
    started = history.timestamp(batch.get("time"))
    if started is None or started < datetime.now().timestamp() - history.HOURS * 3600:
        return
    try:
        batches, _ = history.read(base_dir)
        for item in batches:
            if item.account != str(account) or item.started != batch["time"] or item.target != batch["new_name"]:
                continue
            if item.batch_id != batch.get("batch_id"):
                continue
            missing = missing_ids(batch, checked_rows)
            if not item.outcome and item.removed != set(map(str, missing)):
                _audit(base_dir, account, "后续复查", batch, missing=missing, count=len(checked_rows))
            return
    except OSError:
        logging.warning("本轮复查结果暂时无法写入清理记录")


def matches(batch, task):
    return (str(batch["source_project_id"]) == str(task["source_project_id"])
            and batch["new_name"] == task["new_name"])


def mark_created(base_dir, task):
    """Keep the guard until this target is also visible in a fresh list."""
    account = str(task["advertiser_id"])
    batches = pending_batches(base_dir)
    if account in batches and matches(batches[account], task):
        batches[account]["new_project_id"] = _positive_id(task["new_project_id"])
        write_atomic(_pending_path(base_dir), batches)


def finish_batch(base_dir, task, rows):
    """Only a confirmed target can retire its own account's reservation."""
    account = str(task["advertiser_id"])
    batches = pending_batches(base_dir)
    if account in batches and matches(batches[account], task):
        batch = batches[account]
        target = batch.get("new_project_id") or task.get("new_project_id")
        current = checked_projects(account, rows)
        if not target or not any(str(p["project_id"]) == str(target) and p["name"] == task["new_name"]
                                 for p in current):
            raise CleanupError("新项目暂未在平台列表中核实，只复查，不重复创建或清理。")
        review_pending(base_dir, account, batch, current)
        _audit(base_dir, account, "目标项目已确认", batch, new_name=task["new_name"])
        del batches[account]
        write_atomic(_pending_path(base_dir), batches)


def acknowledge_batch(base_dir, account, expected):
    """Manual recovery of an unresolved batch, never a delete operation."""
    with scan_lock(base_dir):
        batches = pending_batches(base_dir)
        if not expected or batches.get(str(account)) != expected:
            raise CleanupError("待核对记录已改变，请刷新后再操作。")
        _audit(base_dir, account, "人工核对后解除保护", batch=expected)
        del batches[str(account)]
        write_atomic(_pending_path(base_dir), batches)


def free_space(client, base_dir, task, rows, protected, spent):
    """Caller holds scan_lock and has verified a new project is still needed."""
    account = str(task["advertiser_id"])
    rows = checked_projects(account, rows)
    batches = pending_batches(base_dir)
    previous = batches.get(account)
    if previous and not matches(previous, task):
        raise CleanupError("该账户上次清理的重建任务尚未完成，暂不再清理。")
    if previous and previous.get("new_project_id"):
        raise CleanupError("已有新项目 ID，等待列表确认，不重复创建。")
    if len(rows) < LIMIT:
        return rows
    if previous or account in spent:
        raise CleanupError("已经提交过清理，尚未确认有空位。只复查，不重复删除。")
    candidates = oldest_projects(account, rows, set(protected) | {task["source_project_id"]})
    if not candidates:
        raise CleanupError("没有可确认创建时间的可删项目，已停止清理。")
    ids = deletion_body(account, [p["project_id"] for p in candidates])["project_ids"]
    if len(rows) - len(ids) >= LIMIT:
        raise CleanupError("清理一批后仍无法腾出名额，已停止清理。")
    if not is_enabled(base_dir) or (Path(base_dir) / "data" / "stop_monitor.flag").exists():
        raise CleanupError("已关闭自动清理或请求停止，本次不删除。")
    batch = {
        "batch_id": uuid.uuid4().hex,
        "source_project_id": task["source_project_id"], "new_name": task["new_name"],
        "project_ids": ids, "projects": [dict(row, project_id=int(row["project_id"])) for row in display_rows(candidates)],
        "time": datetime.now().strftime(TIME_FORMAT),
    }
    # Write before POST, including when a timeout or process exit loses the response.
    batches[account] = batch
    write_atomic(_pending_path(base_dir), batches)
    spent.add(account)
    _audit(base_dir, account, "准备清理", batch=batch)
    code, errors = None, None
    try:
        response = client.delete_projects(account, ids)
        code = response.get("code")
        errors = len((response.get("data") or {}).get("errors") or [])
    except Exception as exc:
        code = type(exc).__name__
    # Even code 0 can mean partial success. The fresh inventory decides capacity.
    try:
        refreshed = checked_projects(account, client.list_projects(account))
    except Exception:
        _audit(base_dir, account, "复查失败", batch)
        raise
    removed = missing_ids(batch, refreshed)
    _audit(base_dir, account, "清理后复查", batch, code=code, errors=errors, missing=removed, count=len(refreshed))
    if not removed or len(refreshed) >= LIMIT:
        raise CleanupError(f"清理结果待核对（返回 {code}，剩余 {len(refreshed)} 个项目），不会重复删除。")
    return refreshed
