"""Stage immutable artifacts, then explicitly activate one verified release.

Uses the logged-in Alibaba Cloud CLI (aliyun ossutil). No secrets, private
configuration directories or installed application paths are accepted.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if __package__:
    from . import pack_release as release
else:
    import pack_release as release

BUCKET = "luotuoruanjiangengx"
PREFIX = "updates/jian-xiang-mu"
LIVE = PREFIX + "/latest.json"


def fetch(key, limit):
    url = release.HOST + "/" + key
    req = Request(url, headers={"Cache-Control": "no-cache"})
    with urlopen(req, timeout=75) as resp:
        release.require(resp.geturl() == url, "Unexpected redirect")
        content = resp.read(limit + 1)
        release.require(len(content) <= limit, "Remote object exceeds expected size")
        return content


def objects(folder, version):
    package = f"jian-xiang-mu-{version}.zip"
    return {
        f"{PREFIX}/{version}/app.zip": folder / "app.zip",
        f"downloads/packages/{package}": folder / package,
        f"{PREFIX}/{version}/SHA256SUMS.txt": folder / "SHA256SUMS.txt",
        f"{PREFIX}/{version}/latest.json": folder / "latest.json",
    }


def upload(cli, path, key, profile):
    mime = {".zip": "application/zip", ".json": "application/json", ".txt": "text/plain"}[path.suffix]
    command = [str(cli), "ossutil", "api", "put-object", "--region", "cn-beijing",
               "--bucket", BUCKET, "--key", key, "--body", "file://" + path.name, "--content-type", mime]
    if profile:
        command += ["--profile", profile]
    if key == LIVE:
        command += ["--cache-control", "no-cache, max-age=0, must-revalidate"]
    else:
        command += ["--forbid-overwrite", "--cache-control", "public, max-age=86400"]
    result = subprocess.run(command, cwd=path.parent, capture_output=True, timeout=180)
    release.require(not result.returncode, "OSS PUT failed. Check the CLI login and permissions for " + key)


def checksum_file(output, version):
    names = [f"jian-xiang-mu-{version}.zip", "app.zip", "latest.json"]
    canonical = "".join(f"{release.sha((output / name).read_bytes())}  {name}\n" for name in names)
    release.require((output / "SHA256SUMS.txt").read_bytes() == canonical.encode("ascii"),
                    "Unexpected checksum file")


def sync_version(output, version, cli=None, profile=None):
    checksum_file(output, version)
    for key, path in objects(output, version).items():
        local = path.read_bytes()
        try:
            actual = fetch(key, len(local))
        except HTTPError as exc:
            if exc.code != 404 or not cli:
                raise
            upload(cli, path, key, profile)
            actual = fetch(key, len(local))
        release.require(local == actual, "Immutable version conflict: " + key)
        print(release.sha(local), key)


def check_version(before, new):
    def parse(v):
        parts = v.split(".")
        release.require(len(parts) == 3 and all(n.isascii() and n.isdecimal() for n in parts), "Bad version")
        return tuple(map(int, parts))

    current = json.loads(before)["version"]
    release.require(parse(new) > parse(current), "The new version must be higher than live")
    return current


def activate(output, version, expected, cli, profile):
    before = fetch(LIVE, 1024 * 1024)
    release.require(expected and release.sha(before) == expected.lower(), "Live channel changed, stop")
    old = check_version(before, version)
    new = (output / "latest.json").read_bytes()
    versioned = fetch(f"{PREFIX}/{version}/latest.json", len(new))
    release.require(new == versioned and json.loads(new)["version"] == version, "Staging manifest changed")
    backup_dir = output.parent / "channel-backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"{old}-{release.sha(before)}.json"
    if not backup.exists():
        with backup.open("xb") as stream:
            stream.write(before)
    release.require(backup.read_bytes() == before, "Backup failed")
    print("Previous live manifest saved to", backup, flush=True)
    release.require(fetch(LIVE, len(before)) == before, "Concurrent publication detected, stop")
    upload(cli, output / "latest.json", LIVE, profile)
    release.require(fetch(LIVE, len(new)) == new, "Live verification failed, review backup immediately")
    print("Activated and verified", version, release.sha(new))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "stage", "activate"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--shell", type=Path, required=True)
    parser.add_argument("--aliyun", default="aliyun", help="Path to an installed Alibaba Cloud CLI")
    parser.add_argument("--profile", help="Already authorized local profile, defaults to current profile")
    parser.add_argument("--expected-live-sha256", help="Mandatory for activate. Hex digest from before staging.")
    args = parser.parse_args()
    output = args.output.resolve()
    release.verify(output, args.shell)
    version = json.loads((output / "latest.json").read_bytes())["version"]
    cli = None
    if args.action != "verify":
        cli = shutil.which(args.aliyun)
        release.require(cli, "Alibaba Cloud CLI missing")
        cli = Path(cli).resolve()
    if args.action == "stage":
        check_version(fetch(LIVE, 1024 * 1024), version)
    sync_version(output, version, cli if args.action == "stage" else None, args.profile)
    if args.action == "activate":
        activate(output, version, args.expected_live_sha256, cli, args.profile)
    else:
        current = fetch(LIVE, 1024 * 1024)
        print("Live version:", json.loads(current)["version"], "SHA-256:", release.sha(current))


if __name__ == "__main__":
    main()
