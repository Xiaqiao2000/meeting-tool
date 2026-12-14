import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0010_remediation_jira")]

    operations = [
        migrations.AddField(
            model_name="person",
            name="push_mobile",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.CreateModel(
            name="SummaryPushRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField(default=1)),
                ("name", models.CharField(max_length=80)),
                ("group_id", models.CharField(max_length=100)),
                ("lookback_days", models.PositiveSmallIntegerField(default=7)),
                ("message", models.CharField(max_length=500)),
                ("enabled", models.BooleanField(default=True)),
                ("weekdays", models.JSONField()),
                ("time", models.TimeField()),
                ("next_run_at", models.DateTimeField(db_index=True, null=True)),
                ("deleted", models.BooleanField(default=False)),
            ],
        ),
        migrations.CreateModel(
            name="SummaryPushRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("dispatch_key", models.CharField(max_length=48)),
                ("rule_name", models.CharField(max_length=80)),
                ("group_id", models.CharField(max_length=100)),
                ("source", models.CharField(max_length=12)),
                ("operator", models.CharField(blank=True, max_length=150)),
                ("status", models.CharField(max_length=12)),
                ("detail", models.CharField(blank=True, max_length=200)),
                ("project_count", models.PositiveIntegerField(default=0)),
                ("recipient_count", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("finished_at", models.DateTimeField(null=True)),
                ("rule", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="ops.summarypushrule")),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("rule", "dispatch_key"), name="one_summary_push_dispatch")
            ]},
        ),
    ]
