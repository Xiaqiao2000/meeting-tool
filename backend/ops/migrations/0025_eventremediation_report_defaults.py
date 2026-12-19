from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0024_incident_report_workflow"),
    ]

    operations = [
        migrations.AlterField(
            model_name="eventremediation",
            name="report_stage",
            field=models.CharField(db_default="draft", default="draft", max_length=24),
        ),
        migrations.AlterField(
            model_name="eventremediation",
            name="report_data",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
        migrations.AlterField(
            model_name="eventremediation",
            name="quality_review",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
        migrations.AlterField(
            model_name="eventremediation",
            name="sre_group_review",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
    ]
