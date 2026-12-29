from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from docx import Document
from django.test import RequestFactory, TestCase
from django.utils import timezone

from .incident_collector import store_incident
from .test_jira_fixture import with_local_jira
from .models import Audit, Milestone, Person, Project, ProjectGroup, RemediationJira, RemediationTask, Todo


class IncidentReportLifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.sre = Person.objects.create(username="sre_owner", first_name="值班SRE", role="sre")
        cls.peer_sre = Person.objects.create(username="sre_peer", first_name="评审SRE", role="sre")
        cls.member = Person.objects.create(username="dev_member", first_name="研发同学", role="member")
        ev_group = ProjectGroup.objects.get(kind="events")
        cls.event_proj = Project.objects.create(
            name="核心生产事件维护", reporter=cls.sre, group=ev_group, event_system_ids=["CORE-ACT"]
        )
        cls.event_proj.followers.add(cls.peer_sre)

        cls.now = timezone.now()
        store_incident(
            "CORE-ACT",
            [cls.event_proj.pk],
            "INC-20261210-1",
            {
                "reason": "01:16经监控发现，EOD_1日终批前批次执行异常，暂无业务影响。",
                "affected_service": "EOD_1日终批前批次延迟至1:44结束，eod_2延迟至1:45启动",
                "handle_process": "1、手动触发批次任务往下执行；2、拉起临时批次执行 DB_25_1 与 DB23 日终提前批次",
                "level": "P2",
                "reason_type": "变更配置遗漏",
                "occurred_at": cls.now - timedelta(hours=2),
            },
        )
        cls.ev = cls.event_proj.events.get()
        cls.base = f"/api/projects/{cls.event_proj.pk}/events/{cls.ev.pk}"

    def post_json(self, path, payload, code=200):
        resp = self.client.post(path, payload, content_type="application/json")
        self.assertEqual(resp.status_code, code, resp.content[:500])
        return resp.json() if resp.content else None

    def patch_json(self, path, payload, code=200):
        resp = self.client.patch(path, payload, content_type="application/json")
        self.assertEqual(resp.status_code, code, resp.content[:500])
        return resp.json() if resp.content else None

    def checked_report(self):
        self.client.force_login(self.sre)
        data = self.client.get(f"{self.base}/remediation").json()
        with patch("ops.incident_report.evaluate_report_quality", return_value={"passed": True, "score": 5}):
            data = self.post_json(f"{self.base}/report/sre-approve", {"version": data["version"]})
        self.assertEqual(data["report_stage"], "ai_checked")
        return data

    def test_plan_item_cannot_reuse_gateway_key_owned_by_ordinary_todo(self):
        self.client.force_login(self.sre)
        project = Project.objects.create(name="普通项目", reporter=self.sre)
        ms = Milestone.objects.create(project=project, title="计划")
        Todo.objects.create(milestone=ms, title="已核实", assignee=self.sre, jira_gateway=True,
                            jira_key="YWFW-39", sync_state="synced")
        today = timezone.localdate().isoformat()
        result = self.post_json(f"{self.base}/report/plan-item-task", {
            "plan": "short", "item": {"title": "加固", "assignee": self.member.username,
                                       "start_date": today, "end_date": today, "jira_key": "YWFW-39"},
        }, code=409)
        self.assertIn("普通待办", result["error"])
        self.assertFalse(RemediationJira.objects.filter(jira_key="YWFW-39").exists())
        self.assertFalse(RemediationTask.objects.filter(title="加固").exists())

    def test_member_owner_can_prepare_report_and_tasks_but_cannot_review_or_publish(self):
        from .incident_report import QUALITY_CRITERIA

        path = f"{self.base}/remediation"
        report = f"{self.base}/report"
        self.client.force_login(self.sre)
        data = self.patch_json(path, {"version": 0, "owner": self.member.username})
        self.client.force_login(self.member)
        data = self.patch_json(report, {"version": data["version"], "scenario": "确认延迟", "handling": "已恢复"})
        self.assertTrue(data["can_manage"])
        self.assertEqual(data["report_data"]["scenario"], "确认延迟")
        self.post_json(path + "/tasks", {"title": "核对恢复记录", "assignee": self.member.username,
                                         "plan": "short"}, 201)
        data = self.client.get(path).json()
        self.assertEqual(data["tasks"][0]["title"], "核对恢复记录")
        data = self.post_json(report + "/sre-approve", {"version": data["version"], "auto_ai_review": False})
        data = self.post_json(report + "/quality-review", {
            "version": data["version"],
            "items": [{"key": key, "answer": "na"} for key, _, _ in QUALITY_CRITERIA],
        })
        self.assertEqual(data["report_stage"], "ai_checked")
        data = self.post_json(report + "/quality-review", {
            "version": data["version"], "items": [{"key": "scenario_clear", "answer": True}],
        })
        self.assertFalse(data["can_group_review"])
        for decision in ("approve", "reject"):
            self.post_json(report + "/group-review", {
                "version": data["version"], "decision": decision, "comment": "核对",
                "participants": [self.sre.username, self.admin.username],
            }, 403)
        unchanged = self.client.get(path).json()
        for field in ("version", "report_stage", "sre_group_review", "report_published_at", "quality_review"):
            self.assertEqual(unchanged[field], data[field])
        self.assertFalse(Audit.objects.filter(action="report_group_review").exists())

        self.client.force_login(self.admin)
        published = self.post_json(report + "/group-review", {"version": data["version"], "decision": "approve"})
        self.assertTrue(published["can_group_review"])
        self.assertEqual(published["report_stage"], "published")
        self.assertEqual(published["sre_group_review"]["reviewer"], self.admin.username)
        self.client.force_login(self.member)
        draft = self.patch_json(report, {"version": published["version"], "scenario": "补充调查结果"})
        self.assertEqual(draft["report_stage"], "draft")
        self.assertIsNone(draft["report_published_at"])
        self.assertTrue(draft["can_manage"])
        self.assertFalse(draft["can_group_review"])

    def test_final_review_uses_system_role_not_project_membership_or_legacy_admin(self):
        data = self.checked_report()
        path = f"{self.base}/report/group-review"
        payload = {"version": data["version"], "decision": "reject", "comment": "请补充时间线"}
        legacy = Person.objects.create(username="former_admin", role="admin")
        self.client.force_login(legacy)
        self.post_json(path, payload, 403)
        reviewer = Person.objects.create(username="outside_sre", role="sre")
        self.client.force_login(reviewer)
        detail = self.client.get(f"{self.base}/remediation").json()
        self.assertFalse(detail["can_manage"])
        self.assertTrue(detail["can_group_review"])
        self.patch_json(f"{self.base}/report", {"version": data["version"], "scenario": "编辑正文"}, 403)
        rejected = self.post_json(path, payload)
        self.assertEqual(rejected["report_stage"], "draft")
        self.assertEqual(rejected["sre_group_review"]["reviewer"], reviewer.username)
        self.assertEqual(Audit.objects.get(action="report_group_review").actor, reviewer.username)

    def test_final_review_rechecks_actor_when_role_or_status_changed_during_request(self):
        from .incident_report import group_review

        data = self.checked_report()
        for changes in ({"role": "member"}, {"is_active": False}):
            with self.subTest(changes=changes):
                req = RequestFactory().post(f"{self.base}/report/group-review", {
                    "version": data["version"], "decision": "approve",
                }, content_type="application/json")
                req.user = self.sre
                Person.objects.filter(pk=self.sre.pk).update(role="sre", is_active=True)
                Person.objects.filter(pk=self.sre.pk).update(**changes)
                self.assertEqual(group_review(req, self.event_proj.pk, self.ev.pk).status_code, 403)
        self.assertFalse(Audit.objects.filter(action="report_group_review").exists())

    def test_scheduling_an_approved_plan_preserves_review_but_new_content_requires_review(self):
        self.client.force_login(self.sre)
        data = self.patch_json(f"{self.base}/report", {
            "version": 0, "scenario": "已确认", "handling": "已恢复",
            "short_plan_items": [{"title": "核对运行记录"}], "long_plan_items": [],
        })
        data = self.checked_report()
        data = self.post_json(f"{self.base}/report/group-review", {"version": data["version"], "decision": "approve"})
        before = data["report_published_at"]
        item = {"title": "核对运行记录", "assignee": self.sre.username,
                "start_date": "2026-12-23", "end_date": "2026-12-24"}
        saved = self.patch_json(f"{self.base}/report", {"version": data["version"], "short_plan_items": [item]})
        self.assertEqual(saved["report_stage"], "published")
        for key in ("quality_review", "sre_group_review", "report_published_at"):
            self.assertEqual(saved[key], data[key])
        done = self.post_json(f"{self.base}/report/plan-item-task", {
            "version": saved["version"], "plan": "short", "index": 0, "item": item, "create_jira": False,
        }, 201)["detail"]
        self.assertEqual(done["report_stage"], "published")
        self.assertEqual(done["report_published_at"], before)
        draft = self.patch_json(f"{self.base}/report", {"version": done["version"], "scenario": "调查结论变更"})
        self.assertEqual(draft["report_stage"], "draft")
        self.assertIsNone(draft["report_published_at"])

    def test_only_changed_quality_answers_preserve_non_blocking_review(self):
        self.client.force_login(self.sre)
        path = f"{self.base}/report"
        answer = {"key": "scenario_clear", "answer": True}
        with patch("ops.incident_report.evaluate_report_quality", return_value={
            "passed": True, "score": 5, "items": [{**answer, "reason": "评审依据"}],
        }):
            data = self.post_json(path + "/sre-approve", {"version": 0})
        data = self.post_json(path + "/group-review", {"version": data["version"], "decision": "approve"})
        same = self.patch_json(path, {"version": data["version"], "quality_items": [answer]})
        self.assertEqual(same["report_stage"], "published")
        self.assertEqual(same["quality_review"]["items"][0]["reason"], "评审依据")
        self.patch_json(path, {"version": same["version"], "quality_items": [{"key": [], "answer": True}]}, 400)
        # A pre-upgrade client may echo the current answers, but cannot regrade a published revision.
        self.patch_json(path, {"version": same["version"], "quality_items": [{**answer, "answer": "na"}]}, 400)
        after = self.client.get(f"{self.base}/remediation").json()
        for key in ("version", "report_stage", "quality_review", "report_published_at"):
            self.assertEqual(after[key], same[key])

    def test_ai_review_aggregates_answers_and_other_sections_before_reporting_success(self):
        from .incident_report import QUALITY_CRITERIA, evaluate_report_quality

        response = {
            "items": [{"key": key, "answer": True, "passed": True} for key, _, _ in QUALITY_CRITERIA],
            "extra_issues": ["分析过程缺失"],
            "passed": True,
            "summary": "已全部通过",
        }
        with (
            patch("ops.incident_report._resolve_llm", return_value={"model": "synthetic"}),
            patch("ops.incident_report._run_llm_json", return_value=response),
            patch("ops.incident_report.model_selection.identity", return_value={}),
        ):
            result = evaluate_report_quality(self.sre, self.ev, {})
            self.assertEqual(result["checked_by"], "ai")
            self.assertEqual(result["score"], 5)
            self.assertFalse(result["passed"])
            self.assertEqual(result["status"], "failed")
            self.assertIn("分析过程缺失", result["summary"])
            self.assertNotIn("已全部通过", result["summary"])
            response["items"][0]["passed"] = "false"
            response["extra_issues"] = []
            result = evaluate_report_quality(self.sre, self.ev, {})
            self.assertEqual(result["score"], 4)
            self.assertFalse(result["passed"])
            self.assertFalse(result["items"][0]["passed"])

    def test_clean_str_formats_list_and_stringified_list_handling(self):
        from .incident_report import _clean_str
        self.assertEqual(_clean_str(["步骤1：止损", "步骤2：恢复"]), "步骤1：止损\n步骤2：恢复")
        self.assertEqual(_clean_str("['【待SRE补充】动作1', '【待SRE补充】动作2']"), "【待SRE补充】动作1\n【待SRE补充】动作2")

    def test_rejection_and_edits_cannot_reuse_a_passing_review(self):
        data = self.checked_report()
        review = f"{self.base}/report/group-review"
        rejected = self.post_json(review, {"version": data["version"], "decision": "reject", "comment": "核实"})
        self.post_json(review, {"version": rejected["version"], "decision": "approve"}, 400)
        self.assertFalse(rejected["quality_review"].get("passed"))
        data = self.checked_report()
        edited = self.patch_json(f"{self.base}/report", {"version": data["version"], "scenario": "改动后的事实"})
        self.assertEqual(edited["report_stage"], "draft")
        self.assertFalse(edited["quality_review"].get("passed"))
        self.assertFalse(edited["report_data"].get("sre_reviewed_at"))
        self.post_json(review, {"version": edited["version"], "decision": "approve"}, 400)
        self.post_json(f"{self.base}/report/ai-review", {"version": edited["version"]}, 400)

    def test_publication_is_bound_to_the_reviewed_revision(self):
        data = self.checked_report()
        review = f"{self.base}/report/group-review"
        data = self.post_json(review, {"version": data["version"], "decision": "approve"})
        self.post_json(review, {"version": data["version"], "decision": "approve"}, 400)
        data = self.patch_json(f"{self.base}/remediation", {"version": data["version"], "long_plan": "变更长期计划"})
        self.assertEqual(data["report_stage"], "draft")
        self.assertIsNone(data["report_published_at"])
        self.assertFalse(data["quality_review"].get("passed"))
        self.assertFalse(data["sre_group_review"].get("status") == "approved")
        self.assertEqual(data["sre_group_review"]["history"][0]["decision"], "approve")
        self.post_json(review, {"version": data["version"], "decision": "approve"}, 400)
        data = self.checked_report()
        data = self.post_json(review, {"version": data["version"], "decision": "approve"})
        data = self.post_json(f"{self.base}/report/ai-draft", {"version": data["version"], "model_id": "local"})
        self.assertEqual(data["report_stage"], "draft")
        self.assertIsNone(data["report_published_at"])
        self.assertEqual(len(data["sre_group_review"]["history"]), 2)

    def test_quality_requires_manual_review_and_concurrent_draft_is_rejected(self):
        self.client.force_login(self.sre)
        data = self.client.get(f"{self.base}/remediation").json()
        self.post_json(f"{self.base}/report/ai-review", {"version": data["version"]}, 400)
        for route in ("ai-draft", "ai-review"):
            self.post_json(f"{self.base}/report/{route}", {}, 409)
        def generate(*args, **kwargs):
            self.patch_json(f"{self.base}/report", {"version": data["version"], "scenario": "其他人的版本"})
            return {"scenario": "旧内容"}
        with patch("ops.incident_report.generate_report_draft", side_effect=generate):
            self.post_json(f"{self.base}/report/ai-draft", {"version": data["version"]}, 409)
        self.assertEqual(self.client.get(f"{self.base}/remediation").json()["report_data"]["scenario"], "其他人的版本")

    @with_local_jira
    def test_auto_seed_and_full_report_lifecycle_and_auto_tasks(self):
        self.client.force_login(self.sre)

        # 1. Pulled incident automatically gets v1 7-section report seeded from reason & handle_process
        detail = self.client.get(f"{self.base}/remediation").json()
        self.assertEqual(detail["report_stage"], "draft")
        self.assertIn("EOD_1", detail["report_data"]["scenario"])
        self.assertIn("手动触发批次任务", detail["report_data"]["handling"])

        # 2. AI draft endpoint (offline/template fallback works cleanly when no LLM is configured)
        detail = self.post_json(f"{self.base}/report/ai-draft", {"version": detail["version"], "model_id": "local"})
        self.assertEqual(detail["report_stage"], "draft")
        self.assertGreaterEqual(detail["version"], 1)

        # 3. SRE edits all 7 sections including structured short_plan_items & long_plan_items (跟进人、事、开始时间、结束时间)
        today_str = timezone.localdate().isoformat()
        short_end = (timezone.localdate() + timedelta(days=5)).isoformat()
        long_end = (timezone.localdate() + timedelta(days=20)).isoformat()
        detail = self.patch_json(
            f"{self.base}/report",
            {
                "version": detail["version"],
                "scenario": "01:16经监控发现，EOD_1_日终批前批次执行异常（S新核心_账户处理，A+级系统），暂无直接业务交易影响。",
                "conclusion": "原因为变更 ACT-CHG-20261208-0001 调整日终批前任务时遗漏上下游连线，导致批次未自动衔接。",
                "handling": "1、手动终止异常节点并重新触发往下执行；\n2、拉起临时批次执行 DB_25_1 与 DB23_日终提前批次，1:44 恢复完成。",
                "short_plan_items": [
                    {
                        "title": "变更操作做双人复核并补充一键恢复脚本",
                        "assignee": self.member.username,
                        "start_date": today_str,
                        "end_date": short_end,
                        "priority": "high",
                    },
                    {
                        "title": "增加长时间（15分钟）未刷新日志监控告警",
                        "assignee": self.sre.username,
                        "start_date": today_str,
                        "end_date": short_end,
                        "priority": "high",
                    },
                ],
                "long_plan_items": [
                    {
                        "title": "批次编排增加链路完整性自动校验服务化能力",
                        "assignee": self.member.username,
                        "start_date": today_str,
                        "end_date": long_end,
                        "priority": "medium",
                    },
                    {
                        "title": "ACT 批处理图形编排自动化导入导出",
                        "assignee": self.peer_sre.username,
                        "start_date": today_str,
                        "end_date": long_end,
                        "priority": "medium",
                    },
                ],
                "impact_scope": "EOD_1 日终批前批次延迟至 1:44 结束，eod_2 延迟至 1:45 启动，无客户交易业务影响。",
                "timeline": [
                    {"time": "0:40", "actor": "批处理巡检工具", "action": "推送 EOD_1 运行 35 分钟未结束告警"},
                    {"time": "1:16", "actor": "值班SRE", "action": "确认异常并手动触发批次恢复"},
                    {"time": "1:45", "actor": "系统SRE", "action": "启动 eod_2 批次，恢复正常"},
                ],
                "analysis_path": "从 0:40 收到巡检告警到 0:42 定位连线遗漏耗时 2 分钟，通过查看批处理依赖图确认断点。",
            },
        )
        self.assertEqual(detail["short_plan"], detail["report_data"]["short_plan"])
        self.assertEqual(detail["long_plan"], detail["report_data"]["long_plan"])
        self.assertIn("跟进人：研发同学", detail["short_plan"])
        self.assertIn(f"开始时间：{today_str}", detail["short_plan"])
        self.assertIn(f"结束时间：{short_end}", detail["short_plan"])
        self.assertEqual(len(detail["report_data"]["short_plan_items"]), 2)
        self.assertEqual(len(detail["report_data"]["long_plan_items"]), 2)

        # 4. SRE manual approval -> automatically runs 5-item AI quality audit and passes -> ai_checked
        detail = self.post_json(
            f"{self.base}/report/sre-approve",
            {"version": detail["version"], "auto_ai_review": True, "model_id": "local"},
        )
        self.assertTrue(detail["quality_review"]["passed"], detail["quality_review"])
        self.assertEqual(detail["quality_review"]["score"], 5)
        self.assertEqual(len(detail["quality_review"]["items"]), 5)
        self.assertEqual(detail["report_stage"], "ai_checked")

        # 5. Peer SRE group review: reject first -> returns to draft, then re-check & approve -> published
        self.client.force_login(self.peer_sre)
        detail = self.post_json(
            f"{self.base}/report/group-review",
            {"version": detail["version"], "decision": "reject", "comment": "请补充回滚验证细节", "participants": ["评审SRE"]},
        )
        self.assertEqual(detail["report_stage"], "draft")
        self.assertEqual(detail["sre_group_review"]["status"], "rejected")

        self.client.force_login(self.sre)
        self.post_json(f"{self.base}/report/ai-review", {"version": detail["version"], "model_id": "local"}, 400)
        detail = self.post_json(f"{self.base}/report/sre-approve", {"version": detail["version"], "auto_ai_review": False})
        self.assertEqual(detail["report_stage"], "sre_approved")
        detail = self.post_json(f"{self.base}/report/ai-review", {"version": detail["version"], "model_id": "local"})
        self.assertEqual(detail["report_stage"], "ai_checked")

        self.client.force_login(self.peer_sre)
        detail = self.post_json(
            f"{self.base}/report/group-review",
            {
                "version": detail["version"],
                "decision": "approve",
                "comment": "评审通过，同意输出正式事件报告",
                "participants": ["值班SRE", "评审SRE"],
            },
        )
        self.assertEqual(detail["report_stage"], "published")
        self.assertIsNotNone(detail["report_published_at"])

        # 6. Export Markdown & Word report
        md_resp = self.client.get(f"{self.base}/report/export?format=md")
        self.assertEqual(md_resp.status_code, 200)
        md_text = md_resp.content.decode("utf-8")
        for heading in ("质量测评表单", "一、场景描述", "二、结论", "三、处置方式", "四、改进计划", "五、影响范围", "六、事件发生过程", "七、事件分析过程"):
            self.assertIn(heading, md_text)

        docx_resp = self.client.get(f"{self.base}/report/export?format=docx")
        self.assertEqual(docx_resp.status_code, 200)
        word_doc = Document(BytesIO(docx_resp.content))
        joined = "\n".join(p.text for p in word_doc.paragraphs)
        self.assertIn("一、场景描述", joined)
        self.assertIn("四、改进计划", joined)
        self.assertIn("# " + word_doc.paragraphs[0].text, md_text)
        self.assertIn("> " + word_doc.paragraphs[1].text, md_text)
        self.assertIn("报告发布：", word_doc.paragraphs[1].text)
        self.assertNotIn("未正式发布", word_doc.paragraphs[1].text)
        for table in word_doc.tables[1:3]:
            self.assertEqual(table.rows[0].cells[5].text, "优先级")
            for row in table.rows[1:]:
                self.assertIn(row.cells[5].text, ("紧急", "高", "中", "低"))
                self.assertIn(" | ".join(c.text for c in row.cells), md_text)

        # 7. AI extract tasks preserves assignee, start_date & due_date and batch-creates tasks + Jira queue
        self.client.force_login(self.sre)
        extracted = self.post_json(f"{self.base}/report/ai-tasks", {"model_id": "local"})
        self.assertGreaterEqual(len(extracted["tasks"]), 4)
        self.assertEqual(extracted["tasks"][0]["assignee"], self.member.username)
        self.assertEqual(extracted["tasks"][0]["start_date"], today_str)
        self.assertEqual(extracted["tasks"][0]["due_date"], short_end)
        short_cnt = sum(1 for t in extracted["tasks"] if t["plan"] == "short")
        long_cnt = sum(1 for t in extracted["tasks"] if t["plan"] == "long")
        self.assertGreaterEqual(short_cnt, 2)
        self.assertGreaterEqual(long_cnt, 2)

        batch_payload = [
            {
                "plan": t["plan"],
                "title": t["title"],
                "assignee": t["assignee"],
                "priority": t["priority"],
                "start_date": t["start_date"],
                "due_date": t["due_date"],
                "create_jira": True,
            }
            for t in extracted["tasks"][:3]
        ]
        self.post_json(f"{self.base}/report/batch-tasks", {"tasks": batch_payload}, code=400)
        batch_res = self.post_json(f"{self.base}/report/batch-tasks",
                                   {"version": detail["version"], "tasks": batch_payload}, code=201)
        self.assertEqual(batch_res["created"], 3)
        self.assertEqual(RemediationTask.objects.count(), 3)
        self.assertEqual(RemediationJira.objects.count(), 3)
        first_jira = RemediationJira.objects.order_by("pk").first()
        self.assertEqual(first_jira.payload.get("start_date"), today_str)
        self.assertEqual(first_jira.payload.get("end_date"), short_end)

        # 8. Remediation list reflects report_stage & short/long task counts
        rows = self.client.get(f"/api/projects/{self.event_proj.pk}/remediations").json()
        self.assertEqual(rows[0]["report_stage"], "published")
        self.assertTrue(rows[0]["quality_passed"])
        self.assertEqual(rows[0]["total"], 3)

    @with_local_jira
    def test_idea_only_plan_save_optional_jira_and_single_item_generation(self):
        self.client.force_login(self.sre)
        detail = self.client.get(f"{self.base}/remediation").json()

        # 4A: Save idea-only plan items (only title, blank assignee & start/end dates) + 4B optional jira_key
        detail = self.patch_json(
            f"{self.base}/report",
            {
                "version": detail["version"],
                "scenario": "01:16经监控发现，EOD_1_日终批前批次执行异常，暂无直接业务交易影响。",
                "conclusion": "原因为变更调整日终批前任务时遗漏上下游连线导致阻塞。",
                "handling": "1、手动终止异常节点并重新触发往下执行；2、补充一键恢复脚本并验证恢复。",
                "short_plan_items": [
                    {
                        "title": "先记录想法：补充一键恢复脚本与双人复核清单",
                        "assignee": "",
                        "start_date": "",
                        "end_date": "",
                        "priority": "high",
                        "jira_key": "",
                    },
                    {
                        "title": "绑定已有 Jira 的短期加固任务",
                        "assignee": "",
                        "start_date": "",
                        "end_date": "",
                        "priority": "high",
                        "jira_key": "OPS-2026-901",
                    },
                ],
                "long_plan_items": [
                    {
                        "title": "建设链路完整性自动校验服务化平台能力",
                        "assignee": "",
                        "start_date": "",
                        "end_date": "",
                        "priority": "medium",
                        "jira_key": "",
                    },
                ],
                "impact_scope": "EOD_1 批次延迟 28 分钟，无客户交易业务影响。",
                "timeline": [{"time": "01:16", "actor": "值班SRE", "action": "发现异常并处置"}],
                "analysis_path": "从 01:16 到 01:18 耗时 2 分钟定位依赖连线遗漏。",
            },
        )
        sp_items = detail["report_data"]["short_plan_items"]
        self.assertEqual(len(sp_items), 2)
        self.assertEqual(sp_items[0]["assignee"], "")
        self.assertEqual(sp_items[0]["start_date"], "")
        self.assertEqual(sp_items[0]["end_date"], "")
        self.assertEqual(sp_items[1]["jira_key"], "OPS-2026-901")

        # Approve & AI check still passes cleanly with idea-only items
        detail = self.post_json(
            f"{self.base}/report/sre-approve",
            {"version": detail["version"], "auto_ai_review": True, "model_id": "local"},
        )
        self.assertEqual(detail["report_stage"], "ai_checked")

        # 4C: Confirm single row 0 (auto-queues Jira) without altering report_stage
        today_str = timezone.localdate().isoformat()
        end_str = (timezone.localdate() + timedelta(days=5)).isoformat()
        res0 = self.post_json(
            f"{self.base}/report/plan-item-task",
            {
                "version": detail["version"],
                "plan": "short",
                "index": 0,
                "item": {
                    "title": sp_items[0]["title"],
                    "assignee": self.member.username,
                    "start_date": today_str,
                    "end_date": end_str,
                    "priority": "high",
                    "jira_key": "",
                },
                "create_jira": True,
            },
            code=201,
        )
        self.assertTrue(res0["jira_queued"])
        self.assertFalse(res0["jira_bound"])
        self.assertEqual(res0["detail"]["report_stage"], "ai_checked")
        self.assertEqual(res0["detail"]["report_data"]["short_plan_items"][0]["task_id"], res0["task"]["id"])
        self.assertEqual(res0["detail"]["report_data"]["short_plan_items"][0]["sync_state"], "queued")

        # Duplicate generation on the same row is rejected cleanly
        dup_resp = self.client.post(
            f"{self.base}/report/plan-item-task",
            {
                "version": res0["detail"]["version"],
                "plan": "short",
                "index": 0,
                "item": {
                    "title": sp_items[0]["title"],
                    "assignee": self.member.username,
                    "start_date": today_str,
                    "end_date": end_str,
                    "priority": "high",
                },
            },
            content_type="application/json",
        )
        self.assertEqual(dup_resp.status_code, 400)

        # 4B + 4C: Confirm single row 1 with pre-filled manual jira_key -> binds Jira directly as synced
        res1 = self.post_json(
            f"{self.base}/report/plan-item-task",
            {
                "version": res0["detail"]["version"],
                "plan": "short",
                "index": 1,
                "item": {
                    "title": sp_items[1]["title"],
                    "assignee": self.sre.username,
                    "start_date": today_str,
                    "end_date": end_str,
                    "priority": "high",
                    "jira_key": "OPS-2026-901",
                },
                "create_jira": True,
            },
            code=201,
        )
        self.assertTrue(res1["jira_bound"])
        self.assertFalse(res1["jira_queued"])
        self.assertEqual(res1["task"]["jira_key"], "OPS-2026-901")
        self.assertEqual(res1["task"]["sync_state"], "synced")
        self.assertEqual(res1["detail"]["report_data"]["short_plan_items"][1]["jira_key"], "OPS-2026-901")
        self.assertEqual(RemediationTask.objects.count(), 2)
        self.assertEqual(RemediationJira.objects.count(), 2)

        # Markdown export includes Jira column & bound key
        md_text = self.client.get(f"{self.base}/report/export?format=md").content.decode("utf-8")
        self.assertIn("Jira 任务", md_text)
        self.assertIn("OPS-2026-901", md_text)

    def test_three_state_quality_review_manual_override_and_non_blocking_group_review(self):
        self.client.force_login(self.sre)
        detail = self.client.get(f"{self.base}/remediation").json()
        # Save a minimal report that misses one-click recovery & service-ization so AI flags warnings
        detail = self.patch_json(
            f"{self.base}/report",
            {
                "version": detail["version"],
                "scenario": "监控告警 EOD_1 批处理卡住，影响批次耗时，无直接客户交易损失。",
                "conclusion": "变更连线遗漏导致批次等待。",
                "handling": "1、值班人员手动触发恢复继续执行。",
                "short_plan_items": [{"title": "补充值班检查项", "priority": "medium"}],
                "long_plan_items": [],
                "impact_scope": "批次结束时间延后 10 分钟，无业务影响。",
                "timeline": [{"time": "01:00", "actor": "值班SRE", "action": "人工恢复完成"}],
                "analysis_path": "查看日志定位连线遗漏。",
            },
        )
        # Non-blocking AI quality review: even with warnings (passed=False), stage reaches ai_checked
        detail = self.post_json(
            f"{self.base}/report/sre-approve",
            {"version": detail["version"], "auto_ai_review": True, "model_id": "local"},
        )
        self.assertEqual(detail["report_stage"], "ai_checked")
        self.assertFalse(detail["quality_review"]["passed"])

        # Manual override to 'na' (不涉及) succeeds and updates passed & na_count
        detail = self.post_json(
            f"{self.base}/report/quality-review",
            {
                "version": detail["version"],
                "items": [
                    {"key": "scenario_clear", "answer": True},
                    {"key": "business_impact", "answer": "na"},
                    {"key": "steps_clear", "answer": True},
                    {"key": "one_click_recovery", "answer": "na"},
                    {"key": "service_capability", "answer": "na"},
                ],
            },
        )
        qr = detail["quality_review"]
        self.assertTrue(qr["passed"])
        self.assertTrue(qr["manually_adjusted"])
        self.assertEqual(qr["na_count"], 3)
        self.assertEqual(detail["report_stage"], "ai_checked")

        # Markdown export renders 3-state 不涉及 column
        md_text = self.client.get(f"{self.base}/report/export?format=md").content.decode("utf-8")
        self.assertIn("不涉及", md_text)

        # Even if user manually sets an item to False (not passed), group_review still allows approving
        detail = self.post_json(
            f"{self.base}/report/quality-review",
            {
                "version": detail["version"],
                "items": [{"key": "one_click_recovery", "answer": False}],
            },
        )
        self.assertFalse(detail["quality_review"]["passed"])

        self.client.force_login(self.peer_sre)
        detail = self.post_json(
            f"{self.base}/report/group-review",
            {
                "version": detail["version"],
                "decision": "approve",
                "comment": "已人工核对，无需强制质检通过，同意输出报告",
                "participants": ["评审SRE"],
            },
        )
        self.assertEqual(detail["report_stage"], "published")

    def test_meeting_selective_event_ids_pulls_only_chosen_event_and_survives_lock(self):
        from .models import Meeting, ProjectEvent
        ev2 = ProjectEvent.objects.create(
            project=self.event_proj,
            title="第二起指定过会事件",
            description="用于验证会议按单个事件拉取",
            recorder=self.sre,
            occurred_at=timezone.now() - timedelta(days=40),
        )
        today = timezone.localdate()
        self.client.force_login(self.sre)
        created = self.post_json(
            "/api/meetings",
            {
                "kind": "week",
                "title": "选择单起事件测试会",
                "start_date": str(today - timedelta(days=6)),
                "end_date": str(today),
                "scheduled_at": timezone.now().isoformat(),
                "place": "2706",
                "attendees": [self.sre.username],
            },
            code=201,
        )
        # Update agenda to select ONLY ev2 (even though ev2 occurred 40 days ago outside period!)
        updated = self.post_json(
            f"/api/meetings/{created['id']}/agenda",
            {
                "version": created["version"],
                "items": [{"project_id": self.event_proj.pk, "minutes": 10, "event_ids": [ev2.pk]}],
                "excluded_ids": [],
            },
        )
        ev_proj_row = next(p for p in updated["projects"] if p["id"] == self.event_proj.pk)
        self.assertEqual(ev_proj_row["selected_event_ids"], [ev2.pk])
        self.assertEqual([e["id"] for e in ev_proj_row["meeting_events"]], [ev2.pk])
        self.assertIn("会议指定事件", ev_proj_row["meeting_events"][0]["reasons"])

        # Lock meeting preserves selected_event_ids
        locked = self.post_json(
            f"/api/meetings/{created['id']}/lock",
            {"version": updated["version"]},
        )
        locked_proj_row = next(p for p in locked["projects"] if p["id"] == self.event_proj.pk)
        self.assertEqual(locked_proj_row["selected_event_ids"], [ev2.pk])
        self.assertEqual([e["id"] for e in locked_proj_row["meeting_events"]], [ev2.pk])
        self.assertTrue(Meeting.objects.filter(pk=created["id"]).exists())

    def test_quality_review_guards_stage_permissions_version_and_unreviewed_fabrication(self):
        outsider_sre = Person.objects.create(username="sre_outsider", first_name="旁听SRE", role="sre")
        # 0. Ordinary member without manage/group-review permission gets 403
        self.client.force_login(self.member)
        self.post_json(
            f"{self.base}/report/quality-review",
            {"version": 0, "items": [{"key": "business_impact", "answer": "na"}]},
            code=403,
        )
        # 1. Draft stage cannot be hijacked by outsider SRE or manager via quality-review
        self.client.force_login(outsider_sre)
        self.post_json(
            f"{self.base}/report/quality-review",
            {"version": 0, "items": [{"key": "business_impact", "answer": "na"}]},
            code=400,
        )
        # Missing version is rejected with 409
        self.client.force_login(self.sre)
        self.post_json(
            f"{self.base}/report/quality-review",
            {"items": [{"key": "business_impact", "answer": "na"}]},
            code=409,
        )
        # Manager saves valid content and runs sre-approve without auto AI review (sre_approved, empty quality_review)
        detail = self.patch_json(
            f"{self.base}/report",
            {
                "version": 0,
                "scenario": "日终批处理阻塞告警",
                "handling": "人工重试并验证恢复",
                "short_plan_items": [{"title": "补充告警检查"}],
                "long_plan_items": [],
            },
        )
        detail = self.post_json(
            f"{self.base}/report/sre-approve",
            {"version": detail["version"], "auto_ai_review": False},
        )
        self.assertEqual(detail["report_stage"], "sre_approved")

        # Uninvolved peer SRE cannot advance sre_approved via quality-review (403)
        self.client.force_login(outsider_sre)
        self.post_json(
            f"{self.base}/report/quality-review",
            {
                "version": detail["version"],
                "items": [
                    {"key": "scenario_clear", "answer": True},
                    {"key": "business_impact", "answer": "na"},
                    {"key": "steps_clear", "answer": True},
                    {"key": "one_click_recovery", "answer": "na"},
                    {"key": "service_capability", "answer": "na"},
                ],
            },
            code=403,
        )

        # Partial submission when quality_review is empty must be rejected (no fake 5/5)
        self.client.force_login(self.sre)
        self.post_json(
            f"{self.base}/report/quality-review",
            {"version": detail["version"], "items": [{"key": "business_impact", "answer": "na"}]},
            code=400,
        )
        # Full 5-item submission succeeds and advances to ai_checked
        detail = self.post_json(
            f"{self.base}/report/quality-review",
            {
                "version": detail["version"],
                "items": [
                    {"key": "scenario_clear", "answer": True},
                    {"key": "business_impact", "answer": "na"},
                    {"key": "steps_clear", "answer": True},
                    {"key": "one_click_recovery", "answer": False},
                    {"key": "service_capability", "answer": "na"},
                ],
            },
        )
        self.assertEqual(detail["report_stage"], "ai_checked")
        self.assertEqual(detail["quality_review"]["score"], 4)
        self.assertFalse(detail["quality_review"]["passed"])

        # After publish, quality-review cannot overwrite published report
        self.client.force_login(self.peer_sre)
        detail = self.post_json(
            f"{self.base}/report/group-review",
            {"version": detail["version"], "decision": "approve", "comment": "评审通过"},
        )
        self.assertEqual(detail["report_stage"], "published")
        self.post_json(
            f"{self.base}/report/quality-review",
            {"version": detail["version"], "items": [{"key": "one_click_recovery", "answer": True}]},
            code=400,
        )

    def test_patch_report_preserves_extra_issues_and_does_not_rehydrate_invalidated_quality(self):
        self.client.force_login(self.sre)
        five_yes = [
            {"key": k, "index": idx, "label": lbl, "answer": True, "passed": True, "reason": "AI核验通过", "suggestion": ""}
            for k, idx, lbl in (
                ("scenario_clear", 1, "场景"),
                ("business_impact", 2, "影响"),
                ("steps_clear", 3, "步骤"),
                ("one_click_recovery", 4, "一键恢复"),
                ("service_capability", 5, "服务化"),
            )
        ]
        detail = self.patch_json(
            f"{self.base}/report",
            {"version": 0, "scenario": "原始场景", "handling": "原始处置"},
        )
        with patch(
            "ops.incident_report.evaluate_report_quality",
            return_value={
                "status": "failed",
                "passed": False,
                "score": 5,
                "max_score": 5,
                "checked_at": "2026-12-23T01:00:00Z",
                "summary": "存在额外缺项",
                "extra_issues": ["缺少耗时口径"],
                "items": five_yes,
            },
        ):
            detail = self.post_json(
                f"{self.base}/report/sre-approve",
                {"version": detail["version"], "auto_ai_review": True},
            )
        self.assertFalse(detail["quality_review"]["passed"])
        # Saving with unchanged quality_items must not mark manually_adjusted or flip passed=True
        same = self.patch_json(
            f"{self.base}/report",
            {
                "version": detail["version"],
                "quality_items": [{"key": row["key"], "answer": True} for row in five_yes],
            },
        )
        self.assertFalse(same["quality_review"].get("manually_adjusted"))
        self.assertFalse(same["quality_review"]["passed"])
        self.assertEqual(same["quality_review"]["status"], "failed")

        # Both clients must respect other outstanding sections. Only explicit quality changes may regrade.
        revised = [{"key": "one_click_recovery", "answer": "na"}]
        self.patch_json(f"{self.base}/report", {"version": same["version"], "quality_items": revised}, 400)
        same = self.post_json(f"{self.base}/report/quality-review", {
            "version": same["version"], "items": revised,
        })
        self.assertEqual(same["quality_review"]["score"], 5)
        self.assertEqual(same["quality_review"]["extra_issues"], ["缺少耗时口径"])
        self.assertFalse(same["quality_review"]["passed"])
        self.assertEqual(same["quality_review"]["status"], "failed")
        self.assertNotIn("已达标", same["quality_review"]["summary"])

        # Changing report content invalidates review and must not write stale quality_items back
        edited = self.patch_json(
            f"{self.base}/report",
            {
                "version": same["version"],
                "scenario": "更新后的场景说明",
                "quality_items": [{"key": row["key"], "answer": True} for row in five_yes],
            },
        )
        self.assertEqual(edited["report_stage"], "draft")
        self.assertEqual(edited["quality_review"], {})
        md_text = self.client.get(f"{self.base}/report/export?format=md").content.decode("utf-8")
        self.assertIn("待 AI 质量复核", md_text)

    def test_deleted_selected_events_and_group_switch_do_not_deadlock_agenda_or_lock_ghost_ids(self):
        from .models import Meeting, ProjectEvent, ProjectGroup
        ev2 = ProjectEvent.objects.create(
            project=self.event_proj,
            title="将被删除的事件",
            recorder=self.sre,
            occurred_at=timezone.now() - timedelta(days=30),
        )
        ev3 = ProjectEvent.objects.create(
            project=self.event_proj,
            title="保留的指定事件",
            recorder=self.sre,
            occurred_at=timezone.now() - timedelta(days=25),
        )
        std_group = ProjectGroup.objects.create(name="标准项目组", kind="standard", order=20)
        std_proj = Project.objects.create(name="普通项目", reporter=self.sre, group=std_group)
        today = timezone.localdate()
        self.client.force_login(self.sre)
        created = self.post_json(
            "/api/meetings",
            {
                "kind": "week",
                "title": "删除指定事件回归会",
                "start_date": str(today - timedelta(days=6)),
                "end_date": str(today),
                "scheduled_at": timezone.now().isoformat(),
                "place": "2706",
                "attendees": [self.sre.username],
            },
            code=201,
        )
        # Non-event project rejects event_ids
        self.post_json(
            f"/api/meetings/{created['id']}/agenda",
            {
                "version": created["version"],
                "items": [{"project_id": std_proj.pk, "minutes": 5, "event_ids": [ev2.pk]}],
                "excluded_ids": [],
            },
            code=400,
        )
        # Select ev2 and ev3, then delete ev2 externally
        updated = self.post_json(
            f"/api/meetings/{created['id']}/agenda",
            {
                "version": created["version"],
                "items": [{"project_id": self.event_proj.pk, "minutes": 10, "event_ids": [ev2.pk, ev3.pk]}],
                "excluded_ids": [],
            },
        )
        ev2.delete()
        refreshed = self.client.get(f"/api/meetings/{created['id']}").json()
        proj_row = next(p for p in refreshed["projects"] if p["id"] == self.event_proj.pk)
        self.assertEqual(proj_row["selected_event_ids"], [ev3.pk])
        self.assertEqual([e["id"] for e in proj_row["meeting_events"]], [ev3.pk])

        # Locking strips deleted ev2 from m.agenda and preserves surviving ev3
        locked = self.post_json(f"/api/meetings/{created['id']}/lock", {"version": refreshed["version"]})
        m_db = Meeting.objects.get(pk=created["id"])
        row_db = next(r for r in m_db.agenda if r["project_id"] == self.event_proj.pk)
        self.assertEqual(row_db.get("event_ids"), [ev3.pk])
        locked_row = next(p for p in locked["projects"] if p["id"] == self.event_proj.pk)
        self.assertEqual(locked_row["selected_event_ids"], [ev3.pk])


    def test_creating_a_meeting_with_stale_pins_cannot_leave_an_automatic_agenda(self):
        from .models import Meeting

        self.client.force_login(self.sre)
        today = timezone.localdate()
        row = {"project_id": self.event_proj.pk, "minutes": 15, "event_ids": [self.ev.pk + 1000]}
        payload = {
            "kind": "week", "title": "建会时核对事件", "start_date": str(today - timedelta(days=6)),
            "end_date": str(today), "attendees": [self.sre.username],
            "initial_agenda": {"items": [row], "excluded_ids": []},
        }
        self.post_json("/api/meetings", payload, 400)
        self.assertFalse(Meeting.objects.filter(title=payload["title"]).exists())
        row["event_ids"] = [self.ev.pk, self.ev.pk]
        response = self.post_json("/api/meetings", payload, 201)
        self.assertTrue(response["initial_agenda_saved"])
        self.assertEqual(response["projects"][0]["selected_event_ids"], [self.ev.pk])
        self.assertEqual(response["projects"][0]["minutes"], 15)
        self.assertEqual(Meeting.objects.filter(title=payload["title"]).count(), 1)

    def test_deleted_last_pin_requires_an_explicit_selection_before_lock(self):
        from .models import ProjectEvent
        self.client.force_login(self.sre)
        today = timezone.localdate()
        picked = ProjectEvent.objects.create(project=self.event_proj, title="原指定事件", recorder=self.sre,
                                             occurred_at=timezone.now() - timedelta(days=30))
        other = ProjectEvent.objects.create(project=self.event_proj, title="本期其他事件", recorder=self.sre,
                                            occurred_at=timezone.now() - timedelta(days=1))
        meeting = self.post_json("/api/meetings", {
            "kind": "week", "title": "指定事件失效", "start_date": str(today - timedelta(days=6)),
            "end_date": str(today), "scheduled_at": timezone.now().isoformat(), "place": "测试",
            "attendees": [self.sre.username],
        }, 201)
        path = f"/api/meetings/{meeting['id']}"
        item = {"project_id": self.event_proj.pk, "minutes": 10}

        def project(response):
            return next(p for p in response["projects"] if p["id"] == self.event_proj.pk)

        def agenda(current, **selection):
            return self.post_json(path + "/agenda", {
                "version": current["version"], "items": [{**item, **selection}],
            })

        saved = agenda(meeting, event_ids=[picked.pk])
        self.assertEqual(project(saved)["selected_event_ids"], [picked.pk])
        picked.delete()
        stale = self.client.get(path).json()
        self.assertTrue(project(stale)["event_selection_invalid"])
        self.assertEqual(project(stale)["meeting_events"], [])
        self.post_json(path + "/lock", {"version": saved["version"]}, 409)
        moved = agenda(stale, minutes=15)
        self.assertEqual(project(moved)["minutes"], 15)
        self.assertTrue(project(moved)["event_selection_invalid"])
        self.assertEqual(project(moved)["meeting_events"], [])
        self.post_json(path + "/lock", {"version": moved["version"]}, 409)
        restored = agenda(moved, event_ids=[])
        self.assertFalse(project(restored).get("event_selection_invalid"))
        self.assertIn(other.pk, [e["id"] for e in project(restored)["meeting_events"]])
        locked = self.post_json(path + "/lock", {"version": restored["version"]})
        self.assertEqual(locked["status"], "locked")


