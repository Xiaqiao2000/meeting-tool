import base64
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client, SimpleTestCase, TestCase
from nacl.public import Box, PrivateKey, PublicKey

from . import assistant, assistant_settings, model_gateway
from .assistant_failures import GatewayFailure
from .assistant_test_gateway import chat_answer
from .http import Problem
from .model_response import MAX_RESPONSE_BYTES, iter_completion, read_completion
from .models import Audit, Person, RuntimeStatus


SETTINGS = "/api/assistant/settings"
CHALLENGE = SETTINGS + "/challenge"
ASK = "/api/assistant/ask"
BASE = "https://gateway.example/v1"


def envelope(issued, payload):
    sender = PrivateKey.generate()
    box = Box(sender, PublicKey(base64.b64decode(issued["public_key"])))
    return {
        "challenge": issued["challenge"],
        "client_key": base64.b64encode(bytes(sender.public_key)).decode(),
        "ciphertext": base64.b64encode(box.encrypt(json.dumps(payload).encode())).decode(),
    }


class ModelSettingsFixture:
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())) / "assistant"
        self.enterContext(self.settings(OPS_ASSISTANT_CONFIG_DIR=directory))
        self.enterContext(patch.dict(os.environ, ASSISTANT_LLM_URL="", ASSISTANT_LLM_API_KEY=""))
        self.owner = Person.objects.create(username="admin", role="admin")
        self.client.force_login(self.owner)
        self.client.get("/api/session")
        self.key = secrets.token_hex(24)
        self.fields = {"base_url": BASE, "model": "demo", "api_key": self.key, "timeout": 3.5}

    def read(self):
        response = self.client.get(SETTINGS)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn(self.key, response.content.decode())
        self.assertNotIn("api_key", response.json())
        return response.json()

    def post(self, payload, client=None):
        return (client or self.client).post(SETTINGS, payload, content_type="application/json")

    def prepare(self, action, **kwargs):
        issued = self.client.post(CHALLENGE, {}, content_type="application/json")
        self.assertEqual(issued.status_code, 200)
        self.assertIn("no-store", issued["Cache-Control"])
        fields = self.fields if action in ("save", "test") else {}
        return envelope(issued.json(), {"version": self.read()["version"], "action": action, **fields, **kwargs})

    def change(self, action, status=200, **kwargs):
        response = self.post(self.prepare(action, **kwargs))
        self.assertEqual(response.status_code, status)
        self.assertNotIn(self.key, response.content.decode())
        return response.json()


