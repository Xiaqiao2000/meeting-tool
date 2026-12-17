from datetime import date
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY
from django.core.cache import cache
from django.core.management import call_command, CommandError
from io import StringIO
from django.test import Client, TestCase, override_settings

from config.admin_networks import parse_admin_networks

from . import directory
from .models import Audit, Meeting, Milestone, Person, Project, Todo
from .test_login_encryption import encrypted_login

AD = ["ops.authentication.DomainBackend"]
EMERGENCY = ["ops.authentication.EmergencyBackend"]


@override_settings(OPS_AUTH_MODE="ad", AUTHENTICATION_BACKENDS=AD)
class DomainAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def login(self, username="New.User", password="sample"):
        return encrypted_login(self.client, username, password, "/api/login?catalog=1")

    @override_settings(OPS_FEEDBACK_URL="https://feedback.example.test/form?source=ops#report")
    @patch("ops.directory.authenticate", return_value="new.user")
    def test_first_login_then_grant_in_same_session(self, bind):
        self.assertNotIn("feedback_url", self.client.get("/api/session").json())
        data = self.login().json()
        self.assertEqual(data["user"]["role"], "pending")
        self.assertNotIn("feedback_url", data)
        self.assertNotIn("people", data)
        person = Person.objects.get(username="new.user")
        self.assertFalse(person.has_usable_password())
        self.assertEqual(self.client.get("/api/session?catalog=1&view=projects").json(), data)
        for path in ("projects", "people", "audit", "meetings", "jira/create-options"):
            self.assertEqual(self.client.get("/api/" + path).status_code, 403)
        sre = Person.objects.create_user("operator", role="sre")
        staff = Client()
        staff.force_login(sre, backend=AD[0])
        grant = staff.post("/api/people/import", {"people": [{"id": "NEW.User", "role": "member"}]},
                           content_type="application/json")
        self.assertEqual(grant.status_code, 200)
        person.refresh_from_db()
        self.assertEqual(person.role, "member")
        session = self.client.get("/api/session?catalog=1").json()
        self.assertEqual(session["user"]["id"], "new.user")
        self.assertEqual(session["feedback_url"], settings.OPS_FEEDBACK_URL)
        self.assertEqual(self.client.get("/api/projects").status_code, 200)
        self.assertEqual(bind.call_count, 1)
        person.is_active = False
        person.save(update_fields=["is_active"])
        self.assertEqual(self.client.get("/api/projects").status_code, 401)
        self.assertEqual(self.login().status_code, 403)

    @patch("ops.directory.authenticate")
    def test_invalid_unavailable_and_reserved_admin(self, bind):
        known = Person.objects.create_user("known", password="old-local", role="member")
        bind.side_effect = directory.InvalidDomainAccount()
        self.assertEqual(self.login(known.username, "old-local").status_code, 401)
        self.assertEqual(self.client.get("/api/projects").status_code, 401)
        bind.side_effect = TimeoutError("test")
        self.assertEqual(self.login().status_code, 503)
        self.assertFalse(Person.objects.filter(username="New.User").exists())
        self.assertEqual(self.login("ADMIN").status_code, 401)
        self.assertEqual(bind.call_count, 2)
        self.assertFalse(Audit.objects.exists())

    @override_settings(OPS_AUTH_MODE="local", OPS_PUBLIC_EXISTING_ACCOUNTS=True,
                       AUTHENTICATION_BACKENDS=["django.contrib.auth.backends.ModelBackend"])
    @patch("ops.directory.authenticate")
    def test_public_existing_accounts_keep_sessions_and_exclude_emergency_admin(self, bind):
        Person.objects.create_user("existing.user", role="sre", password="existing-test-only")
        Person.objects.create_user("admin", role="admin", password="emergency-test-only")
        self.assertEqual(self.login("admin", "emergency-test-only").status_code, 401)
        self.assertEqual(self.login("existing.user", "existing-test-only").json()["auth_mode"], "local")
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY], "django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get("/api/audit").status_code, 200)
        bind.assert_not_called()

    @patch("ops.directory.authenticate", side_effect=directory.InvalidDomainAccount)
    def test_account_limit_and_outage_not_counted(self, bind):
        with patch("ops.directory.authenticate", side_effect=TimeoutError()):
            for _ in range(9):
                self.assertEqual(self.login().status_code, 503)
        for i in range(8):
            self.assertEqual(encrypted_login(self.client, "User", "wrong",
                REMOTE_ADDR=f"192.0.2.{i + 1}").status_code, 401)
        self.assertEqual(self.login("USER").status_code, 429)
        self.assertEqual(bind.call_count, 8)

    def test_emergency_password_minimum_and_common_password(self):
        with patch("ops.management.commands.setup_local_admin.getpass", return_value="T8!k3vQz"):
            call_command("setup_local_admin", stdout=StringIO())
        user = Person.objects.get(username="admin")
        for rejected in ("T8!k3vQ", "password"):
            with self.subTest(rejected=rejected), self.assertRaises(CommandError), patch(
                "ops.management.commands.setup_local_admin.getpass", return_value=rejected
            ):
                call_command("setup_local_admin", stdout=StringIO())
        user.refresh_from_db()
        self.assertTrue(user.check_password("T8!k3vQz"))

    @patch("ops.management.commands.setup_local_admin.getpass", return_value="isolated-test-only-42")
    def test_existing_legacy_admin_is_preserved(self, prompt):
        person = Person.objects.create_user("admin", role="admin", password="existing", is_superuser=True)
        original_hash = person.password
        with self.assertRaises(CommandError):
            call_command("setup_local_admin", stdout=StringIO())
        person.refresh_from_db()
        self.assertEqual(person.password, original_hash)

    @override_settings(AUTHENTICATION_BACKENDS=EMERGENCY)
    @patch("ops.management.commands.setup_local_admin.getpass", return_value="isolated-test-only-42")
    def test_emergency_backend_is_local_only(self, prompt):
        call_command("setup_local_admin", stdout=StringIO())
        for addr, headers, status in [
            ("192.0.2.1", {}, 401),
            ("127.0.0.1", {"HTTP_X_FORWARDED_FOR": "192.0.2.1"}, 401),
            ("127.0.0.1", {}, 200),
        ]:
            response = encrypted_login(self.client, "admin", "isolated-test-only-42",
                HTTP_HOST="localhost", REMOTE_ADDR=addr, **headers)
            self.assertEqual(response.status_code, status)
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY], EMERGENCY[0])
        with override_settings(AUTHENTICATION_BACKENDS=AD):
            self.assertEqual(self.client.get("/api/projects").status_code, 401)
        self.assertTrue(Audit.objects.filter(action="emergency_login", actor="admin").exists())


    @override_settings(
        AUTHENTICATION_BACKENDS=["ops.authentication.OfficeAdminBackend"], OPS_AUTH_MODE="local",
        ALLOWED_HOSTS=["10.2.4.6"], PUBLIC_ORIGIN="http://10.2.4.6", OPS_ADMIN_NETWORKS=parse_admin_networks("192.0.2.7"),
        OPS_PUBLIC_EXISTING_ACCOUNTS=False, OPS_CLOUDFLARE_ORIGIN=False, SESSION_COOKIE_NAME="omt_office_admin_session",
        SESSION_COOKIE_PATH="/meeting-tool-admin/", MIDDLEWARE=["ops.authentication.office_admin_only", *settings.MIDDLEWARE],
    )
    def test_office_admin_login_audit_and_session_boundaries(self):
        from .authentication import EMERGENCY_GROUP
        from django.contrib.auth.models import Group
        office = Client(HTTP_HOST="10.2.4.6", HTTP_X_OMT_ADMIN_CLIENT="192.0.2.7")
        employee = Person.objects.create_user("office.member", password="fixture-pass")
        admin = Person.objects.create_user("admin", password="fixture-pass", role="admin")

        def login(username):
            return encrypted_login(office, username, "fixture-pass", HTTP_ORIGIN="http://10.2.4.6")

        self.assertEqual(login(employee.username).status_code, 401)
        self.assertEqual(login(admin.username).status_code, 401)
        admin.groups.add(Group.objects.create(name=EMERGENCY_GROUP))
        response = login(admin.username)
        self.assertEqual(response.json()["user"]["id"], "admin")
        self.assertEqual(response.cookies["omt_office_admin_session"]["path"], "/meeting-tool-admin/")
        self.assertEqual(office.session[BACKEND_SESSION_KEY], "ops.authentication.OfficeAdminBackend")
        self.assertEqual(Audit.objects.get(action="emergency_login", actor="admin").after, {"entry": "office_admin"})
        self.assertEqual(office.get("/api/audit").status_code, 200)
        self.assertEqual(office.get("/api/audit", HTTP_X_OMT_ADMIN_CLIENT="198.51.100.7").status_code, 403)
        # Even with the same session store, the other listeners do not restore office admin sessions.
        for backends in (EMERGENCY, AD):
            with self.subTest(backends=backends), override_settings(AUTHENTICATION_BACKENDS=backends):
                self.assertEqual(office.get("/api/audit").status_code, 401)
        admin.groups.clear()
        self.assertEqual(office.get("/api/audit").status_code, 401)


