"""Only resume an interrupted MySQL DDL step if its shape matches exactly."""
from django.core.management.base import CommandError
from django.db import migrations, models


class ResumeColumn(migrations.AddField):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        model = to_state.apps.get_model(app_label, self.model_name)
        field = model._meta.get_field(self.name)
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "SELECT COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                [model._meta.db_table, field.column],
            )
            actual = cursor.fetchone()
        if not actual or schema_editor.collect_sql:
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        if actual != (field.db_type(schema_editor.connection), "YES", None, ""):
            raise CommandError(f"{model._meta.db_table}.{field.column} 与目标字段结构不一致")


class ResumeIndex(migrations.AddIndex):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        table = to_state.apps.get_model(app_label, self.model_name)._meta.db_table
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "SELECT COLUMN_NAME, NON_UNIQUE, SUB_PART, INDEX_TYPE, COLLATION FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND INDEX_NAME = %s ORDER BY SEQ_IN_INDEX",
                [table, self.index.name],
            )
            actual = cursor.fetchall()
        if not actual or schema_editor.collect_sql:
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        if actual != [(field, 1, None, "BTREE", "A") for field in self.index.fields]:
            raise CommandError(f"{table}.{self.index.name} 与目标索引不一致")


class Migration(migrations.Migration):
    dependencies = [("ops", "0020_conclusion_links")]
    operations = [
        ResumeColumn(
            model_name='copiedreport',
            name='plans',
            field=models.TextField(blank=True, null=True),
        ),
        ResumeColumn(
            model_name='projectsummary',
            name='plans',
            field=models.TextField(blank=True, null=True),
        ),
        ResumeColumn(
            model_name='report',
            name='plans',
            field=models.TextField(blank=True, null=True),
        ),
        ResumeColumn(
            model_name='todo',
            name='work_notes',
            field=models.JSONField(blank=True, null=True),
        ),
        ResumeIndex(
            model_name='todo',
            index=models.Index(fields=['completed_at'], name='omt_todo_completed'),
        ),
        ResumeIndex(
            model_name='todo',
            index=models.Index(fields=['created_at'], name='omt_todo_created'),
        ),
    ]
