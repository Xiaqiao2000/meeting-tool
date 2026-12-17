from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command, CommandError
from django.db import connection
from django.core.exceptions import ValidationError
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, TransactionTestCase

from .models import Audit, Person, Project
from .schema_names import RECORDER, legacy_name


class TableNamespaceTests(TestCase):
    def test_application_managed_references_and_indexes(self):
        self.assertFalse(connection.features.supports_foreign_keys)
        from ops.relations import foreign_keys

        expected = {(model._meta.db_table, field.column)
                    for model in apps.get_models(include_auto_created=True)
                    for field in foreign_keys(model)}
        self.assertIn(("omt_meetingdeletion", "meeting_id"), expected)
        self.assertIn(("omt_remediationjira", "task_id"), expected)
        self.assertIn(("omt_summarypushrun", "rule_id"), expected)
        self.assertIn(("omt_projectnote", "project_id"), expected)
        self.assertIn(("omt_projectnote", "author_id"), expected)
        self.assertIn(("omt_projectnote", "updated_by_id"), expected)
        self.assertIn(("omt_projectnoteattachment", "note_id"), expected)
        self.assertIn(("omt_projectnoteattachment", "uploader_id"), expected)
        self.assertIn(("omt_quarterlysummary", "owner_id"), expected)
        self.assertIn(("omt_quarterlysummary", "project_id"), expected)
        self.assertIn(("omt_quarterlyedition", "summary_id"), expected)
        self.assertIn(("omt_quarterlyedition", "editor_id"), expected)
        self.assertIn(("omt_projectnotemetadata", "note_id"), expected)
        self.assertIn(("omt_projectnote_favorites", "person_id"), expected)
        self.assertIn(("omt_projectnote_favorites", "projectnote_id"), expected)
        self.assertIn(("omt_conclusionlink", "conclusion_id"), expected)
        self.assertIn(("omt_writingreport", "owner_id"), expected)
        self.assertIn(("omt_writingreport", "project_id"), expected)
        self.assertEqual(len(expected), 55)
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE "
                           "WHERE TABLE_SCHEMA=DATABASE() AND LEFT(TABLE_NAME,4)='omt_' "
                           "AND REFERENCED_TABLE_NAME IS NOT NULL")
            self.assertEqual(cursor.fetchone(), (0,))
            cursor.execute("SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.STATISTICS "
                           "WHERE TABLE_SCHEMA=DATABASE() AND SEQ_IN_INDEX=1")
            self.assertFalse(expected.difference(cursor.fetchall()))
        reporter = Person.objects.create(username="relations.test")
        missing = reporter.pk + 1_000_000
        with self.assertRaises(ValidationError):
            Project.objects.create(name="无效负责人", reporter_id=missing)
        project = Project.objects.create(name="验证关联", reporter=reporter)
        with self.assertRaises(ValidationError):
            project.followers.add(missing)

    def test_migration_rejects_an_engine_that_would_create_constraints(self):
        with patch.object(connection.features, "supports_foreign_keys", True):
            with self.assertRaisesMessage(CommandError, "禁止创建物理外键"):
                call_command("migrate", interactive=False, stdout=StringIO())

    def test_writing_table_ddl_contains_only_application_managed_relations(self):
        out = StringIO()
        call_command("sqlmigrate", "ops", "0022", stdout=out)
        sql = out.getvalue().upper()
        self.assertIn("OMT_WRITING_PROJECT", sql)
        self.assertIn("OMT_WRITING_HISTORY", sql)
        self.assertNotIn("FOREIGN KEY", sql)
        self.assertNotIn("REFERENCES", sql)

    def test_migration_history_orm_and_physical_tables_agree(self):
        runtime = {m._meta.db_table for m in apps.get_models(include_auto_created=True)}
        historical = MigrationLoader(None).project_state().apps
        rendered = {m._meta.db_table for m in historical.get_models(include_auto_created=True)}
        self.assertEqual(rendered, runtime)
        self.assertEqual(MigrationRecorder.Migration._meta.db_table, RECORDER)
        self.assertTrue(all(t.startswith("omt_") for t in runtime))
        self.assertIn("omt_person_user_permissions", runtime)
        self.assertIn("omt_auth_group_permissions", runtime)
        physical = {t for t in connection.introspection.table_names() if t.startswith("omt_")}
        self.assertEqual(physical, runtime | {RECORDER})