class RoleAndAuditTests(TestCase):
    def setUp(self):
        self.sre = Person.objects.create_user("sre", role="sre")
        self.admin = Person.objects.create_user("admin", role="admin")
        self.member = Person.objects.create_user("member", role="member")
        self.own = Project.objects.create(name="自己项目", reporter=self.sre)
        self.other = Project.objects.create(name="其他项目", reporter=self.member)
        self.other.followers.add(self.member)
        ms = Milestone.objects.create(project=self.other, title="阶段")
        self.todo = Todo.objects.create(milestone=ms, assignee=self.member, title="测试")
        self.meeting = Meeting.objects.create(host=self.sre, kind="week", title="测试会议",
            start_date=date.today(), end_date=date.today())
        self.client.force_login(self.sre)

    def write(self, method, path, **body):
        return getattr(self.client, method)("/api/" + path, body, content_type="application/json")

    def test_sre_can_read_other_projects_and_audit_but_cannot_edit(self):
        response = self.write("post", "projects", name="自己负责", followers=["sre"])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["reporter"], "sre")
        response = self.write("post", "projects", name="成员负责", reporter="member", followers=["member"])
        self.assertEqual(response.status_code, 403)
        response = self.write("post", "projects", name="成员汇报", reporter="member", followers=["member", "sre"])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["reporter"], "member")
        self.assertEqual(self.client.get(f"/api/projects/{self.other.pk}").status_code, 200)
        self.assertEqual(self.write("patch", f"projects/{self.other.pk}", version=1, status="paused").status_code, 403)
        self.assertEqual(self.write("post", "milestones", project_id=self.other.pk, title="测试").status_code, 403)
        self.assertEqual(self.write("patch", f"todos/{self.todo.pk}", version=1, status="done").status_code, 403)
        self.assertEqual(self.write("post", f"meetings/{self.meeting.pk}/report",
                                    project_id=self.other.pk, version=1, progress="修改", report_version=0).status_code, 403)
        self.assertEqual(self.client.get("/api/audit").status_code, 200)
        self.assertEqual(self.write("post", "audit").status_code, 405)

    def test_sre_project_membership_granted_by_another_project_manager(self):
        path = f"projects/{self.other.pk}"
        for change in ({"reporter": "sre"}, {"followers": ["member", "sre"]}):
            self.assertEqual(self.write("patch", path, version=1, **change).status_code, 403)
        self.assertFalse(self.other.involves(self.sre))
        self.client.force_login(self.member)
        self.assertEqual(self.write("patch", path, version=1, followers=["member", "sre"]).status_code, 200)
        self.assertTrue(self.other.involves(self.sre))

    def test_member_can_manage_own_project_and_create_own_meeting(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(f"/api/projects/{self.own.pk}").status_code, 200)
        self.assertEqual(self.write("post", "projects", name="新项目", followers=["member"]).status_code, 403)
        self.assertEqual(self.write("patch", f"projects/{self.own.pk}", version=1, status="paused").status_code, 403)
        self.assertEqual(self.write("post", "milestones", project_id=self.own.pk, title="里程碑").status_code, 403)
        self.assertEqual(self.write("patch", f"projects/{self.other.pk}", version=1, status="paused").status_code, 200)
        self.assertEqual(self.write("post", "milestones", project_id=self.other.pk, title="测试").status_code, 201)
        start = date.today().isoformat()
        meeting = self.write("post", "meetings", kind="week", title="成员发起", start_date=start, end_date=start,
                             attendees=["sre", "member"])
        self.assertEqual(meeting.status_code, 201)
        self.assertEqual(meeting.json()["host"], "member")
        self.assertEqual(self.write("patch", f"meetings/{meeting.json()['id']}", version=1, title="新标题").status_code, 200)
        self.assertEqual(self.write("patch", f"meetings/{self.meeting.pk}", version=1, title="新标题").status_code, 403)
        self.assertEqual(self.client.get("/api/audit").status_code, 403)

    def test_sre_cannot_promote_or_disable_privileged_people(self):
        peer = Person.objects.create_user("other.sre", role="sre")
        for target, data in [(self.member, {"role": "sre"}), (peer, {"active": False}),
                             (peer, {"name": "changed"}), (self.admin, {"role": "member"})]:
            self.assertEqual(self.write("patch", "people/" + target.username, **data).status_code, 403)
        self.assertEqual(self.write("post", "people/import", people=[
            {"id": "ordinary.user"}, {"id": "other.sre", "role": "member"}]).status_code, 403)
        self.assertFalse(Person.objects.filter(username="ordinary.user").exists())
        self.assertEqual(self.write("post", "people/import", people=[{"id": "ordinary.user"}]).status_code, 200)
        self.assertEqual(Person.objects.get(username="ordinary.user").role, "member")
        self.assertEqual(self.write("post", "people/import", people=[{"id": "ADMIN"}]).status_code, 403)

    def test_only_reserved_admin_grants_sre_and_old_business_roles_default_to_member(self):
        for role in ("leader", "admin"):
            with self.subTest(role=role):
                legacy = Person.objects.create_user("former." + role, role=role)
                self.client.force_login(legacy)
                self.assertEqual(self.client.get("/api/session").json()["user"]["role"], "member")
                self.assertEqual(self.client.get("/api/audit").status_code, 403)
                self.assertEqual(self.write("patch", "people/member", role="sre").status_code, 403)
                self.assertEqual(self.write("post", "groups", name="旧角色创建分组").status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.write("patch", "people/member", role="sre").status_code, 200)
        self.assertEqual(self.write("post", "people/import", people=[{"id": "new.sre", "role": "sre"}]).status_code, 200)
        self.assertEqual(self.write("patch", "people/former.leader", role="sre").status_code, 200)
        self.assertEqual(Person.objects.get(username="former.admin").effective_role, "member")

    def test_sre_delegate_is_audited(self):
        self.other.followers.add(self.sre)
        self.assertEqual(self.write("patch", f"todos/{self.todo.pk}", version=1, status="done").status_code, 200)
        entry = Audit.objects.get(object_type="Todo")
        self.assertEqual((entry.actor, entry.after["assignee"]), ("sre", "member"))
        self.assertEqual(self.write("post", f"meetings/{self.meeting.pk}/report", project_id=self.other.pk,
                                    version=1, report_version=0, conclusion="继续观察").status_code, 200)
        self.assertEqual(Audit.objects.filter(action="conclusion", actor="sre").count(), 1)

    def test_only_important_changes_recorded(self):
        path = f"projects/{self.own.pk}"
        self.assertEqual(self.write("patch", path, version=1, name=self.own.name).status_code, 200)
        self.assertFalse(Audit.objects.exists())
        self.assertEqual(self.write("patch", path, version=2, status="paused").status_code, 200)
        entry = Audit.objects.get()
        self.assertEqual((entry.before["status"], entry.after["status"]), ("active", "paused"))
        path = f"meetings/{self.meeting.pk}/report"
        self.assertEqual(self.write("post", path, version=1, project_id=self.own.pk, progress="草稿").status_code, 200)
        self.assertFalse(Audit.objects.filter(action="report").exists())
        self.assertEqual(self.write("post", path, version=2, project_id=self.own.pk, report_version=1, submitted=True).status_code, 200)
        self.assertEqual(Audit.objects.filter(action="report").count(), 1)


