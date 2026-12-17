from django.test import TestCase

from .models import Audit, Person, Project, ProjectEvent, ProjectGroup


class ProjectEventTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.recorder = Person.objects.create_user(
            "event-recorder", first_name="记录成员"
        )
        cls.other = Person.objects.create_user("other")
        cls.reporter = Person.objects.create_user("event-reporter", role="member")
        cls.group, _ = ProjectGroup.objects.get_or_create(
            name="事件维护", defaults={"kind": "events"}
        )
        cls.project = Project.objects.create(
            name="事件台账", group=cls.group, reporter=cls.reporter
        )
        cls.project.followers.add(cls.recorder)
        cls.path = f"/api/projects/{cls.project.pk}/events"

    def test_members_can_create_and_read_but_cannot_change_anothers_record(self):
        self.assertEqual(self.client.get(self.path).status_code, 401)
        data = {"title": "巡检异常", "description": "巡检发现温度告警", "occurred_at": "2026-12-09T08:00:00+08:00"}
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.path, data, content_type="application/json").status_code, 403)
        self.client.force_login(self.recorder)
        created = self.client.post(self.path, data, content_type="application/json")
        self.assertEqual(created.status_code, 201)
        row = created.json()
        self.assertEqual(row["recorder"], self.recorder.username)
        self.assertEqual(row["detail_url"], "https://www.baidu.com/")
        project_url = f"/api/projects/{self.project.pk}"
        project = self.client.get(project_url).json()
        self.assertEqual(project["event_count"], 1)
        self.assertEqual(project["last_event_at"], row["updated_at"])
        self.assertEqual(project["last_occurred_at"], data["occurred_at"])
        self.assertEqual(project["stats"]["total"], 0)
        url = f"{self.path}/{row['id']}"
        for user in (self.other, self.reporter):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.path, {"q": "温度"}).json(), [row])
            self.assertEqual(self.client.get(self.path, {"mine": "1"}).json(), [])
            self.assertEqual(
                self.client.patch(
                    url, {"version": 1}, content_type="application/json"
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.delete(
                    url, {"version": 1}, content_type="application/json"
                ).status_code,
                403,
            )
        self.client.force_login(self.recorder)
        self.assertEqual(
            self.client.get(self.path, {"mine": "1", "q": "记录成员"}).json(), [row]
        )
        edited = self.client.patch(
            url, {"version": 1, "detail_url": ""}, content_type="application/json"
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()["detail_url"], "")
        self.assertEqual(
            self.client.delete(
                url, {"version": 1}, content_type="application/json"
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.delete(
                url, {"version": 2}, content_type="application/json"
            ).status_code,
            204,
        )
        self.assertEqual(self.client.get(self.path).json(), [])
        empty = self.client.get(project_url).json()
        self.assertEqual(empty["event_count"], 0)
        self.assertIsNone(empty["last_event_at"])
        self.assertTrue(
            Audit.objects.filter(
                object_type="ProjectEvent",
                action="delete",
                actor=self.recorder.username,
            ).exists()
        )

    def test_sre_updates_with_original_recorder_and_actual_audit_actor(self):
        sre = Person.objects.create_user("event-sre", role="sre")
        event = ProjectEvent.objects.create(
            project=self.project, recorder=self.recorder, title="运行跟踪", description="待确认"
        )
        self.client.force_login(sre)
        url = f"{self.path}/{event.pk}"
        self.assertEqual(self.client.patch(url, {"version": 1, "description": "尝试"}, content_type="application/json").status_code, 403)
        self.project.followers.add(sre)
        result = self.client.patch(
            url, {"version": 1, "description": "已确认"}, content_type="application/json"
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["recorder"], self.recorder.username)
        entry = Audit.objects.get(object_type="ProjectEvent", action="update")
        self.assertEqual((entry.actor, entry.before["description"], entry.after["description"]),
                         (sre.username, "待确认", "已确认"))
        self.assertEqual(self.client.delete(
            url, {"version": 2}, content_type="application/json"
        ).status_code, 204)

    def test_group_scope_and_invalid_fields(self):
        self.client.force_login(self.recorder)
        data = {"title": "维护窗口", "description": "记录执行时间"}
        for extra in (
            {"title": ""},
            {"description": ""},
            {"detail_url": "javascript:void(0)"},
            {"recorder": self.reporter.username},
        ):
            self.assertEqual(
                self.client.post(
                    self.path, {**data, "occurred_at": "2026-12-09T08:00:00+08:00", **extra}, content_type="application/json"
                ).status_code,
                400,
            )
        other = Project.objects.create(
            name="其他事件项目", group=self.group, reporter=self.reporter
        )
        event = ProjectEvent.objects.create(
            project=other, recorder=self.recorder, **data
        )
        self.assertEqual(self.client.get(f"{self.path}/{event.pk}").status_code, 404)
        self.project.group = None
        self.project.save(update_fields=["group"])
        self.assertEqual(
            self.client.post(
                self.path, data, content_type="application/json"
            ).status_code,
            404,
        )
