from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook, load_workbook

from .models import Audit, Person


class PeopleExcelTests(TestCase):
    template_url = "/api/people/import/template"
    import_url = "/api/people/import/excel"

    def setUp(self):
        self.admin = Person.objects.create_user("admin", role="admin")
        self.sre = Person.objects.create_user("test_staff", role="sre", department="运维")
        self.client.force_login(self.admin)

    def workbook(self, *rows, mobile=False):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "人员导入"
        sheet.append(["账号", "姓名", "角色", "部门", "邮箱"] + (["手机号"] if mobile else []))
        for row in rows:
            sheet.append(row)
        sample = workbook.create_sheet("填写示例")
        sample.append(["example_only", "示例"])
        data = BytesIO()
        workbook.save(data)
        return data.getvalue()

    def post(self, data, mode="preview", key=""):
        return self.client.post(
            f"{self.import_url}?mode={mode}",
            {"file": SimpleUploadedFile("人员.xlsx", data), "preview_key": key},
        )

    def test_template_and_access(self):
        response = self.client.get(self.template_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        work = load_workbook(BytesIO(response.content))
        self.assertEqual(work.sheetnames, ["人员导入", "填写说明"])
        sheet = work["人员导入"]
        self.assertEqual(list(next(sheet.values)), ["账号", "姓名", "角色", "部门", "邮箱", "手机号"])
        self.assertTrue(all(all(cell is None for cell in row) for row in list(sheet.values)[1:]))
        choices = sheet.data_validations.dataValidation
        self.assertEqual([(str(c.sqref), c.formula1) for c in choices], [('C2:C1001', '"普通成员,系统 SRE"')])
        self.assertEqual(self.post(response.content).status_code, 400)
        sheet["A2"], sheet["B2"], sheet["C2"] = "template.user", "测试成员", "普通成员"
        filled = BytesIO()
        work.save(filled)
        data = filled.getvalue()
        preview = self.post(data).json()
        self.assertEqual((preview["created"], preview["errors"]), (1, 0))
        self.assertEqual(self.post(data, "commit", preview["preview_key"]).status_code, 200)
        self.assertEqual(Person.objects.get(username="template.user").role, "member")
        self.client.force_login(self.sre)
        self.assertEqual(self.client.get(self.template_url).status_code, 200)
        self.client.force_login(Person.objects.create_user("template_member", role="member"))
        self.assertEqual(self.client.get(self.template_url).status_code, 403)
        self.assertEqual(self.post(response.content, "commit").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.template_url).status_code, 401)

    def test_preview_commit_and_preservation(self):
        self.sre.is_active = False
        self.sre.save()
        raw = self.workbook(["00123", "新成员", "业务成员"], [], ["TEST_STAFF", "易安"])
        preview = self.post(raw).json()
        self.assertEqual((preview["created"], preview["updated"], preview["errors"]), (1, 1, 0))
        self.assertEqual([row["row"] for row in preview["rows"]], [2, 4])
        self.assertEqual(preview["rows"][1]["dept"], "运维")
        self.assertFalse(Person.objects.filter(username="00123").exists())
        self.assertFalse(Audit.objects.filter(action="import").exists())
        self.assertEqual(self.post(raw, "commit", preview["preview_key"]).json()["count"], 2)
        new_person = Person.objects.get(username="00123")
        self.assertFalse(new_person.has_usable_password())
        self.assertEqual(new_person.role, "member")
        old_password = self.sre.password
        self.sre.refresh_from_db()
        self.assertEqual((self.sre.first_name, self.sre.department, self.sre.role), ("易安", "运维", "sre"))
        self.assertEqual(self.sre.password, old_password)
        self.assertFalse(self.sre.is_active)
        self.assertFalse(Person.objects.filter(username="example_only").exists())
        self.assertEqual(Audit.objects.filter(action="import").count(), 2)

    def test_rejected_rows_and_changed_preview_do_not_write(self):
        raw = self.workbook(["fresh_account", "有效行", "业务成员"], ["admin", "管理员", "成员"])
        preview = self.post(raw).json()
        self.assertEqual(preview["errors"], 1)
        self.assertEqual(preview["rows"][1]["row"], 3)
        self.assertEqual(self.post(raw, "commit").status_code, 422)
        self.assertFalse(Person.objects.filter(username="fresh_account").exists())
        raw = self.workbook(["fresh_account", "有效行", "业务成员"], ["test_staff", "待改"])
        key = self.post(raw).json()["preview_key"]
        Person.objects.filter(pk=self.sre.pk).update(department="新部门")
        self.assertEqual(self.post(raw, "commit", key).status_code, 409)
        self.assertFalse(Person.objects.filter(username="fresh_account").exists())

    def test_duplicate_formula_and_invalid_workbook(self):
        bad = self.workbook(["duplicate", "第一行"], ["DUPLICATE", "第二行"], ["bad_formula", "=1+1"])
        body = self.post(bad).json()
        self.assertEqual(body["errors"], 3)
        self.assertEqual(self.post(b"invalid workbook").status_code, 400)

    def test_sre_batch_cannot_change_privileged_rows(self):
        self.client.force_login(self.sre)
        raw = self.workbook(["new.user", "新成员", "普通成员"], ["admin", "管理员", "成员"],
                            ["new.sre", "新 SRE", "SRE"])
        self.assertEqual(self.post(raw).json()["errors"], 2)
        self.assertEqual(self.post(raw, "commit").status_code, 422)
        self.assertFalse(Person.objects.filter(username="new.user").exists())
        raw = self.workbook(["new.user", "新成员"])
        preview = self.post(raw).json()
        self.assertEqual(preview["rows"][0]["role"], "member")
        self.assertEqual(self.post(raw, "commit", preview["preview_key"]).status_code, 200)
        self.assertEqual(Person.objects.get(username="new.user").role, "member")

    def test_new_account_role_required_and_pending_approval_reuses_row(self):
        pending = Person.objects.create_user("pending.user", role="pending")
        self.assertEqual(self.post(self.workbook(["new.user", "新成员"])).json()["errors"], 1)
        raw = self.workbook(["PENDING.user", "已开通", "系统 SRE"])
        preview = self.post(raw).json()
        self.assertEqual(self.post(raw, "commit", preview["preview_key"]).status_code, 200)
        pending.refresh_from_db()
        self.assertEqual(pending.role, "sre")

    def test_retired_roles_are_invalid_even_for_reserved_admin(self):
        raw = self.workbook(["former.manager", "旧管理员", "管理员"], ["former.lead", "旧领导", "领导"])
        preview = self.post(raw).json()
        self.assertEqual(preview["errors"], 2)
        self.assertEqual(self.post(raw, "commit").status_code, 422)
        self.assertFalse(Person.objects.filter(username__in=["former.manager", "former.lead"]).exists())

    def test_mobile_import_legacy_empty_and_concurrent_update(self):
        number = "13000002009"
        raw = self.workbook(["test_staff", "值班", None, None, None, int(number)], mobile=True)
        preview = self.post(raw).json()
        self.assertEqual(preview["rows"][0]["mobile"], number)
        self.assertEqual(self.post(raw, "commit", preview["preview_key"]).status_code, 200)
        self.sre.refresh_from_db()
        self.assertEqual(self.sre.push_mobile, number)
        for mobile in (False, True):
            old = self.workbook(["test_staff", "人员更新"], mobile=mobile)
            preview = self.post(old).json()
            self.assertEqual(preview["rows"][0]["mobile"], number)
            self.assertEqual(self.post(old, "commit", preview["preview_key"]).status_code, 200)
        snapshot = self.post(raw).json()["preview_key"]
        Person.objects.filter(pk=self.sre.pk).update(push_mobile="13000002010")
        self.assertEqual(self.post(raw, "commit", snapshot).status_code, 409)
        wrong = self.workbook(["test_staff", "值班", None, None, None, "ABC123"], mobile=True)
        self.assertEqual(self.post(wrong).json()["errors"], 1)
        self.assertEqual(self.post(wrong, "commit").status_code, 422)
        for entry in Audit.objects.filter(action="import"):
            self.assertNotIn(number, str(entry.before) + str(entry.after))

    def test_manager_mobile_visibility_and_json_patch_or_import(self):
        number = "+8613900000001"
        row = {"id": "tech.member", "name":"成员", "role":"member", "mobile":number}
        self.assertEqual(self.client.post("/api/people/import", {"people":[row]}, content_type="application/json").status_code, 200)
        for field in ("name", "dept"):
            response = self.client.patch("/api/people/tech.member", {field:"更新"}, content_type="application/json")
            self.assertEqual(response.json()["mobile"], number)
        self.client.post("/api/people/import", {"people": [{"id": row["id"], "mobile": ""}]},
                         content_type="application/json")
        self.assertEqual(Person.objects.get(username=row["id"]).push_mobile, number)
        self.client.force_login(self.sre)
        member = Person.objects.get(username="tech.member")
        rows = {item["id"]:item for item in self.client.get("/api/people").json()}
        self.assertEqual(rows["tech.member"]["mobile"], number)
        self.assertNotIn("mobile", rows["admin"])
        self.assertNotIn("mobile", rows["test_staff"])
        self.assertEqual(self.client.patch("/api/people/admin", {"mobile":number}, content_type="application/json").status_code,403)
        self.assertEqual(self.client.patch("/api/people/tech.member", {"mobile":"abc"}, content_type="application/json").status_code,400)
        self.client.force_login(member)
        self.assertNotContains(self.client.get("/api/people"), number)
        self.assertNotContains(self.client.get("/api/session?catalog=1"), number)

    def test_import_and_person_editor_share_the_name_limit(self):
        name = "名" * 150
        raw = self.workbook(["long_name", name, "业务成员"])
        preview = self.post(raw).json()
        self.assertEqual(preview["errors"], 0)
        self.assertEqual(self.post(raw, "commit", preview["preview_key"]).status_code, 200)
        self.assertEqual(Person.objects.get(username="long_name").first_name, name)
        invalid = self.workbook(["long_name", name + "外", "业务成员"])
        self.assertEqual(self.post(invalid).json()["errors"], 1)