class ModelSettingsTests(ModelSettingsFixture, TestCase):
    def test_active_managers_and_csrf_only(self):
        self.assertEqual(Client().get(SETTINGS).status_code, 401)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        strict.get("/api/session")
        self.assertEqual(strict.post(CHALLENGE, {}, content_type="application/json").status_code, 403)
        token = strict.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(strict.post(CHALLENGE, {}, content_type="application/json",
                                     HTTP_X_CSRFTOKEN=token).status_code, 200)
        for role in ("pending", "member", "leader", "admin"):
            with self.subTest(role=role):
                other = Client()
                other.force_login(Person.objects.create(username="other-" + role, role=role))
                self.assertEqual(other.get(SETTINGS).status_code, 403)
                self.assertEqual(other.post(CHALLENGE, {}, content_type="application/json").status_code, 403)
                self.assertEqual(self.post({}, other).status_code, 403)
        payload = self.prepare("save")
        Person.objects.filter(pk=self.owner.pk).update(role="member")
        self.assertEqual(self.post(payload).status_code, 403)
        self.assertFalse(assistant_settings.file_path().exists())

    def test_one_use_encrypted_request_bound_to_session(self):
        self.assertEqual(self.client.get(SETTINGS + "?model=x").status_code, 400)
        self.assertEqual(self.post({**self.fields, "action": "save"}).status_code, 400)
        body = self.prepare("save")
        self.assertEqual(self.post({**body, "ciphertext": "invalid"}).status_code, 400)
        other = Client()
        other.force_login(self.owner)
        other.cookies[settings.CSRF_COOKIE_NAME] = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(self.post(body, other).status_code, 400)
        self.assertEqual(self.post(body).status_code, 200)
        self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(Audit.objects.filter(object_type="AssistantSettings").count(), 1)

    def test_encrypted_at_rest_and_only_minimum_metadata_in_audit_and_status(self):
        result = self.change("save")
        self.assertEqual(self.read(), result)
        self.assertTrue(result["enabled"] and result["has_saved_key"])
        path = assistant_settings.file_path()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn(self.key.encode(), path.read_bytes())
        self.assertNotIn(BASE.encode(), path.read_bytes())
        self.assertTrue(assistant.llm_config()["api_key"] == self.key)
        audit = Audit.objects.get(object_type="AssistantSettings")
        self.assertEqual(audit.before, {"mode": "deployment"})
        self.assertEqual(audit.after, {"mode": "custom", "operation": "save", "key_changed": True})
        self.client.force_login(Person.objects.create(username="observer", role="sre"))
        for path in ("/api/assistant/config", "/api/system/status"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(BASE, response.content.decode())
            self.assertNotIn(self.key, response.content.decode())

    def test_mode_switches_never_mix_deployment_and_override_credentials(self):
        env = secrets.token_hex(24)
        with patch.dict(os.environ, ASSISTANT_LLM_URL="https://deployed.example", ASSISTANT_LLM_API_KEY=env):
            initial = self.read()
            self.assertTrue(initial["enabled"] and initial["deployment_enabled"])
            self.assertFalse(initial["base_url"] or initial["has_saved_key"])
            self.assertNotIn(env, json.dumps(initial))
            self.change("save", 400, api_key="")
            self.change("save")
            self.change("save", model="changed", api_key="", base_url=BASE + "/")
            self.assertTrue(assistant.llm_config()["api_key"] == self.key)
            self.assertEqual(assistant.llm_config()["model"], "changed")
            self.assertTrue(self.change("disable")["has_saved_key"])
            self.assertIsNone(assistant.llm_config())
            self.change("save", api_key="")
            self.assertTrue(assistant.llm_config()["api_key"] == self.key)
            self.assertFalse(self.change("reset")["has_saved_key"])
            self.assertTrue(assistant.llm_config()["api_key"] == env)
            self.assertNotIn("api_key", assistant_settings.snapshot()[0])
            self.change("disable")
            self.assertIsNone(assistant.llm_config())

    @patch("ops.assistant._chat_completion")
    def test_guard_key_reuse_and_block_stale_test_or_save(self, call):
        self.change("save")
        stale = self.read()["version"]
        new_url = BASE + "/other"
        for action in ("test", "save"):
            self.change(action, 400, api_key="", base_url=new_url)
            self.change(action, 400, model="mistake-" + self.key)
            self.change(action, 400, api_key=secrets.token_hex(24), base_url=BASE + "/" + self.key)
        self.change("disable")
        for action in ("test", "save", "disable", "reset"):
            self.change(action, 409, version=stale)
        call.assert_not_called()
        self.assertIsNone(assistant.llm_config())
        self.assertEqual(self.read()["base_url"], BASE)

    def test_bad_input_and_secret_not_in_body(self):
        for name, value in (("timeout", True), ("timeout", 0.4), ("timeout", 121), ("timeout", None),
                            ("api_key", "line\nbreak"), ("api_key", " "), ("api_key", ""),
                            ("model", "a" * 161), ("model", []), ("base_url", ""), ("other", "unused")):
            with self.subTest(name=name):
                self.change("save", 400, **{name: value})
        self.change("disable", 400, api_key=self.key)
        self.change("invalid", 400)
        self.assertFalse(assistant_settings.file_path().exists())
        self.assertFalse(Audit.objects.filter(object_type="AssistantSettings").exists())

    @patch("ops.assistant._open_gateway")
    def test_probe_is_fixed_and_does_not_change_mode_audit_or_runtime(self, gateway):
        response = gateway.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": self.key}}]}).encode()
        initial = self.read()
        result = self.change("test")
        self.assertEqual(set(result), {"ok", "elapsed_ms"})
        self.assertTrue(result["ok"])
        req, timeout = gateway.call_args.args[1:]
        self.assertEqual(req.full_url, BASE + "/chat/completions")
        self.assertEqual(timeout, 3.5)
        self.assertTrue(req.get_header("Authorization") == "Bearer " + self.key)
        self.assertEqual(json.loads(req.data)["messages"], [{"role": "user", "content": "只回复 OK"}])
        self.assertEqual(json.loads(req.data)["model"], "demo")
        self.assertEqual(json.loads(req.data)["max_tokens"], 4096)
        self.assertEqual(self.read(), initial)
        self.assertFalse(Audit.objects.filter(object_type="AssistantSettings").exists())
        self.assertFalse(RuntimeStatus.objects.filter(key="assistant").exists())

    @patch("ops.model_gateway.HTTPConnection")
    @patch("ops.model_gateway.socket.getaddrinfo")
    def test_intranet_gateway_lookup_test_save_and_chat_with_mixed_addresses(self, lookup, connection):
        endpoint = "http://gateway.example/public/v1/chat/completions"
        lookup.return_value = [(None, None, None, None, (ip, 80)) for ip in ("10.1.2.3", "30.1.2.3")]
        conn = connection.return_value
        conn.sock.getpeername.return_value = ("30.1.2.3", 80)
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.headers = {"Content-Type": "application/json"}
        response.read.side_effect = [
            json.dumps({"data": [{"id": "demo"}]}).encode(),
            json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode(),
            json.dumps({"choices": [{"message": {"content": json.dumps(chat_answer("海边故事"))}}]}).encode(),
        ]
        with patch.dict(os.environ, OPS_ALLOW_INTRANET_HTTP="false"), self.settings(PUBLIC_HTTPS=True):
            models = self.change("probe_models", base_url=endpoint, api_key=self.key)
            self.assertEqual(models["models"], ["demo"])
            self.assertTrue(self.change("test", base_url=endpoint)["ok"])
            self.change("save", base_url=endpoint)
            answer = self.client.post(ASK, {"question": "讲个故事"}, content_type="application/json").json()
            self.assertEqual(answer["answer"], "海边故事")
        self.assertEqual([call.args for call in conn.request.call_args_list], [
            ("GET", "/public/v1/models"), ("POST", "/public/v1/chat/completions"),
            ("POST", "/public/v1/chat/completions"),
        ])

    @patch("ops.assistant._open_gateway")
    def test_default_route_uses_only_chat_endpoint_for_test_and_chat(self, gateway):
        response = gateway.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {
            "reasoning_content": "private", "content": [{"type": "text", "text": json.dumps(chat_answer("海边故事"))}],
        }, "finish_reason": "stop"}]}).encode()
        endpoint = "https://gateway.example/public/v1/chat/completions"
        fields = dict(model_id="", label="网关", description="", enabled=False,
                      base_url=endpoint, model="", timeout=120)
        self.change("disable")
        self.assertTrue(self.change("test", **fields)["ok"])
        self.assertEqual(self.read()["mode"], "offline")
        self.change("save", **{**fields, "enabled": True})
        self.change("resume")
        answer = self.client.post(ASK, {"question": "讲个故事"}, content_type="application/json").json()
        self.assertEqual(answer["answer"], "海边故事")
        self.assertEqual(gateway.call_count, 2)
        for call in gateway.call_args_list:
            _, req, timeout = call.args
            self.assertEqual((req.get_method(), req.full_url, timeout), ("POST", endpoint, 120))
            self.assertNotIn("model", json.loads(req.data))
            self.assertTrue(req.get_header("Authorization") == "Bearer " + self.key)
        self.assertNotIn("max_tokens", json.loads(gateway.call_args.args[1].data))

    @patch("ops.assistant._open_gateway")
    def test_probe_rejected_token_option_uses_same_minimal_payload_as_chat(self, gateway):
        response = MagicMock(status=200)
        response.read.return_value = b'{"choices":[{"message":{"content":"OK"}}]}'
        context = MagicMock()
        context.__enter__.return_value = response
        gateway.side_effect = [HTTPError(BASE, 400, self.key, {}, None), context]
        self.assertTrue(self.change("test")["ok"])
        self.assertEqual(gateway.call_count, 2)
        self.assertLess(gateway.call_args.args[2], self.fields["timeout"])
        self.assertEqual(json.loads(gateway.call_args.args[1].data),
                         {"model": "demo", "messages": [{"role": "user", "content": "只回复 OK"}]})

    @patch("ops.assistant._open_gateway")
    def test_probe_never_retries_after_config_or_session_change(self, gateway):
        def reject(*_):
            if revoke:
                Session.objects.filter(session_key=self.client.session.session_key).delete()
            else:
                assistant_settings.persist({"mode": "offline"})
            raise HTTPError(BASE, 422, self.key, {}, None)

        gateway.side_effect = reject
        for revoke, expected in ((False, 409), (True, 401)):
            gateway.reset_mock()
            self.change("test", expected)
            gateway.assert_called_once()

    @patch("ops.assistant._open_gateway")
    def test_no_automatic_retry_of_business_content_or_switch_to_another_model(self, gateway):
        self.change("save", model="")
        gateway.side_effect = HTTPError(BASE, 400, self.key, {}, None)
        answer = self.client.post(ASK, {"question": "讲个故事"}, content_type="application/json").json()
        self.assertEqual(answer["mode"], "offline")
        self.assertIn("模型 ID", answer["answer"])
        gateway.assert_called_once()

    @patch("ops.assistant_failures.event")
    @patch("ops.assistant._open_gateway")
    def test_probe_distinguishes_blocked_and_unusable_replies_without_echo(self, gateway, event):
        response = gateway.return_value.__enter__.return_value
        response.status = 200
        private = "private-canary"
        for code, body in (
            ("empty_response", b" "),
            ("invalid_response", b"<html>private-canary</html>"),
            ("gateway_error", {"error": {"message": private}}),
            ("no_choices", {"choices": []}),
            ("empty_content", {"choices": [{"message": {"content": " "}, "finish_reason": "stop"}]}),
            ("reasoning_only", {"choices": [{"message": {"reasoning_content": private}}]}),
            ("reasoning_only", {"choices": [{"message": {"content": "<think>private-canary</think>"}}]}),
            ("refused", {"choices": [{"message": {"content": private, "refusal": private}}]}),
            ("refused", {"choices": [{"message": {"content": private}, "finish_reason": "content_filter"}]}),
            ("truncated", {"choices": [{"message": {"content": private}, "finish_reason": "length"}]}),
            ("response_size", b"x" * (MAX_RESPONSE_BYTES + 1)),
        ):
            with self.subTest(code=code):
                response.read.return_value = body if isinstance(body, bytes) else json.dumps(body).encode()
                error = self.change("test", 400)["error"]
                record = event.call_args.kwargs
                self.assertEqual((record["code"], record["http_status"]), (code, 200))
                self.assertIn(record["request_id"], error)
                self.assertNotIn(private, str(record) + error)
                self.assertNotIn(self.key, str(record) + error)
                if code == "truncated":
                    self.assertEqual(record["finish_reason"], "length")
        gateway.side_effect = GatewayFailure("destination")
        self.assertIn("未发送", self.change("test", 400)["error"])
        self.assertIsNone(event.call_args.kwargs["http_status"])

    @patch("ops.assistant._chat_completion")
    def test_sanitized_failure_and_revocation_during_probe(self, call):
        for code, fragment in ((401, "认证"), (402, "账户余额"), (403, "拒绝访问"), (404, "找不到"),
                               (429, "并发数已达上限"), (500, "返回错误"), (503, "暂时不可用")):
            call.side_effect = HTTPError(BASE, code, self.key, {}, None)
            with patch("ops.assistant_failures.event") as event:
                error = self.change("test", 400)["error"]
            self.assertIn(fragment, error)
            self.assertIn(event.call_args.kwargs["request_id"], error)
            self.assertEqual(event.call_args.kwargs["http_status"], code)
            self.assertEqual(event.call_args.kwargs["scene"], "settings")
            self.assertNotIn(self.key, str(event.call_args))
            self.assertFalse(RuntimeStatus.objects.filter(key="assistant").exists())
        call.side_effect = TimeoutError(self.key)
        self.assertIn("超时", self.change("test", 400)["error"])
        call.side_effect = OSError(self.key)
        self.assertIn("连接失败", self.change("test", 400)["error"])
        call.side_effect = lambda *a, **kw: Session.objects.filter(session_key=self.client.session.session_key).delete()
        self.change("test", 401)
        self.assertFalse(assistant_settings.file_path().exists())

    def test_damaged_ciphertext_or_wrong_site_key_pauses_calls_until_reset(self):
        self.change("save")
        path = assistant_settings.file_path()
        with self.settings(SECRET_KEY=secrets.token_hex(32)):
            self.assertIsNone(assistant.llm_config())
            self.assertEqual(self.client.get(SETTINGS).status_code, 401)
            renewed = Client()
            renewed.force_login(self.owner)
            self.assertTrue(renewed.get(SETTINGS).json()["warning"])
        self.client.force_login(self.owner)
        self.client.get("/api/session")
        path.write_bytes(b"damaged")
        with patch.dict(os.environ, ASSISTANT_LLM_URL=BASE, ASSISTANT_LLM_API_KEY=secrets.token_hex(24)):
            self.assertIsNone(assistant.llm_config())
            self.assertFalse(self.read()["enabled"])
            self.change("save", 400)
            restored = self.change("reset")
            self.assertTrue(restored["enabled"])
            self.assertFalse(restored["warning"] or restored["has_saved_key"])

    def test_failed_write_preserves_previous_configuration_and_audit(self):
        initial = self.change("save")
        with patch("ops.site_files.os.replace", side_effect=PermissionError):
            self.change("disable", 503)
        self.assertEqual(self.read(), initial)
        self.assertEqual(Audit.objects.filter(object_type="AssistantSettings").count(), 1)
        path = assistant_settings.file_path()
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_discard_old_replies_and_failures_after_mode_switch(self):
        from .assistant_test_gateway import mock_gateway

        def switch(*args, **kwargs):
            assistant_settings.persist({"mode": "offline"})
            if fail:
                raise OSError
            return "旧模型回复"

        for managed, fail in ((False, False), (True, False), (True, True)):
            with (self.subTest(managed=managed, fail=fail),
                  patch.dict(os.environ, ASSISTANT_LLM_URL=BASE, ASSISTANT_LLM_API_KEY=self.key),
                  patch("ops.assistant._probe_first_model", return_value="mock"),
                  mock_gateway(switch, config=False) as gateway):
                self.change("save" if managed else "reset")
                result = self.client.post(ASK, {"question": "如何创建会议？"}, content_type="application/json").json()
                self.assertEqual(len(gateway), 1)
                self.assertEqual(result["mode"], "offline")
                self.assertNotIn("旧模型回复", result["answer"])
                self.assertFalse(RuntimeStatus.objects.filter(key="assistant").exists())

    @patch("ops.assistant._open_gateway")
    def test_gateway_echo_hidden_and_stale_status_cleared_on_rotation(self, gateway):
        self.change("save")
        response = gateway.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(chat_answer(self.key))}}]}).encode()
        answer = self.client.post(ASK, {"question": "如何创建会议？"}, content_type="application/json")
        self.assertEqual(answer.json()["mode"], "llm")
        self.assertNotIn(self.key, answer.content.decode())
        gateway.side_effect = OSError(self.key)
        answer = self.client.post(ASK, {"question": "如何创建会议？"}, content_type="application/json")
        self.assertEqual(answer.json()["mode"], "offline")
        self.assertTrue(answer.json()["fallback_notice"])
        self.assertNotIn(self.key, RuntimeStatus.objects.get(key="assistant").last_error)
        self.change("save", model="updated")
        status = self.client.get("/api/system/status").json()
        item = next(row for row in status["items"] if row["key"] == "assistant")
        self.assertEqual(item["state"], "idle")


