from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from . import personal_drafts
from .models import Person, Project, ProjectNote, ProjectSummary, WritingReport

URL = "/api/writing/my-drafts"
REPORTS = "/api/writing/reports"


def save(client, data, pk=None):
    return client.post(f"{URL}/{pk}" if pk else URL, data, content_type="application/json")


def sample(pid):
    return {
        "scene": "progress", "project_id": pid, "request_id": "progress-01", "title": "进展草稿",
        "start_date": "2026-11-01", "end_date": "2026-12-31", "progress": "已完成前两项",
        "risk": "待确认维护窗口", "plans": "明年继续联调",
    }


class PersonalDraftTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sre = Person.objects.create(username="test-sre", role="sre")
        cls.owner = Person.objects.create(username="test-peer")
        cls.admin = Person.objects.create(username="admin", role="admin")
        cls.project = Project.objects.create(name="进度演示", reporter=cls.sre)
        cls.project.followers.add(cls.owner)
        cls.data = sample(cls.project.pk)
        cls.note = {"scene": "knowledge", "project_id": None, "request_id": "kb-02",
                    "title": "待核实", "content": "保留分段\n\n  缩进与正文。"}

    def setUp(self):
        self.client.force_login(self.owner)

    def test_create_edit_and_delete_does_not_publish(self):
        first = save(self.client, self.data).json()
        pk = first["id"]
        self.assertEqual(first, save(self.client, self.data).json())
        self.assertEqual(save(self.client, {**self.data, "plans": "不同"}).status_code, 409)
        self.assertEqual(self.client.get(URL, {"scene": "knowledge"}).json(), [])
        listing = self.client.get(URL, {"scene": "progress", "project_id": self.project.pk})
        self.assertIn("no-store", listing["Cache-Control"])
        self.assertEqual(listing.json(), [{k: v for k, v in first.items() if k not in ("progress", "risk", "plans")}])
        self.assertEqual(self.client.get(REPORTS, {"include_quarterly": "1"}).json(), [])
        for path in (f"{REPORTS}/{pk}", f"{REPORTS}/{pk}/export"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.post(f"{REPORTS}/{pk}", {"action": "finalize", "version": 1},
                                          content_type="application/json").status_code, 404)
        edited = {k: v for k, v in self.data.items() if k != "request_id"}
        edited.update(version=first["version"], plans="未来两季补充验收")
        second = save(self.client, edited, pk).json()
        self.assertEqual(second["version"], 2)
        self.assertEqual(second["plans"], edited["plans"])
        self.assertEqual(save(self.client, edited, pk).status_code, 409)
        self.assertEqual(save(self.client, {"action": "delete", "version": 1}, pk).status_code, 409)
        self.assertEqual(self.client.get(f"{URL}/{pk}").json(), second)
        self.assertEqual(save(self.client, {"action": "delete", "version": 2}, pk).json(), {"deleted": True})
        self.assertEqual(self.client.get(f"{URL}/{pk}").status_code, 404)
        self.assertEqual(save(self.client, self.data).status_code, 409)
        self.assertEqual(self.client.get(URL, {"scene": "progress"}).json(), [])
        self.assertFalse(ProjectSummary.objects.exists())
        self.assertFalse(ProjectNote.objects.exists())

    def test_knowledge_can_be_saved_without_project_and_restored_with_its_format(self):
        draft = save(self.client, self.note).json()
        self.assertIsNone(draft["project_id"])
        self.assertEqual(draft["content"], self.note["content"])
        self.assertEqual(self.client.get(URL, {"scene": "knowledge", "project_id": self.project.pk}).json(), [])
        self.project.followers.clear()  # May still read public notes, but cannot post to the project.
        data = {"scene": "knowledge", "project_id": self.project.pk, "version": 1,
                "title": "  经验", "content": "    " + "长" * 2001 + "\n"}
        changed = save(self.client, data, draft["id"]).json()
        self.assertEqual(changed["content"], data["content"])
        self.assertEqual(changed["project_id"], self.project.pk)
        self.assertFalse(ProjectNote.objects.exists())
        self.project.deleted_at = timezone.now()
        self.project.save()
        self.assertEqual(self.client.get(URL, {"scene": "knowledge"}).json(), [])
        self.assertEqual(self.client.get(f"{URL}/{draft['id']}").status_code, 404)

    def test_owner_isolation_access_loss_and_original_report_guards(self):
        draft = save(self.client, self.data).json()
        pk = draft["id"]
        for actor in (self.admin, self.sre):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(URL, {"scene": "progress"}).json(), [])
            self.assertEqual(self.client.get(f"{URL}/{pk}").status_code, 404)
            self.assertEqual(save(self.client, {"action": "delete", "version": 1}, pk).status_code, 404)
        self.client.force_login(self.owner)
        self.project.followers.clear()
        self.assertEqual(self.client.get(URL, {"scene": "progress"}).json(), [])
        self.assertEqual(self.client.get(f"{URL}/{pk}").status_code, 404)
        self.assertEqual(save(self.client, {"action": "delete", "version": 1}, pk).status_code, 404)
        self.assertEqual(save(self.client, self.data).status_code, 403)
        row = WritingReport.objects.create(owner=self.owner, request_id="manual:x", request_hash="a" * 64,
                                           scene="summary", status="final", scope="personal", document={"text": "定稿"})
        self.assertEqual(self.client.get(f"{URL}/{row.pk}").status_code, 404)
        self.assertEqual(save(self.client, {"action": "delete", "version": 1}, row.pk).status_code, 404)
        row.refresh_from_db()
        self.assertEqual(row.document, {"text": "定稿"})

    def test_project_access_rechecked_before_returning_saved_text(self):
        write = personal_drafts.write

        def revoke(*args):
            row = write(*args)
            self.project.followers.clear()
            return row

        with patch.object(personal_drafts, "write", side_effect=revoke):
            result = save(self.client, self.data)
        self.assertEqual(result.status_code, 404)
        self.assertNotIn(self.data["progress"], result.content.decode())
        self.assertEqual(self.client.get(URL, {"scene": "progress"}).json(), [])

    def test_reject_unexpected_or_lossy_requests(self):
        for change in ({"owner": self.sre.pk}, {"status": "final"}, {"scene": ["knowledge"]},
                       {"start_date": "2027-01-01"}, {"project_id": None}, {"project_id": True},
                       {"progress": "长" * 50001}, {"request_id": "bad:"}, {"action": "save"}):
            self.assertEqual(save(self.client, {**self.data, **change}).status_code, 400)
        for params in ({"scene": "summary"}, {"scene": "knowledge", "owner": "1"}, {},
                       {"scene": ["progress", "knowledge"]}):
            self.assertEqual(self.client.get(URL, params).status_code, 400)
        pk = save(self.client, self.note).json()["id"]
        self.assertEqual(save(self.client, {**{k: v for k, v in self.data.items() if k != "request_id"},
                                           "version": 1}, pk).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(f"{URL}/{pk}").status_code, 401)


class DraftRaceTests(TransactionTestCase):
    def test_same_request_and_competing_revisions(self):
        actor = Person.objects.create(username="test-sre", role="sre")
        data = sample(Project.objects.create(name="进度演示", reporter=actor).pk)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(actor)
        gate = Barrier(2)

        def post(i, payload, pk=None):
            try:
                gate.wait(timeout=10)
                return save(clients[i], payload, pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            creates = [pool.submit(post, i, data) for i in range(2)]
            returned = [f.result().json() for f in creates]
            self.assertEqual(returned[0], returned[1])
            row = WritingReport.objects.get()
            data.pop("request_id")
            edits = [pool.submit(post, i, {**data, "version": 1, "plans": str(i)}, row.pk) for i in range(2)]
            self.assertEqual(sorted(f.result().status_code for f in edits), [200, 409])
            row.refresh_from_db()
            self.assertEqual(row.version, 2)
