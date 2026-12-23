"""Offline r23 release tests. No app configuration, services or database required."""
import argparse
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zlib

from package import (
    BACKEND, LIMIT, RELEASE, build, checksums, compress, installed, read_base,
    sha, tar_bytes, verify,
)


def tests(base_path, archive_path):
    base = read_base(base_path)
    archive = archive_path.read_bytes()
    files = verify(archive, base)
    raw = gzip.decompress(archive)

    class ReleaseTests(unittest.TestCase):
        def reject(self, changed, message, rehash=True):
            candidate = {**files, **changed}
            if rehash:
                candidate["SHA256SUMS"] = checksums(candidate)
            with self.assertRaisesRegex(ValueError, message):
                verify(compress(tar_bytes(candidate)), base)

        def test_exact_application_transition(self):
            delta = json.loads(files["delta.json"])
            self.assertEqual(tar_bytes(files), raw)
            self.assertEqual(installed(delta, "old"), base[0].files)
            self.assertEqual(len(installed(delta, "new")), 229)
            self.assertEqual(len(delta["unchanged"]), 163)
            self.assertEqual(sum(not h for h in delta["old"].values()), 56)
            self.assertEqual(sum(not h for h in delta["new"].values()), 51)
            self.assertEqual({k for k in delta["new"] if k.startswith("backend/")}, BACKEND)
            self.assertIn(base[0].avatar, delta["unchanged"])
            self.assertNotIn("delta/" + base[0].avatar, files)

        def test_installed_version_and_manual_match_release(self):
            product, number = RELEASE.rsplit("-", 1)
            status = files.get("delta/backend/ops/system_status.py", b"")
            self.assertIn(f'VERSION = "{product} {number}"'.encode(), status.splitlines())
            label = f"{number} · 待办、工单与例会".encode()
            self.assertTrue(any(label in data for path, data in files.items() if path.endswith(".js")))

        def test_wrong_parent_even_with_same_size(self):
            with TemporaryDirectory() as temp:
                path = Path(temp) / "changed.tar.gz"
                data = base_path.read_bytes()
                path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "原包摘要"):
                    read_base(path)

        def test_existing_delivery_protected(self):
            with TemporaryDirectory() as temp:
                path = Path(temp) / (RELEASE + ".tar.gz")
                path.write_bytes(b"existing")
                with self.assertRaisesRegex(ValueError, "已存在"):
                    build(base, path.parent)
                self.assertEqual(path.read_bytes(), b"existing")

        def test_disallowed_content(self):
            for name in ("../outside", "delta/site/../outside", "delta/site/assets/app.js.map",
                         "delta/backend/config/settings.py", "delta/" + base[0].avatar, "sql/update.sql"):
                with self.subTest(name=name):
                    self.reject({name: b"unexpected"}, "范围")

        def test_bad_checksum_and_rehashed_substitutions(self):
            for name in ("delta/site/index.html", "delta/backend/ops/read.py", "delta/site/assets/usage.md"):
                with self.subTest(name=name):
                    change = {name: files[name] + b"\n"}
                    self.reject(change, "文件摘要", rehash=False)
                    self.reject(change, "增量内容")

        def test_forged_manifest_and_matching_checksums(self):
            name = "backend/ops/incident_report.py"
            delta = json.loads(files["delta.json"])
            delta["new"][name] = sha(b"unexpected")
            self.reject({"delta.json": json.dumps(delta, sort_keys=True, indent=2).encode(),
                         "delta/" + name: b"unexpected"}, "目标文件")
            for key in ("old", "bases"):
                with self.subTest(key=key):
                    delta = json.loads(files["delta.json"])
                    delta[key].clear()
                    self.reject({"delta.json": json.dumps(delta, sort_keys=True, indent=2).encode()}, "升级清单")

        def test_rehashed_support_files(self):
            for name in ("一键升级.sh", "upgrade.py", "现场说明.md"):
                with self.subTest(name=name):
                    self.reject({name: files[name] + b"\n"}, "模板")

        def test_missing_or_duplicate_entry(self):
            subset = {name: value for name, value in files.items() if name != "delta/site/index.html"}
            with self.assertRaisesRegex(ValueError, "数量"):
                verify(compress(tar_bytes(subset)), base)
            # The first member in the canonical tar is SHA256SUMS.
            end = 512 + ((len(files["SHA256SUMS"]) + 511) // 512) * 512
            with self.assertRaisesRegex(ValueError, "重复"):
                verify(compress(raw[:end] + raw), base)

        def test_trailing_truncated_and_oversized_data(self):
            for candidate in (archive + b"extra", archive[:-4], archive + archive,
                              compress(raw + b"\0" * (LIMIT + 1 - len(raw))), compress(raw + b"\0")):
                with self.subTest(size=len(candidate)), self.assertRaises((ValueError, zlib.error)):
                    verify(candidate, base)

    return unittest.defaultTestLoader.loadTestsFromTestCase(ReleaseTests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    result = unittest.TextTestRunner(verbosity=2).run(tests(args.base, args.archive))
    raise SystemExit(not result.wasSuccessful())
