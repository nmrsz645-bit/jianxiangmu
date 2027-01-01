import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from tools import pack_release as release


class ReleaseTests(unittest.TestCase):
    def test_forbidden_files_and_prefixes(self):
        for name in ("../app.exe", "C:/app.exe", "scripts/../app.exe", "/abc", "app\\..\\evil",
                     "config/1", "DATA/a.json", "logs/a", "app.previous/file", "a/foo. ", "a//b",
                     "_internal/_tcl_data/Config/x", "x/tokens.json", ".env"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                release.safe_path(name)
        for name in ("账户ID.txt", "千川接口.txt", "项目名称.txt", "anything.txt",
                     "app/建项目监控.exe", "scripts/publish.ps1", "_internal/file.txt",
                     "_internal/Secret.json", "_internal/tcl8/secret.png", "_internal/a.exe"):
            self.assertFalse(release.allowed_app_file(name))
        for name in release.PROGRAM:
            self.assertTrue(release.allowed_app_file(name))

    def test_old_shell_must_match_pinned_sha(self):
        with TemporaryDirectory() as d:
            shell = Path(d) / "shell.zip"
            shell.write_bytes(b"unrecognized")
            with self.assertRaisesRegex(ValueError, "Unrecognized"):
                release.shell_files(shell)

    def test_reject_dirty_build_before_packaging(self):
        with TemporaryDirectory() as d:
            build = Path(d)
            for name in ("scripts/private.ps1", "config/qianchuan_config.json", "data/tokens.json",
                         "logs/project_monitor.log", "建项目监控/账户ID.txt", "建项目监控/千川接口.txt",
                         "建项目监控/_internal/secret.zip", "建项目监控/_internal/_tcl_data/.env"):
                path = build / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.touch()
                with self.subTest(name=name), self.assertRaises(ValueError):
                    release.collect(build)
                path.unlink()
                while path.parent != build:
                    path = path.parent
                    path.rmdir()

    def test_program_and_full_zip_must_match_with_no_data(self):
        with TemporaryDirectory() as d:
            wd = Path(d)
            app = {name: b"test" for name in release.PROGRAM}
            app["version.json"] = b'{"version":"2.0.7"}'
            outer = {name: b"file" for name in release.OUTER}
            full = {"app/" + name: content for name, content in app.items()}
            full.update(outer)
            full["使用说明.txt"] = b"test"
            payload = wd / "app.zip"
            package = wd / "jian-xiang-mu-2.0.7.zip"
            release.write_zip(payload, app)
            release.write_zip(package, full)
            with self.assertRaises(FileExistsError):
                release.write_zip(package, full)
            meta = dict(version="2.0.7", files=release.archive_hashes(payload),
                        sha256=release.sha(payload.read_bytes()), url=release.CHANNEL + "/2.0.7/app.zip")
            (wd / "latest.json").write_text(json.dumps(meta))
            with patch.object(release, "shell_files", side_effect=lambda path: outer | {"app/Start-App.cmd": b"test"}):
                release.verify(wd, None)
                with ZipFile(package, "a") as z:
                    z.writestr("app/账户ID.txt", "test")
                with self.assertRaises(ValueError):
                    release.verify(wd, None)
            payload.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                release.verify(wd, None)
