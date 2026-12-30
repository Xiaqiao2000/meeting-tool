"""Exercise the verified r26 Python installer on POSIX using isolated services and a read-only MySQL double."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock


ALL = ("web", "admin", "worker", "office-admin")
PARTIAL = ("web", "worker")
OLD = {"backend/ops/jira.py": b"# r25", "site/index.html": b"r25", "site/assets/old.js": b"old",
       "backend/config/urls.py": b"# r25 route"}
NEW = {"backend/ops/jira.py": b"# r26", "site/index.html": b"r26", "site/assets/new.js": b"new",
       "backend/config/urls.py": b"# r26 route", "backend/ops/jira_verification.py": b"# r26 module"}
UNCHANGED = {
    "backend/ops/migrations/0028_project_sprint_scope.py": b"# 0028",
    "backend/config/__init__.py": b"",
    "backend/config/site_origin.py": b'def intranet_site_address(env): return (env["OPS_PUBLIC_ORIGIN"],)\n',
    "bin/services": b"from simulated_services import *\n",
    "bin/run.sh": b"#!/bin/sh\nexit 1\n",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def put(root, path, raw):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    return target


class PowerLoss(BaseException):
    """Skip automatic recovery to simulate an abrupt termination during a file switch."""


class ReadOnlyDB:
    def __init__(self, schema):
        self.columns = {
            "sprint_active": ("tinyint", "NO", "0"),
            "sprint_target_date": ("date", "YES", None),
            "sprint_scope": ("json", "YES", None),
        }
        self.history = [tuple(row) for row in schema["base_history"]] + [
            ("ops", "0027_project_sprint"), ("ops", "0028_project_sprint_scope")
        ]
        self.available = True
        self.locked = False
        self.checks = 0
        self.unexpected = []

    @contextmanager
    def connect(self, **kwargs):
        try:
            yield self
        finally:
            self.locked = False

    @contextmanager
    def cursor(self):
        yield self

    def execute(self, sql, params=None):
        q = " ".join(sql.split())
        if q.startswith("SELECT GET_LOCK("):
            self.locked = self.available
            self.rows = [(int(self.locked), "test_db", "utf8mb4", 1)]
        elif q.startswith("SELECT COUNT(*) FROM information_schema.TABLES "):
            self.rows = [(44,)]
        elif q.startswith("SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE "):
            self.rows = [(0,)]
        elif q.startswith("SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS "):
            self.rows = [(name, *spec) for name, spec in self.columns.items()]
        elif q == "SELECT app, name FROM omt_django_migrations":
            self.checks += 1
            self.rows = self.history.copy()
        else:
            self.unexpected.append(q)
            raise AssertionError("Unexpected SQL")

    def executemany(self, sql, params):
        self.unexpected.append(sql)
        raise AssertionError("Unexpected batch SQL")

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows


class Sandbox:
    def __init__(self, tmp, files, roles):
        self.root = Path(tmp).resolve() / "app"
        self.pkg = self.root.parent / "pkg"
        self.state = self.root / ".omt-r26-upgrade"
        self.mark = self.root / ".omt-r12-workflows/maintenance"
        self.db = ReadOnlyDB(json.loads(files["schema.json"]))
        self.roles = tuple(roles)
        self.events = []
        self.failures = []
        self.env = {
            "OPS_PUBLIC_ORIGIN": "http://localhost",
            "OPS_FRONTEND_DIST": str(self.root / "site"),
            "OPS_DB_HOST": "localhost", "OPS_DB_PORT": "3306", "OPS_DB_NAME": "test_db",
            "OPS_DB_USER": "test", "OPS_DB_PASSWORD": "", "OPS_DB_APPLICATION_RELATIONS": "true",
        }
        for folder in ("logs", "venv", ".omt-r12-workflows"):
            (self.root / folder).mkdir(parents=True)
        self.protected = {
            "config/app.env": b"# synthetic settings",
            "config/admin-office.allow": b"# office",
            "attachments/keep.txt": b"fixture",
        }
        self.identity = sha(json.dumps(["localhost", "3306", "test_db"]).encode())
        original = json.loads(files["delta.json"])
        (r25_id, prior), = original["bases"].items()
        previous = None
        for version, release in (("r22", prior["r22"]), ("r22.1", prior["r22_1"]), ("r23", prior["r23"]),
                                 ("r24", prior["r24"]), ("r25", r25_id)):
            record = {"release": release, "phase": "active"}
            if previous:
                record["previous"] = previous
            if version in ("r22", "r24", "r25"):
                record["database"] = self.identity
            raw = json.dumps(record).encode()
            self.protected[f".omt-{version}-upgrade/receipt.json"] = raw
            previous = sha(raw)
        self.previous = previous
        for name, raw in (OLD | UNCHANGED | self.protected | {".install.lock": b""}).items():
            put(self.root, name, raw).chmod(0o750 if name.startswith("bin/") else 0o640)

        # Only shrink the file set. Keep the archive's baseline IDs, schema and installer logic.
        delta = json.dumps({
            "bases": original["bases"],
            "old": {p: sha(OLD[p]) if p in OLD else None for p in OLD.keys() | NEW.keys()},
            "new": {p: sha(NEW[p]) if p in NEW else None for p in OLD.keys() | NEW.keys()},
            "unchanged": {p: sha(v) for p, v in UNCHANGED.items()},
        }, sort_keys=True).encode()
        put(self.pkg, "delta.json", delta)
        for name, raw in NEW.items():
            put(self.pkg / "delta", name, raw)
        for name in ("database.py", "schema.json", "SHA256SUMS"):
            put(self.pkg, name, files[name])
        pin = sha(files["delta.json"]).encode()
        if files["upgrade.py"].count(pin) != 1:
            raise AssertionError("Expected exactly one installer manifest pin")
        self.script = put(self.pkg, "upgrade.py", files["upgrade.py"].replace(pin, sha(delta).encode()))

    def receipt(self):
        return json.loads((self.state / "receipt.json").read_bytes())

    def fail_once(self, action):
        if self.failures and self.failures[0] == action:
            self.failures.pop(0)
            return True
        return False

    def stop(self, roles):
        self.events.append(("stop", tuple(roles), self.mark.exists(), self.db.locked))
        self.roles = self.roles[1:] if self.fail_once("stop") else ()

    def start(self, origin, roles, networks):
        self.events.append(("start", tuple(roles), self.mark.exists(), self.db.locked))
        self.roles = tuple(roles)
        if self.fail_once("start"):
            self.roles = self.roles[:1]
            raise RuntimeError("Injected partial startup failure")

    @contextmanager
    def environment(self, action, answer):
        controller = SimpleNamespace(
            BASE_ROLES=ALL[:-1], OFFICE=ALL[-1], read_env=lambda: self.env.copy(),
            running=lambda role: role in self.roles, role_pid=lambda role: 100 + ALL.index(role),
            office_admin_networks=lambda: ("test",), office_stamp_matches=lambda networks: True,
            stop=self.stop, start=self.start,
            status=lambda origin, roles, networks: tuple(roles) == self.roles and not self.fail_once("status"),
        )
        connector = SimpleNamespace(connect=self.db.connect, Error=type("DBError", (Exception,), {}))
        modules = {"mysql": SimpleNamespace(connector=connector), "mysql.connector": connector,
                   "simulated_services": controller}
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.object(sys, "path", sys.path.copy()), \
             mock.patch.object(sys, "argv", [str(self.script), action, str(self.root)]), \
             mock.patch.object(sys, "prefix", str(self.root / "venv")), \
             mock.patch.object(sys, "dont_write_bytecode", True), \
             mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch("builtins.input", side_effect=answer if callable(answer) else None, return_value=answer), \
             mock.patch.object(os, "umask"):
            sys.modules.pop("config", None)
            sys.modules.pop("config.site_origin", None)
            yield


def tests(files):
    class Lifecycle(unittest.TestCase):
        def sandbox(self, roles=PARTIAL):
            tmp = TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            sb = Sandbox(tmp.name, files, roles)
            self.assertEqual(len(sb.db.history), 43)
            return sb

        def command(self, sb, action, expected="", *, error=False, answer="y"):
            output = io.StringIO()
            code = 0
            with sb.environment(action, answer), redirect_stdout(output), redirect_stderr(output):
                try:
                    runpy.run_path(str(sb.script), run_name="__main__")
                except SystemExit as exc:
                    code = exc.code
                    if isinstance(code, str):
                        print(code)
            text = output.getvalue()
            self.assertEqual(sb.db.unexpected, [])
            self.assertFalse(sb.db.locked)
            self.assertEqual(bool(code), error, text)
            self.assertIn(expected, text)
            return text

        def assert_install(self, sb, version, roles):
            current = NEW if version == 26 else OLD
            for path, raw in (current | UNCHANGED | sb.protected).items():
                self.assertEqual((sb.root / path).read_bytes(), raw, path)
            for path in (OLD.keys() | NEW.keys()) - current.keys():
                self.assertFalse((sb.root / path).exists(), path)
            for path in current.keys() & OLD.keys():
                self.assertEqual(stat.S_IMODE((sb.root / path).stat().st_mode), 0o640)
            self.assertEqual(sb.roles, tuple(roles))
            self.assertFalse(sb.mark.exists())
            self.assertFalse(list(sb.root.glob(".omt-r26-prepare-*")))
            self.assertEqual(sb.state.exists(), version == 26)
            if version == 26:
                receipt = sb.receipt()
                self.assertEqual(receipt["phase"], "active")
                self.assertEqual(receipt["previous"], sb.previous)
                self.assertEqual(receipt["database"], sb.identity)
                self.assertEqual(receipt["release"], sha(files["SHA256SUMS"]))
                for name, raw in OLD.items():
                    self.assertEqual((sb.state / "files" / name).read_bytes(), raw)

        def test_status_cancel_apply_repeat_rollback_reapply(self):
            for roles in ((), PARTIAL, ALL):
                with self.subTest(roles=roles):
                    sb = self.sandbox(roles)
                    self.assertIn("0028（43 条）", self.command(sb, "status", "前后端 r25"))
                    self.command(sb, "apply", "已取消", answer="n")
                    self.assert_install(sb, 25, roles)
                    self.assertEqual(sb.events, [])
                    cycle = [("stop", roles, True, True), ("start", roles, False, True)] if roles else []
                    for times, action, target in ((1, "apply", 26), (2, "rollback", 25), (3, "apply", 26)):
                        previous_checks = sb.db.checks
                        self.command(sb, action, f"r{target}")
                        self.assertEqual(sb.db.checks - previous_checks, 2)
                        self.assert_install(sb, target, roles)
                        self.command(sb, "status", f"前后端 r{target}")
                        self.command(sb, action, f"前后端 r{target}")
                        self.assertEqual(sb.events, cycle * times)
                        self.assert_install(sb, target, roles)

        def test_rollback_restores_roles_running_at_rollback_time(self):
            sb = self.sandbox(ALL)
            self.command(sb, "apply")
            sb.roles = PARTIAL
            self.command(sb, "rollback", "已取消", answer="n")
            self.assert_install(sb, 26, PARTIAL)
            self.command(sb, "rollback")
            self.assert_install(sb, 25, PARTIAL)

        def test_bad_baseline_before_service_stop(self):
            for name, message in (
                ("site/index.html", "发布清单不符"),
                ("backend/ops/migrations/0029_unknown.py", "额外迁移文件"),
                (".omt-r12-workflows/maintenance", "其他维护任务"),
                ("bin/services", "发布清单不符"),
            ):
                with self.subTest(path=name):
                    sb = self.sandbox()
                    put(sb.root, name, b"foreign")
                    self.command(sb, "apply", message, error=True)
                    self.assertFalse(sb.state.exists())
                    self.assertEqual(sb.events, [])
                    self.assertEqual((sb.root / name).read_bytes(), b"foreign")
            for key, bad, message in (("phase", "switching", "安装记录"), ("previous", "x", "安装记录"),
                                      ("release", "x", "指定 r25"), ("database", "x", "数据库不一致")):
                with self.subTest(key=key):
                    sb = self.sandbox()
                    path = sb.root / ".omt-r25-upgrade/receipt.json"
                    rec = json.loads(path.read_bytes())
                    path.write_text(json.dumps({**rec, key: bad}))
                    self.command(sb, "apply", message, error=True)
                    self.assertEqual(sb.events, [])

        def test_r25_chain_and_preexisting_module(self):
            for key, message in (("release", "指定 r25"), ("database", "数据库不一致")):
                with self.subTest(field=key):
                    sb = self.sandbox()
                    r24 = sb.root / ".omt-r24-upgrade/receipt.json"
                    r25 = sb.root / ".omt-r25-upgrade/receipt.json"
                    r24.write_text(json.dumps({**json.loads(r24.read_bytes()), key: "x" * 64}))
                    r25.write_text(json.dumps({**json.loads(r25.read_bytes()), "previous": sha(r24.read_bytes())}))
                    self.command(sb, "apply", message, error=True)
                    self.assertEqual(sb.events, [])
                    self.assertFalse(sb.state.exists())
            sb = self.sandbox()
            preexisting = put(sb.root, "backend/ops/jira_verification.py", b"local copy")
            self.command(sb, "apply", "发布清单不符", error=True)
            self.assertEqual(preexisting.read_bytes(), b"local copy")
            self.assertEqual(sb.events, [])

        def test_database_preflight_and_confirmation_recheck(self):
            for label, change, message in (
                ("wrong database", lambda sb: sb.env.update(OPS_DB_NAME="another_db"), "目标数据库"),
                ("schema lock", lambda sb: setattr(sb.db, "available", False), "维护锁"),
                ("missing column", lambda sb: sb.db.columns.pop("sprint_scope"), "冲刺字段"),
                ("default", lambda sb: sb.db.columns.update(sprint_active=("tinyint", "NO", "1")), "sprint_active"),
                ("missing", lambda sb: sb.db.history.pop(), "迁移记录"),
                ("duplicate", lambda sb: sb.db.history.append(sb.db.history[-1]), "迁移记录"),
            ):
                with self.subTest(reason=label):
                    sb = self.sandbox()
                    change(sb)
                    self.command(sb, "apply", message, error=True)
                    self.assertEqual(sb.events, [])
                    self.assert_install(sb, 25, PARTIAL)
            sb = self.sandbox()

            def drift(prompt):
                sb.db.history.pop()
                return "y"

            self.command(sb, "apply", "迁移记录", answer=drift, error=True)
            self.assertEqual(sb.db.checks, 2)
            self.assertEqual(sb.events, [])
            self.assert_install(sb, 25, PARTIAL)

        def test_concurrent_locks_and_exclusive_switch_contention(self):
            for name in (".deploy.lock", ".install.lock", "logs/.services.lock"):
                with self.subTest(lock=name):
                    sb = self.sandbox()
                    with (sb.root / name).open("ab") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        self.command(sb, "apply", "另一个部署或服务操作", error=True)
                    self.assertEqual(sb.events, [])
                    self.assert_install(sb, 25, PARTIAL)
            sb = self.sandbox()
            with (sb.root / ".install.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                self.command(sb, "apply", "另一个部署或服务操作", error=True)
            self.assert_install(sb, 25, PARTIAL)
            self.assertEqual([e[0] for e in sb.events], ["stop", "start"])

        def test_service_failure_auto_restores_r25(self):
            for stage in ("stop", "start", "status"):
                with self.subTest(stage=stage):
                    sb = self.sandbox(ALL)
                    sb.failures = [stage]
                    self.command(sb, "apply", "正在恢复前后端 r25", error=True)
                    self.assertEqual(sb.failures, [])
                    self.assert_install(sb, 25, ALL)
                    self.command(sb, "status", "前后端 r25")

        def test_retry_after_failed_automatic_recovery(self):
            sb = self.sandbox()
            sb.failures = ["status", "start"]
            self.command(sb, "apply", "正在恢复前后端 r25", error=True)
            self.assertEqual(sb.failures, [])
            self.assertEqual(sb.receipt()["phase"], "restoring")
            self.command(sb, "apply", "--rollback", error=True)
            self.command(sb, "rollback")
            self.assert_install(sb, 25, PARTIAL)

        def test_backup_write_failure_and_tampering(self):
            sb = self.sandbox()
            replace = os.replace

            def no_space(src, dst):
                if Path(dst).as_posix().endswith("/files/site/index.html"):
                    raise OSError("Injected backup write failure")
                return replace(src, dst)

            with mock.patch.object(os, "replace", no_space):
                self.command(sb, "apply", "未完成", error=True)
            self.assertEqual(sb.events, [])
            self.assert_install(sb, 25, PARTIAL)
            self.command(sb, "apply")
            backup = sb.state / "files/site/index.html"
            backup.write_bytes(b"corrupt")
            sb.events.clear()
            self.command(sb, "rollback", "备份校验失败", error=True)
            self.assertEqual(sb.events, [])
            self.assertEqual(sb.roles, PARTIAL)
            self.assertEqual((sb.root / "site/index.html").read_bytes(), NEW["site/index.html"])

        @contextmanager
        def interrupt_switch(self, sb, exception):
            replace = os.replace

            def interrupt(src, dst):
                if Path(dst) == sb.root / "site/index.html":
                    raise exception
                return replace(src, dst)

            with mock.patch.object(os, "replace", interrupt):
                yield

        def test_write_failure_auto_restores_partial_switch(self):
            sb = self.sandbox()
            with self.interrupt_switch(sb, OSError("Injected write failure")):
                self.command(sb, "apply", "正在恢复前后端 r25", error=True)
            self.assert_install(sb, 25, PARTIAL)

        def test_interrupted_apply_and_rollback(self):
            for action, phase in (("apply", "switching"), ("rollback", "restoring")):
                with self.subTest(action=action):
                    sb = self.sandbox()
                    if action == "rollback":
                        self.command(sb, "apply")
                    with self.interrupt_switch(sb, PowerLoss()), self.assertRaises(PowerLoss):
                        self.command(sb, action)
                    self.assertEqual(sb.receipt()["phase"], phase)
                    self.assertTrue(sb.mark.exists())
                    self.assertEqual(sb.roles, ())
                    source, target = (OLD, NEW) if action == "apply" else (NEW, OLD)
                    self.assertEqual((sb.root / "backend/ops/jira.py").read_bytes(), target["backend/ops/jira.py"])
                    self.assertEqual((sb.root / "site/index.html").read_bytes(), source["site/index.html"])
                    scratch = put(sb.root / "site", sb.receipt()["scratch"], b"incomplete")
                    self.command(sb, "apply", "--rollback", error=True)
                    self.command(sb, "rollback")
                    self.assertFalse(scratch.exists())
                    self.assert_install(sb, 25, PARTIAL)

    return unittest.defaultTestLoader.loadTestsFromTestCase(Lifecycle)


if __name__ == "__main__":
    from package import read_base, verify

    parser = argparse.ArgumentParser(description="使用模拟服务和只读数据库检查 r25 → r26 升级及回退")
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    verified, _ = verify(args.archive.read_bytes(), read_base(args.base))
    result = unittest.TextTestRunner(verbosity=2).run(tests(verified))
    raise SystemExit(not result.wasSuccessful())
