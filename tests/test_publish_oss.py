import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from tools import publish_oss as pub
from tools import pack_release as pack
from tools import check_upgrade as upgrade


class PublishingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "production"
        self.out.mkdir()
        self.v = "2.0.7"
        self.before = b'{"version":"2.0.5"}'
        self.new = b'{"version":"2.0.7"}'
        (self.out / "latest.json").write_bytes(self.new)

    def test_monotonic_versions(self):
        self.assertEqual(pub.check_version(self.before, "2.0.10"), "2.0.5")
        for wrong in ("2.0.5", "2.0.4", "2.0.6.1", "invalid"):
            with self.assertRaises(ValueError):
                pub.check_version(self.before, wrong)

    def test_activation_guards_before_upload(self):
        for remote in ([self.new], [self.before, self.before], [self.before, self.new, self.new]):
            with patch.object(pub, "fetch", side_effect=remote), patch.object(pub, "upload") as upload:
                with self.assertRaises(ValueError):
                    pub.activate(self.out, self.v, pack.sha(self.before), "official", None)
                upload.assert_not_called()

    def test_backup_before_single_live_write(self):
        def write(cli, file, key, profile):
            self.assertEqual(key, pub.LIVE)
            self.assertEqual(file.read_bytes(), self.new)
            backups = list((self.out.parent / "channel-backups").glob("*.json"))
            self.assertEqual([b.read_bytes() for b in backups], [self.before])
        with patch.object(pub, "fetch", side_effect=[self.before, self.new, self.before, self.new]), \
                patch.object(pub, "upload", side_effect=write) as upload:
            pub.activate(self.out, self.v, pack.sha(self.before), "official", None)
            upload.assert_called_once()

    def test_never_overwrite_immutable_files_and_only_create_on_404(self):
        path = self.out / "latest.json"
        with patch.object(pub, "checksum_file"), patch.object(pub, "objects", return_value={"x": path}), \
                patch.object(pub, "upload") as put:
            with patch.object(pub, "fetch", return_value=self.before), self.assertRaises(ValueError):
                pub.sync_version(self.out, self.v, "official")
            with patch.object(pub, "fetch", side_effect=HTTPError("x", 403, "", {}, None)), self.assertRaises(HTTPError):
                pub.sync_version(self.out, self.v, "official")
            put.assert_not_called()
            with patch.object(pub, "fetch", side_effect=[HTTPError("x", 404, "", {}, None), self.new]):
                pub.sync_version(self.out, self.v, "official")
            put.assert_called_once_with("official", path, "x", None)

    def test_only_fixed_public_keys_and_inert_markers(self):
        targets = pub.objects(self.out, self.v)
        self.assertEqual(set(targets), {"updates/jian-xiang-mu/2.0.7/app.zip",
                                       "updates/jian-xiang-mu/2.0.7/SHA256SUMS.txt",
                                       "updates/jian-xiang-mu/2.0.7/latest.json",
                                       "downloads/packages/jian-xiang-mu-2.0.7.zip"})
        self.assertNotIn(pub.LIVE, targets)
        self.assertEqual(json.loads(upgrade.markers()["data/tokens.json"]), {})
        self.assertIn("账户ID.txt", upgrade.markers())
        self.assertEqual(len(upgrade.markers()), 17)

    def test_cli_uses_the_right_public_body_and_existing_profile(self):
        with patch.object(pub.subprocess, "run") as run:
            run.return_value.returncode = 0
            pub.upload("cli", self.out / "latest.json", "updates/jian-xiang-mu/2.0.7/latest.json", "example")
            self.assertIn("--forbid-overwrite", run.call_args.args[0])
            pub.upload("cli", self.out / "latest.json", pub.LIVE, None)
            args = run.call_args.args[0]
            self.assertNotIn("--forbid-overwrite", args)
            self.assertIn("file://latest.json", args)
            self.assertIn("no-cache, max-age=0, must-revalidate", args)
            self.assertEqual(run.call_args.kwargs["cwd"], self.out)