class ProjectOneClickSummaryTests(TestCase):
    def test_project_brief_includes_milestones_due_soon_and_overdue(self):
        user = Person.objects.create(username="sre_sum", first_name="总结员", role="sre")
        group = ProjectGroup.objects.create(name="核心专项组", order=1)
        proj = Project.objects.create(name="新核心批处理治理", reporter=user, group=group, risk="部分接口待联调")
        today = timezone.localdate()

        m1 = Milestone.objects.create(project=proj, title="阶段一·止血", end_date=today - timedelta(days=5), order=1)
        m2 = Milestone.objects.create(project=proj, title="阶段二·验收", end_date=today + timedelta(days=2), order=2)
        Todo.objects.create(milestone=m1, title="完成演练", assignee=user, status="done", end_date=today - timedelta(days=6))
        Todo.objects.create(milestone=m2, title="逾期待办项", assignee=user, status="open", end_date=today - timedelta(days=2))
        Todo.objects.create(milestone=m2, title="临期待办项", assignee=user, status="open", end_date=today + timedelta(days=1))
        Todo.objects.create(milestone=m2, title="阻塞待办项", assignee=user, status="open", block_reason="等待上游排期")

        self.client.force_login(user)
        resp = self.client.post(
            "/api/assistant/ask",
            {
                "question": "一键总结该项目",
                "model_id": "local",
                "brief_scene": "project",
                "context": {"route": f"/projects/{proj.pk}", "project_id": proj.pk, "project_name": proj.name},
                "history": [],
            },
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:500])
        body = resp.json()
        ans = body["answer"]
        self.assertIn("里程碑共 2 个", ans)
        self.assertIn("待办共 4 项", ans)
        self.assertIn("临期（3日内）1 项", ans)
        self.assertIn("逾期 1 项", ans)
        self.assertIn("阻塞 1 项", ans)
        self.assertIn("行动建议", ans)
