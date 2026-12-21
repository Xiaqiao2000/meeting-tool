"""Run offline checks on a build without extracting or installing it."""
import argparse
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build import build, pack
from release import RELEASE, checksums, read_base
from verify import members, scan, verify


class ScanTests(unittest.TestCase):
    def test_css_class_name_is_not_an_api_key(self):
        scan("delta/site/assets/style.css", b".task-filter-button-visible { display: block }")

    def test_rejects_embedded_secret_without_logging_it(self):
        for value in (b"sk-" + b"abc-" * 6, b"Bearer " + b"x" * 18):
            with self.subTest(length=len(value)), self.assertRaisesRegex(ValueError, "凭据") as caught:
                scan("delta/site/assets/main.js", value)
            self.assertNotIn(value.decode(), str(caught.exception))

    def test_rejects_unapproved_addresses_and_files(self):
        for name, data in (("delta/site/.env", b""), ("file.py", b"https://example.invalid"),
                           ("file.py", b"something@" + b"example.invalid"), ("index.js.map", b"")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                scan(name, data)


def archive_tests(base_path, archive_path):
    # The historical archive is provided by the operator and is never stored in Git.
    base = read_base(base_path)
    archive = archive_path.read_bytes()
    verify(archive, base)
    files = members(gzip.decompress(archive))

    class ArchiveTests(unittest.TestCase):
        def test_repack_has_identical_tar_contents(self):
            self.assertEqual(gzip.decompress(pack(files)), gzip.decompress(archive))

        def test_wrong_baseline_rejected_before_build(self):
            with TemporaryDirectory() as directory:
                path = Path(directory) / "wrong.tar.gz"
                original = base_path.read_bytes()
                path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    build(path, path.parent)
                self.assertFalse((path.parent / (RELEASE + ".tar.gz")).exists())

        def test_no_overwrite(self):
            with TemporaryDirectory() as directory:
                target = Path(directory) / (RELEASE + ".tar.gz")
                target.write_bytes(b"already here")
                with self.assertRaisesRegex(ValueError, "已存在"):
                    build(base_path, target.parent)
                self.assertEqual(target.read_bytes(), b"already here")

        def test_invalid_payload_never_published(self):
            with TemporaryDirectory() as directory, patch("build.frontend_files", return_value=[]):
                with self.assertRaises(ValueError):
                    build(base_path, Path(directory))
                self.assertEqual(list(Path(directory).iterdir()), [])

        def test_corruption_or_extra_data(self):
            for bad in (archive[:-1], archive + b"extra", archive[:3] + b"\x08" + archive[4:]):
                with self.assertRaises(ValueError):
                    verify(bad, base)

        def test_unexpected_path(self):
            with self.assertRaisesRegex(ValueError, "路径"):
                verify(pack({**files, "../outside": b"unexpected"}), base)

        def test_changed_file_invalidates_checksums(self):
            with self.assertRaisesRegex(ValueError, "文件校验"):
                verify(pack({**files, "upgrade.py": b"changed"}), base)

        def test_modified_sql_with_recomputed_checksums(self):
            for down in (False, True):
                bad = {**files, base.sql_name(down): b"SELECT 1"}
                bad["SHA256SUMS"] = checksums(bad)
                with self.assertRaisesRegex(ValueError, "模板"):
                    verify(pack(bad), base)

        def test_changed_manifest_with_consistent_local_checksums(self):
            # Extra whitespace leaves JSON semantics and file hashes intact.
            bad = {**files, "delta.json": files["delta.json"] + b"\n"}
            bad["SHA256SUMS"] = checksums(bad)
            with self.assertRaisesRegex(ValueError, "已交付 r22"):
                verify(pack(bad), base)

    return unittest.defaultTestLoader.loadTestsFromTestCase(ArchiveTests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查 r22 构建及保护逻辑")
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ScanTests)
    suite.addTests(archive_tests(args.base, args.archive))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
