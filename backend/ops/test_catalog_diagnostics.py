"""Exercise CMDB diagnostics without a live gateway or a shared cache."""

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.test import SimpleTestCase

from . import system_catalog as catalog
from .http import Problem


class CatalogDiagnosticsTests(SimpleTestCase):
    url = "https://example.invalid/catalog?source=private"

    def setUp(self):
        self.enterContext(patch.object(catalog, "_last_warning", {}))
        self.log = self.enterContext(patch.object(catalog, "event"))
        self.cache = self.enterContext(patch.object(catalog, "cache"))
        self.cache.get.return_value = None
        opener = self.enterContext(patch.object(catalog, "build_opener")).return_value
        self.open = opener.open
        self.read = self.open.return_value.__enter__.return_value.read

    def assert_failure(self, url=None):
        with self.assertRaises(Problem) as caught:
            catalog.load_directory("directory", url or self.url)
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(str(caught.exception), "读取 CMDB 投产系统清单失败")
        self.cache.set.assert_not_called()

    def assert_warning(self, reason, **fields):
        self.log.assert_called_once_with("web", "cmdb.systems_failed", "WARNING", reason=reason, **fields)

    def test_223_systems_fit_the_first_page_and_success_is_cached(self):
        rows = [{"systemId": f"SYS{i:03}", "systemName": f"系统{i}"} for i in range(223)]
        self.read.return_value = json.dumps({"code": "0000", "data": rows}).encode()
        self.assertEqual(catalog.load_directory("directory", self.url), rows)
        self.open.assert_called_once()
        request = self.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {
            "configData": "system_list", "page": 1, "pageSize": 500,
            "filter": "system_production_status = 投产", "fields": ["systemId", "systemName"],
        })
        self.cache.set.assert_called_once_with("directory", rows, 300)
        self.log.assert_not_called()

    def test_safe_business_code_only_and_no_failure_cache(self):
        for code in ("0001", "1", "123456", "1234567", "１２", "10\n", "private", ""):
            with self.subTest(code=code):
                catalog._last_warning.clear()
                self.log.reset_mock()
                self.read.return_value = json.dumps({"code": code, "msg": "private", "data": []}).encode()
                self.assert_failure()
                fields = {"business_code": code} if code in ("0001", "1", "123456") else {}
                self.assert_warning("business_error", **fields)
        self.read.return_value = b'{"code": "0000", "data": []}'
        self.assertEqual(catalog.load_directory("directory", self.url), [])
        self.cache.set.assert_called_once_with("directory", [], 300)

    def test_different_protocol_failures_are_distinguishable(self):
        for reason, raw in (
            ("invalid_json", b"private"),
            ("response_schema", b"[]"),
            ("invalid_code", b'{"code": 0, "data": []}'),
            ("legacy_envelope", b'{"retCode": 200, "retData": []}'),
            ("mixed_envelope", b'{"code": "0000", "data": [], "retCode": 200}'),
            ("invalid_data", b'{"code": "0000", "data": {}}'),
            ("invalid_rows", b'{"code": "0000", "data": [{"systemName":"private"}]}'),
            ("response_size", b"x" * (2 * 1024 * 1024 + 1)),
        ):
            with self.subTest(reason=reason):
                self.log.reset_mock()
                self.read.return_value = raw
                self.assert_failure()
                self.assert_warning(reason)

    def test_repeated_full_page_is_not_cached(self):
        rows = [{"systemId": "SYS", "systemName": "示例"}] * 500
        self.read.return_value = json.dumps({"code": "0000", "data": rows}).encode()
        self.assert_failure()
        self.assertEqual(self.open.call_count, 2)
        self.assert_warning("repeated_page")

    def test_configuration_and_transport_details_stay_private(self):
        self.assert_failure("invalid://private")
        self.open.assert_not_called()
        self.assert_warning("configuration")
        body = BytesIO(b"private")
        for error, reason, fields in (
            (HTTPError(self.url, 403, "private", {}, body), "http", {"http_status": 403}),
            (URLError(TimeoutError("private")), "timeout", {}),
            (OSError("private"), "transport", {}),
        ):
            with self.subTest(reason=reason):
                self.log.reset_mock()
                self.open.side_effect = error
                self.assert_failure()
                self.assert_warning(reason, **fields)
        self.assertTrue(body.closed)

    def test_warning_throttle_never_blocks_an_actual_retry(self):
        self.open.side_effect = TimeoutError("private")
        for now, expected in ((0, 1), (59, 1), (60, 2)):
            with patch.object(catalog, "monotonic", return_value=now):
                self.assert_failure()
            self.assertEqual(self.log.call_count, expected)
        self.assertEqual(self.open.call_count, 3)
