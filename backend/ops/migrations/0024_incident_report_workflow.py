from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0023_schedule_baseline"),
    ]

    operations = [
        migrations.AddField(
            model_name="eventremediation",
            name="report_stage",
            field=models.CharField(default="draft", max_length=24),
        ),
        migrations.AddField(
            model_name="eventremediation",
            name="report_data",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="eventremediation",
            name="quality_review",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="eventremediation",
            name="sre_group_review",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="eventremediation",
            name="report_published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
