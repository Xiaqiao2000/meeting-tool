import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from io import BytesIO
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from .models import (
    EventRemediation, Incident, Milestone, Person, Project, ProjectEvent, ProjectGroup, ProjectSummary,
    RemediationTask, RuntimeStatus, SummaryPushRule, SummaryPushRun, Todo,
)
from .summary_push import _push_content, deliver, next_schedule, process_due_rules, send_text


class PushTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.sre = Person.objects.create(username="oncall", role="sre", first_name="负责人", push_mobile="13000002008")
        cls.member = Person.objects.create(username="operator", role="member")
        cls.active = Project.objects.create(name="在办", reporter=cls.sre)
        cls.active.followers.add(cls.sre, cls.member)

    def setUp(self):
        self.client.force_login(self.admin)
        self.enterContext(patch.dict(os.environ, OPS_ROBOT_URL="http://robot.invalid/send"))
        self.rule = self.client.post("/api/push/rules", {"name": "周报", "group_id": "ops-group"},
                                     content_type="application/json").json()
        self.base = f"/api/push/rules/{self.rule['id']}"

    def send(self, key=None):
        return self.client.post(self.base + "/send", {"version": self.rule["version"], "request_id": key or str(uuid4())},
                                content_type="application/json")

    def test_target_window_role_overlap_and_completed_summary(self):
        day = timezone.localdate()
        other = Person.objects.create(username="second", role="sre")
        inactive = Person.objects.create(username="gone", role="sre", is_active=False)
        Person.objects.create(username="unrelated", role="sre")
        done = Project.objects.create(name="当期完成", status="completed", reporter=self.member, end_date=day)
        done.followers.add(other, self.sre, inactive)
        ProjectSummary.objects.create(project=done, start_date=day-timedelta(days=1), end_date=day, progress="已填")
        Project.objects.create(name="下期", reporter=self.sre, start_date=day+timedelta(days=1))
        Project.objects.create(name="已过期", reporter=self.sre, end_date=day-timedelta(days=7))
        Project.objects.create(name="已归档", reporter=self.sre, archived_at=timezone.now())
        Project.objects.create(name="已删除", reporter=self.sre, deleted_at=timezone.now())
        Project.objects.create(name="没有SRE", reporter=self.member)
        self.sre.push_mobile = "13000002008"
        self.sre.save(update_fields=["push_mobile"])
        data = self.client.get(self.base + "/preview").json()
        self.assertEqual([(p["name"], p["submitted"]) for p in data["projects"]], [("在办",False), ("当期完成",True)])
        self.assertEqual({r["username"]: r["has_mobile"] for r in data["recipients"]}, {"oncall":True,"second":False})
        self.assertIn("总结已填", data["content"])
        self.assertIn("总结待填", data["content"])
        self.assertNotIn(self.sre.push_mobile, json.dumps(data))
        # Partial missing mobile on summary push: sends to SRE with mobile and notes missing one
        with patch("ops.summary_push.send_text", return_value=True) as transport:
            partial = self.send().json()
            self.assertEqual(partial["status"], "sent")
            self.assertIn("缺手机号未 @", partial["detail"])
            self.assertIn("second", partial["detail"])
            self.assertEqual(partial["recipient_count"], 1)
            transport.assert_called_once()
        # All recipients missing mobile -> failed
        self.sre.push_mobile = ""
        self.sre.save(update_fields=["push_mobile"])
        with patch("ops.summary_push.send_text") as transport:
            blocked = self.send().json()
            self.assertEqual(blocked["status"], "failed")
            self.assertIn("提醒联系人", blocked["detail"])
            transport.assert_not_called()
        self.sre.push_mobile = "13000002008"
        self.sre.save(update_fields=["push_mobile"])
        other.push_mobile = "13000002008"
        other.save(update_fields=["push_mobile"])
        with patch("ops.summary_push.send_text", return_value=True) as transport:
            run = self.send().json()
        self.assertEqual((run["status"],run["project_count"],run["recipient_count"]), ("sent",2,2))
        self.assertEqual(transport.call_args.args[3], ["13000002008"])

    def test_admin_permissions_and_contact_updates(self):
        Person.objects.filter(pk=self.sre.pk).update(push_mobile="")
        url = "/api/push/contacts/oncall"
        self.assertEqual(self.client.put(url, {"mobile":"13000002008", "previous_mobile":""},
                                         content_type="application/json").status_code,200)
        self.assertEqual(self.client.put(url, {"mobile":"", "previous_mobile":""},
                                         content_type="application/json").status_code,409)
        rows = self.client.get("/api/push/contacts", {"search":"oncall","page_size":"1"}).json()
        self.assertEqual(rows["items"], [{"username":"oncall","name":"负责人","mobile":"13000002008"}])

    def test_sre_manages_shared_tasks_contacts_and_manual_delivery(self):
        self.client.force_login(self.sre)
        listed = self.client.get("/api/push/rules")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([item["id"] for item in listed.json()["items"]], [self.rule["id"]])
        created = self.client.post("/api/push/rules", {"name": "临时提醒", "group_id": "temp"},
                                   content_type="application/json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.client.delete(f"/api/push/rules/{created.json()['id']}",
                                           {"version": 1}, content_type="application/json").status_code, 204)
        change = {"version": self.rule["version"], "group_id": "new-group", "message": "请填写周报", "time": "15:30"}
        response = self.client.patch(self.base, change, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.rule = response.json()
        self.assertEqual(self.client.patch(self.base, change, content_type="application/json").status_code, 409)
        self.assertIn("请填写周报", self.client.get(self.base + "/preview").json()["content"])
        Person.objects.create(username="backup", role="sre")
        self.assertEqual(self.client.get("/api/push/contacts").json()["total"], 2)
        contact = {"previous_mobile": "", "mobile": "13000002009"}
        self.assertEqual(self.client.put("/api/push/contacts/backup", contact,
                                         content_type="application/json").status_code, 200)
        member_res = self.client.put(
            "/api/push/contacts/operator",
            {"previous_mobile": "", "mobile": "13000002010"},
            content_type="application/json",
        )
        self.assertEqual(member_res.status_code, 200)
        self.assertEqual(member_res.json()["role"], "member")
        Person.objects.create(username="pending-u", role="pending")
        self.assertEqual(self.client.put("/api/push/contacts/pending-u", contact,
                                         content_type="application/json").status_code, 404)
        self.assertEqual(self.client.put("/api/push/contacts/admin", contact,
                                         content_type="application/json").status_code, 404)
        self.assertNotContains(self.client.get("/api/people"), "13000002009")
        with patch("ops.summary_push.send_text", return_value=True) as transport:
            key = str(uuid4())
            result = self.send(key).json()
            self.assertEqual((result["operator"], result["status"]), (self.sre.username, "sent"))
            self.assertEqual(self.send(key).json()["id"], result["id"])
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[1], "new-group")
        self.assertEqual(self.client.get("/api/push/runs").json()["items"], [result])

    def test_non_managers_cannot_access_push_or_send(self):
        pending = Person.objects.create(username="waiting", role="pending")
        former_admin = Person.objects.create(username="former-admin", role="admin")
        with patch("ops.summary_push.send_text") as transport:
            for actor in (self.member, pending, former_admin):
                with self.subTest(actor=actor.username):
                    self.client.force_login(actor)
                    for path in ("/api/push/rules", "/api/push/runs", "/api/push/contacts", self.base + "/preview"):
                        self.assertEqual(self.client.get(path).status_code, 403)
                    for method, path in (("post", "/api/push/rules"), ("patch", self.base),
                                         ("delete", self.base), ("put", "/api/push/contacts/oncall")):
                        response = getattr(self.client, method)(path, {"version": 1}, content_type="application/json")
                        self.assertEqual(response.status_code, 403)
                    self.assertEqual(self.send().status_code, 403)
            transport.assert_not_called()
        self.assertFalse(SummaryPushRun.objects.exists())
        self.client.logout()
        self.assertEqual(self.client.get("/api/push/rules").status_code, 401)

    def test_manual_request_replay_partial_failure_and_missing_gateway(self):
        key = str(uuid4())
        with patch("ops.summary_push.send_text", side_effect=TimeoutError) as transport:
            run = self.send(key).json()
            self.assertEqual(run["status"],"unknown")
            self.assertEqual(self.send(key).json()["id"],run["id"])
            transport.assert_called_once()
        with patch.dict(os.environ, OPS_ROBOT_URL=""), patch("ops.summary_push.send_text") as transport:
            self.assertFalse(self.client.get("/api/push/rules").json()["gateway_configured"])
            self.assertEqual(self.send().json()["status"],"failed")
            transport.assert_not_called()
        self.assertEqual(self.client.get("/api/push/runs", {"page_size":1}).json()["total"],2)
        self.active.archived_at = timezone.now()
        self.active.save()
        with patch("ops.summary_push.send_text") as transport:
            self.assertEqual(self.send().json()["status"],"skipped")
            transport.assert_not_called()

    def test_schedule_update_delete_and_readonly_preview(self):
        self.assertTrue(self.rule["enabled"])
        self.assertEqual((self.rule["weekdays"],self.rule["time"],self.rule["lookback_days"]), ([5],"16:00",7))
        self.assertIsNotNone(self.rule["next_run_at"])
        self.assertEqual(self.client.get(self.base+"/preview").status_code,200)
        self.assertFalse(SummaryPushRun.objects.exists())
        response = self.client.patch(self.base, {"version": 1,"enabled":True,"time":"08:05","weekdays":[1,5]},
                                     content_type="application/json")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["weekdays"],[1,5])
        rule = SummaryPushRule.objects.get(pk=self.rule["id"])
        slot = timezone.localtime(rule.next_run_at)
        self.assertIn(slot.isoweekday(), [1,5])
        self.assertEqual(slot.strftime("%H:%M"),"08:05")
        self.assertGreater(next_schedule(rule, slot), slot)
        self.assertEqual(self.client.patch(self.base, {"version":2,"time":"25:31"},
                                           content_type="application/json").status_code,400)
        self.assertEqual(self.send().status_code,409)
        self.assertEqual(self.client.delete(self.base, {"version":2},
                                            content_type="application/json").status_code,204)
        self.assertEqual(self.client.get(self.base+"/preview").status_code,404)
        with patch("ops.summary_push.send_text") as transport:
            process_due_rules()
            transport.assert_not_called()

    def test_due_worker_collapses_missed_slots_and_recovers_unknowns(self):
        rule = SummaryPushRule.objects.get(pk=self.rule["id"])
        now = timezone.localtime().replace(hour=10,minute=0)
        rule.weekdays = list(range(1,8))
        rule.enabled = True
        rule.time = now.replace(hour=9,minute=0).time()
        rule.next_run_at = now - timedelta(days=8)
        rule.save()
        with patch("ops.summary_push.timezone.now", return_value=now), patch("ops.summary_push.send_text", return_value=True) as transport:
            process_due_rules()
            process_due_rules()
            transport.assert_called_once()
        run = SummaryPushRun.objects.get(rule=rule)
        self.assertEqual((run.status,run.source),("sent","scheduled"))
        SummaryPushRun.objects.filter(pk=run.pk).update(status="sending",created_at=now-timedelta(hours=1))
        with patch("ops.summary_push.timezone.now", return_value=now), patch("ops.summary_push.send_text") as transport:
            process_due_rules()
            transport.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status,"unknown")

    def test_robot_payload_uses_mobile_array_for_one_or_more_recipients(self):
        url = "http://robot.invalid/proxy/utils_base/send/robot"
        for mobiles in (["13000002008"], ["13000002008", "13000002009"]):
            reply = BytesIO(b'{"code":"0000","data":{"sendRet":{"retCode":"0000"}}}')
            reply.status = 200
            with self.subTest(mobiles=mobiles), patch("ops.summary_push.build_opener") as opener:
                opener.return_value.open.return_value = reply
                self.assertTrue(send_text(url, "0007", "项目总结提醒", mobiles))
                request = opener.return_value.open.call_args.args[0]
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(request.full_url, url)
                self.assertEqual(json.loads(request.data), {"data": "项目总结提醒", "msgtype": "text",
                                                           "robotId": "0007", "mobileList": mobiles})

    def test_robot_nested_receipt(self):
        accepted = {"sendRet": {"retCode": "0000", "retMsg": "success", "data": None}}
        for body, expected in (
            ({"code": "0000", "data": accepted}, True),
            ({"code": "9999", "data": accepted}, False),
            ({"code": "0000", "data": {"sendRet": {"retCode": "9999"}}}, False),
            ({"code": "0000", "data": {"sendRet": None}}, False),
            ({"code": "0000", "data": None}, False),
            ({"retCode": "0000"}, False),
        ):
            reply = BytesIO(json.dumps(body).encode())
            reply.status = 200
            with self.subTest(body=body), patch("ops.summary_push.build_opener") as opener:
                opener.return_value.open.return_value = reply
                url = "http://robot.invalid/proxy/utils_base/send/robot"
                self.assertIs(send_text(url, "0007", "项目总结提醒", ["13000002008"]), expected)

    def test_contacts_scope_all_and_sre(self):
        Person.objects.create(username="inactive-m", role="member", is_active=False)
        Person.objects.create(username="pending-m", role="pending")
        default_res = self.client.get("/api/push/contacts").json()
        self.assertEqual([r["username"] for r in default_res["items"]], ["oncall"])
        self.assertNotIn("role", default_res["items"][0])

        sre_res = self.client.get("/api/push/contacts", {"scope": "sre"}).json()
        self.assertEqual([r["username"] for r in sre_res["items"]], ["oncall"])
        self.assertEqual(sre_res["items"][0]["role"], "sre")

        all_res = self.client.get("/api/push/contacts", {"scope": "all"}).json()
        self.assertEqual(
            [(r["username"], r["role"]) for r in all_res["items"]],
            [("oncall", "sre"), ("operator", "member")],
        )
        missing = self.client.get("/api/push/contacts", {"scope": "all", "missing": "1"}).json()
        self.assertEqual([r["username"] for r in missing["items"]], ["operator"])
        self.assertEqual(self.client.get("/api/push/contacts", {"scope": "invalid"}).status_code, 400)

    def test_overdue_todo_rule_defaults_validation_and_delivery(self):
        day = timezone.localdate()
        # Validation checks
        self.assertEqual(
            self.client.post(
                "/api/push/rules",
                {"name": "非法类型", "group_id": "g", "kind": "unknown"},
                content_type="application/json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/push/rules",
                {"name": "非法分组", "group_id": "g", "kind": "overdue_todo", "project_group_ids": ["1"]},
                content_type="application/json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/push/rules",
                {"name": "非法整改开关", "group_id": "g", "kind": "overdue_todo", "include_remediation": "yes"},
                content_type="application/json",
            ).status_code,
            400,
        )

        # Create overdue_todo rule with defaults
        created = self.client.post(
            "/api/push/rules",
            {"name": "每日逾期催办", "group_id": "overdue-grp", "kind": "overdue_todo"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201)
        rule = created.json()
        self.assertEqual(rule["kind"], "overdue_todo")
        self.assertEqual(rule["message"], "以下待办任务已逾期，请及时跟进处理。")
        self.assertEqual(rule["weekdays"], [1, 2, 3, 4, 5])
        self.assertEqual(rule["time"], "09:30")
        self.assertIs(rule["include_remediation"], True)
        self.assertEqual(rule["project_group_ids"], [])
        rule_url = f"/api/push/rules/{rule['id']}"

        # Skipped when no overdue items exist
        with patch("ops.summary_push.send_text") as transport:
            skipped = self.client.post(
                rule_url + "/send",
                {"version": rule["version"], "request_id": str(uuid4())},
                content_type="application/json",
            ).json()
            self.assertEqual(skipped["status"], "skipped")
            self.assertEqual(skipped["detail"], "当前没有需要提醒的逾期待办")
            transport.assert_not_called()

        # Prepare groups, standard todos, and event remediations (including shared incident dedup)
        std_group = ProjectGroup.objects.create(name="常规分组")
        other_group = ProjectGroup.objects.create(name="另一分组")
        ev_group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})

        self.active.group = std_group
        self.active.save(update_fields=["group"])
        other_proj = Project.objects.create(name="其他分组项目", reporter=self.sre, group=other_group)
        archived_proj = Project.objects.create(name="归档项目", reporter=self.sre, group=std_group, archived_at=timezone.now())
        ev_proj_1 = Project.objects.create(name="事件项目A", reporter=self.sre, group=ev_group)
        ev_proj_2 = Project.objects.create(name="事件项目B", reporter=self.sre, group=ev_group)
        archived_ev = Project.objects.create(name="归档事件项目", reporter=self.sre, group=ev_group, archived_at=timezone.now())

        inactive = Person.objects.create(username="gone-member", role="member", is_active=False, push_mobile="13000002004")
        self.member.first_name = "普通成员甲"
        self.member.push_mobile = ""
        self.member.save(update_fields=["first_name", "push_mobile"])

        ms_active = Milestone.objects.create(project=self.active, title="阶段1")
        ms_deleted = Milestone.objects.create(project=self.active, title="已删阶段", deleted=True)
        ms_other = Milestone.objects.create(project=other_proj, title="阶段2")
        ms_archived = Milestone.objects.create(project=archived_proj, title="归档阶段")
        ms_ev = Milestone.objects.create(project=ev_proj_1, title="事件历史里程碑")

        # Should match: member overdue 3 days, sre overdue 1 day
        t_member = Todo.objects.create(milestone=ms_active, title="修复超时", assignee=self.member, end_date=day - timedelta(days=3))
        t_other = Todo.objects.create(milestone=ms_other, title="升级依赖", assignee=self.sre, end_date=day - timedelta(days=1))
        # Should NOT match: done, today due, deleted todo, deleted milestone, archived project, inactive assignee, event project normal todo
        Todo.objects.create(milestone=ms_active, title="已完成", assignee=self.member, status="done", end_date=day - timedelta(days=5))
        Todo.objects.create(milestone=ms_active, title="今日到期", assignee=self.member, end_date=day)
        Todo.objects.create(milestone=ms_active, title="已删待办", assignee=self.member, deleted=True, end_date=day - timedelta(days=2))
        Todo.objects.create(milestone=ms_deleted, title="已删阶段待办", assignee=self.member, end_date=day - timedelta(days=2))
        Todo.objects.create(milestone=ms_archived, title="归档待办", assignee=self.member, end_date=day - timedelta(days=2))
        Todo.objects.create(milestone=ms_active, title="离职待办", assignee=inactive, end_date=day - timedelta(days=4))
        Todo.objects.create(milestone=ms_ev, title="事件项目普通待办", assignee=self.member, end_date=day - timedelta(days=4))

        # Shared incident across ev_proj_1 and ev_proj_2 -> must be deduplicated
        incident = Incident.objects.create(jira_key="INC-900", reason="链路抖动")
        ProjectEvent.objects.create(project=ev_proj_1, incident=incident, title="共享故障A")
        ProjectEvent.objects.create(project=ev_proj_2, incident=incident, title="共享故障B")
        shared_case = EventRemediation.objects.create(incident=incident, owner=self.sre)
        r_shared = RemediationTask.objects.create(
            remediation=shared_case, plan="short", title="补齐限流规则", assignee=self.sre,
            due_date=day - timedelta(days=5), done=False,
        )
        # Archived event project remediation -> must NOT match
        arch_ev = ProjectEvent.objects.create(project=archived_ev, title="归档故障")
        arch_case = EventRemediation.objects.create(manual_event=arch_ev, owner=self.sre)
        RemediationTask.objects.create(
            remediation=arch_case, plan="long", title="归档整改", assignee=self.sre,
            due_date=day - timedelta(days=6), done=False,
        )

        # Preview checks
        preview = self.client.get(rule_url + "/preview").json()
        self.assertEqual(preview["kind"], "overdue_todo")
        self.assertEqual(
            [(item["task_type"], item["id"], item["overdue_days"]) for item in preview["overdue_items"]],
            [("remediation", r_shared.pk, 5), ("todo", t_member.pk, 3), ("todo", t_other.pk, 1)],
        )
        self.assertEqual(preview["missing_mobile_names"], ["普通成员甲"])
        rec_by_user = {r["username"]: r for r in preview["recipients"]}
        self.assertEqual(rec_by_user["oncall"]["overdue_count"], 2)
        self.assertEqual(rec_by_user["oncall"]["max_overdue_days"], 5)
        self.assertEqual(rec_by_user["operator"]["overdue_count"], 1)
        self.assertEqual(rec_by_user["operator"]["max_overdue_days"], 3)
        self.assertNotIn(self.sre.push_mobile, json.dumps(preview))

        # Partial mobile graceful degradation: sre has mobile, member lacks mobile -> sends to sre and notes missing
        with patch("ops.summary_push.send_text", return_value=True) as transport:
            sent = self.client.post(
                rule_url + "/send",
                {"version": rule["version"], "request_id": str(uuid4()), "preview_key": preview["preview_key"]},
                content_type="application/json",
            ).json()
            self.assertEqual(sent["status"], "sent")
            self.assertIn("企微网关已确认接收", sent["detail"])
            self.assertIn("另有 1 人缺手机号未 @", sent["detail"])
            self.assertEqual(sent["recipient_count"], 1)
            self.assertIn("缺手机号，未 @", preview["content"])
            self.assertIn("普通成员甲", sent["detail"])
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[3], ["13000002008"])

        # Filter by project_group_ids=[std_group.pk] + include_remediation=False -> only t_member (missing mobile) -> all missing -> failed
        updated = self.client.patch(
            rule_url,
            {"version": rule["version"], "include_remediation": False, "project_group_ids": [std_group.pk]},
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200)
        rule = updated.json()
        filtered_preview = self.client.get(rule_url + "/preview").json()
        self.assertEqual([item["id"] for item in filtered_preview["overdue_items"]], [t_member.pk])
        with patch("ops.summary_push.send_text") as transport:
            failed = self.client.post(
                rule_url + "/send",
                {"version": rule["version"], "request_id": str(uuid4())},
                content_type="application/json",
            ).json()
            self.assertEqual(failed["status"], "failed")
            self.assertIn("普通成员甲", failed["detail"])
            transport.assert_not_called()


class TaskReminderTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OPS_ROBOT_URL="http://robot.invalid/send"))
        self.transport = self.enterContext(patch("ops.summary_push.send_text", return_value=True))
        self.user = Person.objects.create(username="daily", role="sre", push_mobile="mock-primary")
        self.client.force_login(self.user)
        self.day = timezone.localdate()
        self.a = self.new_stage("甲")
        self.b = self.new_stage("乙")

    def new_stage(self, title):
        group = ProjectGroup.objects.create(name=title)
        project = Project.objects.create(name=title + "项目", reporter=self.user, group=group)
        return Milestone.objects.create(project=project, title="阶段")

    def task(self, stage, days, title, **fields):
        return Todo.objects.create(milestone=stage, title=title, end_date=self.day + timedelta(days=days),
                                   assignee=fields.pop("assignee", self.user), **fields)

    def create_rule(self, stage, kind="overdue_todo", robot="same", **options):
        result = self.client.post("/api/push/rules", {
            "name": stage.project.name + "提醒", "kind": kind, "group_id": robot,
            "project_group_ids": [stage.project.group_id], "weekdays": [self.day.isoweekday()], **options,
        }, content_type="application/json")
        self.assertEqual(result.status_code, 201, result.content)
        return result.json()

    def preview(self, rule):
        return self.client.get(f"/api/push/rules/{rule['id']}/preview").json()

    def send(self, rule, preview):
        return self.client.post(f"/api/push/rules/{rule['id']}/send", {
            "version": rule["version"], "preview_key": preview["preview_key"], "request_id": str(uuid4()),
        }, content_type="application/json")

    def test_summary_scopes_apply_to_preview_and_delivery_without_broadening_missing_groups(self):
        outsider = Person.objects.create(username="outside", first_name="外组负责人", role="sre", push_mobile="external")
        self.b.project.followers.add(outsider)
        rule = self.create_rule(self.a, kind="summary")
        preview = self.preview(rule)
        self.assertEqual([p["id"] for p in preview["projects"]], [self.a.project_id])
        self.assertEqual([r["username"] for r in preview["recipients"]], [self.user.username])
        Project.objects.filter(pk=self.b.project_id).update(group_id=self.a.project.group_id)
        self.assertEqual(self.send(rule, preview).status_code, 409)
        self.transport.assert_not_called()
        Project.objects.filter(pk=self.b.project_id).update(group_id=self.b.project.group_id)
        self.assertEqual(self.send(rule, preview).json()["status"], "sent")
        self.assertEqual(self.transport.call_args.args[2:], (preview["content"], [self.user.push_mobile]))
        self.assertNotIn(outsider.first_name, preview["content"])
        empty = self.create_rule(self.a, kind="summary", project_group_ids=[2**62])
        no_project = self.preview(empty)
        self.assertEqual(no_project["projects"], [])
        self.assertEqual(self.send(empty, no_project).json()["status"], "skipped")
        self.transport.assert_called_once()

    def test_manual_retry_after_missing_contact_replays_then_deduplicates_the_day(self):
        self.task(self.a, 1, "手工临期")
        self.task(self.b, -1, "今天已逾期")
        manual = self.create_rule(self.a, kind="due_soon_todo", enabled=False)
        scheduled = self.create_rule(self.b)
        Person.objects.filter(pk=self.user.pk).update(push_mobile="")
        preview = self.preview(manual)
        self.assertEqual([item["title"] for item in preview["task_items"]], ["今天已逾期", "手工临期"])
        key = str(uuid4())
        url = f"/api/push/rules/{manual['id']}/send"
        payload = {"version": manual["version"], "preview_key": preview["preview_key"], "request_id": key}
        failed = self.client.post(url, payload, content_type="application/json").json()
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(Person.objects.get(pk=self.user.pk).last_overdue_reminder_on)
        Person.objects.filter(pk=self.user.pk).update(push_mobile="mock-new")
        self.assertEqual(self.client.post(url, payload, content_type="application/json").json(), failed)
        self.assertEqual(self.send(manual, preview).status_code, 409)
        self.transport.assert_not_called()
        new = self.preview(manual)
        self.assertEqual(self.send(manual, new).json()["status"], "sent")
        self.assertEqual(self.send(scheduled, self.preview(scheduled)).json()["status"], "skipped")
        self.assertEqual(self.transport.call_args.args[3], ["mock-new"])
        self.transport.assert_called_once()

    def test_manual_other_robot_is_isolated_per_rule_and_group(self):
        colleague = Person.objects.create(username="other", push_mobile="mock-other")
        self.task(self.a, 2, "仅甲展示")
        self.task(self.b, -1, "同人其他群事项")
        self.task(self.b, -2, "乙组同事事项", assignee=colleague)
        manual = self.create_rule(self.a, kind="due_soon_todo", robot="one")
        scheduled = self.create_rule(self.b, robot="two", time="00:00")
        preview = self.preview(manual)
        self.assertEqual(self.send(manual, preview).json()["status"], "sent")
        now = timezone.now()
        SummaryPushRule.objects.filter(pk=scheduled["id"]).update(next_run_at=now)
        process_due_rules()
        self.assertEqual(self.transport.call_count, 2)
        first, second = [call.args for call in self.transport.call_args_list]
        self.assertEqual((first[1], first[3]), ("one", [self.user.push_mobile]))
        self.assertEqual(second[1], "two")
        self.assertCountEqual(second[3], [colleague.push_mobile, self.user.push_mobile])
        self.assertIn("仅甲展示", first[2])
        self.assertNotIn("乙组同事事项", first[2])
        self.assertNotIn("仅甲展示", second[2])
        self.assertIn("乙组同事事项", second[2])
        self.assertIn("同人其他群事项", second[2])

    def test_task_reminders_exclude_legacy_paused_and_completed_without_archive_timestamp(self):
        self.task(self.a, -1, "历史逾期")
        self.task(self.a, 2, "历史临期")
        group = ProjectGroup.objects.create(name="历史事件组", kind="events")
        archived = Project.objects.create(name="历史事件", reporter=self.user, group=group, status="completed")
        event = ProjectEvent.objects.create(project=archived, title="事件")
        case = EventRemediation.objects.create(manual_event=event, owner=self.user)
        for days, plan in [(-1, "short"), (1, "long")]:
            RemediationTask.objects.create(remediation=case, title=plan, assignee=self.user, plan=plan,
                                           due_date=self.day + timedelta(days=days))
        Project.objects.filter(pk=self.a.project_id).update(status="paused", archived_at=None)
        for kind in ("due_soon_todo", "overdue_todo"):
            rule = self.create_rule(self.a, kind=kind, project_group_ids=[])
            self.assertEqual(self.preview(rule)["task_items"], [])

    def test_due_soon_window_includes_today_endpoints_and_shared_remediation(self):
        ev = ProjectGroup.objects.create(name="事件组", kind="events")
        incident = Incident.objects.create(jira_key="INC-DUE", reason="测试事件")
        case = EventRemediation.objects.create(incident=incident, owner=self.user)
        for name in ("关联一", "关联二"):
            project = Project.objects.create(name=name, reporter=self.user, group=ev)
            ProjectEvent.objects.create(incident=incident, project=project, title="相同事件")
        for days, plan in [(1, "short"), (2, "long"), (4, "short"), (-1, "long")]:
            RemediationTask.objects.create(remediation=case, title=plan, assignee=self.user, plan=plan,
                                           due_date=self.day + timedelta(days=days))
        self.task(self.a, -1, "昨天")
        self.task(self.a, 0, "今天")
        self.task(self.a, 3, "三天后")
        self.task(self.a, 4, "四天后")
        self.task(self.a, 1, "完成", status="done")
        self.task(self.a, 1, "删除", deleted=True)
        self.task(self.b, 1, "已归档")
        Project.objects.filter(pk=self.b.project_id).update(archived_at=timezone.now())
        rule = self.create_rule(self.a, kind="due_soon_todo", project_group_ids=[])
        self.assertEqual(rule["time"], "09:30")
        preview = self.preview(rule)
        self.assertEqual(preview["end_date"], (self.day + timedelta(days=3)).isoformat())
        self.assertEqual(preview["overdue_items"], [])
        self.assertEqual(preview["task_items"], preview["due_soon_items"])
        self.assertEqual([(i["kind"], i["days_left"]) for i in preview["task_items"]],
                         [("todo", 0), ("short", 1), ("long", 2), ("todo", 3)])
        self.assertEqual(preview["recipients"][0]["due_soon_count"], 4)
        self.assertEqual(sum(p["task_count"] for p in preview["projects"]), 4)
        self.assertEqual(self.send(rule, preview).json()["status"], "sent")
        self.transport.assert_called_once()

    def test_primary_members_only_merge_today_same_robot_with_separate_task_kinds(self):
        self.task(self.a, -2, "甲组工作")
        self.task(self.b, -1, "乙组工作")
        self.task(self.b, 0, "乙组今天")
        colleague = Person.objects.create(username="other", push_mobile="mock-other")
        self.task(self.b, -1, "仅乙组", assignee=colleague)
        early = self.create_rule(self.a)
        late = self.create_rule(self.b, time="17:00")
        self.create_rule(self.b, kind="due_soon_todo")
        self.create_rule(self.b)
        self.assertTrue(late["warnings"])
        self.assertTrue(all(r["warnings"] for r in self.client.get("/api/push/rules").json()["items"]))
        preview = self.preview(early)
        self.assertEqual([i["title"] for i in preview["task_items"]], ["甲组工作", "乙组工作", "乙组今天"])
        self.assertEqual(preview["recipients"][0]["overdue_count"], 2)
        self.assertEqual(preview["recipients"][0]["due_soon_count"], 1)
        self.assertTrue(preview["warnings"])
        self.assertNotIn("仅乙组", preview["content"])
        self.assertEqual(self.send(early, preview).json()["recipient_count"], 1)
        self.assertEqual(self.transport.call_args.args[2], preview["content"])
        later = self.preview(late)
        self.assertEqual([r["username"] for r in later["recipients"]], ["other"])
        self.assertTrue(later["warnings"])
        self.assertEqual(self.send(late, later).json()["recipient_count"], 1)
        self.assertEqual(self.transport.call_count, 2)

    def test_same_robot_does_not_merge_an_already_sent_peer_into_new_work(self):
        self.task(self.a, -2, "早上已提醒")
        early = self.create_rule(self.a)
        late = self.create_rule(self.b, kind="due_soon_todo")
        self.assertEqual(self.send(early, self.preview(early)).json()["status"], "sent")

        self.task(self.b, 1, "下午新增")
        preview = self.preview(late)
        self.assertEqual([row["title"] for row in preview["task_items"]], ["下午新增"])
        self.assertEqual(self.send(late, preview).json()["status"], "sent")
        self.assertEqual(self.transport.call_args.args[2:], (preview["content"], [self.user.push_mobile]))
        self.assertNotIn("早上已提醒", preview["content"])

    def test_same_robot_merged_peer_only_charges_its_matching_members(self):
        other = Person.objects.create(username="other", push_mobile="mock-other")
        self.task(self.a, -2, "甲组工作")
        self.task(self.a, -1, "同事的甲组工作", assignee=other)
        self.task(self.b, 0, "已合并的乙组工作")
        early = self.create_rule(self.a)
        late = self.create_rule(self.b, kind="due_soon_todo")
        self.assertEqual(self.send(early, self.preview(early)).json()["recipient_count"], 2)

        self.task(self.b, 2, "同事新增乙组工作", assignee=other)
        preview = self.preview(late)
        self.assertEqual([row["username"] for row in preview["recipients"]], [other.username])
        self.assertEqual([row["title"] for row in preview["task_items"]], ["同事新增乙组工作"])
        self.assertEqual(self.send(late, preview).json()["status"], "sent")
        self.assertEqual(self.transport.call_args.args[2:], (preview["content"], [other.push_mobile]))
        self.assertEqual(self.preview(late)["task_items"], [])

    def test_same_robot_keeps_legacy_quota_and_retries_only_missing_contact(self):
        other = Person.objects.create(username="other", push_mobile="")
        self.task(self.a, -1, "主规则")
        self.task(self.a, -1, "缺手机号", assignee=other)
        self.task(self.b, 1, "已发过")
        self.task(self.b, 1, "应可补发", assignee=other)
        early = self.create_rule(self.a)
        late = self.create_rule(self.b, kind="due_soon_todo")
        previous = f"{late['id']}:{self.user.pk}"
        quota = RuntimeStatus.objects.create(
            key=f"push_quota:{self.day.isoformat()}", last_run_at=timezone.now(),
            result="success", counts={"sent": {previous: True}},
        )
        preview = self.preview(early)
        self.assertNotIn("已发过", preview["content"])
        self.assertEqual(preview["missing_mobile_names"], [other.username])
        self.assertEqual(self.send(early, preview).json()["recipient_count"], 1)
        quota.refresh_from_db()
        self.assertCountEqual(quota.counts["sent"], [previous, f"{early['id']}:{self.user.pk}"])
        Person.objects.filter(pk=other.pk).update(push_mobile="mock-other")
        retry = self.preview(late)
        self.assertEqual([row["title"] for row in retry["task_items"]], ["缺手机号", "应可补发"])
        self.assertEqual(self.send(late, retry).json()["status"], "sent")
        self.assertEqual(self.transport.call_args.args[2:], (retry["content"], ["mock-other"]))
        self.assertEqual(self.preview(early)["task_items"], [])

    def test_receipt_during_quota_read_cannot_allow_a_second_send(self):
        self.task(self.a, -1, "正在发送")
        rule = self.create_rule(self.a)
        run = SummaryPushRun.objects.create(
            rule_id=rule["id"], dispatch_key="first", group_id=rule["group_id"], status="sending",
        )

        def receipt_after_read(day):
            # Simulate a successful receipt just after reading an empty daily quota.
            RuntimeStatus.objects.create(
                key=f"push_quota:{day.isoformat()}", last_run_at=timezone.now(),
                result="success", counts={"sent": [f"{rule['id']}:{self.user.pk}"]},
            )
            SummaryPushRun.objects.filter(pk=run.pk).update(status="sent")
            return set()

        with patch("ops.summary_push._sent_quota_keys", side_effect=receipt_after_read):
            second = deliver(rule["id"], now=timezone.now(), request_key="second", requested_version=rule["version"])
        self.assertEqual(second.status, "skipped")
        self.transport.assert_not_called()

    def test_separate_robots_send_only_local_details_and_timeout_does_not_burn_quota(self):
        self.task(self.a, -2, "甲组工作")
        self.task(self.b, -8, "外组私有标记")
        early = self.create_rule(self.a)
        late = self.create_rule(self.b, robot="other-robot")
        preview = self.preview(early)
        for marker in ("乙项目", "外组私有标记", "other-robot"):
            self.assertNotIn(marker, json.dumps(preview, ensure_ascii=False))
        self.assertIn("工作台", preview["content"])
        self.transport.side_effect = TimeoutError
        self.assertEqual(self.send(early, preview).json()["status"], "unknown")
        # Unknown receipt must NOT burn daily quota: admin can retry after checking the group
        self.transport.side_effect = None
        self.transport.return_value = True
        retry_preview = self.preview(early)
        self.assertEqual([i["title"] for i in retry_preview["task_items"]], ["甲组工作"])
        self.assertEqual(self.send(early, retry_preview).json()["status"], "sent")
        # Different robot remains independent
        later = self.preview(late)
        self.assertEqual([i["title"] for i in later["task_items"]], ["外组私有标记"])
        self.assertEqual(self.send(late, later).json()["status"], "sent")
        self.assertEqual(self.transport.call_count, 3)

    def test_disabled_and_other_weekdays_excluded_and_changed_peer_invalidates_preview(self):
        self.task(self.a, -1, "本组")
        self.task(self.b, -1, "待合并")
        early = self.create_rule(self.a)
        peer = self.create_rule(self.b, enabled=False)
        self.create_rule(self.b, weekdays=[self.day.isoweekday() % 7 + 1])
        preview = self.preview(early)
        self.assertEqual([i["title"] for i in preview["task_items"]], ["本组"])
        self.assertEqual(preview["warnings"], [])
        SummaryPushRule.objects.filter(pk=peer["id"]).update(enabled=True)
        self.assertEqual(self.send(early, preview).status_code, 409)
        self.transport.assert_not_called()
        self.assertFalse(SummaryPushRun.objects.exists())

    def test_group_include_remediation_scope_does_not_leak_to_peer(self):
        event_group = ProjectGroup.objects.create(name="本组事件", kind="events")
        other_group = ProjectGroup.objects.create(name="外组事件", kind="events")
        for group in (event_group, other_group):
            project = Project.objects.create(name=group.name, reporter=self.user, group=group)
            event = ProjectEvent.objects.create(title="生产事件", project=project)
            case = EventRemediation.objects.create(manual_event=event, owner=self.user)
            RemediationTask.objects.create(remediation=case, title=group.name, assignee=self.user, plan="long",
                                           due_date=self.day - timedelta(days=1))
        self.task(self.a, -1, "本组")
        early = self.create_rule(self.a, include_remediation=False, project_group_ids=[])
        self.create_rule(self.b, project_group_ids=[event_group.pk])
        preview = self.preview(early)
        self.assertEqual({i["title"] for i in preview["task_items"]}, {"本组", "本组事件"})
        self.assertNotIn("外组事件", preview["content"])


    def test_beijing_new_year_changes_window_and_resets_daily_claim(self):
        before = datetime(2026, 12, 31, 15, 59, 59, tzinfo=UTC)
        after = before + timedelta(seconds=1)
        self.day = timezone.localdate(before)
        self.task(self.a, 0, "年底待办")
        self.task(self.a, 3, "一月三日")
        self.task(self.a, 4, "一月四日")
        with patch("ops.summary_push.timezone.now", return_value=before):
            self.client.force_login(self.user)
            due = self.create_rule(self.a, kind="due_soon_todo", weekdays=list(range(1, 8)))
            late = self.create_rule(self.a, weekdays=list(range(1, 8)))
            first = self.preview(due)
            self.assertEqual([i["title"] for i in first["task_items"]], ["年底待办", "一月三日"])
            self.assertEqual(self.send(due, first).json()["status"], "sent")
            self.assertEqual(self.preview(due)["task_items"], [])
        with patch("ops.summary_push.timezone.now", return_value=after):
            current = self.preview(late)
            self.assertEqual([i["title"] for i in current["overdue_items"]], ["年底待办"])
            self.assertEqual([i["title"] for i in current["due_soon_items"]], ["一月三日", "一月四日"])
            self.assertEqual(self.send(late, current).json()["status"], "sent")
            self.assertEqual(self.preview(due)["task_items"], [])
            self.assertEqual(self.transport.call_count, 2)

    def test_fair_round_robin_truncation_and_wecom_2048_byte_limit(self):
        people = [
            Person.objects.create(username=f"u{i}", first_name=f"成员{i}", push_mobile=f"1390000100{i}")
            for i in range(4)
        ]
        # First person has 25 overdue tasks; other 3 each have 2 overdue tasks
        for n in range(25):
            self.task(self.a, -5, f"大户长标题任务说明第{n}项用于检验企业微信字节截断", assignee=people[0])
        for i in range(1, 4):
            self.task(self.a, -2, f"成员{i}的关键阻塞任务", assignee=people[i])
        rule = self.create_rule(self.a, kind="overdue_todo")
        preview = self.preview(rule)
        content = preview["content"]
        self.assertLessEqual(len(content.encode("utf-8")), 2048)
        self.assertLessEqual(len(content.encode("utf-8")), 2000)
        self.assertNotIn("人未列出", content)
        for i in range(1, 4):
            self.assertIn(f"成员{i}的关键阻塞任务", content)

    def test_long_reminder_keeps_first_owner_and_omission_notice_within_2000_bytes(self):
        self.user.first_name = "名" * 150
        self.user.save(update_fields=["first_name"])
        self.task(self.a, -1, "逾期待办")
        rule = self.create_rule(self.a, message="提" * 500)
        preview = self.preview(rule)
        content = preview["content"]
        self.assertLessEqual(len(content.encode("utf-8")), 2000)
        self.assertTrue(content.startswith("提" * 100))
        self.assertIn("…（正文已截短）", content)
        self.assertIn(self.user.first_name, content)
        self.assertIn("…本群另有 1 项未展开", content)
        self.assertNotIn("人未列出", content)
        self.assertTrue(content.endswith("请登录工作台核对本人全部逾期和临期待办。"))
        self.assertEqual(self.send(rule, preview).json()["status"], "sent")
        self.assertEqual(self.transport.call_args.args[2:], (content, [self.user.push_mobile]))

    def test_omitted_owners_are_counted_without_changing_notification_targets(self):
        people = [
            Person.objects.create(username=f"owner{i}", first_name=str(i) + "📌" * 149,
                                  push_mobile=f"mock-{i}" if i != 2 else "")
            for i in range(3)
        ]
        for i, person in enumerate(people):
            self.task(self.a, i - 3, f"跟进事项{i}", assignee=person)
        self.task(self.a, -1, "额外事项", assignee=people[0])
        rule = self.create_rule(self.a, message="📌" * 500)
        preview = self.preview(rule)
        content = preview["content"]
        self.assertLessEqual(len(content.encode("utf-8")), 2000)
        self.assertNotIn("\ufffd", content)
        self.assertIn("正文已截短", content)
        self.assertIn("共 4 项待办，涉及 3 人", content)
        self.assertIn(people[0].first_name, content)
        self.assertNotIn(people[1].first_name, content)
        self.assertNotIn(people[2].first_name, content)
        self.assertIn("…本群另有 4 项未展开，2 人未列出", content)
        self.assertEqual(len(preview["recipients"]), 3)
        self.assertEqual(preview["missing_mobile_names"], [people[2].first_name])
        sent = self.send(rule, preview).json()
        self.assertEqual((sent["status"], sent["recipient_count"]), ("sent", 2))
        self.assertEqual(self.transport.call_args.args[2:], (content, ["mock-0", "mock-1"]))

    def test_tiny_message_budget_preserves_statistics_without_partial_marker(self):
        statistics = "共 50 项待办，涉及 12 人"
        for room in (0, 1, 8):
            with self.subTest(room=room):
                details = statistics + "\n" + "a" * (2000 - room - len(statistics.encode("utf-8")) - 1)
                content = _push_content(["提醒" * 50, *details.splitlines()])
                self.assertEqual(content, details)
                self.assertLessEqual(len(content.encode("utf-8")), 2000)

    def test_four_byte_message_fits_summary_and_empty_reminder_preview(self):
        message = "📌" * 500
        summary = self.create_rule(self.a, kind="summary", message=message)
        empty = self.create_rule(self.b, kind="due_soon_todo", message=message)
        for rule, label in ((summary, "总结周期"), (empty, "当前没有临期待办")):
            with self.subTest(kind=rule["kind"]):
                preview = self.preview(rule)
                content = preview["content"]
                self.assertLessEqual(len(content.encode("utf-8")), 2000)
                self.assertTrue(content.startswith("📌" * 100))
                self.assertIn("…（正文已截短）", content)
                self.assertNotIn("\ufffd", content)
                self.assertIn(label, content)
                if rule["kind"] == "summary":
                    self.assertIn("…另有 1 个项目，请登录系统查看。", content)
                    self.assertEqual(self.send(rule, preview).json()["status"], "sent")
                    self.assertEqual(self.transport.call_args.args[2:], (content, [self.user.push_mobile]))
        self.transport.assert_called_once()

    def test_summary_push_includes_event_project_member_reporter(self):
        ev_group = ProjectGroup.objects.create(name="事件专项组", kind="events")
        member = Person.objects.create(username="ev-rep", first_name="事件汇报员", role="member", push_mobile="13000002007")
        Project.objects.create(name="生产故障专项", reporter=member, group=ev_group)
        rule = self.client.post("/api/push/rules", {
            "name": "事件总结提醒", "group_id": "ev-bot", "kind": "summary",
            "project_group_ids": [ev_group.pk], "weekdays": [self.day.isoweekday()],
        }, content_type="application/json").json()
        preview = self.preview(rule)
        self.assertEqual([r["username"] for r in preview["recipients"]], ["ev-rep"])
        self.assertEqual(self.send(rule, preview).json()["status"], "sent")


