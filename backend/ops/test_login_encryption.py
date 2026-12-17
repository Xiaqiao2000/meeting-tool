import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import time
from unittest.mock import patch

from django.conf import settings
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from nacl.public import Box, PrivateKey, PublicKey

from .directory import InvalidDomainAccount
from .http import Problem
from .login_encryption import TTL, consume_challenge


def encrypted_body(client, username, password, **headers):
    client.get("/api/session", **headers)
    csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
    response = client.post("/api/login/challenge", {"username": username}, content_type="application/json",
                           HTTP_X_CSRFTOKEN=csrf, **headers)
    assert response.status_code == 200, response.status_code
    issued = response.json()
    sender = PrivateKey.generate()
    box = Box(sender, PublicKey(base64.b64decode(issued["public_key"])))
    return {
        "username": username, "challenge": issued["challenge"],
        "client_key": base64.b64encode(bytes(sender.public_key)).decode(),
        "encrypted_password": base64.b64encode(box.encrypt(password.encode())).decode(),
    }


def encrypted_login(client, username, password, path="/api/login", **headers):
    body = encrypted_body(client, username, password, **headers)
    return client.post(path, body, content_type="application/json",
                       HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value, **headers)


@override_settings(AUTHENTICATION_BACKENDS=["ops.authentication.DomainBackend"])
class EncryptedLoginTests(TestCase):
    def post(self, body, client=None):
        return (client or self.client).post("/api/login", body, content_type="application/json")

    @patch("ops.directory.authenticate", side_effect=InvalidDomainAccount)
    def test_password_preserved_and_failed_attempt_consumes_challenge(self, bind):
        password = " 测试🔒+% " * 12
        body = encrypted_body(self.client, "employee", password)
        self.assertEqual(self.post(body).status_code, 401)
        self.assertEqual(self.post(body).status_code, 400)
        bind.assert_called_once_with("employee", password)

    @patch("ops.directory.authenticate")
    def test_plaintext_tampering_expiry_and_binding(self, bind):
        body = encrypted_body(self.client, "employee", "test-only")
        for change in (
            {"username": "other"}, {"password": "test-only"}, {"client_key": "!" * 44},
            {"client_key": base64.b64encode(bytes(32)).decode()}, {"encrypted_password": "AQ=="},
            {"challenge": body["challenge"] + "0"},
        ):
            with self.subTest(change=list(change)):
                self.assertEqual(self.post({**body, **change}).status_code, 400)
        self.assertEqual(self.post({"username": "employee", "password": "test-only"}).status_code, 400)
        other = Client()
        other.get("/api/session")
        self.assertEqual(self.post(body, other).status_code, 400)
        with override_settings(SESSION_COOKIE_NAME="other_entry"):
            self.assertEqual(self.post(body).status_code, 400)
        with patch("django.core.signing.time.time", return_value=time() + TTL + 2):
            self.assertEqual(self.post(body).status_code, 400)
        bind.assert_not_called()


class ConcurrentChallengeTests(TransactionTestCase):
    def test_only_one_worker_can_consume_the_challenge(self):
        barrier = Barrier(2)

        def attempt():
            try:
                barrier.wait(timeout=5)
                consume_challenge("test-token")
                return True
            except Problem:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(attempt) for _ in range(2)]
            self.assertCountEqual([result.result(timeout=10) for result in attempts], [True, False])
