import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Audit, Person, Project, ProjectNote, ProjectNoteAttachment


class ProjectNotesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Person.objects.create_user("admin", role="admin", first_name="管理员")
        cls.sre = Person.objects.create_user("sre.lead", role="sre", first_name="运维负责人")
        cls.reporter = Person.objects.create_user("pm.rep", role="member", first_name="项目汇报人")
        cls.follower = Person.objects.create_user("dev.fol", role="member", first_name="跟进成员")
        cls.outsider = Person.objects.create_user("guest.mem", role="member", first_name="旁观成员")
        cls.pending = Person.objects.create_user("new.pending", role="pending", first_name="待审批")
        cls.inactive = Person.objects.create_user("left.user", role="member", is_active=False, first_name="离职")
        cls.project = Project.objects.create(name="核心网关", reporter=cls.reporter)
        cls.project.followers.add(cls.follower)
        cls.other_project = Project.objects.create(name="其他项目", reporter=cls.sre)

    def url(self, pk=None, project=None):
        pid = (project or self.project).pk
        return f"/api/projects/{pid}/notes" if pk is None else f"/api/projects/{pid}/notes/{pk}"

    def test_save_attachments_as_one_versioned_change(self):
        self.client.force_login(self.follower)
        url = self.url() + "/save"

        def save(data, *names):
            return self.client.post(url, {
                "note": json.dumps(data),
                "file": [SimpleUploadedFile(name, b"example") for name in names],
            })

        with TemporaryDirectory() as root, override_settings(OPS_NOTE_ATTACHMENT_DIR=root):
            draft = {"title": "新帖", "content": "原始内容"}
            self.assertEqual(save(draft, "first.log", "second.html").status_code, 400)
            self.assertFalse(ProjectNote.objects.exists())
            self.assertFalse(list(Path(root).iterdir()))
            result = save(draft, "first.log")
            self.assertEqual(result.status_code, 201)
            note = result.json()
            before = list(Path(root).iterdir())
            change = {"id": note["id"], "version": note["version"], "title": "更新",
                      "remove": [note["attachments"][0]["id"]]}
            self.client.force_login(self.outsider)
            self.assertEqual(save(change, "a.log").status_code, 403)
            self.client.force_login(self.follower)
            self.assertEqual(save(change, "a.log", "b.html").status_code, 400)
            self.assertEqual(self.client.get(self.url(note["id"])).json(), note)
            self.assertEqual(list(Path(root).iterdir()), before)
            with self.captureOnCommitCallbacks(execute=True):
                changed = save(change, "second.log")
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(changed.json()["version"], note["version"] + 1)
            self.assertEqual([a["filename"] for a in changed.json()["attachments"]], ["second.log"])
            self.assertFalse(before[0].exists())
            self.assertEqual(save(change, "stale.log").status_code, 409)
            self.assertEqual(len(list(Path(root).iterdir())), 1)

    def test_auth_and_read_permissions(self):
        note = ProjectNote.objects.create(
            project=self.project,
            title="链路拓扑",
            category="architecture",
            content="入口经由网关转发",
            pinned=True,
            author=self.reporter,
            updated_by=self.reporter,
        )
        self.assertEqual(self.client.get(self.url()).status_code, 401)
        self.client.force_login(self.pending)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.client.force_login(self.inactive)
        self.assertIn(self.client.get(self.url()).status_code, (401, 403))

        self.client.force_login(self.outsider)
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 200)
        items = res.json()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["id"], note.pk)
        self.assertEqual(item["project_id"], self.project.pk)
        self.assertEqual(item["author"], "pm.rep")
        self.assertEqual(item["author_name"], "项目汇报人")
        self.assertEqual(item["updated_by"], "pm.rep")
        self.assertEqual(item["updated_by_name"], "项目汇报人")
        self.assertIs(item["can_edit"], False)
        self.assertIs(item["can_delete"], False)
        self.assertIs(item["can_pin"], False)
        self.assertEqual(
            self.client.post(
                self.url(),
                {"title": "越权新建", "content": "内容"},
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.patch(
                self.url(note.pk),
                {"title": "越权修改", "version": 1},
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.delete(
                self.url(note.pk),
                {"version": 1},
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_follower_pin_guard_and_own_note_lifecycle(self):
        self.client.force_login(self.follower)
        # Follower cannot create with pinned=True
        denied = self.client.post(
            self.url(),
            {"title": "尝试置顶", "category": "onboarding", "content": "新成员指南", "pinned": True},
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403)

        # Follower can create normal note
        created = self.client.post(
            self.url(),
            {"title": "发布回滚步骤", "category": "release", "content": "先切流量再回滚版本"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201)
        data = created.json()
        self.assertEqual(data["version"], 1)
        self.assertIs(data["pinned"], False)
        self.assertIs(data["can_edit"], True)
        self.assertIs(data["can_delete"], True)
        self.assertIs(data["can_pin"], False)

        # Follower cannot flip pinned on own note
        pin_denied = self.client.patch(
            self.url(data["id"]),
            {"version": 1, "pinned": True},
            content_type="application/json",
        )
        self.assertEqual(pin_denied.status_code, 403)

        # Follower can edit own note content (verifies content-only audit works)
        edited = self.client.patch(
            self.url(data["id"]),
            {"version": 1, "content": "先切灰度流量，再回滚镜像版本"},
            content_type="application/json",
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()["version"], 2)

        # Optimistic lock conflict on stale version
        conflict = self.client.patch(
            self.url(data["id"]),
            {"version": 1, "title": "旧版本覆盖"},
            content_type="application/json",
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertIn("数据已变更", conflict.json()["error"])

        # Reporter pins the note
        self.client.force_login(self.reporter)
        pinned = self.client.patch(
            self.url(data["id"]),
            {"version": 2, "pinned": True},
            content_type="application/json",
        )
        self.assertEqual(pinned.status_code, 200)
        self.assertIs(pinned.json()["pinned"], True)
        self.assertEqual(pinned.json()["updated_by"], "pm.rep")
        self.assertEqual(pinned.json()["version"], 3)

        # Follower cannot unpin it
        self.client.force_login(self.follower)
        unpin_denied = self.client.patch(
            self.url(data["id"]),
            {"version": 3, "pinned": False},
            content_type="application/json",
        )
        self.assertEqual(unpin_denied.status_code, 403)

        # Delete stale version -> 409, current version -> 204
        self.assertEqual(
            self.client.delete(self.url(data["id"]), {"version": 2}, content_type="application/json").status_code,
            409,
        )
        self.assertEqual(
            self.client.delete(self.url(data["id"]), {"version": 3}, content_type="application/json").status_code,
            204,
        )
        self.assertEqual(self.client.get(self.url()).json(), [])
        self.assertEqual(self.client.get(self.url(data["id"])).status_code, 404)

        audits = list(Audit.objects.filter(object_type="ProjectNote", object_id=str(data["id"])).order_by("pk"))
        self.assertEqual([a.action for a in audits], ["create", "update", "update", "delete"])
        for row in audits:
            self.assertEqual(row.after["project_id"], self.project.pk)
            self.assertEqual(row.after["title"], "发布回滚步骤")

    def test_sre_and_reporter_manage_any_note_and_filters_ordering(self):
        now = timezone.now()
        n1 = ProjectNote.objects.create(
            project=self.project,
            title="排障手册-连接池",
            category="troubleshooting",
            content="检查最大连接数与慢查询",
            pinned=False,
            author=self.follower,
            updated_by=self.follower,
        )
        n2 = ProjectNote.objects.create(
            project=self.project,
            title="交接必读-值班入口",
            category="onboarding",
            content="核心告警群与值班表说明",
            pinned=True,
            author=self.reporter,
            updated_by=self.reporter,
        )
        n3 = ProjectNote.objects.create(
            project=self.project,
            title="其他备忘",
            category="other",
            content="包含连接池参数记录",
            pinned=False,
            author=self.reporter,
            updated_by=self.reporter,
        )
        ProjectNote.objects.filter(pk=n1.pk).update(updated_at=now - timedelta(hours=2))
        ProjectNote.objects.filter(pk=n2.pk).update(updated_at=now - timedelta(hours=3))
        ProjectNote.objects.filter(pk=n3.pk).update(updated_at=now - timedelta(hours=1))
        ProjectNote.objects.create(
            project=self.project,
            title="已删除",
            category="other",
            content="不可见",
            author=self.reporter,
            deleted_at=now,
        )
        ProjectNote.objects.create(
            project=self.other_project,
            title="跨项目隔离",
            category="other",
            content="连接池",
            author=self.sre,
        )

        # SRE not involved in project can still create, pin, edit, delete
        self.client.force_login(self.sre)
        listed = self.client.get(self.url()).json()
        self.assertEqual([row["id"] for row in listed], [n2.pk, n3.pk, n1.pk])
        self.assertTrue(all(row["can_edit"] and row["can_delete"] and row["can_pin"] for row in listed))

        # Search q matches both title and content
        searched = self.client.get(self.url(), {"q": "连接池"}).json()
        self.assertEqual([row["id"] for row in searched], [n3.pk, n1.pk])

        # Category filter
        by_cat = self.client.get(self.url(), {"category": "troubleshooting"}).json()
        self.assertEqual([row["id"] for row in by_cat], [n1.pk])
        self.assertEqual(self.client.get(self.url(), {"category": "bad"}).status_code, 400)

        # Pinned filter
        pinned_only = self.client.get(self.url(), {"pinned": "1"}).json()
        self.assertEqual([row["id"] for row in pinned_only], [n2.pk])

        # Follower cannot edit reporter's note
        self.client.force_login(self.follower)
        self.assertEqual(
            self.client.patch(
                self.url(n2.pk),
                {"version": 1, "title": "篡改他人"},
                content_type="application/json",
            ).status_code,
            403,
        )

        # Validation limits (title <= 80, content <= 10000, valid category)
        self.client.force_login(self.sre)
        self.assertEqual(
            self.client.post(
                self.url(),
                {"title": "a" * 81, "content": "ok"},
                content_type="application/json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                self.url(),
                {"title": "超长正文", "content": "x" * 10001},
                content_type="application/json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                self.url(),
                {"title": "非法分类", "category": "invalid", "content": "ok"},
                content_type="application/json",
            ).status_code,
            400,
        )
        max_ok = self.client.post(
            self.url(),
            {"title": "万字经验", "category": "architecture", "content": "x" * 10000, "pinned": True},
            content_type="application/json",
        )
        self.assertEqual(max_ok.status_code, 201)

        # Cross-project note id returns 404
        self.assertEqual(
            self.client.patch(
                self.url(n1.pk, project=self.other_project),
                {"version": 1, "title": "跨项目"},
                content_type="application/json",
            ).status_code,
            404,
        )

    def test_attachments_upload_preview_download_security_limits_and_isolation(self):
        with TemporaryDirectory() as tmpdir, override_settings(OPS_NOTE_ATTACHMENT_DIR=tmpdir):
            self.client.force_login(self.follower)
            note = self.client.post(
                self.url(),
                {"title": "带图排障经验", "category": "troubleshooting", "content": "见下方截图与日志"},
                content_type="application/json",
            ).json()
            att_url = f"{self.url(note['id'])}/attachments"

            # Outsider cannot upload (403)
            self.client.force_login(self.outsider)
            denied_up = self.client.post(
                att_url,
                {"file": SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\n1234", content_type="image/png")},
            )
            self.assertEqual(denied_up.status_code, 403)

            # Author uploads image (also strips malicious path traversal from filename)
            self.client.force_login(self.follower)
            img_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
            up_img = self.client.post(
                att_url,
                {"file": SimpleUploadedFile("../../架构图.png", img_bytes, content_type="image/png")},
            )
            self.assertEqual(up_img.status_code, 201)
            img_att = up_img.json()
            self.assertEqual(img_att["filename"], "架构图.png")
            self.assertEqual(img_att["content_type"], "image/png")
            self.assertEqual(img_att["size"], len(img_bytes))
            self.assertIs(img_att["is_image"], True)
            self.assertEqual(img_att["uploader"], "dev.fol")
            self.assertEqual(img_att["uploader_name"], "跟进成员")

            # Verify stored file uses uuid key inside tmpdir, not client filename
            stored_img = ProjectNoteAttachment.objects.get(pk=img_att["id"])
            self.assertTrue((Path(tmpdir) / stored_img.storage_key).is_file())
            self.assertFalse((Path(tmpdir) / "架构图.png").exists())

            # Author uploads document
            doc_bytes = b"%PDF-1.4 sample"
            up_doc = self.client.post(
                att_url,
                {"file": SimpleUploadedFile("排障手册.pdf", doc_bytes, content_type="application/pdf")},
            )
            self.assertEqual(up_doc.status_code, 201)
            doc_att = up_doc.json()
            self.assertIs(doc_att["is_image"], False)
            self.assertEqual(doc_att["content_type"], "application/pdf")

            # Block .svg (XSS), .html, empty file, and >10MB file
            self.assertEqual(
                self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile("xss.svg", b"<svg onload=alert(1)>", content_type="image/svg+xml")},
                ).status_code,
                400,
            )
            self.assertEqual(
                self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile("bad.html", b"<script>1</script>", content_type="text/html")},
                ).status_code,
                400,
            )
            self.assertEqual(
                self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile("empty.txt", b"", content_type="text/plain")},
                ).status_code,
                400,
            )
            self.assertEqual(
                self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile("big.zip", b"0" * (10 * 1024 * 1024 + 1), content_type="application/zip")},
                ).status_code,
                400,
            )

            # Note list and detail include attachments
            listed = self.client.get(self.url()).json()
            self.assertEqual([a["filename"] for a in listed[0]["attachments"]], ["架构图.png", "排障手册.pdf"])

            # Download/inline preview permissions & headers
            self.client.logout()
            self.assertEqual(self.client.get(f"{att_url}/{img_att['id']}").status_code, 401)
            self.client.force_login(self.pending)
            self.assertEqual(self.client.get(f"{att_url}/{img_att['id']}").status_code, 403)

            # Active outsider can view inline image and download doc
            self.client.force_login(self.outsider)
            inline_res = self.client.get(f"{att_url}/{img_att['id']}?inline=1")
            self.assertEqual(inline_res.status_code, 200)
            self.assertEqual(inline_res["X-Content-Type-Options"], "nosniff")
            self.assertTrue(inline_res["Content-Disposition"].startswith("inline;"))
            self.assertEqual(inline_res.content, img_bytes)

            # Without ?inline=1, image downloads as attachment
            dl_img = self.client.get(f"{att_url}/{img_att['id']}")
            self.assertEqual(dl_img.status_code, 200)
            self.assertEqual(dl_img["X-Content-Type-Options"], "nosniff")
            self.assertTrue(dl_img["Content-Disposition"].startswith("attachment; filename*=UTF-8''"))

            # Even with ?inline=1, non-image MUST stay attachment
            doc_inline = self.client.get(f"{att_url}/{doc_att['id']}?inline=1")
            self.assertEqual(doc_inline.status_code, 200)
            self.assertEqual(doc_inline["X-Content-Type-Options"], "nosniff")
            self.assertTrue(doc_inline["Content-Disposition"].startswith("attachment; filename*=UTF-8''"))
            self.assertEqual(doc_inline.content, doc_bytes)

            # Outsider cannot delete attachment
            self.assertEqual(self.client.delete(f"{att_url}/{doc_att['id']}").status_code, 403)

            # Enforce max 10 attachments per note (already have 2 -> add 8 more, 11th blocked)
            self.client.force_login(self.follower)
            for idx in range(8):
                ok = self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile(f"log-{idx}.log", b"line\n", content_type="text/plain")},
                )
                self.assertEqual(ok.status_code, 201)
            eleventh = self.client.post(
                att_url,
                {"file": SimpleUploadedFile("overflow.txt", b"extra", content_type="text/plain")},
            )
            self.assertEqual(eleventh.status_code, 400)

            # Reporter (manager/reporter permission) can delete attachment & disk file is removed on commit
            self.client.force_login(self.reporter)
            doc_storage_path = Path(tmpdir) / ProjectNoteAttachment.objects.get(pk=doc_att["id"]).storage_key
            self.assertTrue(doc_storage_path.is_file())
            with self.captureOnCommitCallbacks(execute=True):
                deleted_att = self.client.delete(f"{att_url}/{doc_att['id']}")
            self.assertEqual(deleted_att.status_code, 204)
            self.assertFalse(doc_storage_path.exists())
            self.assertEqual(self.client.get(f"{att_url}/{doc_att['id']}").status_code, 404)

            # Audit recorded create & delete for ProjectNoteAttachment
            att_audits = Audit.objects.filter(object_type="ProjectNoteAttachment")
            self.assertTrue(att_audits.filter(action="create", object_id=str(img_att["id"])).exists())
            self.assertTrue(att_audits.filter(action="delete", object_id=str(doc_att["id"])).exists())

            # File changes also invalidate older versions of the note.
            latest = self.client.get(self.url(note["id"])).json()
            self.assertGreater(latest["version"], note["version"])
            note = latest
            # Soft-deleting the parent note isolates its attachments (404 on download/upload/delete)
            self.assertEqual(
                self.client.delete(
                    self.url(note["id"]),
                    {"version": note["version"]},
                    content_type="application/json",
                ).status_code,
                204,
            )
            self.assertEqual(self.client.get(f"{att_url}/{img_att['id']}?inline=1").status_code, 404)
            self.assertEqual(
                self.client.post(
                    att_url,
                    {"file": SimpleUploadedFile("after.txt", b"x", content_type="text/plain")},
                ).status_code,
                404,
            )
            self.assertEqual(self.client.delete(f"{att_url}/{img_att['id']}").status_code, 404)
