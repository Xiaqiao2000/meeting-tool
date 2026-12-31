from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone

from .incident_collector import store_incident
from .jira import refresh_gateway_statuses, refresh_statuses
from .models import (EventRemediation, Milestone, Person, Project, ProjectEvent, ProjectGroup,
                     RemediationDay, RemediationTask, Todo)


class EventRemediationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.owner = Person.objects.create(username="owner", first_name="事件负责人")
        cls.assignee = Person.objects.create(username="assignee")
        cls.reader = Person.objects.create(username="reader")
        group = ProjectGroup.objects.get(kind="events")
        cls.a, cls.b = (Project.objects.create(name=n, reporter=cls.reader, group=group, event_system_ids=["DEMO"])
                        for n in ("项目甲", "项目乙"))
        cls.now = timezone.now()
        cls.today = timezone.localdate()
        store_incident("DEMO", [cls.a.pk, cls.b.pk], "TEST-1",
                       {"reason": "旧故障", "occurred_at": cls.now - timedelta(days=20)})
        cls.ea = cls.a.events.get()
        cls.eb = cls.b.events.get()
        cls.pa, cls.pb = [f"/api/projects/{e.project_id}/events/{e.pk}/remediation" for e in (cls.ea, cls.eb)]

    def send(self, method, path, data, code=200):
        response = getattr(self.client, method)(path, data, content_type="application/json")
        self.assertEqual(response.status_code, code, response.content[:500])
        return response.json() if response.content else None

    def test_event_tasks_belong_to_plans_and_legacy_records_are_preserved(self):
        self.client.force_login(self.admin)
        standard = Project.objects.create(name="普通项目", reporter=self.owner)
        standard.followers.add(self.owner)
        self.a.followers.add(self.owner)
        self.send("post", "/api/milestones", {"project_id": self.a.pk, "title": "错误入口"}, 400)
        self.assertFalse(self.a.milestones.exists())
        current = self.send("post", "/api/milestones", {"project_id": standard.pk, "title": "上线"}, 201)
        data = {"title": "复核", "assignee": "owner"}
        self.send("post", "/api/todos", {**data, "milestone_id": current["id"]}, 201)
        legacy = Milestone.objects.create(project=self.a, title="历史里程碑")
        existing = Todo.objects.create(milestone=legacy, title="历史待办", assignee=self.owner)
        self.send("post", "/api/todos", {**data, "milestone_id": legacy.pk}, 400)
        self.send("patch", f"/api/todos/{existing.pk}", {"version": existing.version, "status": "done"})
        self.assertEqual(legacy.todos.count(), 1)
        self.send("post", self.pa+"/tasks", {**data, "plan": "short"}, 201)

    def test_legacy_event_milestone_tasks_stay_out_of_agendas_and_jira_status_polls(self):
        self.client.force_login(self.admin)
        legacy = Milestone.objects.create(project=self.a, title="历史里程碑")
        for gateway in (False, True):
            Todo.objects.create(milestone=legacy, title="旧待办", assignee=self.owner,
                                jira_key=f"OLD-{int(gateway)}", jira_gateway=gateway)
        sdk = Mock()
        with patch("ops.jira.issue_status") as query:
            refresh_gateway_statuses()
            refresh_statuses(sdk)
            query.assert_not_called()
            sdk.read.assert_not_called()
        dates = {"start_date": str(self.today), "end_date": str(self.today), "kind": "week"}
        response = self.client.get("/api/meetings/preview", dates)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["projects"], [])

    def test_shared_writes_followers_and_recollection(self):
        self.client.force_login(self.assignee)
        self.assertFalse(self.client.get(self.pa).json()["can_manage"])
        self.send("patch", self.pa, {"version": 0, "owner": "reader"}, 403)
        self.assertEqual(EventRemediation.objects.get().owner, self.reader)
        self.client.force_login(self.reader)
        self.send("patch", self.pa, {"version": 0, "owner": "owner"})
        self.client.force_login(self.owner)
        self.send("patch", self.pb, {"version": 1, "short_plan": "限流", "long_plan": "修复连接池", "recovered": True})
        self.send("patch", self.pa, {"version": 1, "long_plan": "旧修改"}, 409)
        task = self.send("post", self.pa + "/tasks", {"title": "补充压测", "plan": "long", "assignee": "assignee",
                                                      "due_date": (self.today-timedelta(days=1)).isoformat()}, 201)
        self.assertEqual(self.client.get(f"/api/projects/{self.b.pk}/remediations").json()[0]["overdue"], 1)
        self.client.force_login(self.assignee)
        url = f"{self.pb}/tasks/{task['id']}"
        self.send("patch", url, {"version": 1, "title": "越权", "done": True}, 403)
        self.send("delete", url, {"version": 1}, 403)
        self.send("patch", url, {"version": 1, "done": True})
        self.send("patch", url, {"version": 1, "done": False}, 409)
        store_incident("DEMO", [self.a.pk], "TEST-1", {"reason": "更新上游事实"})
        view = self.client.get(self.pa).json()
        self.assertEqual(view["event"]["title"], "更新上游事实")
        self.assertEqual([view[k] for k in ("owner", "short_plan", "long_plan")], ["owner", "限流", "修复连接池"])
        self.assertTrue(view["recovered"])
        self.assertIsNone(view["recovered_at"])
        self.assertTrue(view["tasks"][0]["done"])
        self.assertEqual([p["event_id"] for p in view["projects"]], [self.ea.pk, self.eb.pk])
        self.client.force_login(self.owner)
        self.send("delete", url, {"version": 2}, 204)
        self.assertFalse(self.client.get(self.pa).json()["tasks"])
        self.assertEqual(RemediationDay.objects.count(), 1)

    def test_later_project_sres_can_transfer_and_maintain_shared_event(self):
        creator = Person.objects.create(username="creator_sre", role="sre")
        colleague = Person.objects.create(username="follower_sre", role="sre")
        self.client.force_login(creator)
        new_project = self.send("post", "/api/projects", {
            "name": "新建事件项目", "group_id": self.a.group_id, "reporter": creator.username,
            "followers": [colleague.username], "event_system_ids": ["DEMO"],
        }, 201)
        pid = new_project["id"]
        store_incident("DEMO", [pid], "TEST-1", {"reason": "已采集"})
        record = ProjectEvent.objects.get(project_id=pid)
        url = f"/api/projects/{pid}/events/{record.pk}/remediation"
        self.assertTrue(self.client.get(url).json()["can_manage"])
        self.send("patch", url, {"version": 0, "owner": self.owner.username})
        self.client.force_login(colleague)
        self.send("patch", url, {"version": 1, "long_plan": "补齐容量告警", "recovered": True})
        task = self.send("post", url + "/tasks", {"plan": "long", "title": "补报警", "assignee": "assignee"}, 201)
        shared = self.client.get(self.pa).json()
        self.assertEqual(shared["long_plan"], "补齐容量告警")
        self.assertEqual(shared["tasks"][0]["id"], task["id"])
        self.assertFalse(shared["can_manage"])
        self.send("patch", self.pa, {"version": 2, "owner": colleague.username}, 403)
        self.send("delete", self.pa + f"/tasks/{task['id']}", {"version": 1}, 403)

    def test_first_link_reporter_survives_reporter_changes_transfer_and_later_links(self):
        # B is collected first even though A has the smaller project ID.
        self.b.reporter = self.owner
        self.b.save()
        fields = {"reason": "链路延迟"}
        store_incident("DEMO", [self.b.pk], "TEST-2", fields)
        case = EventRemediation.objects.get(incident__jira_key="TEST-2")
        self.assertEqual((case.owner, case.version), (self.owner, 0))
        self.b.reporter = self.reader
        self.b.save()
        store_incident("DEMO", [self.b.pk], "TEST-2", fields)
        case.refresh_from_db()
        self.assertEqual(case.owner, self.owner)
        self.assertFalse(case.activity_days.exists())
        event = self.b.events.get(incident=case.incident)
        self.client.force_login(self.owner)
        self.send("patch", f"/api/projects/{self.b.pk}/events/{event.pk}/remediation",
                  {"version": case.version, "owner": self.assignee.username})
        store_incident("DEMO", [self.a.pk], "TEST-2", fields)
        store_incident("DEMO", [self.a.pk, self.b.pk], "TEST-2", {"reason": "恢复"})
        case.refresh_from_db()
        self.assertEqual((case.owner, case.version), (self.assignee, 1))
        self.assertEqual(ProjectEvent.objects.filter(incident=case.incident).count(), 2)

    def test_manual_event_reporter_is_owner_and_recorder_keeps_pristine_delete(self):
        self.a.followers.add(self.assignee)
        self.client.force_login(self.assignee)
        url = f"/api/projects/{self.a.pk}/events"
        data = {"title": "登记故障", "description": "响应变慢", "occurred_at": self.now.isoformat()}
        record = self.send("post", url, data, 201)
        path = f"{url}/{record['id']}"
        self.assertEqual(record["recorder"], self.assignee.username)
        detail = self.client.get(path + "/remediation").json()
        self.assertEqual((detail["owner"], detail["version"], detail["can_manage"]), ("reader", 0, False))
        self.send("delete", path, {"version": record["version"]}, 204)

        record = self.send("post", url, data, 201)
        path = f"{url}/{record['id']}"
        self.client.force_login(self.reader)
        self.send("post", path + "/remediation/tasks",
                  {"title": "复核", "plan": "short", "assignee": "assignee"}, 201)
        self.client.force_login(self.assignee)
        self.send("delete", path, {"version": record["version"]}, 403)

    def test_project_sre_can_delete_manual_event_with_existing_remediation(self):
        colleague = Person.objects.create(username="project_sre", role="sre")
        self.a.followers.add(colleague)
        record = ProjectEvent.objects.create(project=self.a, recorder=self.owner, title="手工登记")
        EventRemediation.objects.create(manual_event=record, owner=self.owner, short_plan="原措施")
        self.client.force_login(colleague)
        self.send("delete", f"/api/projects/{self.a.pk}/events/{record.pk}", {"version": record.version}, 204)
        self.assertFalse(ProjectEvent.objects.filter(pk=record.pk).exists())

    def test_private_records_do_not_share_and_foreign_tasks_are_rejected(self):
        first, second = [ProjectEvent.objects.create(project=p, recorder=self.owner, title="同名故障", description="登记")
                         for p in (self.a, self.b)]
        one, two = [f"/api/projects/{e.project_id}/events/{e.pk}/remediation" for e in (first, second)]
        self.client.force_login(self.owner)
        task = self.send("post", one+"/tasks", {"plan": "short", "title": "切换备用", "assignee": "owner"}, 201)
        other = self.client.get(two).json()
        self.assertEqual((other["version"], other["tasks"], len(other["projects"])), (0, [], 1))
        self.send("patch", two+f"/tasks/{task['id']}", {"version": 1, "done": True}, 404)
        self.assertEqual(self.client.get(one.replace(f"projects/{self.a.pk}", f"projects/{self.b.pk}")).status_code, 404)
        self.client.force_login(self.admin)
        self.send("delete", one.removesuffix("/remediation"), {"version": 1}, 204)
        self.assertFalse(RemediationTask.objects.exists())
        self.assertTrue(ProjectEvent.objects.filter(pk=second.pk).exists())

    def test_period_filters_and_frozen_meeting(self):
        self.client.force_login(self.admin)
        start = self.today - timedelta(days=6)
        end = self.today
        params = {"start_date": str(start), "end_date": str(end), "kind": "week"}
        def preview():
            return self.client.get("/api/meetings/preview", params).json()["projects"]
        self.assertEqual(preview(), [])
        store_incident("DEMO", [self.a.pk], "TEST-1", {"reason": "采集刷新不算整改"})
        self.assertEqual(preview(), [])
        self.send("patch", self.pa, {"version": 0, "short_plan": "会前方案"})
        case = EventRemediation.objects.get()
        # A later edit must not erase evidence that a prior reporting period had progress.
        RemediationDay.objects.create(remediation=case, day=start-timedelta(days=2))
        earlier = {**params, "start_date": str(start-timedelta(days=4)), "end_date": str(start-timedelta(days=1))}
        self.assertEqual(self.client.get("/api/meetings/preview", earlier).json()["projects"][0]["meeting_events"][0]["reasons"],
                         ["本期整改进展"])
        task = self.send("post", self.pa+"/tasks", {"plan":"long", "title":"老待办", "assignee":"owner",
                                                    "due_date":str(start-timedelta(days=5))}, 201)
        rows = preview()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["meeting_events"][0]["reasons"], ["本期整改进展", "仍有逾期待办"])
        RemediationDay.objects.filter(remediation=case, day__gte=start).delete()
        self.assertEqual(preview()[0]["meeting_events"][0]["reasons"], ["仍有逾期待办"])
        new = ProjectEvent.objects.create(project=self.a, recorder=self.reader, occurred_at=self.now, title="本期新事件")
        ProjectEvent.objects.create(project=self.a, recorder=self.reader, occurred_at=self.now+timedelta(days=2), title="未来")
        agenda = preview()
        self.assertEqual([e["id"] for e in agenda[0]["meeting_events"]], [new.pk,self.ea.pk])
        self.assertEqual(agenda[0]["meeting_events"][0]["reasons"], ["本期发生"])
        self.client.force_login(self.reader)
        summary = self.send("post", f"/api/projects/{self.a.pk}/summaries", {**params, "progress": "项目甲专属"}, 201)
        meeting = self.send("post", "/api/meetings", {**params, "summary_ids":[summary["id"]], "attendees":["reader"]}, 201)
        a, b = meeting["projects"]
        self.assertEqual((a["report"]["progress"], b["report"]["progress"]), ("项目甲专属", ""))
        url = f"/api/meetings/{meeting['id']}"
        for op in ("lock", "start", "end"):
            meeting = self.send("post", url+"/"+op, {"version":meeting["version"]})
        frozen = meeting["projects"]
        self.client.force_login(self.admin)
        self.send("patch", self.pb, {"version":1,"short_plan":"会后方案"})
        self.send("patch", self.pb+f"/tasks/{task['id']}", {"version":1,"done":True})
        self.assertEqual(self.client.get(url).json()["projects"], frozen)
        self.assertIn("会前方案", str(self.client.get(url+"/minutes", {"edition":"km"}).content.decode()))
        self.assertNotIn("会后方案", str(self.client.get(url+"/minutes", {"edition":"km"}).content.decode()))
        minutes = self.client.get(url+"/minutes", {"edition":"execution"}).json()
        self.assertEqual(str(minutes["sections"]).count("老待办"), 1)

    def test_event_archive_status_and_meeting_autopull_exclusion(self):
        self.client.force_login(self.admin)
        start = self.today - timedelta(days=6)
        end = self.today
        params = {"start_date": str(start), "end_date": str(end), "kind": "week"}
        ev = ProjectEvent.objects.create(project=self.a, recorder=self.admin, occurred_at=self.now, title="可归档事件")
        path = f"/api/projects/{self.a.pk}/events/{ev.pk}/remediation"
        # Default status is active (进行中) and included in meeting preview
        detail = self.client.get(path).json()
        self.assertEqual(detail["event_status"], "active")
        self.assertIsNone(detail["archived_at"])
        preview_ids = [e["id"] for p in self.client.get("/api/meetings/preview", params).json()["projects"] for e in p.get("meeting_events", [])]
        self.assertIn(ev.pk, preview_ids)
        # Non-manager reader cannot archive
        self.client.force_login(self.reader)
        self.send("patch", path, {"version": detail["version"], "archived": True}, 403)
        # Manager can archive -> excluded from auto-pulled meetings, listed as archived
        self.client.force_login(self.admin)
        archived = self.send("patch", path, {"version": detail["version"], "archived": True})
        self.assertEqual(archived["event_status"], "archived")
        self.assertTrue(bool(archived["archived_at"]))
        listed = next(row for row in self.client.get(f"/api/projects/{self.a.pk}/remediations").json() if row["id"] == ev.pk)
        self.assertEqual(listed["event_status"], "archived")
        preview_ids_after = [e["id"] for p in self.client.get("/api/meetings/preview", params).json()["projects"] for e in p.get("meeting_events", [])]
        self.assertNotIn(ev.pk, preview_ids_after)
        # Unarchive restores active status and auto-pull visibility
        restored = self.send("patch", path, {"version": archived["version"], "archived": False})
        self.assertEqual(restored["event_status"], "active")
        self.assertIsNone(restored["archived_at"])
        preview_ids_restored = [e["id"] for p in self.client.get("/api/meetings/preview", params).json()["projects"] for e in p.get("meeting_events", [])]
        self.assertIn(ev.pk, preview_ids_restored)
