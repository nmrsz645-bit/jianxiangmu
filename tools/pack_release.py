"""Build the full Windows package and the original UpdateAgent's app-only payload.

Run from an isolated PyInstaller output, never from an installed client.
This utility has no upload credentials and does not change the live channel.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HOST = "https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com"
CHANNEL = HOST + "/updates/jian-xiang-mu"
SHELL_URL = HOST + "/downloads/packages/jian-xiang-mu-2.0.5.zip"
SHELL_SHA256 = "b5629c8273bb60cf5adaea14e692e282031ecb01b52bf886faa26848fbabad9a"
OUTER = {"Start.cmd", "updater/enabled.flag", "updater/UpdateAgent.exe", "updater/updater-config.json"}
SCRIPTS = {"scripts/" + name for name in (
    "import_qianchuan_auth.ps1", "install_startup.ps1", "probe_qianchuan.ps1",
    "startup_status.ps1", "uninstall_startup.ps1", "watchdog.bat",
    "watchdog_loop.bat", "watchdog_mutex.ps1",
)}
EXE = "建项目监控.exe"
PROGRAM = {EXE, "Start-App.cmd", "version.json", "_internal/base_library.zip",
           "_internal/python313.dll", "_internal/_tkinter.pyd"} | SCRIPTS
PRIVATE = {"config", "data", "logs", "app.previous", "tokens.json", ".env", "__pycache__"}
TCL_EXT = {"", ".msg", ".tcl", ".enc", ".gif", ".eps", ".terms", ".tm"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe_path(name):
    parts = name.split("/")
    require(all(p and p not in (".", "..") and p.casefold() not in PRIVATE and
                not p.endswith((" ", ".")) and not any(c in p for c in ":\\\x00") for p in parts),
            "Unsafe or private path in build")
    return PurePosixPath(name)


def allowed_app_file(name):
    p = safe_path(name)
    if name in PROGRAM:
        return True
    if len(p.parts) == 2 and p.parts[0] == "_internal":
        return p.suffix.lower() in {".pyd", ".dll"}
    if len(p.parts) >= 3 and p.parts[0] == "_internal" and p.parts[1] in {"_tcl_data", "_tk_data", "tcl8"}:
        return p.suffix.lower() in TCL_EXT
    return False


def shell_files(shell):
    require(sha(shell.read_bytes()) == SHELL_SHA256, "Unrecognized 2.0.5 shell. Use the pinned public archive.")
    with ZipFile(shell) as z:
        shell_data = {item.filename.replace("\\", "/"): z.read(item) for item in z.infolist()
                      if item.filename.replace("\\", "/") in OUTER | {"app/Start-App.cmd"}}
    cfg = json.loads(shell_data["updater/updater-config.json"])
    require(cfg["manifestUrl"] == CHANNEL + "/latest.json" and cfg["appId"] == "jian-xiang-mu"
            and cfg["appRoot"] == r"..\app" and cfg["versionFile"] == "version.json"
            and {"config", "data", "logs", "*.txt"} <= set(cfg["preservePaths"]), "Unexpected updater settings")
    return shell_data


def collect(build):
    """Reject extra files and links before reading any file contents."""
    require(build.is_dir() and not build.is_symlink() and not build.is_junction(), "Expected clean desktop output")
    paths = {}
    for f in build.rglob("*"):
        name = f.relative_to(build).as_posix()
        safe_path(name)
        require(not f.is_symlink() and not f.is_junction(), "Linked files are not allowed")
        if f.is_dir():
            continue
        if name == "使用说明.txt":
            continue
        app_name = name.removeprefix("建项目监控/")
        expected = app_name in SCRIPTS | {"version.json"} or name.startswith("建项目监控/")
        require(expected and allowed_app_file(app_name) and app_name not in paths
                and app_name != "Start-App.cmd" and f.is_file(), "Unexpected file in desktop output")
        paths[app_name] = f
    require(PROGRAM - {"Start-App.cmd"} <= set(paths), "Incomplete program files")
    require(len({n.casefold() for n in paths}) == len(paths), "Case-insensitive file name collision")
    return {name: path.read_bytes() for name, path in paths.items()}


def write_zip(path, files):
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as z:
        for name, content in sorted(files.items()):
            safe_path(name)
            info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 0
            z.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=6)


def archive_hashes(path):
    with ZipFile(path) as z:
        result = {}
        seen = set()
        for item in z.infolist():
            name = item.filename
            safe_path(name)
            require(name.casefold() not in seen, "Duplicate path")
            seen.add(name.casefold())
            result[name] = sha(z.read(item))
        return result


def verify(directory, shell):
    manifest = json.loads((directory / "latest.json").read_bytes())
    v = manifest["version"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v), "Invalid version")
    require(manifest["url"] == f"{CHANNEL}/{v}/app.zip", "Wrong payload URL")
    payload = directory / "app.zip"
    require(sha(payload.read_bytes()) == manifest["sha256"], "Payload SHA-256 mismatch")
    files = archive_hashes(payload)
    require(files == manifest["files"] and PROGRAM <= files.keys()
            and all(map(allowed_app_file, files)), "Invalid application payload or hash map")
    with ZipFile(payload) as z:
        require(json.loads(z.read("version.json"))["version"] == v, "Version mismatch")
    package = directory / f"jian-xiang-mu-{v}.zip"
    full = archive_hashes(package)
    outer = shell_files(shell)
    require(files["Start-App.cmd"] == sha(outer.pop("app/Start-App.cmd")), "Launcher mismatch")
    expected = {"app/" + name: digest for name, digest in files.items()}
    expected.update({name: sha(content) for name, content in outer.items()})
    require(set(full) == set(expected) | {"使用说明.txt"}
            and all(full[n] == h for n, h in expected.items()), "Full package and OTA differ")
    print(f"Verified {v}: {len(files)} app files, {len(full)} full package files")
    print(f"{manifest['sha256']}  app.zip\n{sha(package.read_bytes())}  {package.name}")


def pack(build, shell, output, notes):
    outer = shell_files(shell)
    app = collect(build)
    app["Start-App.cmd"] = outer.pop("app/Start-App.cmd")
    v = json.loads(app["version.json"])["version"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v), "Invalid version")
    require(build.name == f"建项目监控-{v}", "Build folder version mismatch")
    repo = Path(__file__).resolve().parents[1]
    for name in SCRIPTS | {"version.json", "使用说明.txt"}:
        src = repo / name if name in SCRIPTS else repo / "release_template" / name
        require((build / name).read_bytes() == src.read_bytes(), "Stale or modified script, version or guide")
    require(notes.strip() and len(notes) <= 450, "Use a short public update message")
    output.mkdir(parents=True, exist_ok=False)
    payload = output / "app.zip"
    write_zip(payload, app)
    files = {name: sha(content) for name, content in sorted(app.items())}
    manifest = dict(notes=notes, url=f"{CHANNEL}/{v}/app.zip", version=v, files=files,
                    sha256=sha(payload.read_bytes()))
    (output / "latest.json").write_bytes(json.dumps(manifest, separators=(",", ":")).encode("ascii"))
    package = output / f"jian-xiang-mu-{v}.zip"
    full = {"app/" + name: content for name, content in app.items()}
    write_zip(package, full | outer | {"使用说明.txt": (build / "使用说明.txt").read_bytes()})
    verify(output, shell)
    checks = "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in (package, payload, output / "latest.json"))
    (output / "SHA256SUMS.txt").write_bytes(checks.encode("ascii"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--shell", type=Path, required=True, help="Verified public 2.0.5 full ZIP")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--notes")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.verify:
        verify(args.output, args.shell)
    elif args.build and args.notes:
        pack(args.build, args.shell, args.output, args.notes)
    else:
        parser.error("Provide --build and --notes, or use --verify")
