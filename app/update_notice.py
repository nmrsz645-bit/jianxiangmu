"""Read only the public version number. Installation belongs to the external updater."""

import json
import re
from pathlib import Path
from urllib.request import Request, urlopen

MANIFEST_URL = "https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com/updates/jian-xiang-mu/latest.json"
MAX_BYTES = 1024 * 1024
CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000


def has_launcher(app):
    root = Path(app).parent
    return (Path(app).name.lower() == "app"
            and all((root / path).is_file() for path in (
                "Start.cmd", "updater/UpdateAgent.exe", "updater/updater-config.json")))


def enabled(app):
    return has_launcher(app) and (Path(app).parent / "updater/enabled.flag").is_file()


def version_key(version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2,3}", version):
        raise ValueError("invalid version")
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (4 - len(parts))


def newer_version(current):
    installed = version_key(current)
    request = Request(MANIFEST_URL, headers={"Cache-Control": "no-cache", "Accept": "application/json"})
    with urlopen(request, timeout=8) as response:
        if response.geturl() != MANIFEST_URL:
            raise ValueError("unexpected update channel")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("invalid manifest size")
    info = json.loads(raw.decode("utf-8-sig"))
    latest = info.get("version") if isinstance(info, dict) else None
    return latest if version_key(latest) > installed else None


def instructions(app, version):
    if enabled(app):
        action = "请在「监控控制」点「安全停止」，等后台停止并退出所有窗口，再双击原目录的 Start.cmd，选择「是」。"
    elif has_launcher(app):
        action = "本机启动更新已关闭。请联系维护者确认更新设置，勿解压覆盖原目录。"
    else:
        action = "当前目录没有配套更新器。请按发布说明手动升级，保留原目录内的授权、账户与数据。"
    return f"发现新版本 {version}。\n\n{action}\n\n已经保存的授权和账户资料应留在本机。"