class ManagedGatewayTests(SimpleTestCase):
    def test_stream_joins_only_visible_text_and_stops_at_done(self):
        frames = [
            {"choices": [{"delta": {"role": "assistant", "reasoning_content": "private"}}]},
            {"choices": [{"delta": {"content": "<thi"}}]},
            {"choices": [{"delta": {"content": "nk>private</think>海"}}]},
            {"choices": [{"delta": {"content": "港"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {}},
        ]
        data = ": keepalive\r\n\r\n" + "".join(f"data: {json.dumps(frame)}\r\n\r\n" for frame in frames)
        stream = BytesIO((data + "data: [DONE]\r\n\r\n").encode())
        response = MagicMock(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
        response.readline.side_effect = lambda limit: stream.readline(limit) or self.fail("read past DONE")
        self.assertEqual(read_completion(response), "海港")
        response.read.assert_not_called()

    def test_incomplete_or_invalid_stream_never_returns_partial_text(self):
        partial = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
        for suffix, code in ((b"", "incomplete"), (b"data: {", "invalid_response"),
                             (b'data: {"error":"private"}\n\n', "gateway_error"),
                             (b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}', "truncated"),
                             (b'x' * MAX_RESPONSE_BYTES, "response_size")):
            response = MagicMock(status=200, headers={"Content-Type": "text/event-stream"})
            response.readline.side_effect = BytesIO(partial + suffix).readline
            with self.subTest(code=code), self.assertRaises(GatewayFailure) as error:
                read_completion(response)
            self.assertEqual((error.exception.code, error.exception.status), (code, 200))

    def test_late_read_failures_keep_http_status_and_discard_exception_text(self):
        for failure, code in ((TimeoutError("private"), "timeout"), (OSError("private"), "incomplete")):
            response = MagicMock(status=200, headers={})
            response.read.side_effect = failure
            with self.assertRaises(GatewayFailure) as error:
                read_completion(response)
            self.assertEqual((error.exception.code, error.exception.status), (code, 200))
            self.assertNotIn("private", str(error.exception))

    def test_address_validation_and_explicit_local_opt_in(self):
        validate = model_gateway.validate_address
        self.assertEqual(validate(BASE + "/"), BASE)
        self.assertEqual(validate("http://10.10.2.5:8080/v1"), "http://10.10.2.5:8080/v1")
        with patch.dict(os.environ, ASSISTANT_LLM_URL="", OPS_ALLOW_INTRANET_HTTP="false"):
            for url in ("invalid", "file:///example", "https://user@gateway.example", BASE + "#section",
                        BASE + "?x=1", BASE + "/../", BASE + "//", "https://bad host", "https://[::1]/",
                        "http://127.0.0.1/", "http://localhost/", "http://169.254.169.254", "https://[fe80::1]",
                        "http://224.0.0.1", "https://0.0.0.0", "https://example:0", "https://example:65536"):
                with self.subTest(url=url), self.assertRaises(Problem):
                    validate(url)
        with patch.dict(os.environ, ASSISTANT_LLM_URL="http://127.0.0.1:9900/v1"):
            validate("http://127.0.0.1:9900")
            with self.assertRaises(Problem):
                validate("http://127.0.0.1:9901")

    def test_address_rejection_explains_the_applicable_rule(self):
        with patch.dict(os.environ, OPS_ALLOW_INTRANET_HTTP="true", ASSISTANT_LLM_URL=""):
            with self.assertRaisesRegex(Problem, "特殊地址"):
                model_gateway.validate_address("http://169.254.169.254")
            with self.assertRaisesRegex(Problem, "本机模型"):
                model_gateway.validate_address("http://[::ffff:127.0.0.1]")

    @patch("ops.model_gateway.HTTPConnection")
    @patch("ops.model_gateway.socket.getaddrinfo")
    def test_ordinary_gateway_addresses_are_independent_of_site_protocol(self, lookup, connection):
        hosts = ("10.1.2.3", "100.64.1.2", "30.1.2.3", "8.8.8.8", "2001:4860::1", "::ffff:30.1.2.3")
        lookup.return_value = [(None, None, None, None, (ip, 80)) for ip in hosts]
        conn = connection.return_value
        conn.getresponse.return_value.__enter__.return_value.status = 200
        for setting in (None, "false", "true"):
            with self.subTest(setting=setting), patch.dict(os.environ):
                if setting is None:
                    os.environ.pop("OPS_ALLOW_INTRANET_HTTP", None)
                else:
                    os.environ["OPS_ALLOW_INTRANET_HTTP"] = setting
                for ip in hosts:
                    host = f"[{ip}]" if ":" in ip else ip
                    for scheme in ("http", "https"):
                        url = f"{scheme}://{host}/v1"
                        self.assertEqual(model_gateway.validate_address(url), url)
                    conn.sock.getpeername.return_value = (ip, 80)
                    with model_gateway.open_managed(Request("http://gateway.example/v1"), 2) as response:
                        self.assertEqual(response.status, 200)
        self.assertEqual(conn.request.call_count, 3 * len(hosts))

    @patch("ops.model_gateway.HTTPConnection")
    @patch("ops.model_gateway.socket.getaddrinfo")
    def test_mixed_resolution_and_special_peers_stay_blocked(self, lookup, connection):
        req = Request("http://gateway.example/v1")
        with patch.dict(os.environ, ASSISTANT_LLM_URL=""):
            for address in ("127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "240.0.0.1",
                            "::1", "::", "fe80::1", "ff02::1", "::ffff:169.254.169.254"):
                lookup.return_value = [(None, None, None, None, (ip, 80)) for ip in ("30.1.2.3", address)]
                with self.subTest(address=address), self.assertRaisesRegex(GatewayFailure, "destination"), \
                        model_gateway.open_managed(req, 2):
                    self.fail()
            connection.assert_not_called()
            lookup.return_value = [(None, None, None, None, ("30.1.2.3", 80))]
            conn = connection.return_value
            conn.sock.getpeername.return_value = ("169.254.169.254", 80)
            with self.assertRaisesRegex(GatewayFailure, "peer"), model_gateway.open_managed(req, 2):
                self.fail()
            conn.request.assert_not_called()

    @patch("ops.model_gateway.HTTPSConnection")
    @patch("ops.model_gateway.socket.getaddrinfo")
    def test_block_forbidden_resolution_and_peer_before_credentials(self, lookup, connection):
        req = Request(BASE, headers={"Authorization": secrets.token_hex(32)})
        lookup.return_value = [(None, None, None, None, ("169.254.169.254", 443))]
        with self.assertRaisesRegex(GatewayFailure, "destination"), model_gateway.open_managed(req, 2):
            self.fail()
        connection.assert_not_called()
        lookup.return_value = [(None, None, None, None, ("10.1.1.2", 443))]
        conn = connection.return_value
        conn.sock.getpeername.return_value = ("::ffff:169.254.169.254", 443)
        with self.assertRaisesRegex(GatewayFailure, "peer"), model_gateway.open_managed(req, 2):
            self.fail()
        conn.request.assert_not_called()
        conn.close.assert_called_once()

    @patch("ops.model_gateway.HTTPSConnection")
    @patch("ops.model_gateway.socket.getaddrinfo")
    def test_no_redirect_or_header_forwarding(self, lookup, connection):
        req = Request(BASE, headers={"Authorization": secrets.token_hex(32)})
        lookup.return_value = [(None, None, None, None, ("10.1.1.2", 443))]
        conn = connection.return_value
        conn.sock.getpeername.return_value = ("10.1.1.2", 443)
        conn.getresponse.return_value.__enter__.return_value = MagicMock(status=302)
        with self.assertRaises(HTTPError) as exc, model_gateway.open_managed(req, 2):
            self.fail()
        self.assertEqual(exc.exception.code, 302)
        conn.request.assert_called_once()
        conn.close.assert_called_once()

    def test_cgnat_and_allowlisted_query_params_and_iter_completion(self):
        validate = model_gateway.validate_address
        self.assertEqual(validate("http://100.64.10.2:8080/v1"), "http://100.64.10.2:8080/v1")
        self.assertEqual(validate("https://100.100.1.5/v1"), "https://100.100.1.5/v1")
        azure = "https://gateway.example/openai/deployments/gpt4/chat/completions?api-version=2024-06-01"
        self.assertEqual(validate(azure), azure)
        # Streaming iter_completion strips <thought>/<reasoning> and supports eos + empty keepalive
        frames = [
            {},
            {"choices": [{"delta": {"role": "assistant", "content": "<thou"}}]},
            {"choices": [{"delta": {"content": "ght>secret</thought>可见"}}]},
            {"choices": [{"delta": {"content": "<reasoning>inner</reasoning>正文"}}]},
            {"choices": [{"delta": {}, "finish_reason": "eos"}]},
        ]
        stream = BytesIO(("".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n").encode())
        response = MagicMock(status=200, headers={"Content-Type": "text/event-stream"})
        response.readline.side_effect = stream.readline
        chunks = list(iter_completion(response))
        self.assertEqual("".join(chunks), "可见正文")

    def test_probe_models_and_error_classification(self):
        # Upstream JSON error classification never leaks body text
        resp = MagicMock(status=400, headers={"Retry-After": "12"})
        resp.read.return_value = json.dumps({"error": {"code": "context_length_exceeded", "message": "secret-prompt"}}).encode()
        code, ra = model_gateway._classify_http_error(400, resp)
        self.assertEqual((code, ra), ("too_large", 12))
        resp2 = MagicMock(status=404, headers={})
        resp2.read.return_value = json.dumps({"error": {"message": "model_not_found: xyz"}}).encode()
        self.assertEqual(model_gateway._classify_http_error(404, resp2)[0], "not_found")
