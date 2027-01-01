import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import cleanup_history as history
from app import project_cleanup as cleanup
from app import project_monitor, status_panel, update_notice


APP_TITLE = "建项目监控"
WINDOW_COLOR = "#f4f7f8"
PANEL_COLOR = "#ffffff"
TEXT_COLOR = "#1f2933"
MUTED_COLOR = "#607080"
ACCENT_COLOR = "#0f766e"
WARNING_COLOR = "#b45309"
DANGER_COLOR = "#b42318"
CLEANUP_CONFIRM = (
    "确认对当前监控范围内的账户启用自动清理？\n\n"
    "仅在需要重建且该账户已有 30 个未删除项目时触发。按平台创建时间从早到晚，"
    "跨项目组删除最多 6 个项目，不足 6 个就删除符合条件的项目。\n\n"
    "正在投放的项目也会删除，下属单元可能停止投放。删除无法在本软件撤销。"
    "待复制的源项目和待补单元的目标项目受保护。\n\n"
    "启用后从下次扫描生效，包括后台、开机自启和立即扫描。"
)


def application_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def scripts_dir(base_dir):
    base = Path(base_dir)
    if getattr(sys, "frozen", False) and not (base / "scripts").is_dir():
        return base.parent / "scripts"
    return base / "scripts"


def application_version(base_dir):
    base = Path(base_dir)
    paths = [base / "version.json", base.parent / "version.json"] if getattr(sys, "frozen", False) else [
        base / "release_template" / "version.json"
    ]
    for path in paths:
        info = status_panel.read_json(path, {})
        if isinstance(info, dict) and info.get("version"):
            return str(info["version"])
    return "未知版本"


def project_status(project):
    status = project.get("status_first") or project.get("status")
    return {
        "PROJECT_STATUS_ENABLE": "已启用", "PROJECT_STATUS_DISABLE": "已暂停",
        "PROJECT_STATUS_DONE": "已结束", "PROJECT_STATUS_NOT_START": "未开始",
        "PROJECT_STATUS_BUDGET_EXCEED": "预算不足", "PROJECT_STATUS_NO_SCHEDULE": "非投放时段",
    }.get(status, "未知")


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def extract_setting(text, name):
    for index, raw_line in enumerate(text.splitlines()):
        line = raw_line.strip()
        if not line.startswith(name):
            continue
        tail = line[len(name) :].lstrip(" :：\t")
        if tail:
            return tail
        lines = text.splitlines()
        if index + 1 < len(lines):
            return lines[index + 1].strip()
    return ""


def extract_callback(text):
    matches = re.findall(r"https?://[^\s\]\)]+auth_code=[^\s\]\)]+", text)
    return matches[-1].strip() if matches else ""


def interface_path(base_dir):
    candidates = sorted(Path(base_dir).glob("*.txt"))
    for path in candidates:
        content = read_text(path)
        if "APP_ID" in content and "Secret" in content:
            return path
    return Path(base_dir) / "千川接口.txt"


def load_interface_settings(base_dir):
    content = read_text(interface_path(base_dir))
    return {
        "app_id": extract_setting(content, "APP_ID"),
        "secret": extract_setting(content, "Secret"),
        "callback": extract_callback(content),
    }


def save_interface_settings(base_dir, app_id, secret, callback):
    app_id = app_id.strip()
    secret = secret.strip()
    callback = callback.strip()
    if not re.fullmatch(r"\d{10,}", app_id):
        raise ValueError("APP_ID 应为数字")
    if len(secret) < 16:
        raise ValueError("Secret 长度不正确")
    if not re.match(r"^https?://.+[?&]auth_code=[^&\s]+", callback):
        raise ValueError("请粘贴包含 auth_code 的完整回调地址")
    content = f"APP_ID\n{app_id}\nSecret\n{secret}\ncallback_url: {callback}\n"
    interface_path(base_dir).write_text(content, encoding="utf-8")


def load_account_ids(base_dir):
    return re.findall(r"\b\d{10,}\b", read_text(Path(base_dir) / "账户ID.txt"))


def save_account_ids(base_dir, text):
    ids = []
    for item in re.findall(r"\b\d{10,}\b", text):
        if item not in ids:
            ids.append(item)
    content = "\n".join(ids) + "\n" if ids else "# 留空时使用本次授权自动返回的账户\n"
    (Path(base_dir) / "账户ID.txt").write_text(content, encoding="utf-8")
    return ids


def append_ui_log(base_dir, message):
    log_dir = Path(base_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "desktop_ui.log").open("a", encoding="utf-8") as handle:
        handle.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")


def worker_command(base_dir, once=False):
    args = ["--worker", "--base-dir", str(base_dir)]
    if once:
        args.append("--once")
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).resolve()), *args]


def hidden_subprocess_kwargs():
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startupinfo}


def auth_is_ready(base_dir):
    base_dir = Path(base_dir)
    return (base_dir / "config" / "qianchuan_config.json").is_file() and (base_dir / "data" / "tokens.json").is_file()


def auth_import_succeeded(returncode, output, base_dir):
    if returncode != 0:
        return False
    return "auth_import_done=true" in output or ("token_mode=auth_code" in output and auth_is_ready(base_dir))


def clear_scan_cache(base_dir):
    data_dir = Path(base_dir) / "data"
    for filename in ("last_project_monitor_scan.json", "last_project_monitor_report.json"):
        (data_dir / filename).unlink(missing_ok=True)