class DirectoryContractTests(TestCase):
    @patch.dict("os.environ", {"LDAP_URL": "ldap://dc.test.invalid", "LDAP_BASE_DN": "DC=test",
                              "LDAP_START_TLS": "true", "LDAP_BIND_FORMAT": "{username}@test.invalid"})
    @patch("ops.directory.ldap3.Connection")
    def test_starttls_before_user_bind_and_directory_errors(self, connection):
        conn = connection.return_value
        conn.start_tls.return_value = False
        with self.assertRaises(RuntimeError):
            directory.authenticate("test.user", "test-only")
        conn.bind.assert_not_called()
        conn.start_tls.return_value = True
        conn.bind.return_value = False
        conn.result = {"result": 49}
        with self.assertRaises(directory.InvalidDomainAccount):
            directory.authenticate("test.user", "test-only")
        conn.bind.return_value = True
        conn.entries = []
        conn.result = {"result": 0}
        with self.assertRaises(directory.InvalidDomainAccount):
            directory.authenticate("test.user", "test-only")
        conn.result = {"result": 50}
        with self.assertRaises(RuntimeError):
            directory.authenticate("test.user", "test-only")
        self.assertEqual(conn.unbind.call_count, 4)

    @patch.dict("os.environ", {"LDAP_URL": "ldap://dc.test.invalid", "LDAP_BASE_DN": "DC=test",
                              "LDAP_START_TLS": "false"})
    @patch("ops.directory.ldap3.Connection")
    def test_insecure_or_fixed_bind_configuration_rejected_before_connection(self, connection):
        with self.assertRaises(RuntimeError):
            directory.authenticate("test.user", "test-only")
        with patch.dict("os.environ", {"LDAP_URL": "ldaps://dc.test.invalid",
                                      "LDAP_BIND_FORMAT": "fixed@test.invalid"}):
            with self.assertRaises(RuntimeError):
                directory.authenticate("test.user", "test-only")
        connection.assert_not_called()
