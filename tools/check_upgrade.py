"""Run the pinned public 2.0.5 updater only in a NEW disposable installation.

The operator chooses Yes/No in the original Windows dialog. No real account or
local installation path is accepted. The monitoring program is not launched.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zipfile import ZipFile

if __package__:
    from . import pack_release as release
else:
    import pack_release as release


def markers():
    names = (
        "config/qianchuan_config.json", "config/project_cleanup.json", "config/nested/empty.dat",
        "data/tokens.json", "data/failure_queue.json", "data/last_project_monitor_scan.json",
        "data/project_cleanup_pending.json", "data/custom/sample.bin", "data/worker_state.json",
        "data/账户目录/审计.bin", "logs/project_monitor.log", "logs/extra/记录.log",
        "账户ID.txt", "千川接口.txt", "项目名称.txt", "本机资料.txt", "大写.TXT",
    )
    return {name: (b"" if name.endswith(".dat") else b"[]" if name.endswith("queue.json")
                   else b"{}" if name.endswith(".json") else b"0000000000\r\n0000000001\r\n"
                   if name == "账户ID.txt" else ("INERT FILE CHECK " + name).encode()) for name in names}


def snapshot(folder):
    return {f.relative_to(folder).as_posix(): release.sha(f.read_bytes())
            for f in folder.rglob("*") if f.is_file()}


def exercise(shell, output, live, accept):
    release.require(os.name == "nt", "Windows is required")
    release.verify(output, shell)
    raw = (output / "latest.json").read_bytes()
    meta = json.loads(raw)
    url = release.CHANNEL + ("" if live else "/" + meta["version"]) + "/latest.json"
    with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=30) as response:
        release.require(response.geturl() == url and response.read(len(raw) + 1) == raw,
                        "The selected HTTPS manifest does not match this build")
    with TemporaryDirectory(prefix="jian-205-") as temp:
        root = Path(temp)
        app = root / "app"
        with ZipFile(shell) as z:
            z.extractall(root)
        cfg = root / "updater/updater-config.json"
        if not live:
            obj = json.loads(cfg.read_bytes())
            obj["manifestUrl"] = url
            cfg.write_bytes(json.dumps(obj).encode("ascii"))
        for name, content in markers().items():
            file = app / name
            file.parent.mkdir(exist_ok=True, parents=True)
            with file.open("xb") as stream:
                stream.write(content)
        before = snapshot(app)
        print(f"隔离目录 {root}，请核对版本为 {meta['version']}，在测试弹窗选择「{'是' if accept else '否'}」。", flush=True)
        subprocess.run([root / "updater/UpdateAgent.exe", "--check", cfg], cwd=root, check=True)
        if accept:
            expected = {name: release.sha(value) for name, value in markers().items()}
            actual = snapshot(app)
            release.require(all(actual.get(n) == h for n, h in (expected | meta["files"]).items()),
                            "Data or program files changed unexpectedly")
            release.require(snapshot(root / "app.previous") == before, "Backup mismatch")
            print(f"已验证程序文件、{len(expected)} 个本机测试文件和 app.previous。")
        else:
            release.require(snapshot(app) == before and not (root / "app.previous").exists(),
                            "Decline changed the original installation")
            print("原版保持不变。请同时确认确实弹出了版本选择框。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shell", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--choice", choices=["accept", "decline"], required=True)
    parser.add_argument("--live", action="store_true", help="Use the unmodified public updater configuration")
    args = parser.parse_args()
    exercise(args.shell, args.output, args.live, args.choice == "accept")
