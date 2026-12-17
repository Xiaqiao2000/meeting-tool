"""Multi-connection access boundaries, isolated user choices, and safe request routing."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature

from . import assistant, assistant_settings, model_selection, writing
from .assistant_test_gateway import chat_answer, mock_gateway
from .models import Audit, Person, Project, WritingPolicy
from .test_assistant_settings import ASK, BASE, CHALLENGE, SETTINGS, ModelSettingsFixture, envelope


PUBLIC = "/api/assistant/config"
GENERATE = "/api/writing/generate"
FIRST = {"model_id": "", "label": "常用", "description": "问答与写作", "enabled": True}
SECOND = {**FIRST, "label": "备用", "description": "仅供临时选择"}


class ModelSelectionTests(ModelSettingsFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.sre = Person.objects.create(username="operator", role="sre")
        self.member = Person.objects.create(username="viewer")
        self.viewer = Client()
        self.viewer.force_login(self.member)
        self.other_key = secrets.token_hex(24)
        # A test must never reach any real or synthetic network destination.
        self.enterContext(patch("ops.assistant._open_gateway", side_effect=AssertionError("network call")))

    def submit(self, path, data, status=200):
        result = self.viewer.post(path, data, content_type="application/json")
        self.assertEqual(result.status_code, status)
        for private in (self.key, self.other_key, BASE):
            self.assertFalse(private in result.content.decode())
        return result.json()

    def both(self):
        first = self.change("save", **FIRST)["default_id"]
        second = self.change("save", **SECOND, api_key=self.other_key)["models"][-1]["id"]
        self.assertNotEqual(first, second)
        return first, second

    def test_sre_admin_member_and_revocation(self):
        self.client.force_login(self.sre)
        self.client.get("/api/session")
        self.assertTrue(self.client.get(PUBLIC).json()["can_manage"])
        first, second = self.both()
        row = self.read()["models"][0]
        self.assertEqual(row["base_url"], BASE)
        self.assertTrue(row["has_saved_key"])
        self.assertNotIn("api_key", row)
        public = self.viewer.get(PUBLIC)
        self.assertIn("no-store", public["Cache-Control"])
        self.assertEqual(public.json(), {
            "can_manage": False, "llm_enabled": True, "personal_id": "", "preference_unavailable": False,
            "fallback_from_unavailable": False,
            "default_id": first, "model_id": first, "model_label": "常用",
            "models": [{"id": first, "label": "常用", "description": "问答与写作", "reasoning": False},
                       {"id": second, "label": "备用", "description": "仅供临时选择", "reasoning": False}],
        })
        self.assertEqual(self.viewer.get(SETTINGS).status_code, 403)
        self.submit(CHALLENGE, {}, 403)
        self.assertEqual(self.client.get("/api/writing/settings").status_code, 200)
        self.assertEqual(self.viewer.get("/api/writing/settings").status_code, 403)
        entries = Audit.objects.filter(object_type="AssistantSettings", actor=self.sre.username)
        self.assertEqual(entries.count(), 2)
        self.assertEqual(entries.order_by("id").first().after["model_id"], first)
        for private in (BASE, self.key, self.other_key, "常用", "问答与写作"):
            self.assertFalse(private in str(list(entries.values_list("before", "after"))))
        body = self.prepare("remove", model_id=second)
        Person.objects.filter(pk=self.sre.pk).update(role="member")
        self.assertEqual(self.post(body).status_code, 403)
        self.assertEqual(self.client.get(SETTINGS).status_code, 403)
        self.assertEqual(len(self.viewer.get(PUBLIC).json()["models"]), 2)

    def test_single_model_read_is_lazy_and_preserves_previous_gateway(self):
        version = assistant_settings.persist({"mode": "custom", **self.fields})
        initial = self.read()
        first = initial["models"][0]
        self.assertEqual((first["label"], initial["default_id"]), ("demo", first["id"]))
        self.assertEqual(self.viewer.get(PUBLIC).json()["model_id"], first["id"])
        self.assertTrue(assistant.llm_config(self.member)["api_key"] == self.key)
        self.submit(PUBLIC, {"model_id": first["id"]})
        self.assertEqual(assistant_settings.snapshot()[1], version)
        self.change("save", **SECOND, api_key=self.other_key)
        self.assertEqual(self.read()["models"][0], first)
        self.assertTrue(assistant.llm_config(self.member)["api_key"] == self.key)
        self.change("save", 409)

    def test_legacy_pause_and_deployment_never_cross_to_another_selected_gateway(self):
        with patch.dict(os.environ, ASSISTANT_LLM_URL=BASE, ASSISTANT_LLM_MODEL="managed-outside",
                        ASSISTANT_LLM_API_KEY=self.other_key):
            public = self.viewer.get(PUBLIC).json()
            deployed = public["model_id"]
            self.assertEqual(public["model_label"], "managed-outside")
            self.assertTrue(assistant.llm_config(self.member, deployed)["api_key"] == self.other_key)
            self.submit(PUBLIC, {"model_id": deployed})
            self.change("disable")
            self.change("disable")
            self.assertIsNone(assistant.llm_config())
            self.change("resume")
            self.assertEqual(self.viewer.get(PUBLIC).json()["model_id"], deployed)
            assistant_settings.persist({"mode": "offline", **self.fields})
            old = self.read()
            self.assertFalse(old["enabled"])
            self.assertEqual(len(old["models"]), 1)
            self.change("disable")
            self.change("resume")
            self.assertTrue(assistant.llm_config()["api_key"] == self.key)
            # Personal preference (deployed) is no longer in custom list -> smoothly falls back to site default.
            fallback_cfg = assistant.llm_config(self.member)
            self.assertEqual(fallback_cfg["api_key"], self.key)
            self.assertTrue(fallback_cfg.get("fallback_from_unavailable"))
            # Explicit selection of the unavailable model ID still returns 409.
            self.submit(ASK, {"question": "讲个故事", "model_id": deployed}, 409)
            self.change("reset")
            self.assertEqual(self.viewer.get(PUBLIC).json()["model_id"], deployed)
            with patch.dict(os.environ, ASSISTANT_LLM_URL="https://different.invalid"):
                cfg_resp = self.viewer.get(PUBLIC).json()
                self.assertTrue(cfg_resp["preference_unavailable"])
                self.assertTrue(cfg_resp["fallback_from_unavailable"])
                self.submit(ASK, {"question": "讲个故事", "model_id": deployed}, 409)

    def test_sre_revoked_while_probing_and_user_revoked_during_chat(self):
        first, _ = self.both()
        self.client.force_login(self.sre)
        self.client.get("/api/session")

        def revoke_manager(*args, **kwargs):
            Person.objects.filter(pk=self.sre.pk).update(role="member")

        with patch("ops.assistant._chat_completion", side_effect=revoke_manager):
            self.change("test", 403, **{**FIRST, "model_id": first, "api_key": ""})

        def revoke_user(*args, **kwargs):
            Person.objects.filter(pk=self.member.pk).update(is_active=False)
            return "不能返回这条消息"

        with mock_gateway(revoke_user, config=False):
            result = self.submit(ASK, {"question": "讲个笑话", "model_id": first}, 403)
            self.assertNotIn("不能返回", str(result))

    def test_connection_paused_during_local_lookup_is_not_contacted(self):
        first, _ = self.both()
        from . import assistant_rules
        original = assistant_rules.instructions

        def pause(*args, **kwargs):
            answer = original(*args, **kwargs)
            assistant_settings.persist({"mode": "offline"})
            return answer

        with (patch("ops.assistant_rules.instructions", side_effect=pause),
              patch("ops.assistant._open_gateway") as call, patch("ops.assistant_failures.event") as log):
            result = self.submit(ASK, {"question": "如何创建会议？", "model_id": first}, 409)
        call.assert_not_called()
        self.assertEqual(log.call_args.kwargs["code"], "changed")
        self.assertIn(log.call_args.kwargs["request_id"], result["error"])

    def test_account_preferences_are_private_not_a_site_write(self):
        first, second = self.both()
        old_version = self.read()["version"]
        self.submit(PUBLIC, {"model_id": second, "user_id": self.owner.pk}, 400)
        self.assertEqual(self.viewer.get(PUBLIC + "?username=admin").status_code, 400)
        self.submit(PUBLIC, {"model_id": []}, 400)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.member)
        self.assertEqual(strict.post(PUBLIC, {"model_id": second}, content_type="application/json").status_code, 403)
        self.assertEqual(self.submit(PUBLIC, {"model_id": second})["model_id"], second)
        path = model_selection.preference_path(self.member)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(second.encode(), path.read_bytes())
        other_session = Client()
        other_session.force_login(self.member)
        self.assertEqual(other_session.get(PUBLIC).json()["personal_id"], second)
        self.assertEqual(self.client.get(PUBLIC).json()["model_id"], first)
        self.assertEqual(self.read()["version"], old_version)
        self.assertTrue(assistant.llm_config(self.member)["api_key"] == self.other_key)
        self.assertTrue(assistant.llm_config()["api_key"] == self.key)
        path.write_bytes(b"unreadable")
        unreadable_cfg = self.viewer.get(PUBLIC).json()
        self.assertTrue(unreadable_cfg["preference_unavailable"])
        self.assertTrue(unreadable_cfg["fallback_from_unavailable"])
        self.assertEqual(unreadable_cfg["model_id"], first)
        # Unreadable personal preference smoothly falls back to site default without 409 blocking.
        resolved = assistant.llm_config(self.member)
        self.assertEqual(resolved["model_id"], first)
        self.assertTrue(resolved.get("fallback_from_unavailable"))
        self.assertEqual(self.submit(PUBLIC, {"model_id": ""})["model_id"], first)

    def test_disable_remove_and_pause_never_switch_an_existing_personal_choice(self):
        first, second = self.both()
        self.submit(PUBLIC, {"model_id": first})
        for action in ("remove", "disable_model"):
            self.change(action, 400, model_id=first)
        self.change("set_default", model_id=second)
        self.change("disable_model", model_id=first)
        result = self.viewer.get(PUBLIC).json()
        self.assertEqual([row["id"] for row in result["models"]], [second])
        self.assertTrue(result["preference_unavailable"])
        self.assertTrue(result["fallback_from_unavailable"])
        self.assertEqual((result["personal_id"], result["model_id"]), (first, second))
        # Admin settings exposes per-model preference count.
        self.assertEqual(self.read()["preference_counts"].get(first), 1)
        self.submit(PUBLIC, {"model_id": first}, 409)
        self.change("set_default", 400, model_id=first)
        # Implicit default smoothly falls back to site default (second); explicit unavailable IDs still return 409.
        resolved = assistant.llm_config(self.member)
        self.assertEqual(resolved["model_id"], second)
        self.assertTrue(resolved.get("fallback_from_unavailable"))
        with patch("ops.assistant_failures.event") as log:
            for extra in ({"model_id": first}, {"model_id": "invalid"}):
                error = self.submit(ASK, {"question": "讲个笑话", **extra}, 409)["error"]
                self.assertIn(log.call_args.kwargs["request_id"], error)
                self.assertEqual(log.call_args.kwargs["code"], "unavailable")
        self.change("disable")
        self.assertEqual(self.viewer.get(PUBLIC).json()["models"], [])
        self.submit(ASK, {"question": "讲个笑话", "model_id": second}, 409)
        self.change("enable_model", model_id=first)
        self.assertFalse(self.read()["enabled"])
        self.change("resume")
        self.assertEqual(self.viewer.get(PUBLIC).json()["model_id"], first)
        self.change("remove", model_id=first)
        self.assertTrue(self.viewer.get(PUBLIC).json()["preference_unavailable"])
        self.submit(ASK, {"question": "讲个笑话", "model_id": first}, 409)
        with patch.dict(os.environ, ASSISTANT_LLM_URL=BASE, ASSISTANT_LLM_API_KEY=self.other_key):
            self.assertFalse(self.change("disable_model", model_id=second)["enabled"])
            self.assertIsNone(assistant.llm_config())
            self.assertEqual(self.change("enable_model", model_id=second)["default_id"], second)
            self.assertFalse(self.change("remove", model_id=second)["enabled"])
            self.assertIsNone(assistant.llm_config())

    def test_key_reuse_is_per_connection_and_provider_changes_rotate_public_id(self):
        first, second = self.both()
        fields = {**SECOND, "model_id": second, "api_key": ""}
        self.change("save", 400, **{**fields, "label": FIRST["label"]})
        self.change("save", 400, **{**fields, "description": self.key})
        self.change("save", 400, **{**fields, "label": BASE})
        self.change("save", 400, **{**fields, "label": "新" * 65})
        self.change("save", 400, **{**fields, "description": "新" * 241})
        self.change("save", 400, **{**fields, "enabled": 1})
        self.change("save", 400, **{**fields, "model_id": ""})
        self.change("test", 400, **fields, base_url="https://changed.invalid")
        self.change("save", 400, **fields, base_url="https://changed.invalid")
        with patch("ops.assistant._chat_completion") as call:
            self.assertTrue(self.change("test", **fields)["ok"])
            self.assertTrue(call.call_args.args[0]["api_key"] == self.other_key)
        self.change("save", **fields, timeout=5)
        self.assertEqual(self.read()["models"][1]["id"], second)
        # Editing model or base_url keeps logical ID stable so member preferences stay intact.
        updated_model = self.change("save", **fields, model="different")["models"][1]
        self.assertEqual(updated_model["id"], second)
        self.assertTrue(assistant.llm_config(self.member, second)["api_key"] == self.other_key)
        self.assertEqual(assistant.llm_config(self.member, second)["model"], "different")
        self.assertTrue(assistant.llm_config(self.member, first)["api_key"] == self.key)
        row = self.change("save", **{**SECOND, "model_id": second, "reasoning": True},
                          base_url="https://changed.invalid", model="different")["models"][1]
        self.assertEqual(row["id"], second)
        self.assertTrue(row["reasoning"])
        self.assertTrue(assistant.llm_config(self.member, row["id"])["api_key"] == self.key)
        self.assertTrue(assistant.llm_config(self.member, row["id"])["reasoning"])

    def test_chat_history_is_bound_even_for_two_entries_using_same_model_and_url(self):
        call = self.enterContext(mock_gateway(lambda _: chat_answer("故事里的帆船出发了。"), config=False))
        first, second = self.both()
        self.submit(PUBLIC, {"model_id": second})
        question = "讲一个海上的小故事"
        answer = self.submit(ASK, {"question": question})
        self.assertEqual((answer["model_id"], answer["model_label"]), (second, "备用"))
        history = [{"role": "user", "content": question},
                   {"role": "assistant", "content": answer["answer"], "kind": "chat",
                    "chat_signature": answer["chat_signature"]}]
        follow = {"question": "继续讲", "history": history}
        self.submit(ASK, follow)
        self.assertEqual(len(call[-1]["messages"]), 4)
        result = self.submit(ASK, {**follow, "model_id": first})
        self.assertEqual(result["model_id"], first)
        self.assertEqual([m["content"] for m in call[-1]["messages"][1:]], ["继续讲"])
        self.assertNotIn("帆船", str(call[-1]))
        self.assertEqual(self.viewer.get(PUBLIC).json()["model_id"], second)
        call.clear()
        self.submit(ASK, {"question": question, "model_id": "local"})
        # Private writing pages still allow general chat (without reading private drafts).
        self.submit(ASK, {"question": question, "model_id": first, "context": {"route": "/work-summaries"}})
        call.clear()
        local = self.submit(PUBLIC, {"model_id": "local"})
        self.assertTrue(local["llm_enabled"])
        self.submit(ASK, {"question": question})
        self.assertEqual(call, [])
        self.submit(ASK, {"question": question, "model_id": first})
        self.assertEqual(len(call), 1)

    @patch("ops.assistant._chat_completion", side_effect=TimeoutError)
    def test_writing_manual_choice_local_and_job_default_are_separate(self, call):
        first, second = self.both()
        self.submit(PUBLIC, {"model_id": second})
        project = Project.objects.create(name="测试项目", reporter=self.member)
        payload = {"scene": "project", "project_id": project.pk}
        self.submit(GENERATE, {**payload, "model_id": first})
        call.assert_not_called()
        WritingPolicy.objects.create(pk=1, enabled_scenes=["project"])
        local = self.submit(GENERATE, {**payload, "model_id": "local"})
        self.assertNotIn("model_id", local["generation"])
        self.submit(GENERATE, {**payload, "model_id": "unknown"}, 409)
        self.submit(GENERATE, {**payload, "model_id": None}, 400)
        call.assert_not_called()
        with patch("ops.assistant_failures.event") as log:
            doc = self.submit(GENERATE, payload)
            meta = doc["generation"]
            self.assertEqual((meta["model_id"], meta["model_label"]), (second, "备用"))
            self.assertEqual(log.call_args.kwargs["model_id"], second)
            self.assertIn(log.call_args.kwargs["request_id"], meta["failure_detail"])
            status = self.client.get("/api/system/status").json()
            item = next((row for row in status["items"] if row["key"] == "writing"), None) or next(
                row for row in status["items"] if row["key"] == "assistant"
            )
            self.assertIn(log.call_args.kwargs["request_id"], item["last_error"])
            assistant_item = next(row for row in status["items"] if row["key"] == "assistant")
            metrics = {m["label"]: m["value"] for m in assistant_item["metrics"]}
            self.assertEqual((metrics["已开放模型"], metrics["全站默认"]), (2, "常用"))
            self.assertFalse(self.other_key in str(item) or BASE in str(item))
            self.assertTrue(call.call_args.args[0]["api_key"] == self.other_key)
            self.assertEqual(self.submit(GENERATE, {**payload, "model_id": first})["generation"]["model_id"], first)
            automatic = writing.generate_document(self.member, payload)
            self.assertEqual(automatic["generation"]["model_id"], first)
            self.assertTrue(call.call_args.args[0]["api_key"] == self.key)
        self.assertEqual(call.call_count, 3)

    def test_accepted_writing_stamps_identity_and_signs_it(self):
        from .test_writing import response_for

        _, second = self.both()
        project = Project.objects.create(name="测试项目", reporter=self.member, risk="等待联调确认")
        WritingPolicy.objects.create(pk=1, enabled_scenes=["project"])
        payload = {"scene": "project", "project_id": project.pk, "model_id": second}
        with patch("ops.assistant._chat_completion", side_effect=lambda cfg, messages: response_for(messages)):
            doc = self.submit(GENERATE, payload)
        self.assertEqual(doc["mode"], "llm")
        self.assertEqual(doc["generation"]["model_id"], second)
        self.assertEqual(doc["generation"]["model_label"], "备用")
        self.assertGreater(doc["generation"]["accepted"], 0)
        digest = doc.pop("digest")
        self.assertEqual(writing.seal(self.member, doc, digest[:64]), digest)
        doc["generation"]["model_label"] = "伪造"
        self.assertNotEqual(writing.seal(self.member, doc, digest[:64]), digest)


class ConcurrentRegistryTests(ModelSettingsFixture, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_admin_and_sre_save_same_revision_exactly_once(self):
        other = Client()
        other.force_login(Person.objects.create(username="operator", role="sre"))
        other.get("/api/session")
        body1 = self.prepare("save", **FIRST)
        issued = other.post(CHALLENGE, {}, content_type="application/json").json()
        body2 = envelope(issued, {"version": self.read()["version"], "action": "save", **self.fields, **SECOND})
        ready = Barrier(2)

        def submit(client, data):
            try:
                ready.wait(timeout=10)
                return self.post(data, client).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = pool.map(submit, (self.client, other), (body1, body2))
            self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(len(self.read()["models"]), 1)
        self.assertEqual(Audit.objects.filter(object_type="AssistantSettings").count(), 1)
