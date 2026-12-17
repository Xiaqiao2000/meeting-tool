import os
import sys
from pathlib import Path
from runpy import run_module
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase

import config as config_package
from config.admin_networks import parse_admin_networks
from config.mount_path import normalize_base_path
from config.site_origin import intranet_site_address
from . import model_gateway
from .http import Problem


class PublicSettingsTests(SimpleTestCase):
    def setUp(self):
        dist = Path(self.enterContext(TemporaryDirectory()))
        (dist / "assets").mkdir()
        (dist / "assets/index-Abc12345.js").write_bytes(b"// OPS")
        (dist / "index.html").write_text(
            '<html><head><script src="./assets/index-Abc12345.js"></script></head><body>OPS</body></html>',
            encoding="utf-8",
        )
        self.enterContext(patch.dict(os.environ, {
            "OPS_FRONTEND_DIST": str(dist), "OPS_PUBLIC_EXISTING_ACCOUNTS": "true",
        }))
        os.environ["OPS_PUBLIC_ORIGIN"] = "https://meetings.example.test"
        os.environ.pop("OPS_BASE_PATH", None)
        os.environ.pop("OPS_ALLOW_INTRANET_HTTP", None)

    def test_requires_origin_and_accepts_configured_https_origin(self):
        with patch.dict(os.environ):
            del os.environ["OPS_PUBLIC_ORIGIN"]
            with self.assertRaisesRegex(KeyError, "OPS_PUBLIC_ORIGIN"):
                run_module("config.public_settings")
        config = run_module("config.public_settings")
        self.assertEqual(config["ALLOWED_HOSTS"], ["meetings.example.test"])
        self.assertEqual(config["CSRF_TRUSTED_ORIGINS"], ["https://meetings.example.test"])
        os.environ["OPS_PUBLIC_ORIGIN"] = "https://ops.example.internal:8443"
        config = run_module("config.public_settings")
        self.assertEqual(config["ALLOWED_HOSTS"], ["ops.example.internal"])
        self.assertEqual(config["CSRF_TRUSTED_ORIGINS"], ["https://ops.example.internal:8443"])
        self.assertTrue(config["SESSION_COOKIE_SECURE"])
        self.assertTrue(config["SECURE_SSL_REDIRECT"])

    def test_rejects_non_https_and_invalid_site_configurations(self):
        for value in ("http://ops.test", "https://*.ops.test", "https://.ops.test", "https://ops.test/path",
                      "https://ops.test:8443?x=1", "https://ops.test:99999", "https://ops.test:0"):
            with self.subTest(value=value), patch.dict(os.environ, OPS_PUBLIC_ORIGIN=value):
                with self.assertRaisesMessage(ImproperlyConfigured, "OPS_PUBLIC_ORIGIN"):
                    run_module("config.public_settings")

    def test_field_site_accepts_only_configured_http_origin(self):
        env = dict(OPS_PUBLIC_ORIGIN="http://10.2.4.6:80", OPS_BASE_PATH="/ops-meetings/",
                   OPS_ALLOW_INTRANET_HTTP="true")
        self.assertEqual(intranet_site_address(env), ("http://10.2.4.6", "/ops-meetings"))
        for origin in ("", "https://10.2.4.6", "http://10.2.4.6/ops-meetings/"):
            with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, "OPS_PUBLIC_ORIGIN"):
                intranet_site_address({**env, "OPS_PUBLIC_ORIGIN": origin})
        with self.assertRaisesRegex(ValueError, "OPS_ALLOW_INTRANET_HTTP"):
            intranet_site_address({**env, "OPS_ALLOW_INTRANET_HTTP": "false"})

    def test_normalizes_base_path_and_rejects_invalid_configuration(self):
        for value, expected in (("", ""), ("/", ""), ("ops-meetings", "/ops-meetings"),
                                ("/a/B_2/", "/a/B_2"), ("a/B_2", "/a/B_2")):
            with self.subTest(value=value):
                self.assertEqual(normalize_base_path(value), expected)
        for value in ("//", "//a", "/a//", "/a//b", ".", "../a", "/../", "/a.b", "https://a",
                      "/%2e", "a?b", "a#c", "a;b", "a:b", "表", " a", "a\n", 'a"b', "a\\b"):
            with self.subTest(value=value), patch.dict(os.environ, OPS_BASE_PATH=value):
                with self.assertRaisesMessage(ImproperlyConfigured, "OPS_BASE_PATH"):
                    run_module("config.public_settings")

    def site_settings(self, module):
        # Both "from . import public_settings" and direct imports must see
        # this scenario's settings, independently of previous service roles.
        with patch.dict(sys.modules), patch.dict(vars(config_package)):
            sys.modules.pop("config.public_settings", None)
            vars(config_package).pop("public_settings", None)
            config = run_module(module)
        keys = (
            "ROOT_URLCONF", "MIDDLEWARE", "ALLOWED_HOSTS", "AUTHENTICATION_BACKENDS", "OPS_AUTH_MODE",
            "OPS_BASE_PATH", "FORCE_SCRIPT_NAME", "FRONTEND_DIST", "STATIC_ROOT", "STATIC_URL",
            "WHITENOISE_USE_FINDERS", "WHITENOISE_AUTOREFRESH", "WHITENOISE_IMMUTABLE_FILE_TEST",
            "SECURE_HSTS_SECONDS", "SECURE_SSL_REDIRECT", "CSRF_COOKIE_NAME", "CSRF_COOKIE_PATH",
            "CSRF_COOKIE_SECURE", "SESSION_COOKIE_NAME", "SESSION_COOKIE_PATH", "SESSION_COOKIE_SECURE",
            "CSRF_TRUSTED_ORIGINS", "PUBLIC_ORIGIN", "PUBLIC_HTTPS", "OPS_ADMIN_NETWORKS",
        )
        return self.settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
                             **{key: config[key] for key in keys if key in config})

    def check_responses(self, *, prefix, host, session_name, csrf_name, secure, hsts):
        client = Client()
        params = {"HTTP_HOST": host, "secure": secure}
        html = client.get("/projects/42/timeline", **params)
        self.assertContains(html, f'<head><base href="{prefix}/"><script')
        self.assertEqual(html["CDN-Cache-Control"], "no-store")
        self.assertEqual(html.get("Strict-Transport-Security"), hsts)
        asset = client.get("/assets/index-Abc12345.js", **params)
        self.assertEqual(asset.status_code, 200)
        self.assertEqual(b"".join(asset.streaming_content), b"// OPS")
        self.assertIn("immutable", asset["Cache-Control"])

        session = client.get("/api/session", **params)
        self.assertEqual(session.status_code, 200)
        self.assertIsNone(session.json()["user"])
        self.assertEqual(set(session.cookies), {csrf_name})
        self.assertEqual(session.cookies[csrf_name]["path"], prefix + "/")
        self.assertEqual(bool(session.cookies[csrf_name]["secure"]), secure)

        request = RequestFactory().get("/api/login", **params)
        middleware = SessionMiddleware(lambda request: HttpResponse())
        middleware.process_request(request)
        request.session["user"] = "fixture"
        saved = middleware.process_response(request, HttpResponse())
        self.assertEqual(set(saved.cookies), {session_name})
        self.assertEqual(saved.cookies[session_name]["path"], prefix + "/")
        self.assertEqual(bool(saved.cookies[session_name]["secure"]), secure)

    def test_shared_site_uses_configured_base_and_scoped_cookies(self):
        os.environ["OPS_BASE_PATH"] = "tools/ops-meetings/"
        with self.site_settings("config.public_settings"):
            host = "meetings.example.test"
            self.check_responses(prefix="/tools/ops-meetings", host=host, session_name="omt_sessionid",
                                 csrf_name="omt_csrftoken", secure=True, hsts=None)
            client = Client(HTTP_HOST=host, HTTP_X_FORWARDED_PREFIX="/other-site")
            self.assertContains(client.get("/meetings/1", secure=True), '<head><base href="/tools/ops-meetings/">')
            self.assertEqual(client.get("/meetings/1?view=summary")["Location"],
                             "https://meetings.example.test/tools/ops-meetings/meetings/1?view=summary")

    def test_root_site_preserves_cookies_and_hsts(self):
        with self.site_settings("config.public_settings"):
            self.check_responses(prefix="", host="meetings.example.test", session_name="sessionid",
                                 csrf_name="csrftoken", secure=True, hsts="max-age=31536000")

    def test_intranet_http_accepts_same_origin_csrf_and_scopes_cookies(self):
        os.environ.update(OPS_PUBLIC_ORIGIN="http://10.2.4.6:80", OPS_BASE_PATH="/ops-meetings",
                          OPS_ALLOW_INTRANET_HTTP="true")
        with self.site_settings("config.public_settings"):
            self.check_responses(prefix="/ops-meetings", host="10.2.4.6", session_name="omt_sessionid",
                                 csrf_name="omt_csrftoken", secure=False, hsts=None)
            client = Client(enforce_csrf_checks=True, HTTP_HOST="10.2.4.6")
            client.get("/api/session")
            params = {"content_type": "application/json", "HTTP_X_CSRFTOKEN": client.cookies["omt_csrftoken"].value}
            self.assertEqual(client.post("/api/login", {}, HTTP_ORIGIN="http://10.2.4.6", **params).status_code, 400)
            self.assertEqual(client.post("/api/login", {}, HTTP_ORIGIN="http://other.test", **params).status_code, 403)

    @patch("config.settings.OPS_AUTH_MODE", "ad")
    def test_intranet_model_addresses_across_web_admin_and_worker(self):
        os.environ.update(OPS_PUBLIC_ORIGIN="http://meetings.example", OPS_ALLOW_INTRANET_HTTP="true",
                          OPS_PUBLIC_EXISTING_ACCOUNTS="false", OPS_ADMIN_NETWORKS="192.0.2.0/24")
        urls = ("http://30.1.2.3:8080/v1", "http://[2001:4860::1]/public/v1/chat/completions")
        for module in ("config.intranet_settings", "config.management_settings", "config.office_admin_settings",
                       "config.public_settings"):
            with self.subTest(module=module), self.site_settings(module):
                for url in urls:
                    self.assertEqual(model_gateway.validate_address(url), url)
        os.environ["OPS_PUBLIC_ORIGIN"] = "https://meetings.example"
        for module in ("config.intranet_settings", "config.management_settings", "config.public_settings"):
            with self.subTest(module=module, scheme="https"), self.site_settings(module):
                for url in urls:
                    self.assertEqual(model_gateway.validate_address(url), url)
        for setting in (None, "false"):
            if setting is None:
                os.environ.pop("OPS_ALLOW_INTRANET_HTTP", None)
            else:
                os.environ["OPS_ALLOW_INTRANET_HTTP"] = setting
            with self.subTest(setting=setting), self.site_settings("config.public_settings"):
                for url in urls:
                    self.assertEqual(model_gateway.validate_address(url), url)
                with self.assertRaises(Problem):
                    model_gateway.validate_address("http://169.254.169.254")
            with patch.dict(os.environ, OPS_PUBLIC_ORIGIN="http://meetings.example"), \
                    self.assertRaises(ImproperlyConfigured), self.site_settings("config.public_settings"):
                self.fail("HTTP 站点入口须继续执行原部署校验")

    def test_management_ignores_public_mount_and_uses_loopback_cookies(self):
        os.environ["OPS_BASE_PATH"] = "/ops-meetings"
        with self.site_settings("config.management_settings"):
            self.check_responses(prefix="", host="localhost", session_name="ops_management_session",
                                 csrf_name="csrftoken", secure=False, hsts=None)

    def test_office_admin_network_config(self):
        networks = parse_admin_networks("192.0.2.7, 198.51.100.0/24, 2001:db8::/64, ::1")
        self.assertEqual([str(n) for n in networks], [
            "192.0.2.7/32", "198.51.100.0/24", "2001:db8::/64", "::1/128"
        ])
        for value in ("", "0.0.0.0/0", "::/0", "192.0.2.7/24", "2001:db8::7/64", "ops.test",
                      "192.0.2.7,", "192.0.2.0/255.255.255.0", "fe80::1%en0", "192.0.2.7\n"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "OPS_ADMIN_NETWORKS"):
                parse_admin_networks(value)
        os.environ.update(OPS_PUBLIC_ORIGIN="http://10.2.4.6", OPS_BASE_PATH="/ops-meetings",
                          OPS_ALLOW_INTRANET_HTTP="true", OPS_ADMIN_NETWORKS="")
        with self.assertRaisesMessage(ImproperlyConfigured, "OPS_ADMIN_NETWORKS"):
            with self.site_settings("config.office_admin_settings"):
                pass

    def test_office_admin_site_checks_source_and_serves_scoped_csrf(self):
        os.environ.update(OPS_PUBLIC_ORIGIN="http://10.2.4.6:8080", OPS_BASE_PATH="/ops-meetings",
                          OPS_ALLOW_INTRANET_HTTP="true", OPS_ADMIN_NETWORKS="192.0.2.0/24,2001:db8::/64")
        with self.site_settings("config.office_admin_settings"):
            params = dict(HTTP_HOST="10.2.4.6:8080", HTTP_X_OMT_ADMIN_CLIENT="192.0.2.7")
            client = Client(enforce_csrf_checks=True, **params)
            session = client.get("/api/session")
            self.assertEqual(session.json(), {"auth_mode": "local", "user": None})
            self.assertEqual(session.cookies["omt_csrftoken"]["path"], "/meeting-tool-admin/")
            self.assertContains(client.get("/login"), '<base href="/meeting-tool-admin/">')
            self.assertEqual(client.get("/api/session", HTTP_X_OMT_ADMIN_CLIENT="2001:db8::7",
                                        HTTP_X_FORWARDED_FOR="198.51.100.7").status_code, 200)
            for change in ({"HTTP_HOST": "10.2.4.6"}, {"REMOTE_ADDR": "192.0.2.7"}, {"secure": True},
                           {"HTTP_X_OMT_ADMIN_CLIENT": ""}, {"HTTP_X_OMT_ADMIN_CLIENT": "198.51.100.7"},
                           {"HTTP_X_OMT_ADMIN_CLIENT": "192.0.2.7, 192.0.2.8"}):
                with self.subTest(change=change):
                    self.assertEqual(client.get("/api/session", **change).status_code, 403)
            csrf = {"content_type": "application/json", "HTTP_X_CSRFTOKEN": session.cookies["omt_csrftoken"].value}
            self.assertEqual(client.post("/api/login", {}, HTTP_ORIGIN="http://10.2.4.6:8080", **csrf).status_code,
                             400)  # Reached the normal username validator.
            self.assertEqual(client.post("/api/login", {}, **csrf).status_code, 403)
            self.assertEqual(client.post("/api/login", {}, HTTP_ORIGIN="http://other.test", **csrf).status_code, 403)
