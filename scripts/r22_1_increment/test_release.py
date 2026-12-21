"""Exercise r22.1 release guards without installing the patch or running a server."""
import argparse
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from build import build, manifest, pack
from verify import RELEASE, checksums, installed, members, read_base, verify


def tests(base_path, archive_path):
    base = read_base(base_path)
    archive = archive_path.read_bytes()
    verify(archive, base)
    raw = gzip.decompress(archive)
    files = members(raw)

    site = {p: h for p, h in installed(json.loads(files["delta.json"]), "new").items() if p.startswith("site/")}

    class PatchTests(unittest.TestCase):
        def test_rebuild_with_inherited_assets_and_exact_manifest_encoding(self):
            self.assertEqual(manifest(base, site), files["delta.json"])
            self.assertEqual(gzip.decompress(pack(files)), raw)

        def test_reject_changed_avatar_or_non_frontend_file(self):
            with self.assertRaisesRegex(ValueError, "头像"):
                manifest(base, {**site, base.avatar: "changed"})
            with self.assertRaisesRegex(ValueError, "前端"):
                manifest(base, {**site, "backend/extra.py": "unexpected"})

        def test_wrong_r22_package(self):
            with TemporaryDirectory() as tmp:
                altered = Path(tmp) / "baseline.tar.gz"
                original = base_path.read_bytes()
                altered.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    read_base(altered)

        def test_cannot_overwrite_delivery(self):
            with TemporaryDirectory() as tmp:
                out = Path(tmp)
                target = out / (RELEASE + ".tar.gz")
                target.write_bytes(b"existing")
                with self.assertRaisesRegex(ValueError, "已存在"):
                    build(base_path, out)
                self.assertEqual(target.read_bytes(), b"existing")

        def test_reject_non_site_content_and_unsafe_paths(self):
            for path in ("delta/backend/server.py", "delta/site/assets/debug.js.map",
                         "delta/migrate.sql", "delta/site/../config", "../outside"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    verify(pack({**files, path: b"unexpected"}), base)

        def test_corrupt_asset(self):
            with self.assertRaisesRegex(ValueError, "文件校验"):
                verify(pack({**files, "delta/site/index.html": b"changed"}), base)

        def test_substitution_with_new_checksums(self):
            for path, message in (("upgrade.py", "模板"), ("delta/site/index.html", "增量内容"),
                                  ("delta.json", "交付的 r22.1")):
                tampered = {**files, path: files[path] + b"\n"}
                tampered["SHA256SUMS"] = checksums(tampered)
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                    verify(pack(tampered), base)

        def test_no_trailing_data(self):
            with self.assertRaisesRegex(ValueError, "尾随数据"):
                verify(archive + b"trailing", base)

    return unittest.defaultTestLoader.loadTestsFromTestCase(PatchTests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    result = unittest.TextTestRunner(verbosity=2).run(tests(args.base, args.archive))
    raise SystemExit(0 if result.wasSuccessful() else 1)