class ConcurrentPushTests(TransactionTestCase):
    def test_disabled_manual_rules_share_in_flight_guard_but_do_not_merge(self):
        person = Person.objects.create(username="manual", push_mobile="mock")
        project = Project.objects.create(name="手动提醒", reporter=person)
        stage = Milestone.objects.create(project=project, title="进度")
        now = timezone.now()
        rules = []
        for kind, offset in (("overdue_todo", -1), ("due_soon_todo", 1)):
            Todo.objects.create(milestone=stage, title=kind, assignee=person,
                                end_date=timezone.localdate(now) + timedelta(days=offset))
            rules.append(SummaryPushRule.objects.create(
                name=kind, group_id="same", kind=kind, weekdays=list(range(1, 8)), time=time(0),
                enabled=False, message="提醒",
            ))
        start = Barrier(2)
        finish = Event()

        def dispatch(rule):
            try:
                start.wait(timeout=10)
                return deliver(rule.pk, now=now, request_key="manual:" + uuid4().hex, requested_version=1)
            finally:
                finish.set()
                connections.close_all()

        def hold_gateway(*args):
            self.assertTrue(finish.wait(10))
            return True

        with (patch.dict(os.environ, OPS_ROBOT_URL="http://robot.invalid/send"),
              patch("ops.summary_push.send_text", side_effect=hold_gateway) as transport,
              ThreadPoolExecutor(max_workers=2) as pool):
            runs = list(pool.map(dispatch, rules))
            self.assertCountEqual([r.status for r in runs], ["skipped", "sent"])
            transport.assert_called_once()
            sent = next(r for r in runs if r.status == "sent")
            other = next(r for r in rules if r.pk != sent.rule_id)
            self.assertIn(sent.rule_name, transport.call_args.args[2])
            self.assertNotIn(other.kind, transport.call_args.args[2])
            retry = deliver(other.pk, now=now, request_key="manual:" + uuid4().hex, requested_version=1)
            self.assertEqual(retry.status, "sent")
            self.assertIn(other.kind, transport.call_args.args[2])
            self.assertNotIn(sent.rule_name, transport.call_args.args[2])

    def test_manual_and_scheduled_mixed_reminders_share_one_claim(self):
        person = Person.objects.create(username="mixed", push_mobile="mock-mixed")
        project = Project.objects.create(name="提醒范围", reporter=person)
        stage = Milestone.objects.create(project=project, title="进度")
        now = timezone.now()
        for label, offset in [("已过期", -1), ("马上到期", 1)]:
            Todo.objects.create(milestone=stage, title=label, assignee=person,
                                end_date=timezone.localdate(now) + timedelta(days=offset))
        rules = [SummaryPushRule.objects.create(
            name=kind, group_id="mixed", kind=kind, weekdays=list(range(1, 8)), time=time(0),
            next_run_at=now, message="提醒",
        ) for kind in ("overdue_todo", "due_soon_todo")]

        def dispatch(rule):
            manual = {"request_key": "manual:" + uuid4().hex, "requested_version": 1}
            try:
                options = manual if rule.kind == "due_soon_todo" else {}
                return deliver(rule.pk, now=now, **options).status
            finally:
                connections.close_all()

        with (patch.dict(os.environ, OPS_ROBOT_URL="http://robot.invalid/send"),
              patch("ops.summary_push.send_text", return_value=True) as transport,
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertCountEqual(pool.map(dispatch, rules), ["skipped", "sent"])
            transport.assert_called_once()
            content = transport.call_args.args[2]
            self.assertEqual(content.count("已过期"), 1)
            self.assertEqual(content.count("马上到期"), 1)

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

    def test_repeated_request_during_gateway_call_reuses_the_committed_claim(self):
        sre = Person.objects.create(username="push-sre", role="sre", push_mobile="13000002008")
        Project.objects.create(name="并发项目", reporter=sre)
        rule = SummaryPushRule.objects.create(name="专用", group_id="group", weekdays=[5], time=time(16),
                                              message="请填总结", enabled=False)
        entered = Event()
        finish = Event()
        key = "manual:" + uuid4().hex

        def dispatch():
            try:
                return deliver(rule.pk, now=timezone.now(), operator="admin", request_key=key, requested_version=1)
            finally:
                connections.close_all()

        def hold_gateway(*args):
            entered.set()
            self.assertTrue(finish.wait(10))
            return True

        with (patch.dict(os.environ, OPS_ROBOT_URL="http://robot.invalid/send"),
              patch("ops.summary_push.send_text", side_effect=hold_gateway) as transport,
              ThreadPoolExecutor(max_workers=2) as pool):
            first = pool.submit(dispatch)
            try:
                self.assertTrue(entered.wait(10))
                second = pool.submit(dispatch).result(timeout=5)
                self.assertEqual(second.status, "sending")
            finally:
                finish.set()
            completed = first.result(timeout=5)
        self.assertEqual(completed.pk, second.pk)
        self.assertEqual(completed.status, "sent")
        transport.assert_called_once()
        self.assertEqual(SummaryPushRun.objects.count(), 1)