class ManagerApp(tk.Tk):
    def __init__(self, base_dir):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.version = application_version(base_dir)
        self.title(f"{APP_TITLE}  v{self.version}")
        self.geometry("1160x760")
        self.minsize(1000, 680)
        self.configure(bg=WINDOW_COLOR)
        self._build_style()
        self._build_shell()
        self.next_retention_check = 0
        self.show_page("overview")
        self.refresh_all()
        self.after(10000, self.auto_refresh)
        if getattr(sys, "frozen", False) and update_notice.enabled(self.base_dir):
            self.after(15000, self._background_update_check)

    def _build_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background=PANEL_COLOR, fieldbackground=PANEL_COLOR, foreground=TEXT_COLOR, rowheight=28)
        style.configure("Treeview.Heading", background="#e8eef0", foreground=TEXT_COLOR, relief="flat")
        style.map("Treeview", background=[("selected", "#d7f0eb")], foreground=[("selected", TEXT_COLOR)])

    def _build_shell(self):
        sidebar = tk.Frame(self, bg="#12343b", width=210)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="建项目监控", bg="#12343b", fg="white", font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w", padx=22, pady=(28, 4))
        tk.Label(sidebar, text="千川项目自动扩容", bg="#12343b", fg="#b5ced1", font=("Microsoft YaHei UI", 10)).pack(anchor="w", padx=22, pady=(0, 24))
        self.nav_buttons = {}
        for key, label in (("overview", "总览"), ("accounts", "账户与项目"), ("cleanup", "项目清理"),
                           ("history", "清理记录"), ("auth", "授权配置"), ("control", "监控控制"), ("logs", "运行日志")):
            button = tk.Button(sidebar, text=label, anchor="w", relief="flat", borderwidth=0, padx=22, pady=12, bg="#12343b", fg="#d9ecee", activebackground="#1c545b", activeforeground="white", font=("Microsoft YaHei UI", 11), command=lambda item=key: self.show_page(item))
            button.pack(fill="x")
            self.nav_buttons[key] = button
        tk.Label(sidebar, text=f"v{self.version} 本地桌面版", bg="#12343b", fg="#a8c4c7", font=("Microsoft YaHei UI", 9)).pack(side="bottom", anchor="w", padx=22, pady=(6, 18))
        self.update_busy = False
        self.update_results = queue.Queue()
        self.update_available = None
        self.update_button = tk.Button(sidebar, text="检查更新", command=self.check_update, anchor="w",
                                      relief="flat", borderwidth=0, padx=22, pady=9, bg="#1c545b",
                                      fg="white", activebackground=ACCENT_COLOR, activeforeground="white",
                                      font=("Microsoft YaHei UI", 10))
        self.update_button.pack(side="bottom", fill="x")

        self.body = tk.Frame(self, bg=WINDOW_COLOR)
        self.body.pack(side="right", fill="both", expand=True)
        self.pages = {}
        self._build_overview()
        self._build_accounts()
        self._build_cleanup()
        self._build_history()
        self._build_auth()
        self._build_control()
        self._build_logs()

    def _background_update_check(self):
        if update_notice.enabled(self.base_dir):
            self.check_update(manual=False)
        self.after(update_notice.CHECK_INTERVAL_MS, self._background_update_check)

    def check_update(self, manual=True):
        if self.update_busy:
            return
        if manual and self.update_available:
            messagebox.showinfo(APP_TITLE, update_notice.instructions(self.base_dir, self.update_available))
            return
        self.update_busy = True
        if manual:
            self.update_button.config(text="正在检查…")
        self.update_button.config(state="disabled")
        threading.Thread(target=self._fetch_update, daemon=True).start()
        self.after(200, lambda: self._show_update(manual))

    def _fetch_update(self):
        try:
            result = (True, update_notice.newer_version(self.version))
        except (OSError, ValueError, HTTPException, RecursionError):
            result = (False, None)
        self.update_results.put(result)

    def _show_update(self, manual):
        try:
            ok, latest = self.update_results.get_nowait()
        except queue.Empty:
            self.after(200, lambda: self._show_update(manual))
            return
        self.update_busy = False
        if ok:
            self.update_available = latest
        label = f"发现新版 {self.update_available}" if self.update_available else "检查更新"
        self.update_button.config(text=label, state="normal", bg=ACCENT_COLOR if self.update_available else "#1c545b")
        if manual:
            if not ok:
                messagebox.showwarning(APP_TITLE, "暂时无法检查更新，请检查网络后重试。监控不受影响。")
            elif latest:
                messagebox.showinfo(APP_TITLE, update_notice.instructions(self.base_dir, latest))
            else:
                messagebox.showinfo(APP_TITLE, f"当前版本 {self.version}，暂未发现更新。")

    def page_frame(self, key, title, subtitle):
        page = tk.Frame(self.body, bg=WINDOW_COLOR)
        header = tk.Frame(page, bg=WINDOW_COLOR)
        header.pack(fill="x", padx=32, pady=(26, 16))
        tk.Label(header, text=title, bg=WINDOW_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 21, "bold")).pack(anchor="w")
        tk.Label(header, text=subtitle, bg=WINDOW_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=(4, 0))
        self.pages[key] = page
        return page

    def card(self, parent):
        frame = tk.Frame(parent, bg=PANEL_COLOR, highlightbackground="#dce5e7", highlightthickness=1)
        return frame

    def action_button(self, parent, text, command, color=ACCENT_COLOR):
        return tk.Button(parent, text=text, command=command, bg=color, fg="white", activebackground=color, activeforeground="white", relief="flat", borderwidth=0, padx=15, pady=8, font=("Microsoft YaHei UI", 10, "bold"), cursor="hand2")

    def _build_overview(self):
        page = self.page_frame("overview", "运行总览", "监控状态每 10 秒自动刷新")
        actions = tk.Frame(page, bg=WINDOW_COLOR)
        actions.pack(fill="x", padx=32, pady=(0, 14))
        self.action_button(actions, "启动后台监控", self.start_monitor).pack(side="left")
        self.action_button(actions, "刷新状态", self.refresh_all, "#2f6570").pack(side="left", padx=10)
        self.overview_status = tk.Label(actions, text="", bg=WINDOW_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 10))
        self.overview_status.pack(side="right")
        metrics = tk.Frame(page, bg=WINDOW_COLOR)
        metrics.pack(fill="x", padx=32)
        self.metric_vars = {}
        for key, label in (("running", "监控状态"), ("accounts", "已检测账户"), ("projects", "项目数量"), ("full", "已满项目"), ("failures", "失败队列")):
            box = self.card(metrics)
            box.pack(side="left", fill="x", expand=True, padx=(0 if key == "running" else 10, 0), ipady=12)
            tk.Label(box, text=label, bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=16)
            var = tk.StringVar(value="--")
            value = tk.Label(box, textvariable=var, bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 18, "bold"))
            value.pack(anchor="w", padx=16, pady=(5, 0))
            if key == "accounts":
                value.configure(cursor="hand2")
                value.bind("<Button-1>", lambda _event: self.open_account_checks())
            self.metric_vars[key] = var
        self.account_alert = tk.Button(page, relief="flat", borderwidth=0, anchor="w", padx=14, pady=7,
                                       bg="#fff0ed", fg=DANGER_COLOR, cursor="hand2",
                                       font=("Microsoft YaHei UI", 10, "bold"), command=self.open_account_checks)
        self.overview_content = content = tk.Frame(page, bg=WINDOW_COLOR)
        content.pack(fill="both", expand=True, padx=32, pady=18)
        left = self.card(content)
        left.pack(side="left", fill="both", expand=True, padx=(0, 9))
        tk.Label(left, text="接近或达到上限的项目", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 8))
        self.risk_tree = ttk.Treeview(left, columns=("account", "project", "units"), show="headings")
        for column, label, width in (("account", "账户", 150), ("project", "项目", 260), ("units", "单元数", 80)):
            self.risk_tree.heading(column, text=label)
            self.risk_tree.column(column, width=width, anchor="w")
        self.risk_tree.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        right = self.card(content)
        right.pack(side="right", fill="both", expand=True, padx=(9, 0))
        tk.Label(right, text="最近运行记录", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 8))
        self.recent_log = tk.Text(right, bg=PANEL_COLOR, fg=TEXT_COLOR, relief="flat", borderwidth=0, wrap="word", font=("Consolas", 9), state="disabled")
        self.recent_log.pack(fill="both", expand=True, padx=14, pady=(0, 12))

    def table(self, parent, columns, stretch, height=5):
        frame = tk.Frame(parent, bg=PANEL_COLOR)
        frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        tree = ttk.Treeview(frame, columns=[key for key, _, _ in columns], show="headings",
                            height=height, selectmode="browse")
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=width, minwidth=width, anchor="w", stretch=key == stretch)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        tree.tag_configure("ok", foreground=ACCENT_COLOR)
        tree.tag_configure("missing", background="#fff0ed", foreground=DANGER_COLOR)
        tree.tag_configure("partial", background="#fff7e8", foreground=WARNING_COLOR)
        tree.tag_configure("pending", foreground=MUTED_COLOR)
        return tree

    def _build_accounts(self):
        page = self.page_frame("accounts", "账户与项目", "每行一个账户 ID。下方按最近一次扫描显示，点击检测结果可定位到上方对应行。")
        top = self.card(page)
        top.pack(fill="x", padx=32, pady=(0, 14))
        tk.Label(top, text="账户 ID", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 6))
        field = tk.Frame(top, bg=PANEL_COLOR)
        field.pack(fill="x", padx=16)
        self.account_text = tk.Text(field, height=5, bg="#fbfcfc", fg=TEXT_COLOR, relief="solid", borderwidth=1,
                                    font=("Consolas", 10), wrap="none")
        scroll = ttk.Scrollbar(field, orient="vertical", command=self.account_text.yview)
        self.account_text.configure(yscrollcommand=scroll.set)
        self.account_text.tag_configure("missing", foreground=DANGER_COLOR, background="#ffe7e2")
        self.account_text.insert("1.0", "\n".join(load_account_ids(self.base_dir)))
        scroll.pack(side="right", fill="y")
        self.account_text.pack(side="left", fill="x", expand=True)
        actions = tk.Frame(top, bg=PANEL_COLOR)
        actions.pack(fill="x", padx=16, pady=12)
        self.action_button(actions, "保存账户 ID", self.save_accounts).pack(side="left")
        self.action_button(actions, "刷新结果", self.refresh_all, "#2f6570").pack(side="left", padx=10)
        self.account_hint = tk.Label(actions, text="", bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 10, "bold"))
        self.account_hint.pack(side="right")
        self.account_tabs = ttk.Notebook(page)
        self.account_tabs.pack(fill="both", expand=True, padx=32, pady=(0, 22))
        checks, projects = self.card(self.account_tabs), self.card(self.account_tabs)
        self.account_tabs.add(checks, text="  账户检测  ")
        self.account_tabs.add(projects, text="  各账户前 10 个项目  ")
        bar = tk.Frame(checks, bg=PANEL_COLOR)
        bar.pack(fill="x", padx=12, pady=9)
        self.check_time = tk.Label(bar, bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9))
        self.check_time.pack(side="left")
        self.only_missing = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="只看未检测到的账户", bg=PANEL_COLOR, fg=DANGER_COLOR, cursor="hand2",
                       variable=self.only_missing, command=self.refresh_accounts).pack(side="right")
        self.check_tree = self.table(checks, (("position", "序号", 58), ("aid", "账户 ID", 196),
            ("status", "检测状态", 106), ("count", "项目数", 76), ("reason", "说明", 180)), "reason")
        self.check_tree.bind("<<TreeviewSelect>>", self.locate_account)
        self.account_tree = self.table(projects, (("account", "账户 ID", 183), ("project", "项目名称", 222),
            ("units", "单元数", 77), ("project_id", "项目 ID", 180)), "project")

    def open_account_checks(self):
        self.account_tabs.select(0)
        self.only_missing.set(False)
        self.show_page("accounts")
        self.check_tree.yview_moveto(0)

    def locate_account(self, _event):
        selection = self.check_tree.selection()
        if selection and selection[0].isdigit():
            match = self.account_text.search(r"\m" + selection[0] + r"\M", "1.0", stopindex="end", regexp=True)
            if match:
                self.account_text.see(match)
                self.account_text.mark_set("insert", match)

    def _build_cleanup(self):
        page = self.page_frame("cleanup", "项目清理", "只有重建需要新名额时才清理。按账户分别计算，保护本轮待复制的源项目。")
        policy = self.card(page)
        policy.pack(fill="x", padx=32, pady=(0, 14))
        line = tk.Frame(policy, bg=PANEL_COLOR)
        line.pack(fill="x", padx=16, pady=(12, 5))
        self.cleanup_label = tk.Label(line, bg=PANEL_COLOR, font=("Microsoft YaHei UI", 12, "bold"))
        self.cleanup_label.pack(side="left")
        self.cleanup_toggle = self.action_button(line, "", self.toggle_cleanup)
        self.cleanup_toggle.pack(side="right")
        self.action_button(line, "查看清理记录", lambda: self.show_page("history"), "#2f6570").pack(side="right", padx=10)
        tk.Label(policy, text="满 30 个项目时，按平台创建时间跨组清理最早的 6 个，不足 6 个时按实际数量清理。",
                 bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 10), wraplength=650, justify="left").pack(anchor="w", padx=16)
        tk.Label(policy, text="包含正在投放的项目。删除整个项目会影响下属单元，软件无法撤销。",
                 bg=PANEL_COLOR, fg=DANGER_COLOR, font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=16, pady=(4, 12))
        card = self.card(page)
        card.pack(fill="both", expand=True, padx=32, pady=(0, 20))
        controls = tk.Frame(card, bg=PANEL_COLOR)
        controls.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(controls, text="预览账户", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.cleanup_account = ttk.Combobox(controls, state="readonly", width=34, font=("Microsoft YaHei UI", 10))
        self.cleanup_account.pack(side="left", padx=10)
        self.cleanup_account.bind("<<ComboboxSelected>>", lambda _event: self.reset_preview())
        self.preview_button = self.action_button(controls, "只读预览", self.start_preview)
        self.preview_button.pack(side="left")
        self.reconcile_button = self.action_button(controls, "核对上次清理", self.review_pending, "#2f6570")
        self.reconcile_button.pack(side="right")
        self.cleanup_hint = tk.Label(card, bg=PANEL_COLOR, fg=MUTED_COLOR, anchor="w",
                                     font=("Microsoft YaHei UI", 9), justify="left", wraplength=665)
        self.cleanup_hint.pack(fill="x", padx=16, pady=(0, 8))
        self.cleanup_notice = tk.Label(card, bg=PANEL_COLOR, fg=WARNING_COLOR, anchor="w",
                                       font=("Microsoft YaHei UI", 9), justify="left", wraplength=665)
        self.cleanup_notice.pack(side="bottom", fill="x", padx=16, pady=(8, 12))
        table = tk.Frame(card, bg=PANEL_COLOR)
        table.pack(fill="both", expand=True, padx=16)
        self.cleanup_tree = ttk.Treeview(table, columns=("rank", "name", "created", "status"), show="headings", height=6)
        for key, label, width in (("rank", "顺序", 54), ("name", "项目名称", 315), ("created", "平台创建时间", 178), ("status", "状态", 88)):
            self.cleanup_tree.heading(key, text=label)
            self.cleanup_tree.column(key, width=width, minwidth=width, anchor="w", stretch=key == "name")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.cleanup_tree.yview)
        self.cleanup_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.cleanup_tree.pack(fill="both", expand=True)
        self.preview_results = queue.Queue()
        self.preview_busy = False
        self.preview_ids = []
        self.pending = {}

    def selected_account(self):
        index = self.cleanup_account.current()
        return self.preview_ids[index] if 0 <= index < len(self.preview_ids) else None

    def reset_preview(self):
        self.cleanup_tree.delete(*self.cleanup_tree.get_children())
        hint = "预览只查询，不会创建或删除。未满 30 个时也可查看排序。"
        if not self.selected_account():
            hint = "暂无账户。请先保存账户列表，或在授权后完成一次常规扫描。"
        self.cleanup_hint.configure(text=hint, fg=MUTED_COLOR)
        self.refresh_cleanup_notice()

    def refresh_cleanup_notice(self):
        batch = self.pending.get(self.selected_account())
        self.reconcile_button.configure(state="normal" if batch else "disabled")
        if batch:
            text = f"上次清理待核对 · {batch.get('time', '')} · 暂停再次清理该账户。"
        elif self.pending:
            text = f"有 {len(self.pending)} 个账户待核对，请选择标注「待核对」的账户。"
        else:
            text = "此处显示候选顺序。实际重建时会重新查询，无需手动删除。"
        self.cleanup_notice.configure(text=text)

    def refresh_cleanup(self):
        enabled = cleanup.is_enabled(self.base_dir)
        self.cleanup_label.configure(text="自动清理已开启" if enabled else "自动清理已关闭",
                                     fg=DANGER_COLOR if enabled else TEXT_COLOR)
        self.cleanup_toggle.configure(text="关闭自动清理" if enabled else "开启自动清理",
                                      bg="#2f6570" if enabled else DANGER_COLOR)
        self.nav_buttons["cleanup"].configure(text="项目清理  ·  已开启" if enabled else "项目清理")
        current = self.selected_account()
        problem = None
        try:
            self.pending = cleanup.pending_batches(self.base_dir)
        except cleanup.CleanupError as exc:
            self.pending = {}
            problem = str(exc)
        ids = load_account_ids(self.base_dir)
        if not ids:
            ids = [str(row["advertiser_id"]) for row in status_panel.collect_account_status(self.base_dir)["accounts"]
                   if row.get("advertiser_id")]
        self.preview_ids = list(dict.fromkeys(ids + list(self.pending)))
        labels = [f"{n:02}  ·  {aid}" + ("  待核对" if aid in self.pending else "")
                  for n, aid in enumerate(self.preview_ids, 1)]
        self.cleanup_account.configure(values=labels)
        if labels:
            self.cleanup_account.current(self.preview_ids.index(current) if current in self.preview_ids else 0)
        else:
            self.cleanup_account.set("")
        if current != self.selected_account() or not self.cleanup_hint.cget("text"):
            self.reset_preview()
        self.preview_button.configure(state="disabled" if self.preview_busy or not labels else "normal")
        self.refresh_cleanup_notice()
        if problem:
            self.cleanup_notice.configure(text=problem)

    def toggle_cleanup(self):
        enabling = not cleanup.is_enabled(self.base_dir)
        if enabling and not messagebox.askyesno(APP_TITLE, CLEANUP_CONFIRM, icon="warning", default="no"):
            return
        try:
            cleanup.set_enabled(self.base_dir, enabling)
            append_ui_log(self.base_dir, "项目自动清理已开启" if enabling else "项目自动清理已关闭")
        except OSError:
            messagebox.showerror(APP_TITLE, "保存清理设置或操作记录失败，请检查目录写入权限。")
        self.refresh_cleanup()

    def start_preview(self):
        account = self.selected_account()
        if self.preview_busy or not account:
            return
        if not auth_is_ready(self.base_dir):
            messagebox.showinfo(APP_TITLE, "请先导入授权。预览不会自动续期或变更授权。")
            return
        self.reset_preview()
        self.preview_busy = True
        self.preview_button.configure(state="disabled")
        self.cleanup_account.configure(state="disabled")
        self.cleanup_hint.configure(text="正在核对项目及待复制源，查询期间可以切换页面…")
        threading.Thread(target=self._query_preview, args=(account,), daemon=True).start()
        self.after(150, self._show_preview)

    def _query_preview(self, account):
        try:
            result = project_monitor.preview_cleanup(self.base_dir, account)
        except cleanup.CleanupError as exc:
            result = str(exc)
        except Exception:
            result = "未取得完整列表，请检查网络、账户权限及授权有效期。预览不会刷新授权。"
        self.preview_results.put((account, result))

    def _show_preview(self):
        try:
            account, result = self.preview_results.get_nowait()
        except queue.Empty:
            self.after(150, self._show_preview)
            return
        self.preview_busy = False
        self.cleanup_account.configure(state="readonly")
        self.refresh_cleanup()
        if account != self.selected_account():
            self.reset_preview()
            return
        if isinstance(result, str):
            self.cleanup_hint.configure(text=result, fg=DANGER_COLOR)
            return
        for n, row in enumerate(result["projects"], 1):
            self.cleanup_tree.insert("", "end", values=(n, row["name"], row["project_create_time"], project_status(row)))
        count = result["count"]
        reason = "未满 30 个" if count < cleanup.LIMIT else "暂无重建" if not result["rebuilds"] else "已满且需要重建"
        self.cleanup_hint.configure(text=f"{result['time']}  ·  {count} 个项目  ·  {reason}  ·  仅预览，未执行操作", fg=TEXT_COLOR)

    def review_pending(self):
        account = self.selected_account()
        batch = self.pending.get(account)
        if not batch:
            return
        names = "\n".join(p["name"] for p in batch.get("projects", []))
        detail = (f"账户 {account}\n待重建 {batch['new_name']}\n上次提交的项目如下，结果请以平台为准。\n\n{names}\n\n"
                  "仅在你已核对后台、确认无需继续等待时解除。解除本身不删除项目，"
                  "之后重建时可能再次删除最多 6 个项目。确认解除保护？")
        if messagebox.askyesno(APP_TITLE, detail, icon="warning", default="no"):
            try:
                cleanup.acknowledge_batch(self.base_dir, account, batch)
            except (OSError, cleanup.CleanupError) as exc:
                messagebox.showerror(APP_TITLE, str(exc))
            self.refresh_cleanup()

    def _build_history(self):
        page = self.page_frame("history", "清理记录", "只保留最近 72 小时的清理批次。只读预览不计入记录，复查结果以平台未删除项目列表为准。")
        bar = tk.Frame(page, bg=WINDOW_COLOR)
        bar.pack(fill="x", padx=32, pady=(0, 12))
        self.history_account = ttk.Combobox(bar, width=23, state="readonly", font=("Microsoft YaHei UI", 10))
        self.history_account.pack(side="left")
        self.history_account.bind("<<ComboboxSelected>>", lambda _event: self.refresh_history())
        self.history_stats = tk.Label(bar, bg=WINDOW_COLOR, fg=ACCENT_COLOR, font=("Microsoft YaHei UI", 10, "bold"))
        self.history_stats.pack(side="left", padx=14)
        self.action_button(bar, "刷新记录", self.refresh_history, "#2f6570").pack(side="right")
        upper = self.card(page)
        upper.pack(fill="both", expand=True, padx=32, pady=(0, 12))
        self.history_hint = tk.Label(upper, bg=PANEL_COLOR, fg=TEXT_COLOR, anchor="w",
                                     font=("Microsoft YaHei UI", 10, "bold"))
        self.history_hint.pack(fill="x", padx=14, pady=10)
        self.history_tree = self.table(upper, (("time", "清理时间", 164), ("account", "账户 ID", 174),
            ("result", "复查结果", 136), ("target", "重建目标", 154)), "target", 3)
        self.history_tree.bind("<<TreeviewSelect>>", self.show_history_projects)
        lower = self.card(page)
        lower.pack(fill="both", expand=True, padx=32, pady=(0, 20))
        self.history_detail = tk.Label(lower, bg=PANEL_COLOR, fg=TEXT_COLOR, anchor="w",
                                       font=("Microsoft YaHei UI", 10, "bold"))
        self.history_detail.pack(fill="x", padx=14, pady=10)
        self.history_projects = self.table(lower, (("name", "项目名称", 239), ("time", "平台创建时间", 164),
            ("status", "清理前状态", 103), ("result", "清理结果", 100)), "name", 6)
        self.history_projects.bind("<Double-1>", self.history_project_info)
        self.history_projects.bind("<Return>", self.history_project_info)
        self.history_batches = {}

    def refresh_history(self):
        batches, incomplete = history.read(self.base_dir)
        choices = ["全部账户", *dict.fromkeys(batch.account for batch in batches)]
        selected = self.history_account.get()
        self.history_account.configure(values=choices)
        self.history_account.set(selected if selected in choices else choices[0])
        if self.history_account.current() > 0:
            batches = [b for b in batches if b.account == selected]
        removed = sum(len(b.removed or ()) for b in batches)
        unknown = sum(len(b.projects) for b in batches if b.removed is None)
        self.history_stats.configure(text=f"{len(batches)} 批   ·   已移除 {removed} 个   ·   待复查 {unknown} 个")
        if incomplete:
            hint = "部分记录不完整或暂时无法读取，以下只统计可核实的记录。"
        elif batches:
            hint = "清理批次   ·   选择一行查看项目明细"
        else:
            hint = "最近 72 小时没有清理记录。需要重建且账户满 30 个项目时才会触发清理。"
        self.history_hint.configure(text=hint, fg=WARNING_COLOR if incomplete else TEXT_COLOR)
        updated = {b.key: b for b in batches}
        if updated == self.history_batches and self.history_detail.cget("text"):
            return
        previous = self.history_tree.selection()
        self.history_batches = updated
        self.history_tree.delete(*self.history_tree.get_children())
        for batch in batches:
            tag = "pending" if batch.removed is None else "ok" if len(batch.removed) == len(batch.projects) else "partial"
            self.history_tree.insert("", "end", iid=batch.key, tags=(tag,),
                                     values=(batch.started, batch.account, batch.summary, batch.target))
        if batches:
            key = previous[0] if previous and previous[0] in updated else batches[0].key
            self.history_tree.selection_set(key)
            self.history_tree.see(key)
        self.show_history_projects()

    def show_history_projects(self, _event=None):
        self.history_projects.delete(*self.history_projects.get_children())
        selection = self.history_tree.selection()
        batch = self.history_batches.get(selection[0]) if selection else None
        if not batch:
            self.history_detail.configure(text="项目明细")
            return
        note = "复查于 " + batch.checked if batch.checked else "尚无有效复查结果"
        outcome = f"   ·   {batch.outcome}" if batch.outcome else ""
        self.history_detail.configure(text=f"项目明细   ·   {note}{outcome}   ·   双击查看完整信息")
        for index, project in enumerate(batch.projects):
            result = batch.result(project)
            tag = {"已移除": "ok", "仍在列表": "partial", "待复查": "pending"}[result]
            self.history_projects.insert("", "end", iid=str(index), tags=(tag,), values=(
                project["name"], project.get("project_create_time") or "未知", project_status(project), result))

    def history_project_info(self, _event):
        selected, picked = self.history_tree.selection(), self.history_projects.selection()
        if selected and picked:
            batch = self.history_batches[selected[0]]
            project = batch.projects[int(picked[0])]
            messagebox.showinfo("清理明细", f"账户 ID  {batch.account}\n清理时间  {batch.started}\n"
                                f"重建目标  {batch.target}\n\n项目名称  {project['name']}\n项目 ID  {project['project_id']}\n"
                                f"平台创建时间  {project.get('project_create_time') or '未知'}\n"
                                f"清理前状态  {project_status(project)}\n复查结果  {batch.result(project)}")

    def _build_auth(self):
        page = self.page_frame("auth", "授权配置", "首次使用或更换千川接口时，在这里填写并导入授权。")
        card = self.card(page)
        card.pack(fill="x", padx=32, pady=(0, 14))
        form = tk.Frame(card, bg=PANEL_COLOR)
        form.pack(fill="x", padx=20, pady=18)
        self.auth_vars = {"app_id": tk.StringVar(), "secret": tk.StringVar(), "callback": tk.StringVar()}
        for row, (key, label, secret) in enumerate((("app_id", "APP_ID", False), ("secret", "Secret", True), ("callback", "完整回调地址", False))):
            tk.Label(form, text=label, bg=PANEL_COLOR, fg=TEXT_COLOR, width=13, anchor="w", font=("Microsoft YaHei UI", 10)).grid(row=row, column=0, sticky="w", pady=7)
            entry = tk.Entry(form, textvariable=self.auth_vars[key], show="*" if secret else "", bg="#fbfcfc", fg=TEXT_COLOR, relief="solid", borderwidth=1, font=("Microsoft YaHei UI", 10))
            entry.grid(row=row, column=1, sticky="ew", pady=7)
        form.grid_columnconfigure(1, weight=1)
        actions = tk.Frame(card, bg=PANEL_COLOR)
        actions.pack(fill="x", padx=20, pady=(0, 18))
        self.action_button(actions, "保存并导入授权", self.import_auth).pack(side="left")
        self.auth_status = tk.Label(actions, text="", bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9))
        self.auth_status.pack(side="left", padx=12)
        output = self.card(page)
        output.pack(fill="both", expand=True, padx=32, pady=(0, 22))
        tk.Label(output, text="授权结果", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 8))
        self.auth_output = tk.Text(output, bg=PANEL_COLOR, fg=TEXT_COLOR, relief="flat", borderwidth=0, wrap="word", font=("Consolas", 9), state="disabled")
        self.auth_output.pack(fill="both", expand=True, padx=14, pady=(0, 12))

    def _build_control(self):
        page = self.page_frame("control", "监控控制", "后台运行不显示命令窗口；停止会在当前扫描结束后生效。")
        card = self.card(page)
        card.pack(fill="x", padx=32, pady=(0, 14))
        buttons = tk.Frame(card, bg=PANEL_COLOR)
        buttons.pack(fill="x", padx=20, pady=20)
        self.action_button(buttons, "启动后台监控", self.start_monitor).pack(side="left")
        self.action_button(buttons, "安全停止", self.stop_monitor, DANGER_COLOR).pack(side="left", padx=10)
        self.action_button(buttons, "立即扫描一次", self.scan_once, "#2f6570").pack(side="left")
        tk.Label(card, text="立即扫描会执行重建。若开启自动清理，还可能删除正在投放的项目。仅查看名单请用「项目清理」的只读预览。", bg=PANEL_COLOR, fg=WARNING_COLOR, font=("Microsoft YaHei UI", 9), wraplength=650, justify="left").pack(anchor="w", padx=20, pady=(0, 18))
        startup = self.card(page)
        startup.pack(fill="x", padx=32, pady=(0, 14))
        tk.Label(startup, text="开机自启", bg=PANEL_COLOR, fg=TEXT_COLOR, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=20, pady=(18, 5))
        tk.Label(startup, text="登录 Windows 后自动启动后台监控。软件会优先使用计划任务，权限不足时自动改用启动文件夹。", bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=20)
        startup_actions = tk.Frame(startup, bg=PANEL_COLOR)
        startup_actions.pack(fill="x", padx=20, pady=16)
        self.action_button(startup_actions, "安装开机自启", self.install_startup).pack(side="left")
        self.action_button(startup_actions, "取消开机自启", self.uninstall_startup, "#6b7280").pack(side="left", padx=10)
        self.startup_status = tk.Label(startup_actions, text="", bg=PANEL_COLOR, fg=MUTED_COLOR, font=("Microsoft YaHei UI", 9))
        self.startup_status.pack(side="left", padx=12)

    def _build_logs(self):
        page = self.page_frame("logs", "运行日志", "日志默认保留 72 小时。")
        card = self.card(page)
        card.pack(fill="both", expand=True, padx=32, pady=(0, 22))
        actions = tk.Frame(card, bg=PANEL_COLOR)
        actions.pack(fill="x", padx=16, pady=14)
        self.action_button(actions, "刷新日志", self.refresh_logs, "#2f6570").pack(side="left")
        self.action_button(actions, "打开日志文件夹", self.open_logs, "#6b7280").pack(side="left", padx=10)
        self.log_text = tk.Text(card, bg=PANEL_COLOR, fg=TEXT_COLOR, relief="flat", borderwidth=0, wrap="none", font=("Consolas", 9), state="disabled")
        self.log_text.pack(fill="both", expand=True, padx=14, pady=(0, 14))

    def show_page(self, key):
        if key == "cleanup":
            self.refresh_cleanup()
        elif key == "history":
            self.refresh_history()
        elif key == "accounts":
            self.refresh_accounts()
        for name, page in self.pages.items():
            page.pack_forget()
            self.nav_buttons[name].configure(bg="#12343b")
        self.pages[key].pack(fill="both", expand=True)
        self.nav_buttons[key].configure(bg="#1c545b")

    def set_text(self, widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def refresh_all(self):
        self.refresh_dashboard()
        self.refresh_accounts()
        self.refresh_cleanup()
        self.refresh_auth_fields()
        self.refresh_logs()
        self.refresh_startup_status()

    def auto_refresh(self):
        self.refresh_dashboard()
        self.refresh_accounts()
        if self.pages["cleanup"].winfo_ismapped():
            self.refresh_cleanup()
        if self.pages["history"].winfo_ismapped():
            self.refresh_history()
        self.refresh_logs()
        self.after(10000, self.auto_refresh)

    def refresh_dashboard(self):
        status = status_panel.collect_status(self.base_dir)
        if not status["running"] and time.monotonic() >= self.next_retention_check:
            self.next_retention_check = time.monotonic() + 60
            cleanup.expire_idle_history(self.base_dir)
        self.metric_vars["running"].set("运行中" if status["running"] else "未运行")
        coverage = status["coverage"]
        total = len(coverage["rows"])
        self.metric_vars["accounts"].set(f"{coverage['detected']} / {total}" if total else "0")
        missing = coverage["missing"]
        self.nav_buttons["accounts"].configure(text=f"账户与项目  ·  {len(missing)} 未检测" if missing else "账户与项目")
        if missing:
            preview = "   ".join(row["account"] for row in missing[:3])
            more = " 等" if len(missing) > 3 else ""
            self.account_alert.configure(text=f"{len(missing)} 个账户未检测到    {preview}{more}     查看详情  ›")
            if not self.account_alert.winfo_manager():
                self.account_alert.pack(before=self.overview_content, fill="x", padx=32, pady=(12, 0))
        else:
            self.account_alert.pack_forget()
        self.metric_vars["projects"].set(str(status["project_count"]))
        self.metric_vars["full"].set(str(len(status["full_projects"])))
        self.metric_vars["failures"].set(str(status["failure_count"]))
        stamp = status["generated_at"].replace("T", " ")
        self.overview_status.configure(text=f"最近扫描  {stamp}" if stamp != "none" else "等待首次扫描完成")
        for item in self.risk_tree.get_children():
            self.risk_tree.delete(item)
        risk_rows = status["full_projects"] + status["near_projects"]
        for row in risk_rows:
            self.risk_tree.insert("", "end", values=(row.get("account"), row.get("name"), row.get("units")))
        if not risk_rows:
            self.risk_tree.insert("", "end", values=("", "当前没有单元数达到 80 的项目", ""))
        self.set_text(self.recent_log, "\n".join(status["recent_logs"] or ["暂无日志"]))

    def refresh_accounts(self):
        status = status_panel.collect_account_status(self.base_dir)
        coverage = status["coverage"]
        rows, missing = coverage["rows"], coverage["missing"]
        total = len(rows)
        source = "已保存" if coverage["manual"] else "自动获取"
        summary = f"{source} {total}  ·  已检测 {coverage['detected']}  ·  未检测到 {len(missing)}"
        if coverage["pending"]:
            summary += f"  ·  待扫描 {coverage['pending']}"
        self.account_hint.configure(text=summary, fg=DANGER_COLOR if missing else TEXT_COLOR)
        self.account_text.tag_remove("missing", "1.0", "end")
        bad = {row["account"] for row in missing}
        for n, line in enumerate(self.account_text.get("1.0", "end-1c").splitlines(), 1):
            for found in re.finditer(r"\b\d{10,}\b", line):
                if found.group() in bad:
                    self.account_text.tag_add("missing", f"{n}.{found.start()}", f"{n}.{found.end()}")
        labels = {"ok": "已检测", "partial": "已检测", "missing": "未检测到", "pending": "待扫描"}
        visible = missing if self.only_missing.get() else sorted(rows, key=lambda r: r["state"] != "missing")
        stamp = status["generated_at"].replace("T", " ")
        hint = f"最近扫描  {stamp}" if stamp != "none" else "等待首次扫描完成"
        if not visible and self.only_missing.get():
            hint += "   ·   暂无未检测记录"
        self.check_time.configure(text=hint)
        keys = []
        for index, row in enumerate(visible):
            aid, state = row["account"], row["state"]
            keys.append(aid)
            values = (row["position"], aid, labels[state], row["count"] if row["count"] is not None else "—", row["reason"])
            if self.check_tree.exists(aid):
                self.check_tree.item(aid, values=values, tags=(state,))
                self.check_tree.move(aid, "", index)
            else:
                self.check_tree.insert("", index, iid=aid, values=values, tags=(state,))
        self.check_tree.delete(*set(self.check_tree.get_children()).difference(keys))
        previous = self.account_tree.yview()[0]
        self.account_tree.delete(*self.account_tree.get_children())
        for account in status["accounts"]:
            for project in account.get("projects") or []:
                self.account_tree.insert("", "end", values=(account["advertiser_id"], project["name"],
                                                            project["unit_count"], project["project_id"]))
        self.account_tree.yview_moveto(previous)

    def refresh_auth_fields(self):
        settings = load_interface_settings(self.base_dir)
        for key, value in settings.items():
            if not self.auth_vars[key].get():
                self.auth_vars[key].set(value)

    def refresh_logs(self):
        parts = []
        for filename in ("project_monitor.log", "desktop_ui.log"):
            path = self.base_dir / "logs" / filename
            lines = status_panel.tail_lines(path, 80)
            if lines:
                parts.append(f"[{filename}]\n" + "\n".join(lines))
        if hasattr(self, "log_text"):
            self.set_text(self.log_text, "\n\n".join(parts) if parts else "暂无日志")

    def refresh_startup_status(self):
        script = scripts_dir(self.base_dir) / "startup_status.ps1"
        if not script.exists():
            self.startup_status.configure(text="当前软件版未生成开机自启脚本")
            return
        try:
            output = subprocess.check_output(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-BaseDir", str(self.base_dir)], text=True, encoding="utf-8", errors="replace", timeout=12, **hidden_subprocess_kwargs())
            self.startup_status.configure(text="已启用" if "_exists=true" in output.lower() else "未启用")
        except (OSError, subprocess.SubprocessError):
            self.startup_status.configure(text="状态读取失败")

    def save_accounts(self):
        try:
            ids = save_account_ids(self.base_dir, self.account_text.get("1.0", "end"))
        except ValueError as exc:
            messagebox.showerror(APP_TITLE, str(exc))
            return
        append_ui_log(self.base_dir, f"account ids saved count={len(ids)}")
        self.account_text.delete("1.0", "end")
        self.account_text.insert("1.0", "\n".join(ids))
        clear_scan_cache(self.base_dir)
        self.refresh_dashboard()
        self.refresh_accounts()
        if ids:
            self.account_hint.configure(text=f"已保存 {len(ids)} 个账户 ID")
            messagebox.showinfo(APP_TITLE, "账户 ID 已保存，下次扫描将按新列表执行。")
        else:
            self.account_hint.configure(text="未手动指定账户，将使用授权账户")
            messagebox.showinfo(APP_TITLE, "已清空手动账户 ID。请重新导入授权，软件将使用本次授权返回的账户。")

    def import_auth(self):
        try:
            save_interface_settings(self.base_dir, self.auth_vars["app_id"].get(), self.auth_vars["secret"].get(), self.auth_vars["callback"].get())
        except ValueError as exc:
            messagebox.showerror(APP_TITLE, str(exc))
            return
        self.auth_status.configure(text="正在导入授权，请稍候…")
        self.set_text(self.auth_output, "正在向千川验证授权…")
        threading.Thread(target=self._import_auth_worker, daemon=True).start()

    def _import_auth_worker(self):
        script = scripts_dir(self.base_dir) / "import_qianchuan_auth.ps1"
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-BaseDir", str(self.base_dir)]
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, **hidden_subprocess_kwargs())
            output = (result.stdout + "\n" + result.stderr).strip()
            ok = auth_import_succeeded(result.returncode, output, self.base_dir)
            append_ui_log(self.base_dir, f"auth import exit={result.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            output, ok = str(exc), False
            append_ui_log(self.base_dir, f"auth import error={exc}")
        self.after(0, lambda: self._finish_auth_import(ok, output))

    def _finish_auth_import(self, ok, output):
        self.set_text(self.auth_output, output or "未返回结果")
        has_account_warning = "ERROR project list failed" in output
        self.auth_status.configure(text="授权已导入，账户列表有警告" if ok and has_account_warning else "授权导入成功" if ok else "授权导入失败，请查看结果")
        if ok:
            detail = "授权导入成功。现在可以启动后台监控。"
            if has_account_warning:
                detail += "\n\n账户 ID 列表中有当前授权无权限的账户，请在“账户与项目”中删除或替换这些账户 ID。"
            messagebox.showinfo(APP_TITLE, detail)
        else:
            messagebox.showerror(APP_TITLE, "授权导入失败，请查看页面中的错误信息。")

    def start_monitor(self):
        if not auth_is_ready(self.base_dir):
            messagebox.showerror(APP_TITLE, "尚未导入授权。请先在“授权配置”保存并导入授权。")
            self.show_page("auth")
            return
        stop_file = project_monitor.stop_file_path(self.base_dir)
        stop_file.unlink(missing_ok=True)
        status = status_panel.collect_status(self.base_dir)
        if status["running"]:
            messagebox.showinfo(APP_TITLE, "后台监控已经在运行。")
            return
        try:
            subprocess.Popen(worker_command(self.base_dir), cwd=self.base_dir, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"启动失败：{exc}")
            append_ui_log(self.base_dir, f"monitor start failed error={exc}")
            return
        append_ui_log(self.base_dir, "monitor start requested")
        self.overview_status.configure(text="后台监控正在启动，首次扫描约需 1 分钟")
        self.after(1500, self.refresh_dashboard)

    def stop_monitor(self):
        stop_file = project_monitor.stop_file_path(self.base_dir)
        stop_file.parent.mkdir(parents=True, exist_ok=True)
        stop_file.write_text("stop\n", encoding="utf-8")
        append_ui_log(self.base_dir, "monitor stop requested")
        messagebox.showinfo(APP_TITLE, "已请求停止。当前 API 扫描结束后，后台监控会安全退出。")

    def scan_once(self):
        if not auth_is_ready(self.base_dir):
            messagebox.showerror(APP_TITLE, "尚未导入授权。请先在“授权配置”保存并导入授权。")
            self.show_page("auth")
            return
        detail = "立即扫描将按规则创建达到阈值的项目。"
        if cleanup.is_enabled(self.base_dir):
            detail += "已启用自动清理，满额重建可能删除正在投放的旧项目。"
        if not messagebox.askyesno(APP_TITLE, detail + "确认继续？", default="no"):
            return
        try:
            subprocess.Popen(worker_command(self.base_dir, once=True), cwd=self.base_dir, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"启动扫描失败：{exc}")
            return
        append_ui_log(self.base_dir, "one-time scan requested")
        self.overview_status.configure(text="已启动一次扫描")

    def run_startup_script(self, name, success_text):
        script = scripts_dir(self.base_dir) / name
        if not script.exists():
            messagebox.showerror(APP_TITLE, "开机自启脚本不存在。")
            return
        def worker():
            try:
                result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-BaseDir", str(self.base_dir)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45, **hidden_subprocess_kwargs())
                output = (result.stdout + "\n" + result.stderr).strip()
                ok = result.returncode == 0
            except (OSError, subprocess.SubprocessError) as exc:
                output, ok = str(exc), False
            append_ui_log(self.base_dir, f"startup script={name} exit={int(ok)} output={output[:180]}")
            self.after(0, lambda: self._finish_startup(ok, success_text, output))
        threading.Thread(target=worker, daemon=True).start()

    def _finish_startup(self, ok, success_text, output):
        self.refresh_startup_status()
        if ok:
            messagebox.showinfo(APP_TITLE, success_text)
        else:
            messagebox.showerror(APP_TITLE, f"操作失败：{output}")

    def install_startup(self):
        self.run_startup_script("install_startup.ps1", "开机自启已安装。")

    def uninstall_startup(self):
        self.run_startup_script("uninstall_startup.ps1", "开机自启已取消。")

    def open_logs(self):
        log_dir = self.base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(log_dir)


def main():
    if "--worker" in sys.argv:
        sys.argv = [arg for arg in sys.argv if arg != "--worker"]
        project_monitor.main()
        return
    ManagerApp(application_base_dir()).mainloop()


if __name__ == "__main__":
    main()
