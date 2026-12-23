from datetime import date, datetime, timedelta
from io import BytesIO
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import load_workbook

from .models import (
    Audit, Conclusion, ConclusionLink, CopiedReport, EventRemediation, Incident, Meeting, MeetingDeletion,
    Milestone, Person, Project, ProjectEvent, ProjectGroup, RemediationTask, Report, Todo, WorkHistory,
)


def at(value):
    return patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime.fromisoformat(value)))


class WorkItemsTests(TestCase):
    today = date(2026, 1, 10)

    @classmethod
    def setUpTestData(cls):
        cls.me = Person.objects.create(username="owner", role="sre", first_name="甲")
        cls.peer = Person.objects.create(username="peer", first_name="乙")
        cls.none = Person.objects.create(username="other", role="sre")
        cls.group = ProjectGroup.objects.create(name="纠正预防", kind="events")
        with at("2025-12-20"):
            cls.p = Project.objects.create(name="主项目", reporter=cls.me, end_date=date(2025, 12, 31))
            cls.p.followers.add(cls.peer)
            cls.m = Milestone.objects.create(project=cls.p, title="交付", end_date=date(2025, 12, 31))
            cls.stale = Project.objects.create(name="闲置项目", reporter=cls.peer)
            cls.stale.followers.add(cls.me)
            cls.empty = Milestone.objects.create(project=cls.stale, title="未拆分")
            cls.event_a = Project.objects.create(name="故障甲", reporter=cls.peer, group=cls.group)
            cls.event_b = Project.objects.create(name="故障乙", reporter=cls.me, group=cls.group)
            cls.own_task = Todo.objects.create(pk=101, title="当期执行", milestone=cls.m, assignee=cls.me,
                                               end_date=cls.today, priority="high")
            cls.other_task = Todo.objects.create(title="返工", milestone=cls.m, assignee=cls.peer,
                                                 end_date=cls.today - timedelta(days=9), block_reason="缺资料")
        with at("2026-01-01"):
            cls.incident = Incident.objects.create(reason="重复故障", occurred_at=timezone.now(), jira_key="LOCAL-1")
            for project in (cls.event_a, cls.event_b):
                ProjectEvent.objects.create(project=project, incident=cls.incident,
                                            title="故障原文", occurred_at=timezone.now())
            cls.case = EventRemediation.objects.create(incident=cls.incident, owner=cls.peer)
            cls.short = RemediationTask.objects.create(pk=101, title="短期检查", plan="short", remediation=cls.case,
                                                       assignee=cls.me, due_date=cls.today + timedelta(days=3))
            cls.long = RemediationTask.objects.create(title="长期检查", plan="long", remediation=cls.case,
                                                      assignee=cls.me, due_date=cls.today - timedelta(days=1))
        with at("2026-01-10"):
            cls.archived = Project.objects.create(name="暂停", reporter=cls.me, status="paused")
            point = Milestone.objects.create(project=cls.archived, title="历史节点")
            Todo.objects.create(title="历史工作", milestone=point, assignee=cls.me)
            cls.deleted = Project.objects.create(name="已删除", reporter=cls.me, deleted_at=timezone.now())
            point = Milestone.objects.create(project=cls.deleted, title="无效节点")
            Todo.objects.create(title="无效工作", milestone=point, assignee=cls.me)

    def setUp(self):
        self.client.force_login(self.me)
        clock = at("2026-01-10T12:00:00")
        clock.start()
        self.addCleanup(clock.stop)

    def get(self, path="/api/work-items", **params):
        result = self.client.get(path, params)
        self.assertEqual(result.status_code, 200, result.content[:200])
        return result.json()

    def disable_peer(self, *tasks):
        rows = [{"id": task.pk, "version": task.version, "assignee": self.none.username} for task in tasks]
        return self.client.patch("/api/people/peer", {"active": False, "transfers": rows},
                                 content_type="application/json")

    def test_atomic_disable_rechecks_remediation_and_exact_versions(self):
        task = self.other_task
        self.assertFalse(self.get("/api/people/peer")["pending_remediation"])
        RemediationTask.objects.filter(pk=self.short.pk).update(assignee=self.peer)
        self.assertTrue(self.get("/api/people/peer")["pending_remediation"])
        self.assertEqual(self.disable_peer(task).status_code, 409)
        RemediationTask.objects.filter(pk=self.short.pk).update(done=True)
        self.assertEqual(self.disable_peer().status_code, 409)
        self.assertEqual(self.disable_peer(task, task).status_code, 400)
        task.version += 1
        self.assertEqual(self.disable_peer(task).status_code, 409)
        task.refresh_from_db()
        self.assertEqual(task.assignee, self.peer)
        self.assertFalse(self.p.followers.filter(pk=self.none.pk).exists())
        self.assertEqual(self.disable_peer(task).status_code, 200)
        self.peer.refresh_from_db()
        task.refresh_from_db()
        self.assertFalse(self.peer.is_active)
        self.assertEqual(task.assignee, self.none)
        self.assertTrue(self.p.followers.filter(pk=self.none.pk).exists())

    def test_disable_rolls_back_first_project_when_second_is_forbidden(self):
        project = Project.objects.create(name="未参与的项目", reporter=self.peer)
        point = Milestone.objects.create(project=project, title="节点")
        other = Todo.objects.create(milestone=point, title="第二条", assignee=self.peer)
        count = Audit.objects.count()
        self.assertEqual(self.disable_peer(self.other_task, other).status_code, 403)
        self.other_task.refresh_from_db()
        self.peer.refresh_from_db()
        self.assertTrue(self.peer.is_active)
        self.assertEqual(self.other_task.assignee, self.peer)
        self.assertFalse(self.p.followers.filter(pk=self.none.pk).exists())
        self.assertEqual(Audit.objects.count(), count)

    def workbench(self):
        board = self.get("/api/workbench")
        self.assertEqual(board["today"], "2026-01-10")
        self.assertEqual([g["key"] for g in board["groups"]], ["mine", "today", "risks"])
        self.assertEqual([len(g["items"]) for g in board["groups"]], [5, 5, 5])
        result = {}
        for group in board["groups"]:
            for card in group["items"]:
                self.assertEqual(card["count"], len(card["rows"]))
                self.assertEqual(len(set(r["id"] for r in card["rows"])), card["count"])
                self.assertTrue(all(r["route"].startswith("/") for r in card["rows"]))
                result[card["key"]] = card["rows"]
        return result

    def test_scopes_permissions_deduplication_and_archive(self):
        mine = self.get()
        self.assertEqual(len(mine), 3)
        self.assertEqual({r["item_kind"] for r in mine}, {"todo", "short_remediation", "long_remediation"})
        self.assertEqual(len([r for r in mine if r["id"] == 101]), 2)
        short = self.get(kind="short_remediation")[0]
        self.assertCountEqual(short["project_ids"], [self.event_a.pk, self.event_b.pk])
        self.assertEqual(short["project_id"], self.event_b.pk)
        self.assertTrue(short["can_toggle"] and short["can_edit"])
        self.assertTrue(short["created_at"])
        scoped = self.get(project_id=self.event_a.pk)
        self.assertEqual(len(scoped), 2)
        self.assertFalse(scoped[0]["can_edit"])
        self.assertTrue(scoped[0]["can_toggle"])
        self.assertEqual([r["title"] for r in self.get(archived=1)], ["历史工作"])
        self.assertEqual(len(self.get(scope="all")), 4)
        self.assertEqual(len(self.get(scope="team")), 4)
        self.assertEqual([r["assignee"] for r in self.get(scope="team", others_only=1)], ["peer"])
        self.client.force_login(self.none)
        self.assertEqual(self.get(scope="team"), [])
        self.assertFalse(any(r["can_toggle"] or r["can_create_jira"] for r in self.get(scope="all")))
        self.event_a.status = "completed"
        self.event_a.save()
        self.assertEqual(len(self.get(scope="all")), 4)
        self.event_b.deleted_at = timezone.now()
        self.event_b.save()
        self.assertEqual(len(self.get(scope="all")), 2)
        self.assertEqual(len(self.get(scope="all", archived=1)), 3)

    def test_searches_work_notes_in_list_and_export(self):
        from .models import WORK_FIELDS
        notes = {key: "唯一检索词" + key for key in WORK_FIELDS}
        Todo.objects.filter(pk=self.own_task.pk).update(work_notes=notes)
        for term in notes.values():
            self.assertEqual([r["title"] for r in self.get(q=term)], [self.own_task.title])
            response = self.client.get("/api/work-items/export", {"q": term})
            book = load_workbook(BytesIO(response.content), read_only=True)
            self.assertEqual([r[3] for r in list(book.active.values)[1:]], [self.own_task.title])
            book.close()

    def test_period_matches_inverted_historical_remediation_schedule(self):
        from .models import RemediationJira
        RemediationJira.objects.create(task=self.long, state="synced", jira_gateway=True, jira_key="OPS-44",
                                       payload={"start_date": "2026-01-13", "end_date": "2026-01-18"})
        rows = self.get(kind="long_remediation", date_by="period", date_from="2026-01-10", date_to="2026-01-10")
        self.assertEqual([row["id"] for row in rows], [self.long.id])
        self.assertEqual(self.get(kind="long_remediation", date_by="period",
                                  date_from="2026-01-14", date_to="2026-01-15"), [])

    def test_project_list_counts_only_actionable_task_kind_for_event_projects(self):
        point = Milestone.objects.create(project=self.event_a, title="历史普通里程碑")
        Todo.objects.create(milestone=point, title="旧的已完成工作", status="done", assignee=self.me, end_date=self.today)
        counts = self.get("/api/work-items/project-counts", date_by="due",
                          date_from=self.today.isoformat(), date_to=self.today.isoformat())
        self.assertNotIn(self.event_a.pk, [row["project_id"] for row in counts])

    def test_filters_and_export_match(self):
        self.assertEqual(len(self.get(filter="today")), 1)
        self.assertEqual(len(self.get(filter="due_soon")), 2)
        self.assertEqual(len(self.get(filter="blocked", scope="team")), 1)
        self.assertEqual(len(self.get(filter="overdue", scope="team")), 2)
        self.assertEqual(len(self.get(scope="team", priority="high")), 1)
        self.assertEqual(len(self.get(q="交付")), 1)
        self.assertEqual(len(self.get(q="检查")), 2)
        self.assertEqual(len(self.get(q="故障原文")), 2)
        for filters in ({"scope": "team", "others_only": 1}, {"filter": "due_soon"},
                        {"archived": 1}, {"kind": "short_remediation", "assignee": "owner"}):
            export = self.client.get("/api/work-items/export", filters)
            self.assertEqual(export.status_code, 200)
            book = load_workbook(BytesIO(export.content), read_only=True)
            self.assertEqual([r[3] for r in list(book.active.values)[1:]], [r["title"] for r in self.get(**filters)])
            book.close()
        for key in ("scope", "filter", "kind", "status", "project_id", "priority"):
            self.assertEqual(self.client.get("/api/work-items", {key: "bad"}).status_code, 400)
        for path in ("/api/work-items", "/api/work-items/export", "/api/analytics", "/api/workbench"):
            self.client.force_login(Person.objects.get_or_create(username="pending", defaults={"role": "pending"})[0])
            self.assertEqual(self.client.get(path).status_code, 403)
            self.client.logout()
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_shared_workbench_counts_and_personal_project_scope(self):
        cards = self.workbench()
        expected = {"pending": 3, "todo": 1, "short_remediation": 1, "long_remediation": 1, "meetings": 0,
                    "today": 1, "due_soon": 2, "overdue": 1, "reports": 0, "conclusions": 0, "delayed": 1,
                    "blocked": 1, "stale": 2, "jira_error": 0, "milestones": 2}
        self.assertEqual({key: len(rows) for key, rows in cards.items()}, expected)
        self.assertIn(f"/projects/{self.event_b.pk}?tab=events&event=", cards["short_remediation"][0]["route"])
        self.assertIn(f"&ms={self.m.pk}", cards["today"][0]["route"])
        self.client.force_login(self.none)
        self.assertFalse(any(self.workbench().values()))

    def test_health_thresholds_real_progress_and_completion(self):
        def health():
            return {row["name"]: row for row in self.get("/api/analytics")["projects"]}
        data = health()
        self.assertEqual(data["主项目"]["health"], "severe")
        self.assertIn("最长 21 天", " ".join(data["主项目"]["health_reasons"]))
        self.assertEqual(data["闲置项目"]["health"], "attention")
        self.assertEqual(data["故障甲"]["health"], "risk")
        with at("2026-01-05"):
            self.other_task.block_reason = ""
            self.other_task.save()
        self.other_task.block_reason = "重新阻塞"
        self.other_task.save()
        state = health()["主项目"]
        self.assertEqual(state["health"], "risk")
        self.assertIn("最长 0 天", " ".join(state["health_reasons"]))
        self.assertEqual(state["days_since_update"], 0)
        self.p.end_date = self.today - timedelta(days=14)
        self.p.save()
        self.assertEqual(health()["主项目"]["health"], "severe")
        self.assertEqual(self.get("/api/projects/" + str(self.p.pk))["health"], "severe")
        Audit.objects.create(action="report", object_type="Meeting", object_id="123", actor="owner",
                             after={"project_id": self.stale.pk})
        self.assertEqual(health()["闲置项目"]["health"], "normal")
        self.short.done = self.long.done = True
        self.short.save()
        self.long.save()
        self.assertEqual(health()["故障甲"]["rate"], 100)
        self.assertTrue(all(r["completed_at"] for r in self.get(status="done")))
        self.long.done = False
        self.long.save()
        self.assertIsNone(self.get(kind="long_remediation")[0]["completed_at"])


    def test_calendar_months_shared_incidents_and_no_hindsight(self):
        with at("2025-12-31T23:59:59.999999"):
            self.own_task.status = "done"
            self.own_task.completed_at = timezone.now()
            self.own_task.save()
        with at("2026-01-01T00:00:00"):
            self.own_task.status = "open"
            self.own_task.completed_at = None
            self.own_task.save()
            self.p.end_date = self.today + timedelta(days=10)
            self.p.save()
        for when in ("2025-12-31T23:59:59.999999", "2026-01-01T00:00:00", "2026-01-10T12:00:01"):
            with at(when):
                ProjectEvent.objects.create(project=self.event_a, title="  重复故障  ", occurred_at=timezone.now())
        self.short.done = True
        self.short.save()
        result = self.get("/api/analytics")
        self.assertEqual(result["trend"][-2:], [
            {"month": "2025-12", "delayed": 0, "rate": 50.0}, {"month": "2026-01", "delayed": 0, "rate": 25.0},
        ])
        self.assertEqual(len(result["trend"]), 6)
        self.assertIsNone(result["trend"][0]["rate"])
        self.assertEqual(result["remediation"], {
            "total": 2, "done": 1, "rate": 50, "short_total": 1, "short_done": 1, "long_total": 1, "long_done": 0,
        })
        self.assertEqual([r["count"] for r in result["repeated_incidents"]], [2])
        self.assertEqual(len(result["repeated_incidents"][0]["projects"]), 2)
        by_project = {p["id"]: p["event_ids"] for p in result["repeated_incidents"][0]["projects"]}
        self.assertEqual(by_project[self.event_b.pk], [self.event_b.events.get().pk])
        self.assertEqual(by_project[self.event_a.pk], list(
            self.event_a.events.filter(occurred_at__gte=timezone.make_aware(datetime(2026, 1, 1)),
                                       occurred_at__lte=timezone.now()).order_by("pk").values_list("pk", flat=True)
        ))
        self.assertEqual([r["count"] for r in result["overdue_distribution"]], [1, 0, 1, 0])
        self.assertEqual([(r["assignee"], r["open"]) for r in result["load"]], [("owner", 2), ("peer", 1)])
        self.assertEqual(sum(result["health"].values()), 4)
        self.assertEqual(result["warnings"], [])
        WorkHistory.objects.create(kind="coverage", record_id=1, at=timezone.now(), snapshot={})
        self.assertTrue(self.get("/api/analytics")["warnings"])

    def meeting(self, **kwargs):
        params = dict(title="准备评审", host=self.peer, kind="week", start_date=date(2026, 1, 1),
                      end_date=date(2026, 1, 8))
        meeting = Meeting.objects.create(**{**params, **kwargs})
        meeting.attendees.add(self.me, self.peer)
        return meeting

    def test_draft_live_and_copied_reports_use_the_actual_agenda(self):
        draft = self.meeting()
        pinned = [{"project_id": self.p.pk, "minutes": 5}]
        copy = self.meeting(status="locked", agenda=pinned)
        self.meeting(status="live", agenda=pinned, voided_at=timezone.now())
        MeetingDeletion.objects.create(meeting=self.meeting())
        cards = self.workbench()
        self.assertEqual(len(cards["meetings"]), 2)
        self.assertCountEqual([r["title"] for r in cards["reports"]], ["主项目", "主项目", "故障乙"])
        Report.objects.create(project=self.p, kind=draft.kind, start_date=draft.start_date, end_date=draft.end_date,
                              progress="已提交", submitted=True)
        self.assertEqual([r["title"] for r in self.workbench()["reports"]], ["故障乙"])
        CopiedReport.objects.create(project=self.p, meeting=copy, progress="独立草稿")
        draft.excluded_ids = [self.event_b.pk]
        draft.save()
        self.assertEqual([r["id"] for r in self.workbench()["reports"]], [f"{copy.pk}-{self.p.pk}"])

    def test_linked_conclusions_are_personal_distinct_and_stop_on_completion(self):
        meeting = self.meeting(status="live", agenda=[{"project_id": self.p.pk, "minutes": 5}])
        conclusion = Conclusion.objects.create(project=self.p, meeting=meeting, text="请本周执行")
        self.assertEqual(len(self.workbench()["conclusions"]), 1)
        self.client.force_login(self.peer)
        self.assertEqual(len(self.workbench()["conclusions"]), 1)
        self.client.force_login(self.me)
        second = Todo.objects.create(title="另一项", milestone=self.m, assignee=self.me)
        for task in (self.own_task, second):
            ConclusionLink.objects.create(conclusion=conclusion, source="todo", task_id=task.pk)
        meeting.status = "ended"
        meeting.snapshot = {"projects": [{"id": self.p.pk, "name": "旧项目名", "report": {"conclusion": "原文"}}]}
        meeting.save()
        cards = self.workbench()
        self.assertEqual(len(cards["conclusions"]), 1)
        self.assertIn("旧项目名", cards["conclusions"][0]["subtitle"])
        self.assertEqual(cards["conclusions"][0]["title"], "原文")
        self.assertFalse(cards["meetings"])
        self.client.force_login(self.peer)
        self.assertFalse(self.workbench()["conclusions"])
        self.client.force_login(self.me)
        self.own_task.assignee = self.peer
        self.own_task.save()
        second.status = "done"
        second.save()
        self.assertFalse(self.workbench()["conclusions"])
        self.client.force_login(self.peer)
        self.assertEqual(len(self.workbench()["conclusions"]), 1)
        meeting.voided_at = timezone.now()
        meeting.save()
        self.assertFalse(self.workbench()["conclusions"])

    def test_removed_agenda_and_unbound_shared_remediation(self):
        meeting = self.meeting()
        conclusion = Conclusion.objects.create(project=self.event_a, meeting=meeting, text="复查告警")
        ConclusionLink.objects.create(conclusion=conclusion, source="short", task_id=self.short.pk)
        self.assertEqual(len(self.workbench()["conclusions"]), 1)
        meeting.excluded_ids = [self.event_a.pk]
        meeting.save()
        self.assertFalse(self.workbench()["conclusions"])
        meeting.excluded_ids = []
        meeting.save()
        ProjectEvent.objects.filter(project=self.event_a).delete()
        self.assertFalse(self.workbench()["conclusions"])
        self.assertEqual(len(self.get(kind="short_remediation")), 1)

    def test_event_totals_count_shared_incident_once_per_scope_and_local_period(self):
        endpoint = "/api/analytics"
        self.assertEqual(self.get(endpoint)["event_counts"], {"all": 1, "active": 1})
        self.event_a.status = "not_started"
        self.event_a.save()
        with at("2025-12-31T23:59:59.999999"):
            ProjectEvent.objects.create(project=self.event_a, title="重复故障", occurred_at=timezone.now())
            ProjectEvent.objects.create(project=self.event_a, title="重复故障", occurred_at=timezone.now())
        self.assertEqual(self.get(endpoint)["event_counts"], {"all": 3, "active": 1})
        self.assertEqual(self.get(endpoint, event_end_date="2025-12-31")["event_counts"], {"all": 2, "active": 0})
        self.assertEqual(self.get(endpoint, event_start_date="2026-01-01")["event_counts"], {"all": 1, "active": 1})
        self.event_b.archived_at = timezone.now()
        self.event_b.save()
        self.assertEqual(self.get(endpoint)["event_counts"], {"all": 3, "active": 0})
        self.event_a.deleted_at = timezone.now()
        self.event_a.save()
        self.assertEqual(self.get(endpoint)["event_counts"], {"all": 0, "active": 0})
        self.assertEqual(self.client.get(endpoint, {
            "event_start_date": "2026-01-01", "event_end_date": "2025-12-31",
        }).status_code, 400)

    def test_query_counts_not_proportional_to_task_or_project_count(self):
        paths = ("/api/work-items", "/api/analytics", "/api/workbench", "/api/projects")
        def counts():
            result = []
            for path in paths:
                with CaptureQueriesContext(connection) as queries:
                    self.get(path)
                result.append(len(queries))
            return result
        self.meeting()
        before = counts()
        for i in range(12):
            p = Project.objects.create(name=f"新增项目 {i}", reporter=self.me)
            m = Milestone.objects.create(project=p, title="新节点")
            Todo.objects.create(title="新增", milestone=m, assignee=self.me, block_reason="待确认")
            self.meeting()
            RemediationTask.objects.create(title="整改", plan="long", remediation=self.case, assignee=self.me)
        after = counts()
        for path, original, current in zip(paths, before, after):
            self.assertLessEqual(current, original + 1, (path, before, after))
            self.assertLessEqual(current, 28, (path, after))
