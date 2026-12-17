"""Exercise encrypted connection management with a scripted Chat Completions gateway."""
import json
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import Client, TestCase

from . import assistant, assistant_settings
from .assistant_test_gateway import mock_gateway, native_call
from .models import Audit, Person, RuntimeStatus
from .test_assistant_settings import BASE, ModelSettingsFixture


CONNECTION = {"model_id": "", "label": "测试接入", "description": "用途说明", "enabled": True}
COMPAT = {"action": "call_tools", "calls": [{"tool": "lookup_demo", "args": {"station": "Q7"}}]}


def native_replies():
    return ["**OK**", "Q7", native_call("lookup_demo", station="Q7"), "ZX-6439"]


class AssistantCapabilitiesTests(ModelSettingsFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("ops.assistant._open_gateway", side_effect=AssertionError("unexpected request")))

    def detect(self, replies, **kwargs):
        with mock_gateway(replies, config=False) as calls:
            result = self.change("detect", **{**self.fields, **CONNECTION, **kwargs})
        self.assertEqual(result["calls"], len(calls))
        self.assertLessEqual(len(calls), 6)
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertEqual(result["ok"], bool(result["detection_token"]))
        return result, calls

    def test_native_uses_only_fictitious_data_and_does_not_save(self):
        initial = self.read()
        for reasoning in (True, False):
            replies = native_replies()
            replies[2].update(content="private-output", reasoning_content="private-trace")
            result, calls = self.detect(replies, reasoning=reasoning, model="")
            self.assertTrue(result["ok"])
            self.assertEqual(result["capabilities"]["recommended"], "native")
            self.assertEqual(result["capabilities"]["checks"], {
                "chat": True, "markdown": True, "native": True, "compat": None,
                "tool_result": True, "follow_up": True,
            })
            self.assertEqual(len(calls), 4)
            self.assertNotIn("Q7", calls[1]["messages"][-1]["content"])
            self.assertIn("Q7", calls[1]["messages"][0]["content"])
            self.assertEqual(calls[2]["tools"][0]["function"]["name"], "lookup_demo")
            self.assertNotIn("ZX-6439", str(calls[:3]))
            msg, result_msg = calls[-1]["messages"][-2:]
            self.assertEqual(msg.get("reasoning_content"), "private-trace" if reasoning else None)
            self.assertEqual((result_msg["role"], result_msg["tool_call_id"]), ("tool", msg["tool_calls"][0]["id"]))
            self.assertEqual(json.loads(result_msg["content"]), {"code": "ZX-6439"})
            self.assertTrue(all("model" not in payload for payload in calls))
            for secret in (BASE, self.key, "private-output", CONNECTION["label"], CONNECTION["description"]):
                self.assertNotIn(secret, str(calls))
                self.assertNotIn(secret, str(result))
            self.assertNotIn("private-trace", str(result))
        self.assertEqual(self.read(), initial)
        self.assertFalse(assistant_settings.file_path().exists())
        self.assertFalse(Audit.objects.filter(object_type="AssistantSettings").exists())
        self.assertFalse(RuntimeStatus.objects.filter(key="assistant").exists())

    def test_fixed_probe_values_must_match_exactly_except_outer_whitespace(self):
        lookup = native_call("lookup_demo", station="Q7")
        for station, replies, expected in (
            ("Q70", [lookup, "ZX-6439"], (False, True, "native")),
            ("Q7", [lookup, "ZX-64390", COMPAT, "ZX-64390"], (True, False, "text")),
            (" \tQ7\n", [lookup, " ZX-6439\r\n"], (True, True, "native")),
            ("Q7", [lookup, "ZX-64390", COMPAT, "\nZX-6439 "], (True, True, "compat")),
        ):
            with self.subTest(station=station, expected=expected):
                result, _ = self.detect(["**OK**", station, *replies])
                self.assertTrue(result["ok"])
                caps = result["capabilities"]
                checks = caps["checks"]
                self.assertEqual((checks["follow_up"], checks["tool_result"], caps["recommended"]), expected)

    def test_incompatible_ignored_or_wrong_native_calls_try_text_protocol(self):
        unsupported = HTTPError(BASE, 422, "private", {}, None)
        unsupported.gateway_code = "unsupported_tools"
        for reply in (HTTPError(BASE, 400, "private", {}, None), unsupported,
                      "工具被忽略", native_call("lookup_demo", station="wrong"), native_call("query_tasks")):
            with self.subTest(reply=type(reply).__name__):
                result, calls = self.detect(["OK", "Q7", reply, COMPAT, "ZX-6439"])
                self.assertEqual(len(calls), 5)
                self.assertEqual(result["capabilities"]["recommended"], "compat")
                self.assertEqual(result["capabilities"]["checks"], {
                    "chat": True, "markdown": False, "native": False, "compat": True,
                    "tool_result": True, "follow_up": True,
                })
                self.assertIn("tools", calls[2])
                self.assertTrue(all("tools" not in c for c in calls[3:]))
                self.assertEqual(json.loads(calls[-1]["messages"][-2]["content"]), COMPAT)
                self.assertIn("ZX-6439", calls[-1]["messages"][-1]["content"])
                self.assertNotIn("private", str(result))

    def test_broken_native_result_uses_sixth_call_to_verify_compat_result(self):
        for reply in ("incorrect", HTTPError(BASE, 400, "unsupported tool role", {}, None)):
            result, calls = self.detect([*native_replies()[:3], reply, COMPAT, "ZX-6439"])
            self.assertEqual(len(calls), 6)
            caps = result["capabilities"]
            self.assertTrue(caps["checks"]["native"] and caps["checks"]["compat"])
            self.assertTrue(caps["checks"]["tool_result"])
            self.assertEqual(caps["recommended"], "compat")
            self.assertIn("原生工具调用成功", result["notice"])
            self.assertNotIn("incorrect", str(calls[-1]))

    def test_text_only_support_requires_a_completed_probe(self):
        for compat, expected_result in ((["无法调用"], None), ([COMPAT, "没有返回工具值"], False)):
            result, _ = self.detect(["OK", "错误代号", "忽略工具", *compat])
            self.assertTrue(result["ok"])
            self.assertTrue(result["notice"])
            caps = result["capabilities"]
            self.assertEqual(caps["recommended"], "text")
            self.assertFalse(caps["checks"]["follow_up"])
            self.assertIs(caps["checks"]["tool_result"], expected_result)

    @patch("ops.assistant_failures.event")
    def test_network_or_auth_failure_is_not_saved_as_text_only(self, event):
        for sequence in ([HTTPError(BASE, 401, "private-marker", {}, None)],
                         ["OK", "Q7", TimeoutError("private-marker")],
                         ["OK", "Q7", "ignored", HTTPError(BASE, 503, "private-marker", {}, None)]):
            result, calls = self.detect(sequence)
            self.assertEqual(len(calls), len(sequence))
            self.assertFalse(result["ok"])
            self.assertEqual(result["detection_token"], "")
            self.assertIn("排查编号", result["notice"])
            for private in ("private-marker", BASE, self.key):
                self.assertNotIn(private, str(result))
                self.assertNotIn(private, str(event.call_args))

    @patch("ops.assistant_failures.event")
    def test_all_requests_share_the_total_timeout(self, event):
        for timeout, budget in ((120, 60), (1, 1)):
            with (patch("ops.assistant_capabilities.time") as clock,
                  patch("ops.model_transport.request_turn") as turn):
                clock.monotonic.return_value = 10

                def reply(cfg, messages, *, tools, deadline):
                    self.assertEqual(deadline, 10 + budget)
                    clock.monotonic.return_value = 10 + budget
                    return {"content": "OK", "tool_calls": []}

                turn.side_effect = reply
                result = self.change("detect", **{**self.fields, "timeout": timeout})
                turn.assert_called_once()
                self.assertFalse(result["ok"])
                self.assertEqual(result["calls"], 1)
                self.assertIn("超时", result["notice"])

    def test_save_binds_connection_and_preserves_manual_choice(self):
        result, _ = self.detect(native_replies())
        token = result["detection_token"]
        caps = result["capabilities"]
        saved = self.change("save", **CONNECTION, detection_token=token, timeout=7, tool_mode="compat")
        row = saved["models"][0]
        self.assertEqual((row["tool_mode"], row["capabilities"]), ("compat", caps))
        self.assertEqual(self.read(), saved)
        self.assertNotIn(token, str(saved))
        self.assertNotIn(token, str(Audit.objects.get(object_type="AssistantSettings").after))
        self.assertNotIn(b"capabilities", assistant_settings.file_path().read_bytes())
        self.assertNotIn("capabilities", self.client.get("/api/assistant/config").content.decode())
        fields = {**CONNECTION, "model_id": row["id"], "api_key": "", "label": "改名"}
        for mode in ("text", "native", "auto", "compat"):
            self.change("save", **fields, tool_mode=mode)
            cfg = assistant.llm_config()
            self.assertEqual((cfg["tool_mode"], cfg["capabilities"]), (mode, caps))
        unchanged = self.change("save", **fields)["models"][0]
        self.assertEqual((unchanged["tool_mode"], unchanged["capabilities"]), ("compat", caps))

    def test_token_rejects_tampering_expiry_different_connection_and_stale_version(self):
        first = self.change("save", **CONNECTION)["default_id"]
        other = self.change("save", **{**CONNECTION, "label": "另一接入"})["models"][-1]
        fields = {**CONNECTION, "model_id": first, "api_key": ""}
        result, _ = self.detect(native_replies(), **fields)
        token = result["detection_token"]
        initial = self.read()
        for change in ({"model": "new"}, {"base_url": "https://changed.invalid", "api_key": self.key},
                       {"api_key": "replacement"}, {"reasoning": True},
                       {"model_id": other["id"], "label": other["label"]}, {"detection_token": token + "x"}):
            response = self.change("save", 400, **{**fields, "detection_token": token, **change})
            self.assertIn("重新检测", response["error"])
        with patch.object(assistant_settings, "DETECTION_TTL", -1):
            self.change("save", 400, **fields, detection_token=token)
        self.assertEqual(self.read(), initial)
        self.change("save", **fields, detection_token=token)
        self.change("save", 400, **fields, detection_token=token)

    def test_connection_change_invalidates_saved_detection(self):
        fields = CONNECTION.copy()
        for change in ({"model": "new"}, {"base_url": "https://changed.invalid"}, {"api_key": "replacement"},
                       {"reasoning": True}):
            result, _ = self.detect(native_replies(), **fields)
            saved = self.change("save", **fields, detection_token=result["detection_token"])
            self.assertTrue(saved["models"][0]["capabilities"])
            fields.update(change, model_id=saved["default_id"])
            updated = self.change("save", **fields)
            self.assertEqual(saved["default_id"], updated["default_id"])
            self.assertIsNone(updated["models"][0]["capabilities"])
            self.assertIsNone(assistant.llm_config()["capabilities"])

    def test_legacy_defaults_invalid_fields_and_unauthorized_detection(self):
        assistant_settings.persist({"mode": "custom", **self.fields})
        row = self.read()["models"][0]
        self.assertEqual((row["tool_mode"], row["capabilities"]), ("auto", None))
        self.assertEqual(assistant.llm_config()["tool_mode"], "auto")
        self.change("save", 400, tool_mode="unknown")
        self.change("save", 400, capabilities={"recommended": "native"})
        self.change("detect", 400, **self.fields, detection_token="untrusted")
        self.change("detect", 400, **self.fields, question="untrusted")
        viewer = Client()
        viewer.force_login(Person.objects.create(username="viewer", role="member"))
        self.assertEqual(self.post(self.prepare("detect", **self.fields), viewer).status_code, 403)

    def test_change_or_revoked_role_stops_before_next_round(self):
        def change(payload):
            assistant_settings.persist({"mode": "offline"})
            return "OK"

        def revoke(payload):
            Person.objects.filter(pk=self.owner.pk).update(role="member")
            return "OK"

        for reply, status in ((change, 409), (revoke, 403)):
            with mock_gateway(reply, config=False) as calls:
                self.change("detect", status, **self.fields)
                self.assertEqual(len(calls), 1)