class LegacyRenameTests(TransactionTestCase):
    def test_history_and_m2m_survive_atomic_roundtrip(self):
        person = Person.objects.create_user("test.rename")
        project = Project.objects.create(name="保留数据", reporter=person)
        project.followers.add(person)
        recorder = MigrationRecorder(connection)
        before = list(recorder.migration_qs.order_by("pk").values_list("pk", "app", "name", "applied"))
        names = {m._meta.db_table for m in apps.get_models(include_auto_created=True)} | {RECORDER}
        out = StringIO()
        call_command("rename_legacy_tables", reverse=True, stdout=out)
        self.assertIn("预检通过", out.getvalue())
        self.assertTrue(project.followers.filter(pk=person.pk).exists())
        call_command("rename_legacy_tables", reverse=True, apply=True, stdout=out)
        try:
            for name in names:
                self.assertIn(legacy_name(name), connection.introspection.table_names())
            with self.assertRaisesMessage(CommandError, "检测到旧版"):
                call_command("migrate", interactive=False, stdout=out)
            self.assertFalse(names & set(connection.introspection.table_names()))
            call_command("rename_legacy_tables", apply=True, stdout=out)
            call_command("rename_legacy_tables", apply=True, stdout=out)
            self.assertTrue(project.followers.filter(pk=person.pk).exists())
            self.assertEqual(before, list(recorder.migration_qs.order_by("pk").values_list("pk", "app", "name", "applied")))
        finally:
            # An assertion before the forward rename must not leave the disposable test DB in its old layout.
            if RECORDER not in connection.introspection.table_names():
                call_command("rename_legacy_tables", apply=True, stdout=out)

    def test_migrate_refuses_untracked_prefixed_table(self):
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE omt_fixture_collision (id BIGINT PRIMARY KEY) ENGINE=InnoDB")
            try:
                with self.assertRaisesMessage(CommandError, "实际表与迁移历史不一致"):
                    call_command("migrate", interactive=False, stdout=StringIO())
            finally:
                cursor.execute("DROP TABLE omt_fixture_collision")


class SharedBootstrapTests(TransactionTestCase):
    def test_plan_rejects_foreign_table_referencing_app_table(self):
        # Simulate the external information_schema row without REFERENCES privileges.
        def external_reference(execute, query, params, many, context):
            if query.startswith("SELECT TABLE_NAME, REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE"):
                return execute("SELECT 'portal_fixture_project', 'omt_project'", (), many, context)
            return execute(query, params, many, context)

        with connection.execute_wrapper(external_reference):
            with self.assertRaisesMessage(CommandError, "检测到跨越 omt_ 范围的外键"):
                call_command("bootstrap_deployment", plan=True, stdout=StringIO())

    def test_plan_rejects_case_variant_of_reserved_table(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT @@lower_case_table_names")
            if cursor.fetchone()[0] != 0:
                self.skipTest("Server itself rejects case-only duplicate table names")
            cursor.execute("CREATE TABLE OMT_PROJECT (marker INT PRIMARY KEY)")
            try:
                cursor.execute("INSERT INTO OMT_PROJECT VALUES (73)")
                with self.assertRaises(CommandError):
                    call_command("bootstrap_deployment", plan=True, stdout=StringIO())
                cursor.execute("SELECT marker FROM OMT_PROJECT")
                self.assertEqual(cursor.fetchall(), [(73,)])
            finally:
                cursor.execute("DROP TABLE OMT_PROJECT")

    def test_read_only_plan_and_bootstrap_preserve_another_sites_django_tables(self):
        originals = {
            "django_migrations": ("app VARCHAR(40), name VARCHAR(80), applied DATETIME",
                                  "'portal', '0001_initial', '2021-03-01'"),
            "django_content_type": ("app_label VARCHAR(40), model VARCHAR(40)", "'portal', 'event'"),
            "auth_group": ("name VARCHAR(40)", "'portal-staff'"),
            "auth_permission": ("codename VARCHAR(40)", "'portal_access'"),
            "django_session": ("session_data VARCHAR(40)", "'portal-session'"),
        }
        with connection.cursor() as cursor:
            created = []
            try:
                for table, (columns, values) in originals.items():
                    cursor.execute(f"CREATE TABLE {table} (id INT PRIMARY KEY, {columns})")
                    created.append(table)
                    cursor.execute(f"INSERT INTO {table} VALUES (9, {values})")

                def snapshot():
                    records = {}
                    for table in originals:
                        cursor.execute(f"SHOW CREATE TABLE {table}")
                        definition = cursor.fetchone()[1]
                        cursor.execute(f"SELECT * FROM {table} ORDER BY id")
                        records[table] = (definition, cursor.fetchall())
                    return records

                before = snapshot()
                statements = []

                def observe(execute, query, params, many, context):
                    statements.append(query.split(None, 1)[0].upper())
                    return execute(query, params, many, context)

                with connection.execute_wrapper(observe), patch(
                    "ops.management.commands.setup_local_admin.getpass", side_effect=AssertionError("plan prompted")
                ):
                    call_command("bootstrap_deployment", plan=True, stdout=StringIO())
                self.assertFalse({"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP",
                                  "TRUNCATE", "RENAME"} & set(statements))
                self.assertFalse(Person.objects.filter(username="admin").exists())
                self.assertEqual(snapshot(), before)
                with patch("ops.management.commands.setup_local_admin.getpass", return_value="test-only-Local-42"):
                    call_command("bootstrap_deployment", stdout=StringIO())
                self.assertEqual(snapshot(), before)
                self.assertTrue(Person.objects.filter(username="admin").exists())
                self.assertEqual(Audit.objects.filter(action="emergency_setup").count(), 1)
            finally:
                for table in reversed(created):
                    cursor.execute(f"DROP TABLE {table}")
