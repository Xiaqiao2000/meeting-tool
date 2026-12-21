"""Jira Server REST v2, adapted from the disk-fault tool's HttpJira."""

from config.loopback import LOOPBACK_V4, LOOPBACK_V6
import base64
import json
import os
import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class JiraError(Exception):
    def __init__(self, message, uncertain=False, *, reason="jira_error"):
        super().__init__(message)
        self.uncertain = uncertain
        self.reason = reason


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self):
        try:
            self.config = json.loads(Path(os.environ["OPS_JIRA_CONFIG"]).read_text())
            c = self.config
            if not all(isinstance(c[k], str) and c[k].strip() for k in ("baseUrl", "username", "password")):
                raise ValueError()
            parsed = urlsplit(c["baseUrl"])
            if (
                parsed.scheme != "http"
                or parsed.hostname not in ("localhost", LOOPBACK_V4, LOOPBACK_V6)
                or parsed.port == 0
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
                or not re.fullmatch(r"[A-Z][A-Z0-9_]*", c["projectKey"])
                or not re.fullmatch(r"[0-9]+", c["issueTypeId"])
            ):
                raise ValueError()
            self.root = c["baseUrl"].rstrip("/") + "/rest/api/2"
            self.auth = (
                "Basic "
                + base64.b64encode(
                    (c["username"] + ":" + c["password"]).encode()
                ).decode()
            )
            self.timeout = float(c.get("timeoutSeconds", 10))
            if not 0 < self.timeout <= 30:
                raise ValueError()
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            raise JiraError("请配置本机测试 Jira 连接", reason="configuration") from None
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, payload=None, expected=200):
        body = (
            json.dumps(payload, ensure_ascii=False).encode()
            if payload is not None
            else None
        )
        req = Request(
            self.root + path,
            data=body,
            method=method,
            headers={
                "Authorization": self.auth,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        writing = method != "GET"
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(2 * 1024 * 1024 + 1)
                if resp.status != expected or len(raw) > 2 * 1024 * 1024:
                    raise JiraError("Jira 返回了无法确认的响应", writing)
            return None if expected == 204 else json.loads(raw)
        except HTTPError as exc:
            exc.close()
            raise JiraError(
                f"Jira 请求未通过（HTTP {exc.code}）", writing and exc.code >= 500,
                reason=f"http_{exc.code}",
            ) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise JiraError("Jira 连接失败或返回格式无效", writing, reason="transport_or_response") from None

    def find(self, label):
        query = urlencode(
            {
                "jql": f'project = "{self.config["projectKey"]}" AND labels = "{label}"',
                "maxResults": 2,
                "fields": "key",
            }
        )
        result = self.request("GET", "/search?" + query)
        if result.get("total") == 0 and result.get("issues") == []:
            return None
        if result.get("total") != 1 or len(result.get("issues", [])) != 1:
            raise JiraError("关联标识查询结果不唯一，请核对", True)
        return result["issues"][0]["key"]

    def read(self, key, label):
        path = "/issue/" + quote(key, safe="")
        obj = self.request(
            "GET",
            path
            + "?fields=project,issuetype,labels,summary,description,assignee,status",
        )
        f = obj["fields"]
        if (
            obj["key"] != key
            or f["project"]["key"] != self.config["projectKey"]
            or f["issuetype"]["id"] != self.config["issueTypeId"]
            or label not in f["labels"]
        ):
            raise JiraError("Jira 关联信息已变化，请核对", True)
        return f

    def check_create_fields(self, account):
        c = self.config
        query = urlencode(
            {
                "projectKeys": c["projectKey"],
                "issuetypeIds": c["issueTypeId"],
                "expand": "projects.issuetypes.fields",
            }
        )
        meta = self.request("GET", "/issue/createmeta?" + query)
        matches = [
            item["fields"]
            for project in meta["projects"]
            if project["key"] == c["projectKey"]
            for item in project["issuetypes"]
            if item["id"] == c["issueTypeId"]
        ]
        supplied = {
            "project",
            "issuetype",
            "summary",
            "description",
            "assignee",
            "labels",
            "reporter",
        }
        if len(matches) != 1 or not {"summary", "assignee", "labels"}.issubset(
            matches[0]
        ):
            raise JiraError("测试 Jira 项目或类型缺少必要字段")
        if any(
            name not in supplied
            and field.get("required")
            and not field.get("hasDefaultValue")
            for name, field in matches[0].items()
        ):
            raise JiraError("测试 Jira 存在尚未映射的必填字段")
        query = urlencode(
            {"project": c["projectKey"], "username": account, "maxResults": 100}
        )
        users = self.request("GET", "/user/assignable/search?" + query)
        if not any(
            user.get("active") and user.get("name") == account for user in users
        ):
            raise JiraError("测试 Jira 找不到可分配的跟进人，请检查账号映射")
        return "reporter" in matches[0] and matches[0]["reporter"].get("required")

    def create(self, label, fields):
        f = {
            **fields,
            "project": {"key": self.config["projectKey"]},
            "issuetype": {"id": self.config["issueTypeId"]},
            "labels": [label],
        }
        if self.check_create_fields(fields["assignee"]["name"]):
            f["reporter"] = {"name": self.config["username"]}
        result = self.request("POST", "/issue", {"fields": f}, 201)
        key = result.get("key") if isinstance(result, dict) else None
        if not isinstance(key, str) or not re.fullmatch(
            re.escape(self.config["projectKey"]) + r"-[0-9]+", key
        ):
            raise JiraError("无法确认 Jira 创建结果", True)
        return key

    def transition(self, key, remote, done):
        target = "done" if done else "new"
        if remote["status"]["statusCategory"]["key"] == target:
            return
        path = "/issue/" + quote(key, safe="") + "/transitions"
        choices = self.request("GET", path)["transitions"]
        candidates = [
            x["id"] for x in choices if x["to"]["statusCategory"]["key"] == target
        ]
        configured = self.config.get(
            "completeTransition" if done else "reopenTransition"
        )
        if configured:
            candidates = [i for i in candidates if i == str(configured)]
        if len(candidates) != 1:
            raise JiraError("无法唯一确定 Jira 状态转换，请核对测试工作流")
        self.request("POST", path, {"transition": {"id": candidates[0]}}, 204)


def business_fields(remote):
    return {
        "summary": remote["summary"],
        "description": remote.get("description") or "",
        "assignee": {"name": (remote.get("assignee") or {}).get("name")},
    }
