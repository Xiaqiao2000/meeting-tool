from datetime import date, datetime
from io import BytesIO
from urllib.parse import unquote

from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from .models import (
    EventRemediation, Incident, Milestone, Person, Project, ProjectEvent, ProjectGroup, ProjectNote, ProjectSummary,
    RemediationJira, RemediationTask, Todo,
)


class ProjectExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.reporter = Person.objects.create_user("reporter", role="sre", first_name="汇报人甲")
        cls.reader = Person.objects.create_user("reader")
        cls.other = Project.objects.create(name="其他项目私有名称", reporter=cls.reader)
        cls.group, _ = ProjectGroup.objects.get_or_create(name="事件维护", defaults={"kind": "events"})
        cls.start = date(2026, 12, 1)
        cls.end = date(2026, 12, 31)
        cls.now = timezone.make_aware(datetime(2026, 12, 11, 14, 30, 19))

    def url(self, project):
        return f"/api/projects/{project.pk}/export"

    def workbook(self, project):
        self.client.force_login(self.reader)
        response = self.client.get(self.url(project))
        self.assertEqual(response.status_code, 200)
        self.assertIn("openxmlformats-officedocument", response.headers["Content-Type"])
        book = load_workbook(BytesIO(response.content), read_only=True)
        self.addCleanup(book.close)
        return response, book

    def records(self, book, title):
        rows = book[title].values
        headers = next(rows)
        return [dict(zip(headers, row)) for row in rows]

    def test_standard_project_all_visible_rows_summary_and_safe_text(self):
        project = Project.objects.create(name='周报/<试点>\n二', reporter=self.reporter, archived_at=self.now,
                                         status="completed", risk="=SUM(1,1)")
        project.followers.add(self.reporter)
        stage = Milestone.objects.create(project=project, title="收尾", assignee=self.reader)
        done = Todo.objects.create(milestone=stage, title="=1+1", assignee=self.reader, status="done",
                                   completed_at=self.now, jira_key="OPS-1", jira_status="关闭", sync_state="synced",
                                   jira_baseline={"assignee": {"name": "jira.member"}})
        Todo.objects.create(milestone=stage, title="未完成的工作", assignee=self.reporter)
        Todo.objects.create(milestone=stage, title="已删待办", assignee=self.reader, deleted=True)
        removed = Milestone.objects.create(project=project, title="已删阶段", deleted=True)
        Todo.objects.create(milestone=removed, title="已删阶段的待办", assignee=self.reader)
        foreign = Milestone.objects.create(project=self.other, title="其他项目阶段")
        Todo.objects.create(milestone=foreign, title="其他项目任务", assignee=self.reader)
        for p in [project, self.other]:
            ProjectSummary.objects.create(project=p, start_date=self.start, end_date=self.end,
                                          progress=p.name, risk="季度风险")
        ProjectNote.objects.create(project=project, title="架构说明", category="architecture",
                                   content="=CMD()", pinned=True, author=self.reporter, updated_by=self.reporter)
        ProjectNote.objects.create(project=project, title="已删经验", category="other",
                                   content="不应导出", author=self.reader, deleted_at=self.now)
        ProjectNote.objects.create(project=self.other, title="其他项目经验", category="release",
                                   content="其他项目私有经验", author=self.reader)

        response, book = self.workbook(project)
        self.assertIn(f"项目导出-{project.pk}-周报__试点__二.xlsx", unquote(response.headers["Content-Disposition"]))
        self.assertEqual(book.sheetnames, ["项目信息", "里程碑", "待办", "项目总结", "项目经验"])
        info = dict(list(book["项目信息"].iter_rows(min_row=2, max_col=2, values_only=True)))
        self.assertEqual(info["状态"], "已完成")
        self.assertEqual(info["归档时间"], self.now.replace(tzinfo=None))
        self.assertEqual(info["跟进人"], "汇报人甲（reporter）")
        self.assertEqual([r["里程碑"] for r in self.records(book, "里程碑")], ["收尾"])
        rows = self.records(book, "待办")
        self.assertEqual([r["待办标题"] for r in rows], ["=1+1", "未完成的工作"])
        self.assertEqual((rows[0]["待办ID"], rows[0]["状态"], rows[0]["完成时间"]),
                         (done.pk, "已完成", self.now.replace(tzinfo=None)))
        self.assertEqual((rows[0]["Jira 工单"], rows[0]["Jira 状态"], rows[0]["Jira 经办人账号"]),
                         ("OPS-1", "关闭", "jira.member"))
        for sheet, value in [("项目信息", "=SUM(1,1)"), ("待办", "=1+1")]:
            cell, = [c for row in book[sheet] for c in row if c.value == value]
            self.assertEqual(cell.data_type, "s")
        summaries = self.records(book, "项目总结")
        self.assertEqual([(r["项目进展"], r["风险"]) for r in summaries], [(project.name, "季度风险")])
        notes = self.records(book, "项目经验")
        self.assertEqual(
            [(r["置顶"], r["分类"], r["标题"], r["正文"], r["作者"]) for r in notes],
            [("是", "架构与链路", "架构说明", "=CMD()", "汇报人甲（reporter）")],
        )
        note_cell, = [c for row in book["项目经验"] for c in row if c.value == "=CMD()"]
        self.assertEqual(note_cell.data_type, "s")

    def test_shared_event_and_manual_plans_tasks_are_scoped_to_linked_cases(self):
        project = Project.objects.create(name="本次事件项目", reporter=self.reporter, group=self.group,
                                         event_system_ids=["PAY"])
        self.other.group = self.group
        self.other.save()
        source = Incident.objects.create(jira_key="EV-18", system="支付平台", system_ids=["PAY"], reason="分流异常",
                                         reason_type="变更", affected_service="支付", handle_process="切换路由")
        shared = ProjectEvent.objects.create(project=project, incident=source, title="本项目关联事件", occurred_at=self.now)
        ProjectEvent.objects.create(project=self.other, incident=source, title="其他项目关联标题")
        case = EventRemediation.objects.create(incident=source, owner=self.reporter, recovered_at=self.now,
                                               short_plan="恢复流量", long_plan="调整路由")
        task = RemediationTask.objects.create(remediation=case, assignee=self.reader, plan="short", title="检查恢复",
                                              priority="high", done=True, due_date=self.end)
        RemediationJira.objects.create(task=task, jira_key="FIX-12", jira_status="已关闭", jira_gateway=True,
                                      jira_assignee_account="jira-reader", state="synced",
                                      payload={"project_id": self.other.pk, "private": "其他项目请求私有内容",
                                               "start_date": "2026-12-01", "end_date": "2026-12-31"})
        manual = ProjectEvent.objects.create(project=project, recorder=self.reader, title="人工补录")
        own_case = EventRemediation.objects.create(manual_event=manual, owner=self.reporter, long_plan="复核资源")
        RemediationTask.objects.create(remediation=own_case, assignee=self.reporter, plan="long", title="复核任务")
        ProjectEvent.objects.create(project=project, title="旧版未登记发生时间", recorder=self.reader)
        private = ProjectEvent.objects.create(project=self.other, title="其他项目单独事件")
        private_case = EventRemediation.objects.create(manual_event=private, long_plan="其他项目私有方案")
        RemediationTask.objects.create(remediation=private_case, assignee=self.reader, plan="short", title="其他项目私有任务")
        ProjectSummary.objects.create(project=project, start_date=self.start, end_date=self.end, progress="已核验恢复")
        historical = Milestone.objects.create(project=project, title="早期里程碑")
        Todo.objects.create(milestone=historical, assignee=self.reader, title="早期普通待办")
        _, book = self.workbook(project)
        self.assertEqual(book.sheetnames, ["项目信息", "事件", "整改方案", "整改待办", "历史里程碑", "历史待办", "项目总结", "项目经验"])
        self.assertEqual(self.records(book, "历史待办")[0]["待办标题"], "早期普通待办")
        self.assertEqual(self.records(book, "项目总结")[0]["项目进展"], "已核验恢复")
        events = {r["事件名称"]: r for r in self.records(book, "事件")}
        self.assertEqual(set(events), {"本项目关联事件", "人工补录", "旧版未登记发生时间"})
        self.assertEqual(events["本项目关联事件"]["业务影响"], "支付")
        self.assertEqual(events["本项目关联事件"]["事件系统"], "支付平台")
        self.assertEqual(events["本项目关联事件"]["采集系统ID"], "PAY")
        self.assertEqual(events["旧版未登记发生时间"]["故障发生时间"], "待补录")
        self.assertEqual(events["本项目关联事件"]["故障发生时间"], self.now.replace(tzinfo=None))
        plans = {r["事件名称"]: r for r in self.records(book, "整改方案")}
        self.assertEqual(plans["旧版未登记发生时间"]["整改负责人"], "reader")
        self.assertEqual((plans["本项目关联事件"]["短期方案"], plans["本项目关联事件"]["长期方案"]),
                         ("恢复流量", "调整路由"))
        self.assertNotIn("业务恢复状态", plans["本项目关联事件"])
        self.assertNotIn("业务恢复时间", plans["本项目关联事件"])
        case.refresh_from_db()
        self.assertEqual(case.recovered_at, self.now)
        tasks = {r["待办标题"]: r for r in self.records(book, "整改待办")}
        self.assertEqual(set(tasks), {"检查恢复", "复核任务"})
        self.assertEqual(tasks["检查恢复"]["Jira 开始日期"], "2026-12-01")
        self.assertEqual((tasks["检查恢复"]["项目事件ID"], tasks["检查恢复"]["事件编号"], tasks["检查恢复"]["所属方案"],
                          tasks["检查恢复"]["跟进人"], tasks["检查恢复"]["状态"], tasks["检查恢复"]["Jira 工单"],
                          tasks["检查恢复"]["Jira 状态"], tasks["检查恢复"]["Jira 经办人账号"]),
                         (shared.pk, "EV-18", "短期", "reader", "已完成", "FIX-12", "已关闭", "jira-reader"))
        self.assertEqual((tasks["复核任务"]["项目事件ID"], tasks["复核任务"]["所属方案"], tasks["复核任务"]["状态"]),
                         (manual.pk, "长期", "未完成"))
        self.assertFalse(any("其他项目" in str(cell) for sheet in book for row in sheet.values for cell in row))

    def test_empty_project_keeps_headers_and_access_matches_detail(self):
        project = Project.objects.create(name="空项目", reporter=self.reporter, group=self.group)
        path = self.url(project)
        self.assertEqual(self.client.get(path).status_code, 401)
        pending = Person.objects.create_user("pending", role="pending")
        self.client.force_login(pending)
        self.assertEqual(self.client.get(path).status_code, 403)
        _, book = self.workbook(project)
        self.assertEqual(book.sheetnames, ["项目信息", "事件", "整改方案", "整改待办", "项目总结", "项目经验"])
        for title in book.sheetnames[1:]:
            rows = list(book[title].values)
            self.assertEqual(len(rows), 1)
            self.assertTrue(all(rows[0]))
        self.assertEqual(self.client.post(path).status_code, 405)
        project.deleted_at = self.now
        project.save()
        self.assertEqual(self.client.get(path).status_code, 404)
