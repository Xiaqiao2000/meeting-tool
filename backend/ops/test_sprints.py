from datetime import timedelta
from unittest.mock import Mock

from django.test import TestCase
from django.utils import timezone

from .jira import next_job
from .jira_client import JiraError
from .models import (
    Audit,
    EventRemediation,
    Incident,
    JiraJob,
    Milestone,
    Person,
    Project,
    ProjectEvent,
    ProjectGroup,
    RemediationJira,
    RemediationTask,
    Todo,
)


class SprintBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sre = Person.objects.create_user(username="sprint_sre", first_name="张工", role="sre")
        cls.member = Person.objects.create_user(username="sprint_member", first_name="李工", role="member")
        cls.other = Person.objects.create_user(username="sprint_other", first_name="王工", role="member")

        cls.std_group = ProjectGroup.objects.create(name="开发类", kind="standard", order=1)
        cls.event_group, _ = ProjectGroup.objects.get_or_create(
            kind="events", defaults={"name": "事件维护", "order": 0}
        )

    def setUp(self):
        self.client.force_login(self.sre)
        self.today = timezone.localdate()

    def test_toggle_sprint_fields_and_validation(self):
        project = Project.objects.create(
            name="核心发布冲刺",
            group=self.std_group,
            reporter=self.sre,
            start_date=self.today - timedelta(days=5),
            end_date=self.today + timedelta(days=15),
        )
        project.followers.add(self.sre, self.member)

        # Validation: sprint_target_date earlier than start_date -> 400
        bad = self.client.patch(
            f"/api/projects/{project.pk}",
            {
                "version": project.version,
                "sprint_active": True,
                "sprint_target_date": (self.today - timedelta(days=10)).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Valid activation
        target = (self.today + timedelta(days=10)).isoformat()
        ok = self.client.patch(
            f"/api/projects/{project.pk}",
            {"version": project.version, "sprint_active": True, "sprint_target_date": target},
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        body = ok.json()
        self.assertTrue(body["sprint_active"])
        self.assertEqual(body["sprint_target_date"], target)

        # Stale version -> 409
        stale = self.client.patch(
            f"/api/projects/{project.pk}",
            {"version": project.version, "sprint_active": False},
            content_type="application/json",
        )
        self.assertEqual(stale.status_code, 409)

        # Unauthorized member cannot toggle sprint
        self.client.force_login(self.other)
        denied = self.client.patch(
            f"/api/projects/{project.pk}",
            {"version": body["version"], "sprint_active": False},
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

    def test_standard_project_four_color_risks_and_unscheduled(self):
        project = Project.objects.create(
            name="高可用改造",
            group=self.std_group,
            reporter=self.sre,
            start_date=self.today - timedelta(days=10),
            end_date=self.today + timedelta(days=20),
            sprint_active=True,
            sprint_target_date=self.today + timedelta(days=7),
        )
        project.followers.add(self.sre, self.member)
        milestone = Milestone.objects.create(
            project=project,
            title="一期割接",
            start_date=self.today - timedelta(days=5),
            end_date=self.today + timedelta(days=5),
        )

        # 1. Red: overdue
        t_overdue = Todo.objects.create(
            milestone=milestone, title="逾期任务", assignee=self.member,
            start_date=self.today - timedelta(days=4), end_date=self.today - timedelta(days=2),
            status="doing",
        )
        # 2. Red: exceeds milestone end_date (+6d > +5d)
        t_ms_overflow = Todo.objects.create(
            milestone=milestone, title="超出里程碑", assignee=self.sre,
            start_date=self.today + timedelta(days=3), end_date=self.today + timedelta(days=6),
            status="open",
        )
        # 3. Red: exceeds sprint_target_date (+9d > +7d)
        t_target_overflow = Todo.objects.create(
            milestone=milestone, title="超出冲刺目标", assignee=self.sre,
            start_date=self.today + timedelta(days=4), end_date=self.today + timedelta(days=9),
            status="open",
        )
        # 4. Orange: blocked (not overdue / not overflowing)
        t_blocked = Todo.objects.create(
            milestone=milestone, title="等待防火墙审批", assignee=self.member,
            start_date=self.today, end_date=self.today + timedelta(days=4),
            status="doing", block_reason="网络组未批复工单",
        )
        # 5. Yellow: due within 2 days
        t_due_soon = Todo.objects.create(
            milestone=milestone, title="临期检查", assignee=self.member,
            start_date=self.today, end_date=self.today + timedelta(days=2),
            status="doing",
        )
        # 6. Yellow: started in past but still open
        t_late_start = Todo.objects.create(
            milestone=milestone, title="滞后未启动", assignee=self.sre,
            start_date=self.today - timedelta(days=1), end_date=self.today + timedelta(days=4),
            status="open",
        )
        # 7. Green: normal future task
        t_green = Todo.objects.create(
            milestone=milestone, title="正常排期", assignee=self.sre,
            start_date=self.today + timedelta(days=3), end_date=self.today + timedelta(days=5),
            status="open",
        )
        # 8. Unscheduled: missing end_date
        t_unsched = Todo.objects.create(
            milestone=milestone, title="待定排期", assignee=self.sre,
            start_date=None, end_date=None, status="open",
        )
        # 9. Done yesterday -> yesterday_done bucket
        t_done_yest = Todo.objects.create(
            milestone=milestone, title="昨日完成项", assignee=self.member,
            start_date=self.today - timedelta(days=3), end_date=self.today - timedelta(days=1),
            status="done", completed_at=timezone.now() - timedelta(days=1),
        )

        res = self.client.get("/api/sprints/board")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data["projects"]), 1)
        proj = data["projects"][0]
        self.assertEqual(proj["project_risk"], "red")
        self.assertEqual(proj["stats"]["unscheduled"], 1)

        by_id = {item["raw_id"]: item for item in proj["groups"][0]["items"]}
        self.assertEqual(by_id[t_overdue.pk]["risk_level"], "red")
        self.assertEqual(by_id[t_overdue.pk]["overdue_days"], 2)
        self.assertEqual(by_id[t_overdue.pk]["daily_bucket"], "overdue")

        self.assertEqual(by_id[t_ms_overflow.pk]["risk_level"], "red")
        self.assertTrue(any("里程碑" in r for r in by_id[t_ms_overflow.pk]["risk_reasons"]))

        self.assertEqual(by_id[t_target_overflow.pk]["risk_level"], "red")
        self.assertTrue(any("冲刺目标日" in r for r in by_id[t_target_overflow.pk]["risk_reasons"]))

        self.assertEqual(by_id[t_blocked.pk]["risk_level"], "orange")
        self.assertEqual(by_id[t_blocked.pk]["daily_bucket"], "blocked")

        self.assertEqual(by_id[t_due_soon.pk]["risk_level"], "yellow")
        self.assertEqual(by_id[t_due_soon.pk]["daily_bucket"], "today")

        self.assertEqual(by_id[t_late_start.pk]["risk_level"], "yellow")
        self.assertEqual(by_id[t_late_start.pk]["daily_bucket"], "today")

        self.assertEqual(by_id[t_green.pk]["risk_level"], "green")
        self.assertEqual(by_id[t_green.pk]["daily_bucket"], "later")

        self.assertFalse(by_id[t_unsched.pk]["has_schedule"])
        self.assertIsNone(by_id[t_unsched.pk]["visual_end_date"])

        self.assertEqual(by_id[t_done_yest.pk]["risk_level"], "done")
        self.assertEqual(by_id[t_done_yest.pk]["daily_bucket"], "yesterday_done")

        # Overload check: member has 3 overlapping tasks in [today, today+2d]: overdue, blocked, due_soon
        loads = {row["assignee"]: row for row in data["person_loads"]}
        self.assertTrue(loads[self.member.username]["overloaded"])
        self.assertEqual(loads[self.member.username]["active_3d_count"], 3)
        self.assertTrue(by_id[t_overdue.pk]["assignee_overloaded"])

    def test_event_projects_short_before_long_shared_dedup_and_permissions(self):
        ev_proj_1 = Project.objects.create(
            name="12月事件管理", group=self.event_group, reporter=self.sre, sprint_active=True
        )
        ev_proj_2 = Project.objects.create(
            name="核心支付专项", group=self.event_group, reporter=self.sre, sprint_active=True
        )
        ev_proj_1.followers.add(self.sre, self.member)
        ev_proj_2.followers.add(self.sre)

        incident = Incident.objects.create(
            jira_key="INC-2026-900", system="CORE-PAY", level="P1",
            reason="缓存热点击穿", occurred_at=timezone.now() - timedelta(days=2),
        )
        e1 = ProjectEvent.objects.create(
            project=ev_proj_1, incident=incident, title="支付网关热点击穿",
            description="监控告警", occurred_at=incident.occurred_at, recorder=self.sre,
        )
        ProjectEvent.objects.create(
            project=ev_proj_2, incident=incident, title="支付网关热点击穿",
            description="监控告警", occurred_at=incident.occurred_at, recorder=self.sre,
        )
        case = EventRemediation.objects.create(incident=incident, owner=self.sre)

        # Create long task BEFORE short task to verify short-before-long ordering
        t_long = RemediationTask.objects.create(
            remediation=case, plan="long", title="长期限流治理", assignee=self.member,
            due_date=self.today + timedelta(days=5), priority="medium",
        )
        t_short = RemediationTask.objects.create(
            remediation=case, plan="short", title="短期缓存分片", assignee=self.member,
            due_date=self.today - timedelta(days=1), priority="urgent",
        )
        RemediationJira.objects.create(
            task=t_long, state="synced", jira_key="YWFW-101", jira_gateway=True,
            payload={"start_date": self.today.isoformat(), "end_date": (self.today + timedelta(days=5)).isoformat()},
        )

        # As SRE: both projects see the shared incident, but summary KPIs deduplicate (total=2, not 4!)
        res = self.client.get("/api/sprints/board").json()
        self.assertEqual(res["summary"]["sprint_project_count"], 2)
        self.assertEqual(res["summary"]["total"], 2)
        self.assertEqual(res["summary"]["overdue"], 1)
        loads = {r["assignee"]: r for r in res["person_loads"]}
        # Deduplicated load count must be 2 (not 4), so NOT overloaded
        self.assertEqual(loads[self.member.username]["open_total"], 2)
        self.assertEqual(loads[self.member.username]["active_3d_count"], 2)
        self.assertFalse(loads[self.member.username]["overloaded"])

        p1 = next(p for p in res["projects"] if p["id"] == ev_proj_1.pk)
        items = p1["groups"][0]["items"]
        self.assertEqual([i["plan"] for i in items], ["short", "long"])
        self.assertEqual(p1["groups"][0]["shared_project_count"], 2)
        # Visual start derived for short task (no raw start_date), raw start_date preserved for Jira-backed long task
        self.assertIsNone(items[0]["start_date"])
        self.assertIsNotNone(items[0]["visual_start_date"])
        self.assertEqual(items[1]["start_date"], self.today.isoformat())
        self.assertEqual(items[1]["jira_key"], "YWFW-101")

        # Permission boundary: plain assignee (member) gets can_edit=False, can_toggle=True
        self.client.force_login(self.member)
        member_view = self.client.get(f"/api/sprints/board?project_id={ev_proj_1.pk}").json()
        m_items = member_view["projects"][0]["groups"][0]["items"]
        self.assertFalse(m_items[0]["can_edit"])
        self.assertTrue(m_items[0]["can_toggle"])

        # Member can toggle done, but cannot change due_date -> 403
        bad_patch = self.client.patch(
            f"/api/projects/{ev_proj_1.pk}/events/{e1.pk}/remediation/tasks/{t_short.pk}",
            {"version": t_short.version, "due_date": (self.today + timedelta(days=2)).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(bad_patch.status_code, 403)
        ok_toggle = self.client.patch(
            f"/api/projects/{ev_proj_1.pk}/events/{e1.pk}/remediation/tasks/{t_short.pk}",
            {"version": t_short.version, "done": True},
            content_type="application/json",
        )
        self.assertEqual(ok_toggle.status_code, 200)

    def test_archived_excluded_from_war_room_and_single_project_query(self):
        archived = Project.objects.create(
            name="已归档冲刺", group=self.std_group, reporter=self.sre,
            status="completed", archived_at=timezone.now(), sprint_active=True,
        )
        inactive = Project.objects.create(
            name="未开启冲刺", group=self.std_group, reporter=self.sre,
            status="active", sprint_active=False,
        )

        board = self.client.get("/api/sprints/board").json()
        self.assertEqual(board["projects"], [])
        cand_ids = [c["id"] for c in board["candidates"]]
        self.assertIn(inactive.pk, cand_ids)
        self.assertNotIn(archived.pk, cand_ids)

        # Single project query works for both inactive and archived projects
        single_inactive = self.client.get(f"/api/sprints/board?project_id={inactive.pk}").json()
        self.assertEqual(len(single_inactive["projects"]), 1)
        self.assertEqual(single_inactive["projects"][0]["id"], inactive.pk)
        self.assertFalse(single_inactive["projects"][0]["sprint_active"])

        single_archived = self.client.get(f"/api/sprints/board?project_id={archived.pk}").json()
        self.assertEqual(len(single_archived["projects"]), 1)
        self.assertTrue(single_archived["projects"][0]["archived"])

    def test_sprint_scope_sub_events_and_milestones(self):
        # 1. Event project with 2 sub-events: select only sub-event #1
        ev_proj = Project.objects.create(
            name="事件细粒度冲刺", group=self.event_group, reporter=self.sre, sprint_active=True
        )
        ev_proj.followers.add(self.sre, self.member)
        e1 = ProjectEvent.objects.create(
            project=ev_proj, title="子事件A-核心支付", description="现象A",
            occurred_at=timezone.now(), recorder=self.sre,
        )
        e2 = ProjectEvent.objects.create(
            project=ev_proj, title="子事件B-日志延迟", description="现象B",
            occurred_at=timezone.now(), recorder=self.sre,
        )
        c1 = EventRemediation.objects.create(manual_event=e1, owner=self.sre)
        c2 = EventRemediation.objects.create(manual_event=e2, owner=self.sre)
        RemediationTask.objects.create(
            remediation=c1, plan="short", title="修复支付缓存", assignee=self.member,
            due_date=self.today - timedelta(days=1),
        )
        RemediationTask.objects.create(
            remediation=c2, plan="short", title="调整日志采集", assignee=self.member,
            due_date=self.today + timedelta(days=3),
        )

        # Invalid event_id rejected with 400
        bad = self.client.patch(
            f"/api/projects/{ev_proj.pk}",
            {"version": ev_proj.version, "sprint_scope": {"event_ids": [999999]}},
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)

        # Scope strictly to e1
        ok = self.client.patch(
            f"/api/projects/{ev_proj.pk}",
            {"version": ev_proj.version, "sprint_scope": {"event_ids": [e1.pk]}},
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.json()["sprint_scope"], {"event_ids": [e1.pk]})

        board = self.client.get("/api/sprints/board").json()
        p_ev = next(p for p in board["projects"] if p["id"] == ev_proj.pk)
        self.assertTrue(p_ev["scope_filtered"])
        self.assertEqual(p_ev["scope_selected_count"], 1)
        self.assertEqual(p_ev["scope_total_count"], 2)
        self.assertEqual([g["raw_id"] for g in p_ev["groups"]], [e1.pk])
        self.assertEqual(p_ev["stats"]["total"], 1)
        # Candidate exposes both sub-events in scope_options with overdue counts
        cand_ev = next(c for c in board["candidates"] if c["id"] == ev_proj.pk)
        self.assertEqual(len(cand_ev["scope_options"]), 2)
        opt_e1 = next(o for o in cand_ev["scope_options"] if o["id"] == e1.pk)
        self.assertEqual(opt_e1["overdue_count"], 1)

        # 2. Standard project with 2 milestones: select only m1, and test all_scope=1 override
        std_proj = Project.objects.create(
            name="普通细粒度冲刺", group=self.std_group, reporter=self.sre, sprint_active=True
        )
        std_proj.followers.add(self.sre, self.member)
        m1 = Milestone.objects.create(project=std_proj, title="冲刺里程碑M1")
        m2 = Milestone.objects.create(project=std_proj, title="非冲刺里程碑M2")
        Todo.objects.create(milestone=m1, title="M1待办", assignee=self.member, end_date=self.today)
        Todo.objects.create(milestone=m2, title="M2待办", assignee=self.member, end_date=self.today)

        ok2 = self.client.patch(
            f"/api/projects/{std_proj.pk}",
            {"version": std_proj.version, "sprint_scope": {"milestone_ids": [m1.pk]}},
            content_type="application/json",
        )
        self.assertEqual(ok2.status_code, 200)

        scoped = self.client.get(f"/api/sprints/board?project_id={std_proj.pk}").json()["projects"][0]
        self.assertEqual([g["raw_id"] for g in scoped["groups"]], [m1.pk])
        self.assertTrue(scoped["scope_filtered"])

        full = self.client.get(f"/api/sprints/board?project_id={std_proj.pk}&all_scope=1").json()["projects"][0]
        self.assertEqual([g["raw_id"] for g in full["groups"]], [m1.pk, m2.pk])
        self.assertFalse(full["scope_filtered"])

    def test_sprint_scope_sub_event_plans_single_tasks_and_custom_order(self):
        ev_proj = Project.objects.create(
            name="事件阶段与单任务冲刺", group=self.event_group, reporter=self.sre, sprint_active=True
        )
        ev_proj.followers.add(self.sre, self.member)
        e1 = ProjectEvent.objects.create(
            project=ev_proj, title="子事件P1", description="现象", occurred_at=timezone.now(), recorder=self.sre
        )
        e2 = ProjectEvent.objects.create(
            project=ev_proj, title="子事件P2", description="现象", occurred_at=timezone.now(), recorder=self.sre
        )
        c1 = EventRemediation.objects.create(manual_event=e1, owner=self.sre)
        c2 = EventRemediation.objects.create(manual_event=e2, owner=self.sre)
        t1_short = RemediationTask.objects.create(
            remediation=c1, plan="short", title="E1短期应急", assignee=self.member, due_date=self.today
        )
        RemediationTask.objects.create(
            remediation=c1, plan="long", title="E1长期架构", assignee=self.member, due_date=self.today + timedelta(days=5)
        )
        t2_long = RemediationTask.objects.create(
            remediation=c2, plan="long", title="E2单条重点整改", assignee=self.member, due_date=self.today + timedelta(days=2)
        )
        RemediationTask.objects.create(
            remediation=c2, plan="long", title="E2其他整改", assignee=self.member, due_date=self.today + timedelta(days=6)
        )

        # Pick e1's SHORT milestone stage + e2's single specific task t2_long, plus custom order=0
        res = self.client.patch(
            f"/api/projects/{ev_proj.pk}",
            {
                "version": ev_proj.version,
                "sprint_scope": {
                    "event_plans": [{"event_id": e1.pk, "plan": "short"}],
                    "task_ids": [{"event_id": e2.pk, "task_id": t2_long.pk}],
                    "order": 0,
                },
            },
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)

        # Standard project with single todo picked + custom order=1
        std_proj = Project.objects.create(
            name="普通单任务冲刺", group=self.std_group, reporter=self.sre, sprint_active=True
        )
        std_proj.followers.add(self.sre, self.member)
        m1 = Milestone.objects.create(project=std_proj, title="底座里程碑")
        td1 = Todo.objects.create(
            milestone=m1, title="关键单待办", assignee=self.member, end_date=self.today - timedelta(days=3)
        )
        Todo.objects.create(milestone=m1, title="次要待办", assignee=self.member, end_date=self.today + timedelta(days=5))

        res2 = self.client.patch(
            f"/api/projects/{std_proj.pk}",
            {"version": std_proj.version, "sprint_scope": {"todo_ids": [td1.pk], "order": 1}},
            content_type="application/json",
        )
        self.assertEqual(res2.status_code, 200, res2.content)

        board = self.client.get("/api/sprints/board").json()
        # Custom order puts ev_proj (order=0, green) BEFORE std_proj (order=1, red)!
        self.assertEqual([p["id"] for p in board["projects"]], [ev_proj.pk, std_proj.pk])

        p_ev = board["projects"][0]
        ev_item_ids = {i["raw_id"] for g in p_ev["groups"] for i in g["items"]}
        self.assertEqual(ev_item_ids, {t1_short.pk, t2_long.pk})
        # Candidate scope_options exposes event plans and tasks for drag builder
        cand_ev = next(c for c in board["candidates"] if c["id"] == ev_proj.pk)
        opt_e1 = next(o for o in cand_ev["scope_options"] if o["id"] == e1.pk)
        self.assertEqual([pl["plan"] for pl in opt_e1["plans"]], ["short", "long"])

        p_std = board["projects"][1]
        std_item_ids = {i["raw_id"] for g in p_std["groups"] for i in g["items"]}
        self.assertEqual(std_item_ids, {td1.pk})

    def test_invalid_scope_does_not_silently_select_the_whole_project(self):
        standard = Project.objects.create(name="普通项目", group=self.std_group, reporter=self.sre)
        events = Project.objects.create(name="事件项目", group=self.event_group, reporter=self.sre)
        for project, scope in (
            (standard, []),
            (standard, {"todo_ids": False}),
            (standard, {"milestone_ids": {}}),
            (standard, {"event_ids": [1]}),
            (standard, {"event_plans": [{"event_id": 1, "plan": "short"}]}),
            (standard, {"task_ids": [{"event_id": 1, "task_id": 1}]}),
            (events, {"event_ids": 0}),
            (events, {"event_plans": ""}),
            (events, {"task_ids": {}}),
            (events, {"milestone_ids": [1]}),
            (events, {"todo_ids": [1]}),
        ):
            with self.subTest(project=project.pk, scope=scope):
                response = self.client.patch(
                    f"/api/projects/{project.pk}",
                    {"version": project.version, "sprint_active": True, "sprint_scope": scope},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400, response.content)
                version = project.version
                project.refresh_from_db()
                self.assertEqual(project.version, version)
                self.assertFalse(project.sprint_active)
                self.assertEqual(project.sprint_scope, {})

    def test_deleting_one_selected_todo_keeps_order_and_remaining_selection(self):
        project = Project.objects.create(name="限选待办", group=self.std_group, reporter=self.sre, sprint_active=True)
        milestone = Milestone.objects.create(project=project, title="上线")
        removed, kept, other = [
            Todo.objects.create(milestone=milestone, title=title, assignee=self.member)
            for title in ("删除项", "保留项", "未选项")
        ]
        project.sprint_scope = {"order": 0, "todo_ids": [removed.pk, kept.pk]}
        project.save(update_fields=["sprint_scope"])
        version = project.version
        response = self.client.delete(
            f"/api/todos/{removed.pk}", {"version": removed.version}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 204, response.content)
        project.refresh_from_db()
        self.assertEqual(project.version, version + 1)
        self.assertTrue(project.sprint_active)
        self.assertEqual(project.sprint_scope, {"order": 0, "todo_ids": [kept.pk]})
        board = self.client.get("/api/sprints/board").json()
        self.assertEqual([i["raw_id"] for i in board["projects"][0]["groups"][0]["items"]], [kept.pk])
        self.assertTrue(Todo.objects.filter(pk=other.pk, deleted=False).exists())
        stale = self.client.patch(
            f"/api/projects/{project.pk}", {"version": version, "sprint_scope": {}}, content_type="application/json",
        )
        self.assertEqual(stale.status_code, 409)

    def test_kind_switch_cannot_turn_a_detail_selection_into_the_whole_project(self):
        for whole in (False, True):
            project = Project.objects.create(name=f"切换{whole}", group=self.std_group, reporter=self.sre,
                                             sprint_active=True, sprint_target_date=self.today)
            milestone = Milestone.objects.create(project=project, title="上线")
            project.sprint_scope = {"order": 1} if whole else {"order": 1, "milestone_ids": [milestone.pk]}
            project.save(update_fields=["sprint_scope"])
            for group in (self.event_group, self.std_group):
                response = self.client.patch(
                    f"/api/projects/{project.pk}", {"version": project.version, "group_id": group.pk},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                project.refresh_from_db()
                self.assertEqual(project.sprint_active, whole)
                self.assertEqual(project.sprint_target_date, self.today)
                self.assertEqual(project.sprint_scope, {"order": 1} if whole else {})

    def test_removing_last_milestone_or_manual_event_exits_sprint(self):
        for group in (self.std_group, self.event_group):
            project = Project.objects.create(name=group.name, group=group, reporter=self.sre,
                                             sprint_active=True, sprint_target_date=self.today)
            if group == self.event_group:
                row = ProjectEvent.objects.create(project=project, title="手工事件", occurred_at=timezone.now(),
                                                  recorder=self.sre)
                case = EventRemediation.objects.create(manual_event=row, owner=self.sre)
                task = RemediationTask.objects.create(remediation=case, plan="short", title="待办", assignee=self.sre)
                project.sprint_scope = {"event_ids": [row.pk], "event_plans": [{"event_id": row.pk, "plan": "long"}],
                                        "task_ids": [{"event_id": row.pk, "task_id": task.pk}]}
                url = f"/api/projects/{project.pk}/events/{row.pk}"
            else:
                row = Milestone.objects.create(project=project, title="上线")
                project.sprint_scope = {"milestone_ids": [row.pk]}
                url = f"/api/milestones/{row.pk}"
            project.save(update_fields=["sprint_scope"])
            response = self.client.delete(url, {"version": row.version}, content_type="application/json")
            self.assertEqual(response.status_code, 204, response.content)
            project.refresh_from_db()
            self.assertFalse(project.sprint_active)
            self.assertEqual(project.sprint_scope, {})
            self.assertEqual(project.sprint_target_date, self.today)

    def test_sdk_delete_prunes_only_after_success_and_leaves_whole_project_intact(self):
        for whole in (False, True):
            project = Project.objects.create(name=f"联动删除{whole}", group=self.std_group, reporter=self.sre,
                                             sprint_active=True, sprint_target_date=self.today)
            milestone = Milestone.objects.create(project=project, title="上线")
            todo = Todo.objects.create(milestone=milestone, title="联动待办", assignee=self.member,
                                       sync_state="queued", jira_key=f"OPS-{project.pk}", jira_gateway=False)
            scope = {"order": 1} if whole else {"order": 1, "todo_ids": [todo.pk]}
            project.sprint_scope = scope
            project.save(update_fields=["sprint_scope"])
            job = JiraJob.objects.create(todo=todo, action="delete", payload={"title": todo.title, "description": ""})
            client = Mock()
            client.request.side_effect = JiraError("删除失败")
            self.assertTrue(next_job(lambda: client))
            project.refresh_from_db()
            todo.refresh_from_db()
            self.assertFalse(todo.deleted)
            self.assertTrue(project.sprint_active)
            self.assertEqual(project.sprint_scope, scope)
            version = project.version
            JiraJob.objects.filter(pk=job.pk, state="failed").update(state="queued")
            client.request.side_effect = None
            self.assertTrue(next_job(lambda: client))
            project.refresh_from_db()
            todo.refresh_from_db()
            self.assertTrue(todo.deleted)
            self.assertEqual(project.sprint_active, whole)
            self.assertEqual(project.sprint_target_date, self.today)
            self.assertEqual(project.sprint_scope, scope if whole else {})
            self.assertEqual(project.version, version if whole else version + 1)

    def test_last_task_deleted_or_moved_out_of_selected_phase(self):
        for delete in (True, False):
            project = Project.objects.create(name=f"选定整改阶段{delete}", group=self.event_group, reporter=self.sre,
                                             sprint_active=True, sprint_target_date=self.today)
            event = ProjectEvent.objects.create(project=project, title="手工事件", occurred_at=timezone.now(),
                                                recorder=self.sre)
            case = EventRemediation.objects.create(manual_event=event, owner=self.sre)
            first, last = [
                RemediationTask.objects.create(remediation=case, plan="short", title=name, assignee=self.sre)
                for name in ("第一项", "最后一项")
            ]
            scope = {"order": 7, "event_plans": [{"event_id": event.pk, "plan": "short"}]}
            project.sprint_scope = scope
            project.save(update_fields=["sprint_scope"])
            version = project.version
            path = f"/api/projects/{project.pk}/events/{event.pk}/remediation/tasks/"
            response = self.client.delete(path + str(first.pk), {"version": first.version}, content_type="application/json")
            self.assertEqual(response.status_code, 204, response.content)
            project.refresh_from_db()
            self.assertTrue(project.sprint_active)
            self.assertEqual(project.sprint_scope, scope)
            self.assertEqual(project.version, version)
            if delete:
                response = self.client.delete(path + str(last.pk), {"version": last.version}, content_type="application/json")
                self.assertEqual(response.status_code, 204, response.content)
            else:
                response = self.client.patch(path + str(last.pk), {"version": last.version, "plan": "long"},
                                             content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(RemediationTask.objects.filter(pk=last.pk, plan="long").exists())
            project.refresh_from_db()
            self.assertFalse(project.sprint_active)
            self.assertEqual(project.sprint_scope, {})
            self.assertEqual(project.sprint_target_date, self.today)
            self.assertEqual(project.version, version + 1)
            stale = self.client.patch(f"/api/projects/{project.pk}",
                                      {"version": project.version, "sprint_scope": scope, "sprint_active": True},
                                      content_type="application/json")
            self.assertEqual(stale.status_code, 400)

    def test_preserved_wrong_kind_scope_after_rollback_never_expands(self):
        project = Project.objects.create(name="回退后切换过类型", group=self.std_group, reporter=self.sre,
                                         sprint_active=True, sprint_scope={"event_ids": [123]})
        milestone = Milestone.objects.create(project=project, title="里程碑")
        Todo.objects.create(milestone=milestone, title="未选中", assignee=self.member)
        row = self.client.get(f"/api/sprints/board?project_id={project.pk}").json()["projects"][0]
        self.assertTrue(row["scope_stale"])
        self.assertEqual(row["groups"], [])

    def test_last_shared_remediation_task_removes_both_projects_from_sprints(self):
        incident = Incident.objects.create(jira_key="INC-902", reason="共享事件", occurred_at=timezone.now())
        case = EventRemediation.objects.create(incident=incident, owner=self.sre)
        selected = RemediationTask.objects.create(remediation=case, plan="short", title="选中整改", assignee=self.member)
        other = RemediationTask.objects.create(remediation=case, plan="long", title="其他整改", assignee=self.member)
        links = []
        for order in (0, 1):
            project = Project.objects.create(
                name=f"共享事件项目{order}", group=self.event_group, reporter=self.sre,
                sprint_active=True, sprint_target_date=self.today,
            )
            event = ProjectEvent.objects.create(
                project=project, incident=incident, title="共享事件", description="演练",
                occurred_at=incident.occurred_at, recorder=self.sre,
            )
            project.sprint_scope = {"order": order, "task_ids": [{"event_id": event.pk, "task_id": selected.pk}]}
            project.save(update_fields=["sprint_scope"])
            links.append((project, event))

        # Delete through the higher project ID to exercise cleanup of the other link.
        source, event = links[-1]
        response = self.client.delete(
            f"/api/projects/{source.pk}/events/{event.pk}/remediation/tasks/{selected.pk}",
            {"version": selected.version}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 204, response.content)
        for project, _ in links:
            previous, version = project.sprint_scope, project.version
            project.refresh_from_db()
            self.assertFalse(project.sprint_active)
            self.assertEqual(project.sprint_target_date, self.today)
            self.assertEqual(project.sprint_scope, {})
            self.assertEqual(project.version, version + 1)
            change = Audit.objects.get(object_type="Project", object_id=str(project.pk), action="update")
            self.assertEqual(change.before["sprint_scope"], previous)
            self.assertEqual(change.after["sprint_scope"], {})
            self.assertFalse(change.after["sprint_active"])
        self.assertFalse(RemediationTask.objects.filter(pk=selected.pk).exists())
        self.assertTrue(RemediationTask.objects.filter(pk=other.pk).exists())
        self.assertEqual(self.client.get("/api/sprints/board").json()["projects"], [])

    def test_audit_pruning_create_validation_and_inactive_target_date(self):
        # 1. Create with non-empty sprint_scope IDs rejected
        bad_create = self.client.post(
            "/api/projects",
            {
                "name": "非法预设冲刺",
                "group_id": self.std_group.pk,
                "followers": [self.sre.username],
                "sprint_scope": {"milestone_ids": [12345]},
            },
            content_type="application/json",
        )
        self.assertEqual(bad_create.status_code, 400)

        # 2. Sprint field mutations record Audit log entries
        proj = Project.objects.create(
            name="审计与删项清理",
            group=self.std_group,
            reporter=self.sre,
            start_date=self.today - timedelta(days=5),
            end_date=self.today + timedelta(days=20),
        )
        proj.followers.add(self.sre, self.member)
        m1 = Milestone.objects.create(project=proj, title="里程碑1")
        td1 = Todo.objects.create(milestone=m1, title="待办1", assignee=self.member, end_date=self.today)
        other = Todo.objects.create(milestone=m1, title="未选待办", assignee=self.member)

        before_audits = Audit.objects.filter(object_type="Project", object_id=str(proj.pk)).count()
        upd = self.client.patch(
            f"/api/projects/{proj.pk}",
            {
                "version": proj.version,
                "sprint_active": True,
                "sprint_target_date": (self.today + timedelta(days=2)).isoformat(),
                "sprint_scope": {"todo_ids": [td1.pk]},
            },
            content_type="application/json",
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(
            Audit.objects.filter(object_type="Project", object_id=str(proj.pk)).count(),
            before_audits + 1,
        )

        # 3. Deleting pinned todo prunes Project.sprint_scope automatically
        del_res = self.client.delete(
            f"/api/todos/{td1.pk}",
            {"version": td1.version},
            content_type="application/json",
        )
        self.assertEqual(del_res.status_code, 204)
        proj.refresh_from_db()
        self.assertEqual(proj.sprint_scope, {})
        self.assertFalse(proj.sprint_active)
        self.assertEqual(proj.sprint_target_date, self.today + timedelta(days=2))
        self.assertEqual(proj.version, upd.json()["version"] + 1)
        updates = Audit.objects.filter(object_type="Project", object_id=str(proj.pk), action="update")
        self.assertEqual(updates.count(), 2)
        change = updates.order_by("pk").last()
        self.assertEqual(change.actor, self.sre.username)
        self.assertEqual(change.before["sprint_scope"], {"todo_ids": [td1.pk]})
        self.assertTrue(change.before["sprint_active"])
        self.assertEqual(change.after["sprint_scope"], {})
        self.assertFalse(change.after["sprint_active"])
        self.assertTrue(Todo.objects.filter(pk=other.pk, deleted=False).exists())
        board = self.client.get("/api/sprints/board").json()
        self.assertEqual(board["projects"], [])
        self.assertEqual(board["summary"]["total"], 0)

        # 4. Deactivating sprint and moving start_date past old sprint_target_date auto-clears stale target
        off = self.client.patch(
            f"/api/projects/{proj.pk}",
            {"version": proj.version, "sprint_active": False},
            content_type="application/json",
        )
        self.assertEqual(off.status_code, 200)
        moved = self.client.patch(
            f"/api/projects/{proj.pk}",
            {"version": off.json()["version"], "start_date": (self.today + timedelta(days=5)).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertIsNone(moved.json()["sprint_target_date"])



