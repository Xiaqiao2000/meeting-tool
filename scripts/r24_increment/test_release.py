"""Offline r24 archive integrity tests and isolated upgrade/rollback state-machine tests."""
import argparse
import builtins
from contextlib import contextmanager
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
import types
import unittest
from unittest import mock
import zlib

from package import (
    BACKEND,
    LIMIT,
    R22_1_ID,
    R22_ID,
    R23_FILE_COUNT,
    R23_ID,
    RELEASE,
    build,
    checksums,
    compress,
    installed,
    read_base,
    schema_plan,
    sha,
    tar_bytes,
    verify,
)


BASE_HISTORY = tuple(schema_plan()["base_history"])


class FakeMySQLError(Exception):
    def __init__(self, msg, errno=1142):
        super().__init__(msg)
        self.errno = errno


class FakeMySQLState:
    """In-memory MySQL 8.0 state machine modeling schema_plan + database.py queries."""

    def __init__(self, *, db_name="ops_prod", allow_ddl=True, fail_activate=False):
        self.db_name = db_name
        self.allow_ddl = allow_ddl
        self.fail_activate = fail_activate
        self.table_count = 44
        self.fk_count = 0
        self.columns = {}
        self.migrations = set(BASE_HISTORY)
        self.project_rows = [{"id": 1, "sprint_active": 0, "sprint_target_date": None, "sprint_scope": None}]
        self.locked = False

    def pre_add_columns(self):
        self.columns = {
            "sprint_active": ("tinyint", "NO", "0"),
            "sprint_target_date": ("date", "YES", None),
            "sprint_scope": ("json", "YES", None),
        }

    def snapshot(self):
        return (
            dict(self.columns),
            set(self.migrations),
            [dict(r) for r in self.project_rows],
        )

    def restore(self, snap):
        self.columns, self.migrations, self.project_rows = snap


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        st = self.conn.state
        q = " ".join(sql.split())
        self._rows = []
        self.rowcount = 0
        if q.startswith("SELECT GET_LOCK("):
            st.locked = True
            self._rows = [(1, st.db_name, "utf8mb4", 1)]
        elif q.startswith("SET SESSION"):
            return
        elif "information_schema.TABLES" in q:
            self._rows = [(st.table_count,)]
        elif "information_schema.KEY_COLUMN_USAGE" in q:
            self._rows = [(st.fk_count,)]
        elif "information_schema.COLUMNS" in q:
            self._rows = [(k, *v) for k, v in st.columns.items()]
        elif q == "SELECT app, name FROM omt_django_migrations":
            self._rows = sorted(st.migrations)
        elif "WHERE 1=0" in q:
            return
        elif q.startswith("ALTER TABLE `omt_project`"):
            if not st.allow_ddl:
                raise FakeMySQLError("ALTER command denied", errno=1142)
            st.pre_add_columns()
        elif q.startswith("UPDATE omt_project SET sprint_scope = JSON_OBJECT()"):
            if st.fail_activate:
                raise FakeMySQLError("Injected activate error", errno=1205)
            for row in st.project_rows:
                if row.get("sprint_scope") is None:
                    row["sprint_scope"] = {}
            self.rowcount = len(st.project_rows)
        elif q.startswith("DELETE FROM omt_django_migrations WHERE app=%s AND name=%s"):
            entry = tuple(params)
            if entry in st.migrations:
                st.migrations.remove(entry)
                self.rowcount = 1
            else:
                self.rowcount = 0
        else:
            raise AssertionError(f"Unhandled fake SQL: {q}")

    def executemany(self, sql, seq):
        st = self.conn.state
        if "INSERT INTO omt_django_migrations" in sql:
            if st.fail_activate:
                raise FakeMySQLError("Injected migration insert error", errno=1205)
            for entry in seq:
                st.migrations.add(tuple(entry))
            self.rowcount = len(seq)
        else:
            raise AssertionError(f"Unhandled fake executemany: {sql}")

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConnection:
    def __init__(self, state):
        self.state = state
        self._tx_snap = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.state.locked = False
        return False

    def cursor(self):
        return FakeCursor(self)

    def start_transaction(self):
        self._tx_snap = self.state.snapshot()

    def commit(self):
        self._tx_snap = None

    def rollback(self):
        if self._tx_snap is not None:
            self.state.restore(self._tx_snap)
            self._tx_snap = None


class FakeFcntl:
    LOCK_SH = 1
    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def __init__(self):
        self.blocked_paths = set()
        self.fd_names = {}
        self.locks = {}

    def flock(self, fileobj, flags):
        fd = fileobj.fileno() if hasattr(fileobj, "fileno") else fileobj
        name = self.fd_names.get(fd, str(fd))
        if name in self.blocked_paths:
            raise BlockingIOError("resource temporarily unavailable")
        self.locks[name] = flags


