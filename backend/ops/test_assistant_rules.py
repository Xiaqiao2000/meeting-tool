import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature

from . import assistant_rules as rules, assistant_settings
from .http import Problem
from .models import Audit, Person, WritingPolicy

API = "/api/assistant/rules"
DRAFT = {"agent": "    合成测试规则\n\n优先查找待办。\n", "business": "测试口径甲"}
PREVIEW = {"action": "preview", "question": "第二篇讲了什么", "previous_tool": "notes", **DRAFT}


class AssistantRulesTests(TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())) / "assistant"
        self.enterContext(self.settings(OPS_ASSISTANT_CONFIG_DIR=directory))
        self.enterContext(patch("ops.assistant_rules.site_signing_key", return_value="isolated-test-site"))
        self.owner = Person.objects.create(username="admin", role="admin")
        self.client.force_login(self.owner)
        self.audit = Audit.objects.filter(object_type="AssistantRules")

    def read(self):
        response = self.client.get(API)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def post(self, payload, status=200):
        response = self.client.post(API, payload, content_type="application/json")
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def save(self, current, **changes):
        return self.post({"action": "save", "version": current["version"], **DRAFT, **changes})

    @patch("ops.assistant_planner.preview")
    def test_non_managers_cannot_read_history_preview_or_write(self, preview):
        version = self.read()["version"]
        self.assertEqual(Client().get(API).status_code, 401)
        for role in ("leader", "admin", "member", "pending"):
            with self.subTest(role=role):
                other = Client()
                other.force_login(Person.objects.create(username="other-" + role, role=role))
                self.assertEqual(other.get(API).status_code, 403)
                for payload in ({"action": "save", **DRAFT}, {"action": "reset"}, PREVIEW):
                    response = other.post(API, {**payload, "version": version}, content_type="application/json")
                    self.assertEqual(response.status_code, 403)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post(API, {"action": "reset", "version": version},
                                     content_type="application/json").status_code, 403)
        preview.assert_not_called()
        self.assertFalse(rules.file_path().exists())
        self.assertFalse(self.audit.exists())

    def test_sre_can_preview_save_and_reset_with_attributed_history(self):
        sre = Person.objects.create(username="ops.sre", role="sre")
        original = self.save(self.read(), business="管理员保存的口径")
        self.client.force_login(sre)
        self.assertEqual(self.read(), original)
        preview = self.post({**PREVIEW, "version": original["version"], "model_id": "local"})
        self.assertFalse(preview["planned"])
        self.assertEqual(self.read(), original)
        saved = self.save(original)
        rules.invalidate_cache()
        self.assertEqual(self.read(), saved)
        self.assertEqual(rules.instructions(), rules.combined(DRAFT))
        self.post({"action": "reset", "version": original["version"]}, 409)
        reset = self.post({"action": "reset", "version": saved["version"]})
        self.assertEqual([r["actor"] for r in reset["history"]], [sre.username, sre.username, "admin"])
        self.assertEqual(self.audit.filter(actor=sre.username).count(), 2)
        Person.objects.filter(pk=sre.pk).update(role="member")
        self.assertEqual(self.client.get(API).status_code, 403)
        self.client.force_login(self.owner)
        rules.invalidate_cache()
        self.assertEqual(self.read(), reset)
        self.assertEqual(rules.instructions(), rules.combined(rules.defaults()))

    @patch("ops.assistant_planner.preview")
    def test_sre_demotion_during_preview_hides_result(self, preview):
        sre = Person.objects.create(username="operator", role="sre")
        self.client.force_login(sre)

        def demote(request, *args):
            Person.objects.filter(pk=sre.pk).update(role="member")
            return {"tool": "projects"}

        preview.side_effect = demote
        result = self.post({**PREVIEW, "version": self.read()["version"]}, 403)
        preview.assert_called_once()
        self.assertNotIn("tool", result)
        self.assertFalse(self.audit.exists())

    def test_defaults_save_reset_and_restore_are_immediate_and_private(self):
        original = self.read()
        self.assertTrue(original["is_default"])
        self.assertEqual(original["history"], [])
        root = Path(__file__).with_name("assistant_prompts")
        shipped = "\n\n".join((root / name).read_text(encoding="utf-8") for name in ("agent.md", "business.md"))
        self.assertEqual(rules.instructions(), shipped)
        self.assertFalse(rules.file_path().exists())
        saved = self.save(original)
        self.assertFalse(saved["is_default"])
        self.assertIn("catalog", saved)
        self.assertEqual(saved, self.read())
        self.assertEqual(rules.instructions(), DRAFT["agent"] + "\n\n" + DRAFT["business"])
        entry, = saved["history"]
        self.assertEqual(entry["version"], saved["version"])
        self.assertEqual(entry["actor"], "admin")
        self.assertIsNotNone(datetime.fromisoformat(entry["changed_at"]).tzinfo)
        self.assertEqual(rules.file_path().stat().st_mode & 0o777, 0o600)
        self.assertFalse(assistant_settings.file_path().exists())
        reset = self.post({"action": "reset", "version": saved["version"]})
        self.assertTrue(reset["is_default"])
        self.assertNotEqual(reset["version"], original["version"])
        self.assertEqual(rules.instructions(), shipped)
        self.assertEqual(reset["history"][1], entry)
        self.assertEqual(reset["history"][0]["version"], reset["version"])
        restored = self.save(reset, agent=entry["agent"], business=entry["business"])
        self.assertNotEqual(restored["version"], saved["version"])
        self.assertEqual(restored["agent"], DRAFT["agent"])
        self.assertEqual([r["action"] for r in restored["history"]], ["save", "reset", "save"])
        audits = list(self.audit.order_by("pk").values_list("before", "after"))
        self.assertEqual([after["operation"] for _, after in audits], ["save", "reset", "save"])
        for text in ("合成测试规则", "测试口径甲"):
            self.assertNotIn(text.encode(), rules.file_path().read_bytes())
            self.assertNotIn(text, json.dumps(audits, ensure_ascii=False))

    def test_reset_tracks_new_packaged_rules_but_keeps_original_snapshot(self):
        saved = self.save(self.read())
        reset = self.post({"action": "reset", "version": saved["version"]})
        with patch("ops.assistant_rules.defaults", return_value=DRAFT):
            new = self.read()
            self.assertEqual(new["agent"], DRAFT["agent"])
            self.assertEqual(new["history"], reset["history"])
            self.assertNotEqual(new["version"], reset["version"])
            self.post({"action": "save", **DRAFT, "version": reset["version"]}, 409)

    def test_maximum_lengths_and_history_limit(self):
        current = self.read()
        for i in range(12):
            current = self.save(current, agent="文" * 8000, business=f"{i:02d}" + "稿" * 7998)
        history = self.read()["history"]
        self.assertEqual([int(row["business"][:2]) for row in history], list(range(11, 1, -1)))
        self.assertEqual(len({row["version"] for row in history}), 10)

    @patch("ops.assistant_planner.preview")
    def test_invalid_fields_cannot_be_saved_or_previewed(self, preview):
        version = self.read()["version"]
        self.assertEqual(self.client.get(API, {"agent": "x"}).status_code, 400)
        for action in ({"action": "save", **DRAFT}, PREVIEW):
            for invalid in ({"agent": " \t"}, {"agent": "a" * 8001}, {"agent": []},
                            {"business": "\x00"}, {"business": None}, {"business": "文" * 8001},
                            {"business": ""}, {"extra": True}):
                self.post({**action, "version": version, **invalid}, 400)
        for invalid in ({"previous_tool": "unknown"}, {"previous_tool": []}, {"question": "  "},
                        {"question": "题" * 501}):
            self.post({**PREVIEW, "version": version, **invalid}, 400)
        self.post({"action": "reset", "version": version, **DRAFT}, 400)
        self.post({"action": "save", "version": version}, 400)
        self.post({"action": "restore", "version": version}, 400)
        preview.assert_not_called()
        self.assertFalse(rules.file_path().exists())
        self.assertFalse(self.audit.exists())

    @patch("ops.assistant_planner.preview")
    def test_reject_stale_edits_reset_and_preview(self, preview):
        original = self.read()
        saved = self.save(original)
        for action in ({"action": "save", **DRAFT}, {"action": "reset"}, PREVIEW):
            self.post({**action, "version": original["version"]}, 409)
        preview.assert_not_called()
        self.assertEqual(self.read(), saved)
        self.assertEqual(self.audit.count(), 1)

    def test_catalog_mtime_cache_and_preview_diagnostics(self):
        current = self.read()
        catalog = current["catalog"]
        self.assertTrue(any(t["name"] == "tasks" for t in catalog["tools"]))
        canonical = {t["name"]: t for t in catalog["canonical_tools"]}
        self.assertIn("scope", canonical["query_tasks"]["parameters"]["properties"])
        self.assertIn("get_personal_work_summary_material", canonical)
        self.assertTrue(any(p["code"] == "project" for p in catalog["previous_tools"]))
        # Save and verify cache hits & invalidates properly
        saved = self.save(current)
        first = rules.snapshot()
        second = rules.snapshot()
        self.assertEqual(first["version"], saved["version"])
        self.assertEqual(second["version"], saved["version"])
        # Preview with optional model_id returns human-readable steps + local_fallback
        res = self.post({
            **PREVIEW, "version": saved["version"], "previous_tool": "project", "model_id": "local",
        })
        self.assertIn("steps", res)
        self.assertIn("local_fallback", res)
        self.assertFalse(res["planned"])

    @patch("ops.assistant_planner.preview")
    def test_concurrent_save_during_preview_invalidates_result(self, preview):
        original = self.read()
        second = Client()
        second.force_login(self.owner)

        def edit(*args):
            payload = {"action": "save", "version": original["version"], **DRAFT}
            response = second.post(API, payload, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            return {"tool": "note"}

        preview.side_effect = edit
        result = self.post({**PREVIEW, "version": original["version"]}, 409)
        self.assertNotIn("tool", result)
        self.assertEqual(self.audit.count(), 1)

    @patch("ops.assistant_planner.preview", return_value={"tool": "note"})
    def test_preview_uses_unsaved_draft_and_does_not_persist(self, preview):
        current = self.read()
        for previous in ("", "notes", "note", "projects", "tasks", "meetings"):
            result = self.post({**PREVIEW, "version": current["version"], "previous_tool": previous})
            self.assertEqual(result, {"tool": "note"})
            self.assertEqual(preview.call_args.args[1:], (PREVIEW["question"], previous,
                                                          DRAFT["agent"] + "\n\n" + DRAFT["business"]))
        self.assertEqual(self.read(), current)
        self.assertFalse(rules.file_path().exists())
        self.assertFalse(self.audit.exists())

    @patch("ops.assistant_planner.preview")
    def test_session_revocation_during_preview_hides_result(self, preview):
        def revoke(request, *args):
            Session.objects.filter(session_key=request.session.session_key).delete()
            return {"tool": "note"}

        preview.side_effect = revoke
        result = self.post({**PREVIEW, "version": self.read()["version"]}, 401)
        self.assertNotIn("tool", result)

    def test_corruption_and_missing_key_do_not_fall_back_or_overwrite(self):
        saved = self.save(self.read())
        path = rules.file_path()
        original = path.read_bytes()
        with patch("ops.assistant_rules.site_signing_key", side_effect=FileNotFoundError):
            self.assertEqual(self.client.get(API).status_code, 503)
        bad_actor = [{**saved["history"][0], "actor": "\n"}]
        for raw in (original[:-1], rules.box().encrypt(b"[{}]"), b"x" * (rules.MAX_BYTES + 1),
                    rules.box().encrypt(json.dumps(bad_actor).encode())):
            path.write_bytes(raw)
            with self.assertRaises(Problem) as error:
                rules.instructions()
            self.assertEqual(error.exception.status, 503)
            self.assertEqual(self.client.get(API).status_code, 503)
            self.post({"action": "reset", "version": saved["version"]}, 503)
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.audit.count(), 1)

    def test_failed_write_rolls_back_audit_and_preserves_last_revision(self):
        saved = self.save(self.read())
        with patch("ops.site_files.os.replace", side_effect=PermissionError):
            self.post({"action": "reset", "version": saved["version"]}, 503)
        self.assertEqual(self.read(), saved)
        self.assertEqual(self.audit.count(), 1)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentAISettingsTests(TransactionTestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())) / "assistant"
        self.enterContext(self.settings(OPS_ASSISTANT_CONFIG_DIR=directory))
        self.enterContext(patch("ops.assistant_rules.site_signing_key", return_value="isolated-test-site"))
        self.client.force_login(Person.objects.create(username="admin", role="admin"))
        self.sre = Person.objects.create(username="sre-user", role="sre")
        self.other = Client()
        self.other.force_login(self.sre)
        policy = self.client.get("/api/writing/settings").json()
        self.edits = {
            API: {**DRAFT, "action": "save", "version": self.client.get(API).json()["version"]},
            "/api/writing/settings": {"enabled_scenes": ["todos"], "version": 0, "schedules": policy["schedules"]},
        }

    def test_cross_account_initial_writes_have_one_winner(self):
        for url, payload in self.edits.items():
            ready = Barrier(2)

            def save(client):
                try:
                    ready.wait(timeout=10)
                    return client.post(url, payload, content_type="application/json").status_code
                finally:
                    connections.close_all()

            with self.subTest(url=url), ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(save, [self.client, self.other])), [200, 409])
        rules.invalidate_cache()
        self.assertEqual(len(rules.snapshot()["history"]), 1)
        self.assertEqual(WritingPolicy.objects.get().version, 1)
        self.assertEqual(Audit.objects.filter(object_type="AssistantRules").count(), 1)
        self.assertEqual(Audit.objects.filter(action="writing_settings").count(), 1)

    def test_demotion_while_waiting_for_write_lock_denies_both_edits(self):
        for url, payload in self.edits.items():
            waiting = Event()

            def mark_lock(execute, sql, params, many, context):
                if "FOR UPDATE" in sql.upper():
                    waiting.set()
                return execute(sql, params, many, context)

            def save():
                try:
                    with connection.execute_wrapper(mark_lock):
                        return self.other.post(url, payload, content_type="application/json").status_code
                finally:
                    connections.close_all()

            with self.subTest(url=url), ThreadPoolExecutor(max_workers=1) as pool:
                Person.objects.filter(pk=self.sre.pk).update(role="sre")
                with transaction.atomic():
                    Person.objects.select_for_update().order_by("pk").first()
                    pending = pool.submit(save)
                    self.assertTrue(waiting.wait(10))
                    Person.objects.filter(pk=self.sre.pk).update(role="member")
                self.assertEqual(pending.result(timeout=10), 403)
        self.assertFalse(rules.file_path().exists())
        self.assertFalse(WritingPolicy.objects.exists())
        self.assertFalse(Audit.objects.filter(object_type="AssistantRules").exists())
        self.assertFalse(Audit.objects.filter(action="writing_settings").exists())
