from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
from io import BytesIO
import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from . import assistant
from .models import (EventRemediation, Milestone, Person, Project, ProjectEvent, ProjectGroup,
                     RemediationTask, SummaryPushRule, Todo)
from .summary_push import deliver


class _FakeHttpResponse:
    def __init__(self, body, status=200):
        self.status = status
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if isinstance(body, (dict, list)) else body
        self._stream = BytesIO(raw)

    def read(self, size=-1):
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ReviewTests(TestCase):
    def setUp(self):
        self.member = Person.objects.create(username="engineer", role="sre")
        self.client.force_login(self.member)
        self.project = Project.objects.create(name="项目", reporter=self.member)
        ms = Milestone.objects.create(project=self.project, title="阶段")
        yesterday = timezone.localdate() - timedelta(days=1)
        self.overdue_todo = Todo.objects.create(milestone=ms, title="逾期", assignee=self.member, end_date=yesterday)
        group = ProjectGroup.objects.create(name="事件组", kind="events")
        self.event_project = Project.objects.create(name="已删项目", group=group, reporter=self.member)
        event = ProjectEvent.objects.create(project=self.event_project, title="事件", recorder=self.member)
        source = EventRemediation.objects.create(manual_event=event, owner=self.member)
        self.remediation_task = RemediationTask.objects.create(
            remediation=source, plan="short", title="已删整改", assignee=self.member, due_date=yesterday,
        )

    def submit(self, method, path, data, code):
        res = getattr(self.client, method)(
            "/api/" + path, data, content_type="application/json"
        )
        self.assertEqual(res.status_code, code, res.content[:350])
        return res.json() if res.content else None

    def test_milestone_bounds_and_project_shrink(self):
        project = self.project
        project.start_date = date(2026, 3, 1)
        project.end_date = date(2026, 3, 20)
        project.save()
        draft = {"title": "边界校验", "project_id": project.pk}
        self.submit("post", "milestones", {**draft, "end_date": "2026-02-28"}, 400)
        self.submit("post", "milestones", {**draft, "start_date": "2026-03-21"}, 400)
        created = self.submit("post", "milestones", {
            **draft, "start_date": "2026-03-01", "end_date": "2026-03-20",
        }, 201)
        self.submit("patch", f"milestones/{created['id']}", {
            "version": created["version"], "end_date": "2026-03-21",
        }, 400)
        self.submit("patch", f"projects/{project.pk}", {
            "version": project.version, "start_date": "2026-03-02",
        }, 400)
        project.refresh_from_db()
        self.assertEqual(project.start_date, date(2026, 3, 1))

    def _ask(self, payload):
        return self.client.post(
            "/api/assistant/ask",
            payload,
            content_type="application/json",
        )

    def test_deleted_event_and_config_absent_from_answers_and_model(self):
        self.client.force_login(self.member)
        self.event_project.deleted_at = timezone.now()
        self.event_project.save()
        marker = "https://query.invalid/fixture"
        self.overdue_todo.title = f"参数 {marker} api_key=sample-marker"
        self.overdue_todo.save()
        payload = {"question": "我有哪些逾期待办？"}
        with patch.dict(os.environ, {"OPS_INCIDENT_QUERY_URL": marker}), patch.object(assistant, "llm_config") as cfg:
            cfg.return_value = None
            answer = self._ask(payload).json()
            serialized = json.dumps(answer, ensure_ascii=False)
            for hidden in (self.event_project.name, self.remediation_task.title, marker, "sample-marker"):
                self.assertNotIn(hidden, serialized)
            cfg.return_value = {"url": "https://mock.invalid/chat", "api_key": "", "timeout": 1}
            with patch.object(assistant, "build_opener") as build, patch.object(assistant, "_probe_first_model", return_value="mock"):
                build.return_value.open.return_value = _FakeHttpResponse(
                    {"choices": [{"message": {"content": "结果 token=sample-marker"}}]}
                )
                result = self._ask({**payload, "history": [{"role": "user", "content": f"参数 {marker}"}]}).json()
                self.assertEqual(result["mode"], "llm")
                self.assertNotIn("sample-marker", result["answer"])
                sent = build.return_value.open.call_args.args[0].data.decode()
                for hidden in (self.event_project.name, self.remediation_task.title, marker, "sample-marker"):
                    self.assertNotIn(hidden, sent)


class ConcurrentPushTests(TransactionTestCase):
    def test_overlapping_rules_claim_each_person_once_per_day(self):
        person = Person.objects.create(username="daily", push_mobile="mock")
        project = Project.objects.create(name="多人并发", reporter=person)
        ms = Milestone.objects.create(project=project, title="进度")
        now = timezone.now()
        day = timezone.localdate(now)
        Todo.objects.create(milestone=ms, title="逾期待办", assignee=person, end_date=day - timedelta(days=1))
        rules = [SummaryPushRule.objects.create(
            name=f"规则{idx}", group_id="group", kind="overdue_todo", weekdays=list(range(1, 8)),
            time=time(0), next_run_at=now, message="提醒",
        ) for idx in range(2)]

        def dispatch(rule):
            try:
                return deliver(rule.pk, now=now).status
            finally:
                connections.close_all()

        with (patch.dict(os.environ, OPS_ROBOT_URL="https://robot.invalid/send"),
              patch("ops.summary_push.send_text", return_value=True) as transport,
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertCountEqual(pool.map(dispatch, rules), ["skipped", "sent"])
            self.assertEqual(transport.call_count, 1)
            repeat = deliver(rules[0].pk, now=now, request_key="manual:" + uuid4().hex, requested_version=1)
            self.assertEqual(repeat.status, "skipped")
            self.assertEqual(deliver(rules[0].pk, now=now + timedelta(days=1)).status, "sent")
            self.assertEqual(transport.call_count, 2)