def _make_site_content_for_hash(target_hash):
    # We seed synthetic r23 files and patch expected hashes in delta.json?
    # Better: use real bytes from r23 archive when available, and deterministic
    # placeholder bytes for r23 unchanged files, building a consistent test package
    # OR seeding exact real bytes? Wait: we have the exact r24 archive; for unchanged
    # files whose bytes aren't in r24, we only have their SHA-256!
    raise NotImplementedError


def tests(base_path, archive_path):
    base = read_base(base_path)
    archive = archive_path.read_bytes()
    files, tar_sha = verify(archive, base)
    raw = gzip.decompress(archive)

    class ReleaseArchiveTests(unittest.TestCase):
        def reject(self, changed, message, rehash=True):
            candidate = {**files, **changed}
            if rehash:
                candidate["SHA256SUMS"] = checksums(candidate)
            with self.assertRaisesRegex(ValueError, message):
                verify(compress(tar_bytes(candidate)), base)

        def test_exact_application_and_schema_transition(self):
            delta = json.loads(files["delta.json"])
            self.assertEqual(tar_bytes(files), raw)
            self.assertEqual(installed(delta, "old"), base[0].files)
            self.assertEqual(len(installed(delta, "old")), R23_FILE_COUNT)
            self.assertEqual({k for k in delta["new"] if k.startswith("backend/")}, BACKEND)
            self.assertEqual(len(BACKEND), 17)
            self.assertIn("delta/backend/ops/jira.py", files)
            self.assertIn("delta/backend/ops/system_catalog.py", files)
            self.assertIn("delta/backend/ops/jira_create_api.py", files)
            self.assertIn(base[0].avatar, delta["unchanged"])
            self.assertNotIn("delta/" + base[0].avatar, files)
            self.assertIn("delta/backend/ops/sprints.py", files)
            self.assertIn("delta/backend/ops/migrations/0027_project_sprint.py", files)
            self.assertIn("delta/backend/ops/migrations/0028_project_sprint_scope.py", files)
            self.assertEqual(delta["bases"], {R23_ID: {"r22": R22_ID, "r22_1": R22_1_ID}})

        def test_installed_version_and_manual_match_r24(self):
            status = files.get("delta/backend/ops/system_status.py", b"")
            self.assertIn(b'VERSION = "ops-meetings r24"', status.splitlines())
            label = "r24 · 待办、工单与例会".encode("utf-8")
            self.assertTrue(any(label in data for path, data in files.items() if path.endswith(".js")))

        def test_sql_scripts_have_guards_and_no_destructive_ops(self):
            up_sql = files["r24_升级.sql"].decode("utf-8")
            down_sql = files["r24_回滚.sql"].decode("utf-8")
            self.assertEqual(up_sql.count("ADD COLUMN"), 3)
            self.assertNotIn("DROP COLUMN", up_sql)
            self.assertIn("R24_SCHEMA_OK", up_sql)
            self.assertIn("GET_LOCK", up_sql)
            self.assertEqual(down_sql.count("DROP COLUMN"), 3)
            self.assertNotIn("ADD COLUMN", down_sql)
            self.assertIn("R24_STOP_KEEP_R24_DATA", down_sql)
            self.assertIn("R23_SCHEMA_OK", down_sql)
            self.assertNotIn("DROP TABLE", up_sql + down_sql)
            self.assertNotIn("DELETE FROM", up_sql + down_sql)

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
            for name in (
                "../outside",
                "delta/site/../outside",
                "delta/site/assets/app.js.map",
                "delta/backend/config/settings.py",
                "delta/backend/ops/test_sprints.py",
                "delta/" + base[0].avatar,
                "sql/extra.sql",
            ):
                with self.subTest(name=name):
                    self.reject({name: b"unexpected"}, "范围|异常")

        def test_bad_checksum_and_rehashed_substitutions(self):
            for name in ("delta/site/index.html", "delta/backend/ops/sprints.py"):
                with self.subTest(name=name):
                    change = {name: files[name] + b"\n"}
                    self.reject(change, "文件摘要", rehash=False)
                    self.reject(change, "增量内容")

        def test_forged_manifest_and_matching_checksums(self):
            name = "backend/ops/sprints.py"
            delta = json.loads(files["delta.json"])
            delta["new"][name] = sha(b"unexpected")
            self.reject(
                {
                    "delta.json": json.dumps(delta, sort_keys=True, indent=2).encode(),
                    "delta/" + name: b"unexpected",
                },
                "升级清单|模板",
            )
            for key in ("old", "bases"):
                with self.subTest(key=key):
                    delta = json.loads(files["delta.json"])
                    delta[key].clear()
                    self.reject({"delta.json": json.dumps(delta, sort_keys=True, indent=2).encode()}, "升级清单|模板")

        def test_rehashed_support_files(self):
            for name in (
                "一键升级.sh",
                "upgrade.py",
                "database.py",
                "schema.json",
                "r24_升级.sql",
                "r24_回滚.sql",
                "DBA执行步骤.md",
                "现场说明.md",
            ):
                with self.subTest(name=name):
                    self.reject({name: files[name] + b"\n"}, "模板")

        def test_privacy_scanner_blocks_sensitive_strings(self):
            from package import scan

            for label, payload_bytes in (
                ("email", b"contact admin@corp.example.com\n"),
                ("phone", b"mobile 13812345678\n"),
                ("ipv4", b"host = 10.20.30.40\n"),
                ("secret", b"api_key='sk-1234567890abcdef123456'\n"),
                ("homedir", b"path = /home/deploy/app\n"),
                ("url", b"https://internal.corp.local/api\n"),
            ):
                with self.subTest(label=label):
                    with self.assertRaises(ValueError):
                        scan("delta/backend/ops/sprints.py", payload_bytes)

        def test_missing_or_duplicate_entry(self):
            subset = {name: value for name, value in files.items() if name != "delta/site/index.html"}
            with self.assertRaisesRegex(ValueError, "文件摘要|增量内容|清单"):
                verify(compress(tar_bytes(subset)), base)
            end = 512 + ((len(files["SHA256SUMS"]) + 511) // 512) * 512
            with self.assertRaisesRegex(ValueError, "重复"):
                verify(compress(raw[:end] + raw), base)

        def test_trailing_truncated_and_oversized_data(self):
            for candidate in (
                archive + b"extra",
                archive[:-4],
                archive + archive,
                compress(raw + b"\0" * (LIMIT + 1 - len(raw))),
                compress(raw + b"\0"),
            ):
                with self.subTest(size=len(candidate)), self.assertRaises((ValueError, zlib.error)):
                    verify(candidate, base)

    class SimulatedLifecycleTests(unittest.TestCase):
        """Run the actual extracted upgrade.py + database.py against an isolated mock Linux/MySQL sandbox."""

        def _setup_sandbox(self, temp_root, *, initial_services, allow_ddl=True, fail_activate=False):
            root = Path(temp_root) / "ops-meetings"
            pkg = Path(temp_root) / "pkg"
            root.mkdir()
            pkg.mkdir()

            # Build a tiny consistent synthetic delta inside pkg using the EXACT real upgrade.py + database.py code!
            old_files = {
                "site/index.html": b"<html>r23</html>\n",
                "site/assets/app-old11111.js": b"console.log('r23')\n",
                "backend/ops/system_status.py": b'VERSION = "ops-meetings r23"\n',
                "backend/ops/migrations/0026_incident_system.py": b"# 0026\n",
            }
            unchanged_files = {
                "site/assets/team-avatars-CG_JmqrP.jpg": b"JPGDATA",
                "backend/config/site_origin.py": (
                    b'def intranet_site_address(env):\n    return (env["OPS_PUBLIC_ORIGIN"],)\n'
                ),
                "bin/services": (
                    b'import json, os\nfrom pathlib import Path\n'
                    b'BASE_ROLES = ("web", "admin", "worker")\n'
                    b'OFFICE = "office-admin"\n'
                    b'STATE_FILE = Path(__file__).resolve().parents[1] / "logs/fake_services.json"\n'
                    b'def _load(): return json.loads(STATE_FILE.read_text("utf-8"))\n'
                    b'def _save(d): STATE_FILE.write_text(json.dumps(d), "utf-8")\n'
                    b'def read_env():\n'
                    b'    env = {}\n'
                    b'    for line in (Path(__file__).resolve().parents[1] / "config/app.env").read_text("utf-8").splitlines():\n'
                    b'        if "=" in line:\n'
                    b'            k, v = line.split("=", 1)\n'
                    b'            env[k] = v\n'
                    b'    return env\n'
                    b'def running(role): return role in _load()["running"]\n'
                    b'def role_pid(role): return 1000 if running(role) else None\n'
                    b'def office_admin_networks(): return ("10.0.0.0/8",)\n'
                    b'def office_stamp_matches(nets): return True\n'
                    b'def stop(roles):\n'
                    b'    d = _load()\n'
                    b'    d["running"] = [r for r in d["running"] if r not in roles]\n'
                    b'    d["history"].append(["stop", list(roles)])\n'
                    b'    _save(d)\n'
                    b'def start(origin, roles, nets):\n'
                    b'    d = _load()\n'
                    b'    for r in roles:\n'
                    b'        if r not in d["running"]: d["running"].append(r)\n'
                    b'    d["history"].append(["start", list(roles)])\n'
                    b'    _save(d)\n'
                    b'def status(origin, roles, nets): return set(roles) <= set(_load()["running"])\n'
                ),
            }
            new_files = {
                "site/index.html": b"<html>r24</html>\n",
                "site/assets/app-new22222.js": b"console.log('r24')\n",
                "backend/ops/system_status.py": b'VERSION = "ops-meetings r24"\n',
                "backend/ops/sprints.py": b"# sprints\n",
                "backend/ops/migrations/0027_project_sprint.py": b"# 0027\n",
                "backend/ops/migrations/0028_project_sprint_scope.py": b"# 0028\n",
            }

            # Write installed r23 files + required directories
            for rel in (
                "site/assets",
                "backend/config",
                "backend/ops/migrations",
                ".omt-r12-workflows",
                "bin",
                "config",
                "logs",
                "venv",
                "attachments",
            ):
                (root / rel).mkdir(parents=True, exist_ok=True)
            for rel, content in (old_files | unchanged_files).items():
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
            (root / "bin/run.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
            os.chmod(root / "bin/run.sh", 0o755)
            (root / "logs/startup.log").write_text("", encoding="utf-8")
            (root / ".install.lock").write_bytes(b"")
            (root / "attachments/custom.txt").write_text("user-attachment-keep", encoding="utf-8")

            db_identity = sha(json.dumps(["localhost", "3306", "ops_prod"]).encode())
            (root / "config/app.env").write_text(
                f"OPS_PUBLIC_ORIGIN=http://localhost:8786\n"
                f"OPS_FRONTEND_DIST={root / 'site'}\n"
                f"OPS_DB_HOST=localhost\n"
                f"OPS_DB_PORT=3306\n"
                f"OPS_DB_NAME=ops_prod\n"
                f"OPS_DB_USER=ops_user\n"
                f"OPS_DB_PASSWORD=isolated_test_only\n"
                f"OPS_DB_APPLICATION_RELATIONS=true\n",
                encoding="utf-8",
            )
            (root / "config/admin-office.allow").write_text("10.0.0.0/8\n", encoding="utf-8")
            (root / "logs/fake_services.json").write_text(
                json.dumps({"running": list(initial_services), "history": []}), encoding="utf-8"
            )

            # Seed r22 -> r22.1 -> r23 receipt chain
            r22_rec = json.dumps({"phase": "active", "release": R22_ID, "database": db_identity}).encode()
            (root / ".omt-r22-upgrade").mkdir()
            (root / ".omt-r22-upgrade/receipt.json").write_bytes(r22_rec)
            r22_1_rec = json.dumps({"phase": "active", "release": R22_1_ID, "previous": sha(r22_rec)}).encode()
            (root / ".omt-r22.1-upgrade").mkdir()
            (root / ".omt-r22.1-upgrade/receipt.json").write_bytes(r22_1_rec)
            r23_rec = json.dumps({"phase": "active", "release": R23_ID, "previous": sha(r22_1_rec)}).encode()
            (root / ".omt-r23-upgrade").mkdir()
            (root / ".omt-r23-upgrade/receipt.json").write_bytes(r23_rec)

            # Build test delta.json + pkg using the REAL extracted upgrade.py, database.py, schema.json!
            changed_keys = (old_files.keys() | new_files.keys()) - {"backend/ops/migrations/0026_incident_system.py"}
            unchanged_map = {k: sha(v) for k, v in unchanged_files.items()}
            unchanged_map["backend/ops/migrations/0026_incident_system.py"] = sha(
                old_files["backend/ops/migrations/0026_incident_system.py"]
            )
            delta_bytes = json.dumps(
                {
                    "bases": {R23_ID: {"r22": R22_ID, "r22_1": R22_1_ID}},
                    "old": {k: sha(old_files[k]) if k in old_files else None for k in changed_keys},
                    "new": {k: sha(new_files[k]) if k in new_files else None for k in changed_keys},
                    "unchanged": unchanged_map,
                },
                sort_keys=True,
                indent=2,
            ).encode()
            (pkg / "delta.json").write_bytes(delta_bytes)
            for k, v in new_files.items():
                if k in changed_keys:
                    dp = pkg / "delta" / k
                    dp.parent.mkdir(parents=True, exist_ok=True)
                    dp.write_bytes(v)
            (pkg / "database.py").write_bytes(files["database.py"])
            (pkg / "schema.json").write_bytes(files["schema.json"])
            # Update the manifest hash inside the REAL extracted upgrade.py for this sandbox delta
            real_up = files["upgrade.py"].decode("utf-8")
            real_up = re.sub(
                r'hashlib\.sha256\(MANIFEST\)\.hexdigest\(\) == "[a-f0-9]{64}"',
                f'hashlib.sha256(MANIFEST).hexdigest() == "{sha(delta_bytes)}"',
                real_up,
            )
            (pkg / "upgrade.py").write_text(real_up, encoding="utf-8")
            (pkg / "SHA256SUMS").write_bytes(b"synthetic-r24-release-receipt\n")

            db_state = FakeMySQLState(allow_ddl=allow_ddl, fail_activate=fail_activate)
            fake_fcntl = FakeFcntl()
            return root, pkg, db_state, fake_fcntl, old_files, new_files

        @contextmanager
        def _env(self, root, db_state, fake_fcntl, *, answer="y", fail_on_write_name=None):
            fake_mysql = types.ModuleType("mysql")
            fake_conn_mod = types.ModuleType("mysql.connector")
            fake_conn_mod.Error = FakeMySQLError
            fake_conn_mod.connect = lambda **kwargs: FakeConnection(db_state)
            fake_mysql.connector = fake_conn_mod

            orig_open = os.open
            orig_replace = os.replace
            orig_access = os.access
            orig_fchmod = getattr(os, "fchmod", None)
            orig_getuid = getattr(os, "getuid", None)
            orig_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", None)
            orig_O_DIRECTORY = getattr(os, "O_DIRECTORY", None)

            def compat_open(path, flags, mode=0o777):
                p = Path(path)
                if orig_O_DIRECTORY is None and p.is_dir():
                    # Windows cannot os.open a directory for sync(); return a benign pipe/file fd
                    r_fd, w_fd = os.pipe()
                    os.close(w_fd)
                    fake_fcntl.fd_names[r_fd] = p.name
                    return r_fd
                if orig_O_NOFOLLOW is None:
                    flags &= ~0x20000
                if orig_O_DIRECTORY is None:
                    flags &= ~0x10000
                fd = orig_open(path, flags, mode)
                fake_fcntl.fd_names[fd] = p.name
                return fd

            def compat_fsync(fd):
                try:
                    return orig_fsync(fd)
                except OSError:
                    if os.name == "nt":
                        return None
                    raise

            orig_fsync = os.fsync

            def maybe_fail_replace(src, dst):
                p_src, p_dst = Path(src), Path(dst)
                if (
                    fail_on_write_name
                    and ".omt-r24-prepare-" not in p_dst.as_posix()
                    and ".omt-r24-upgrade" not in p_dst.as_posix()
                    and p_dst.as_posix().endswith(fail_on_write_name)
                ):
                    raise OSError(f"Simulated disk write failure on {fail_on_write_name}")
                # POSIX rename(dir, empty_dir) atomically replaces an empty directory; Windows requires rmdir first.
                if os.name == "nt" and p_src.is_dir() and p_dst.is_dir() and not any(p_dst.iterdir()):
                    p_dst.rmdir()
                return orig_replace(src, dst)

            orig_path_lstat = Path.lstat

            def compat_lstat(self_path):
                st = orig_path_lstat(self_path)
                if os.name == "nt" and st.st_uid == 0:
                    vals = list(st)
                    vals[4] = 1000  # st_uid
                    return os.stat_result(vals)
                return st

            saved_modules = {k: sys.modules.get(k) for k in ("fcntl", "mysql", "mysql.connector", "config", "config.site_origin")}
            saved_path = list(sys.path)
            try:
                sys.modules["fcntl"] = fake_fcntl
                sys.modules["mysql"] = fake_mysql
                sys.modules["mysql.connector"] = fake_conn_mod
                sys.modules.pop("config", None)
                sys.modules.pop("config.site_origin", None)
                if orig_O_NOFOLLOW is None:
                    os.O_NOFOLLOW = 0x20000
                if orig_O_DIRECTORY is None:
                    os.O_DIRECTORY = 0x10000
                if orig_fchmod is None:
                    os.fchmod = lambda fd, m: None
                if orig_getuid is None:
                    os.getuid = lambda: 1000
                with mock.patch.object(sys, "version_info", (3, 11, 14)), \
                     mock.patch.object(sys, "prefix", str(root / "venv")), \
                     mock.patch.object(os, "open", compat_open), \
                     mock.patch.object(os, "fsync", compat_fsync), \
                     mock.patch.object(os, "replace", maybe_fail_replace), \
                     mock.patch.object(Path, "lstat", compat_lstat), \
                     mock.patch.object(os, "access", lambda p, m: True if os.name == "nt" else orig_access(p, m)), \
                     mock.patch.object(sys.stdin, "isatty", lambda: True), \
                     mock.patch.object(builtins, "input", lambda prompt="": answer):
                    yield
            finally:
                sys.path[:] = saved_path
                for k, v in saved_modules.items():
                    if v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = v
                if orig_O_NOFOLLOW is None and hasattr(os, "O_NOFOLLOW"):
                    delattr(os, "O_NOFOLLOW")
                if orig_O_DIRECTORY is None and hasattr(os, "O_DIRECTORY"):
                    delattr(os, "O_DIRECTORY")
                if orig_fchmod is None and hasattr(os, "fchmod"):
                    delattr(os, "fchmod")
                if orig_getuid is None and hasattr(os, "getuid"):
                    delattr(os, "getuid")

        def _exec(self, pkg, root, action, db_state, fake_fcntl, **kwargs):
            buf_out, buf_err = io.StringIO(), io.StringIO()
            code = 0
            exit_msg = ""
            with self._env(root, db_state, fake_fcntl, **kwargs), \
                 mock.patch.object(sys, "argv", [str(pkg / "upgrade.py"), action, str(root)]), \
                 mock.patch.object(sys, "stdout", buf_out), \
                 mock.patch.object(sys, "stderr", buf_err):
                try:
                    runpy.run_path(str(pkg / "upgrade.py"), run_name="__main__")
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
                    exit_msg = str(exc.code) if isinstance(exc.code, str) else ""
            return code, buf_out.getvalue(), buf_err.getvalue() + exit_msg

        def test_full_lifecycle_across_all_service_states(self):
            for services in ([], ["web", "worker"], ["web", "admin", "worker", "office-admin"]):
                with self.subTest(services=services), TemporaryDirectory() as tmp:
                    root, pkg, db, ff, old_files, new_files = self._setup_sandbox(tmp, initial_services=services)
                    # 1. Read-only --status
                    code, out, err = self._exec(pkg, root, "status", db, ff)
                    self.assertEqual(code, 0, err)
                    self.assertIn("前后端 r23", out)
                    self.assertIn("0026（41 条）", out)
                    svc_state = json.loads((root / "logs/fake_services.json").read_text("utf-8"))
                    self.assertEqual(svc_state["history"], [])

                    # 2. User cancels
                    code, out, err = self._exec(pkg, root, "apply", db, ff, answer="n")
                    self.assertEqual(code, 0, err)
                    self.assertIn("已取消", out)
                    self.assertFalse((root / ".omt-r24-upgrade").exists())
                    self.assertEqual(len(db.migrations), 41)

                    # 3. Apply r24
                    code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y")
                    self.assertEqual(code, 0, err)
                    self.assertIn("已升级至 r24", out)
                    self.assertEqual(len(db.migrations), 43)
                    self.assertIn(("ops", "0028_project_sprint_scope"), db.migrations)
                    self.assertEqual(set(db.columns), {"sprint_active", "sprint_target_date", "sprint_scope"})
                    self.assertEqual(db.project_rows[0]["sprint_scope"], {})
                    self.assertTrue((root / "backend/ops/sprints.py").is_file())
                    self.assertFalse((root / "site/assets/app-old11111.js").exists())
                    self.assertEqual((root / "attachments/custom.txt").read_text("utf-8"), "user-attachment-keep")
                    svc_state = json.loads((root / "logs/fake_services.json").read_text("utf-8"))
                    self.assertEqual(svc_state["running"], services)

                    # Simulate user writing sprint config data in r24!
                    db.project_rows[0]["sprint_active"] = 1
                    db.project_rows[0]["sprint_scope"] = {"milestone_ids": [10]}

                    # 4. Status after upgrade + repeat apply (idempotent)
                    code, out, err = self._exec(pkg, root, "status", db, ff)
                    self.assertEqual(code, 0, err)
                    self.assertIn("前后端 r24", out)
                    self.assertIn("0028（43 条）", out)
                    code, out, err = self._exec(pkg, root, "apply", db, ff)
                    self.assertEqual(code, 0, err)
                    self.assertIn("前后端 r24", out)

                    # 5. Rollback to r23 (preserves columns & sprint data!)
                    code, out, err = self._exec(pkg, root, "rollback", db, ff, answer="y")
                    self.assertEqual(code, 0, err)
                    self.assertIn("已恢复前后端 r23", out)
                    self.assertEqual(len(db.migrations), 41)
                    self.assertNotIn(("ops", "0027_project_sprint"), db.migrations)
                    self.assertEqual(set(db.columns), {"sprint_active", "sprint_target_date", "sprint_scope"})
                    self.assertEqual(db.project_rows[0]["sprint_active"], 1)
                    self.assertFalse((root / "backend/ops/sprints.py").exists())
                    self.assertTrue((root / "site/assets/app-old11111.js").is_file())
                    self.assertEqual((root / "site/index.html").read_bytes(), old_files["site/index.html"])
                    svc_state = json.loads((root / "logs/fake_services.json").read_text("utf-8"))
                    self.assertEqual(svc_state["running"], services)

                    # 6. Repeat rollback (idempotent)
                    code, out, err = self._exec(pkg, root, "rollback", db, ff)
                    self.assertEqual(code, 0, err)
                    self.assertIn("前后端 r23", out)

                    # 7. Re-upgrade to r24 (reuses existing 3 columns & preserved sprint data!)
                    code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y")
                    self.assertEqual(code, 0, err)
                    self.assertEqual(len(db.migrations), 43)
                    self.assertEqual(db.project_rows[0]["sprint_active"], 1)

        def test_dml_only_account_and_dba_pre_extend_flow(self):
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"], allow_ddl=False)
                # Without DBA pre-extend, apply fails cleanly and auto-rolls back!
                code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y")
                self.assertNotEqual(code, 0)
                self.assertIn("DBA执行步骤.md", err)
                self.assertEqual(len(db.migrations), 41)
                self.assertFalse((root / ".omt-r24-upgrade").exists())
                self.assertEqual(json.loads((root / "logs/fake_services.json").read_text("utf-8"))["running"], ["web"])

                # DBA runs r24_升级.sql (adds 3 columns)
                db.pre_add_columns()
                code, out, err = self._exec(pkg, root, "status", db, ff)
                self.assertEqual(code, 0, err)
                self.assertIn("三个 r24 字段已就绪", out)
                # Now DML-only apply succeeds!
                code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y")
                self.assertEqual(code, 0, err)
                self.assertEqual(len(db.migrations), 43)

        def test_rejects_incompatible_defaults_and_corrupt_history_before_upgrade(self):
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                db.pre_add_columns()
                for col, default in (("sprint_active", "1"), ("sprint_target_date", "2026-01-01"),
                                     ("sprint_scope", "{}")):
                    with self.subTest(column=col):
                        db.columns[col] = (*db.columns[col][:2], default)
                        code, _, err = self._exec(pkg, root, "status", db, ff)
                        self.assertNotEqual(code, 0)
                        self.assertIn(col, err)
                        db.pre_add_columns()
                for history in (list(BASE_HISTORY) + [BASE_HISTORY[0]],
                                [("ops", "unknown"), *BASE_HISTORY[1:]]):
                    db.migrations = history
                    code, _, err = self._exec(pkg, root, "status", db, ff)
                    self.assertNotEqual(code, 0)
                    self.assertIn("迁移记录", err)
                self.assertFalse((root / ".omt-r24-upgrade").exists())
                self.assertEqual(json.loads((root / "logs/fake_services.json").read_text())["history"], [])

        def test_rejects_bad_baseline_modified_file_extra_migration_and_concurrent_lock(self):
            # 1. Modified managed file
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                (root / "site/index.html").write_bytes(b"tampered")
                code, out, err = self._exec(pkg, root, "status", db, ff)
                self.assertNotEqual(code, 0)
                self.assertIn("发布清单不符", err)

            # 2. Extra unknown migration file
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                (root / "backend/ops/migrations/0029_unknown.py").write_bytes(b"# extra")
                code, out, err = self._exec(pkg, root, "status", db, ff)
                self.assertNotEqual(code, 0)
                self.assertIn("额外迁移文件", err)

            # 3. Wrong r23 receipt
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                (root / ".omt-r23-upgrade/receipt.json").unlink()
                code, out, err = self._exec(pkg, root, "status", db, ff)
                self.assertNotEqual(code, 0)
                self.assertIn("安装记录", err)

            # 4. Concurrent lock
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                ff.blocked_paths.add(".deploy.lock")
                code, out, err = self._exec(pkg, root, "status", db, ff)
                self.assertNotEqual(code, 0)
                self.assertIn("另一个部署或服务操作", err)

        def test_controlled_write_failure_and_tampered_backup(self):
            # 1. Mid-switch write failure triggers automatic rollback
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, old_files, _ = self._setup_sandbox(tmp, initial_services=["web", "worker"])
                code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y", fail_on_write_name="site/index.html")
                self.assertNotEqual(code, 0)
                self.assertIn("正在恢复前后端 r23", err)
                self.assertEqual((root / "site/index.html").read_bytes(), old_files["site/index.html"])
                self.assertEqual(len(db.migrations), 41)
                self.assertFalse((root / ".omt-r12-workflows/maintenance").exists())
                self.assertEqual(
                    json.loads((root / "logs/fake_services.json").read_text("utf-8"))["running"],
                    ["web", "worker"],
                )

            # 2. Tampered backup rejected on rollback
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, _, _ = self._setup_sandbox(tmp, initial_services=["web"])
                self.assertEqual(self._exec(pkg, root, "apply", db, ff, answer="y")[0], 0)
                (root / ".omt-r24-upgrade/files/site/index.html").write_bytes(b"corrupted-backup")
                code, out, err = self._exec(pkg, root, "rollback", db, ff, answer="y")
                self.assertNotEqual(code, 0)
                self.assertIn("备份校验失败", err)

        def test_interrupted_upgrade_and_interrupted_rollback_recovery(self):
            # 1. Interrupted upgrade (phase=switching + leftover scratch + maintenance mark + half-written files)
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, old_files, new_files = self._setup_sandbox(tmp, initial_services=["web", "admin"])
                self.assertEqual(self._exec(pkg, root, "apply", db, ff, answer="y")[0], 0)
                # Mutate state to simulate crash mid-switch
                rec_path = root / ".omt-r24-upgrade/receipt.json"
                rec = json.loads(rec_path.read_text("utf-8"))
                rec["phase"] = "switching"
                rec_path.write_text(json.dumps(rec), "utf-8")
                (root / ".omt-r12-workflows/maintenance").write_bytes((rec["scratch"] + "\n").encode())
                (root / "site" / rec["scratch"]).write_bytes(b"leftover-temp")
                (root / "site/index.html").write_bytes(old_files["site/index.html"])
                db.migrations.discard(("ops", "0027_project_sprint"))
                db.migrations.discard(("ops", "0028_project_sprint_scope"))
                (root / "logs/fake_services.json").write_text(json.dumps({"running": [], "history": []}), "utf-8")

                # apply must refuse
                code, out, err = self._exec(pkg, root, "apply", db, ff, answer="y")
                self.assertNotEqual(code, 0)
                self.assertIn("--rollback", err)

                # rollback recovers cleanly!
                code, out, err = self._exec(pkg, root, "rollback", db, ff, answer="y")
                self.assertEqual(code, 0, err)
                self.assertFalse((root / "site" / rec["scratch"]).exists())
                self.assertFalse((root / ".omt-r12-workflows/maintenance").exists())
                self.assertFalse((root / "backend/ops/sprints.py").exists())
                self.assertEqual(
                    json.loads((root / "logs/fake_services.json").read_text("utf-8"))["running"],
                    ["web", "admin"],
                )

            # 2. Interrupted rollback (phase=restoring + maintenance mark)
            with TemporaryDirectory() as tmp:
                root, pkg, db, ff, old_files, _ = self._setup_sandbox(tmp, initial_services=["web"])
                self.assertEqual(self._exec(pkg, root, "apply", db, ff, answer="y")[0], 0)
                rec_path = root / ".omt-r24-upgrade/receipt.json"
                rec = json.loads(rec_path.read_text("utf-8"))
                rec["phase"] = "restoring"
                rec_path.write_text(json.dumps(rec), "utf-8")
                (root / ".omt-r12-workflows/maintenance").write_bytes((rec["scratch"] + "\n").encode())
                (root / "logs/fake_services.json").write_text(json.dumps({"running": [], "history": []}), "utf-8")

                code, out, err = self._exec(pkg, root, "rollback", db, ff, answer="y")
                self.assertEqual(code, 0, err)
                self.assertEqual(len(db.migrations), 41)
                self.assertEqual((root / "site/index.html").read_bytes(), old_files["site/index.html"])
                self.assertEqual(json.loads((root / "logs/fake_services.json").read_text("utf-8"))["running"], ["web"])

    suite = unittest.TestSuite()
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReleaseArchiveTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SimulatedLifecycleTests))
    return suite


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="运行 r24 离线归档测试及隔离升级/回滚状态机测试")
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    result = unittest.TextTestRunner(verbosity=2).run(tests(args.base, args.archive))
    raise SystemExit(not result.wasSuccessful())
