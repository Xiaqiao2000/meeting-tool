from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from threading import Barrier

from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone
from docx import Document

from .models import Audit, Meeting, MeetingDeletion, MinutesRevision, Person, Project, Report
from .read import meeting_detail, review


def create_meeting(host, title, *, ended=False, project=None, kind="week"):
    day = date(2026, 12, 4)
    m = Meeting.objects.create(
        host=host,
        title=title,
        kind=kind,
        start_date=day,
        end_date=day,
        status="live" if ended else "draft",
        agenda=[{"project_id": project.pk, "minutes": 5}] if project else [],
    )
    if ended:
        m.snapshot = meeting_detail(m)
        m.status, m.ended_at = "ended", timezone.now()
        m.snapshot.update(status="ended", ended_at=m.ended_at.isoformat())
        m.save()
    return m


class MeetingRecordsTests(TestCase):
    def setUp(self):
        self.host = Person.objects.create_user("record-host", role="sre")
        self.sre = Person.objects.create_user("record-sre", role="sre")
        self.legacy_leader = Person.objects.create_user("record-leader", role="leader")
        self.member = Person.objects.create_user("record-member", role="member")
        self.project = Project.objects.create(name="项目", reporter=self.host)
        self.m = create_meeting(self.host, "验收会议", ended=True, project=self.project)
        self.path = f"/api/meetings/{self.m.pk}"
        self.client.force_login(self.host)

    def action(self, op, version):
        return self.client.post(
            self.path + "/" + op, {"version": version}, content_type="application/json"
        )

    def revise(self, version, sections, edition="execution"):
        return self.client.patch(
            self.path + "/minutes?edition=" + edition,
            {"base_revision": version, "sections": sections},
            content_type="application/json",
        )

    def test_copied_long_summary_can_be_saved_and_submitted_without_truncation(self):
        period = {"start_date": "2026-12-01", "end_date": "2026-12-07"}
        fields = {"progress": "进" * 4999 + "甲", "risk": "险" * 4999 + "乙", "plans": "计" * 4999 + "丙"}
        summaries = f"/api/projects/{self.project.pk}/summaries"
        source = self.client.post(summaries, {**period, **fields}, content_type="application/json")
        self.assertEqual(source.status_code, 201)
        created = self.client.post("/api/meetings", {
            **period, "kind": "week", "attendees": [self.host.username], "summary_ids": [source.json()["id"]],
        }, content_type="application/json")
        self.assertEqual(created.status_code, 201)
        meeting = created.json()
        url = f"/api/meetings/{meeting['id']}/report"
        for changes in ({"conclusion": "保留原汇报"}, {"submitted": True, **fields}):
            report = meeting["projects"][0]["report"]
            self.assertEqual({key: report[key] for key in fields}, fields)
            saved = self.client.post(url, {
                "project_id": self.project.pk, "version": meeting["version"], "report_version": report["version"],
                **changes,
            }, content_type="application/json")
            self.assertEqual(saved.status_code, 200, saved.content[:200])
            meeting = saved.json()
        report = meeting["projects"][0]["report"]
        self.assertTrue(report["submitted"])
        self.assertEqual(report["conclusion"], "保留原汇报")
        self.assertEqual({key: report[key] for key in fields}, fields)

    def test_period_report_text_limits_leave_conclusion_unchanged(self):
        meeting = create_meeting(self.host, "会议汇报", project=self.project)
        url = f"/api/meetings/{meeting.pk}/report"
        data = {"project_id": self.project.pk, "version": meeting.version, "report_version": 0,
                "progress": "进" * 5000, "risk": "险" * 5000, "plans": "计" * 5000, "conclusion": "结" * 2000}
        for key in ("progress", "risk", "plans", "conclusion"):
            with self.subTest(key=key):
                failed = self.client.post(url, {**data, key: data[key] + "尾"}, content_type="application/json")
                self.assertEqual(failed.status_code, 400)
                self.assertIn(key, failed.json()["error"])
        self.assertFalse(Report.objects.exists())
        saved = self.client.post(url, data, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content[:200])
        report = saved.json()["projects"][0]["report"]
        for key in ("progress", "risk", "plans", "conclusion"):
            self.assertEqual(report[key], data[key])

    def test_delete_only_admin_or_creator_including_voided_meetings(self):
        admin = Person.objects.create_user("admin", role="admin")
        for actor in (self.sre, self.member, self.legacy_leader):
            self.client.force_login(actor)
            response = self.client.delete(self.path, {"version": 1}, content_type="application/json")
            self.assertEqual(response.status_code, 403)
        for actor, creator, voided in ((admin, self.host, True), (self.member, self.member, False)):
            meeting = create_meeting(creator, "删除验收", ended=True, project=self.project)
            original = meeting.snapshot
            url = f"/api/meetings/{meeting.pk}"
            self.client.force_login(actor)
            if voided:
                self.client.post(url+"/void", {"version": 1}, content_type="application/json")
                meeting.refresh_from_db()
            self.assertEqual(self.client.delete(url, {"version": 0}, content_type="application/json").status_code, 409)
            self.assertEqual(self.client.delete(url, {"version": meeting.version}, content_type="application/json").status_code, 204)
            self.assertTrue(MeetingDeletion.objects.filter(meeting_id=meeting.pk).exists())
            self.assertEqual(Meeting._base_manager.get(pk=meeting.pk).snapshot, original)
            for suffix in ("", "/minutes"):
                self.assertEqual(self.client.get(url+suffix).status_code, 404)
            for suffix in ("", "?voided=1"):
                self.assertNotIn(meeting.pk, [m["id"] for m in self.client.get("/api/meetings"+suffix).json()])
            self.assertEqual(self.client.post(url+"/restore", {"version": meeting.version+1},
                             content_type="application/json").status_code, 404)
            self.assertTrue(Audit.objects.filter(action="delete", object_type="Meeting", object_id=str(meeting.pk)).exists())

    def test_void_restore_and_history_visibility(self):
        original = self.m.snapshot
        shared = Report.objects.create(
            project=self.project,
            kind="week",
            start_date=self.m.start_date,
            end_date=self.m.end_date,
            progress="跨会议周期汇报",
        )
        self.client.force_login(self.member)
        self.assertEqual(self.action("void", 1).status_code, 403)
        self.client.force_login(self.host)
        self.assertEqual(self.action("void", 1).json()["status"], "ended")
        self.assertEqual(self.client.get("/api/meetings").json(), [])
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertEqual(self.client.get(self.path + "/minutes").status_code, 404)
        self.assertEqual(self.client.get(f"/api/projects/{self.project.pk}/timeline").json(), [])
        pending = create_meeting(self.host, "下一场")
        self.assertIsNone(review(pending)["meeting_id"])
        self.assertEqual(self.client.get("/api/meetings?voided=1").json()[0]["id"], self.m.pk)
        for actor in (self.member, self.legacy_leader):
            self.client.force_login(actor)
            self.assertEqual(self.client.get("/api/meetings?voided=1").json(), [])
            self.assertEqual(self.action("restore", 2).status_code, 403)
        self.client.force_login(self.sre)
        self.assertEqual(self.client.get("/api/meetings?voided=1").json()[0]["id"], self.m.pk)
        self.assertEqual(self.action("restore", 1).status_code, 409)
        self.assertEqual(self.action("restore", 2).json()["voided_at"], None)
        self.assertEqual(self.client.get(self.path).json()["version"], 3)
        self.assertEqual(review(pending)["meeting_id"], self.m.pk)
        self.assertEqual(
            self.client.get(f"/api/projects/{self.project.pk}/timeline").json()[0]["id"], self.m.pk
        )
        self.m.refresh_from_db()
        self.assertEqual(self.m.snapshot, original)
        self.assertTrue(Report.objects.filter(pk=shared.pk, progress="跨会议周期汇报").exists())
        self.assertCountEqual(
            Audit.objects.values_list("action", "actor"),
            [("void", self.host.username), ("restore", self.sre.username)],
        )

    def test_edition_revisions_are_immutable_and_word_uses_selected_revision(self):
        new = [{"heading": "会后补录", "lines": ["核实排期", "周三完成"]}]
        original = self.client.get(self.path + "/minutes").json()
        self.assertEqual(original["revision"], 1)
        self.assertEqual(self.revise(1, original["sections"]).json()["revision"], 1)
        self.assertFalse(MinutesRevision.objects.exists())
        for actor in (self.member, self.legacy_leader):
            self.client.force_login(actor)
            self.assertEqual(self.revise(1, new).status_code, 403)
        self.client.force_login(self.sre)
        v2 = self.revise(1, new).json()
        self.assertEqual((v2["revision"], v2["revisions"][0]["editor"]), (2, self.sre.username))
        self.assertEqual(self.revise(1, new).status_code, 409)
        self.assertEqual(self.revise(2, []).status_code, 400)
        self.assertEqual(
            self.revise(2, [{"heading": "标题", "lines": ["非法\x00字符"]}]).status_code, 400
        )
        self.assertEqual(self.revise(2, new).json()["revision"], 2)
        self.assertEqual(self.client.get(self.path + "/minutes?edition=km").json()["revision"], 1)
        self.client.force_login(self.member)
        old = self.client.get(self.path + "/minutes?revision=1").json()
        self.assertEqual(old["sections"], original["sections"])
        self.assertFalse(old["can_revise"])
        for n, present in [(1, False), (2, True)]:
            resp = self.client.get(
                self.path + "/minutes", {"format": "docx", "revision": n, "sections": "0"}
            )
            self.assertEqual(resp.status_code, 200)
            paragraphs = [p.text for p in Document(BytesIO(resp.content)).paragraphs]
            self.assertEqual("核实排期" in paragraphs, present)
        self.assertEqual(self.client.get(self.path + "/minutes?revision=3").status_code, 404)
        self.assertEqual(Audit.objects.filter(action="minutes_revise").count(), 1)
        self.m.refresh_from_db()
        self.assertNotIn("会后补录", str(self.m.snapshot))

    def test_page_filters_and_legacy_array(self):
        Meeting.objects.bulk_create(
            [
                Meeting(
                    title=f"分页会议 {i:02d}",
                    kind="week" if i % 2 else "month",
                    host=self.host,
                    start_date=self.m.start_date,
                    end_date=self.m.end_date,
                )
                for i in range(31)
            ]
        )
        self.assertEqual(len(self.client.get("/api/meetings").json()), 32)

        def page(**params):
            return self.client.get(
                "/api/meetings", {"page": 1, "page_size": 5, "q": "分页会议", **params}
            )

        first = page().json()
        last = page(page=99).json()
        self.assertEqual(
            (first["total"], first["kind_counts"], len(first["items"])),
            (31, {"all": 31, "week": 15, "month": 16}, 5),
        )
        self.assertEqual((last["page"], len(last["items"])), (7, 1))
        self.assertEqual(page(kind="week", status="draft").json()["total"], 15)
        self.assertEqual(page(page_size=101).status_code, 400)
        self.assertEqual(page(q="无此会议").json()["page"], 1)

    def test_draft_edit_conflict_and_restore_each_stage(self):
        draft = create_meeting(self.host, "首次筹备")
        path = f"/api/meetings/{draft.pk}"
        data = {"version": 1, "title": "改期", "place": "新会场", "attendees": [self.member.username]}
        updated = self.client.patch(path, data, content_type="application/json").json()
        self.assertEqual(
            (updated["title"], updated["place"], updated["attendees"]),
            ("改期", "新会场", [self.member.username]),
        )
        self.assertEqual(self.client.patch(path, data, content_type="application/json").status_code, 409)
        for state in ("draft", "locked", "live"):
            meeting = create_meeting(self.host, state)
            meeting.status = state
            meeting.save(update_fields=["status"])
            self.path = f"/api/meetings/{meeting.pk}"
            self.assertEqual(self.action("void", 1).status_code, 200)
            self.assertEqual(self.action("lock", 2).status_code, 404)
            self.assertEqual(
                self.client.patch(self.path, data, content_type="application/json").status_code, 404
            )
            self.assertEqual(self.action("restore", 2).json()["status"], state)

    def test_read_older_audit_records_while_new_rows_are_written(self):
        Audit.objects.bulk_create(
            [
                Audit(actor=self.host.username, action="update", object_type="Meeting", object_id=str(n))
                for n in range(505)
            ]
        )
        first = self.client.get("/api/audit", {"actor": self.host.username}).json()
        self.assertEqual(len(first), 500)
        Audit.objects.create(
            actor=self.host.username, action="void", object_type="Meeting", object_id="new"
        )
        older = self.client.get("/api/audit", {"before_id": first[-1]["id"], "limit": 10}).json()
        self.assertEqual([entry["object_id"] for entry in older], ["4", "3", "2", "1", "0"])
        self.assertEqual(self.client.get("/api/audit", {"limit": 501}).status_code, 400)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get("/api/audit", {"before_id": first[-1]["id"]}).status_code, 403)


class ConcurrentMinutesTests(TransactionTestCase):
    def test_two_editors_publish_same_base_once(self):
        editor = Person.objects.create_user("minutes-editor", role="sre")
        meeting = create_meeting(editor, "并发修订", ended=True)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(editor)
        gate = Barrier(2, timeout=10)

        def publish(i):
            close_old_connections()
            try:
                gate.wait()
                return (
                    clients[i]
                    .patch(
                        f"/api/meetings/{meeting.pk}/minutes",
                        {"base_revision": 1, "sections": [{"heading": "修订", "lines": [str(i)]}]},
                        content_type="application/json",
                    )
                    .status_code
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(publish, range(2)), [200, 409])
        self.assertEqual(MinutesRevision.objects.filter(meeting=meeting).count(), 2)
        self.assertEqual(Audit.objects.filter(action="minutes_revise").count(), 1)
