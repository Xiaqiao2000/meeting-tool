from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0025_eventremediation_report_defaults")]

    operations = [
        migrations.AddField(
            model_name="incident",
            name="system",
            field=models.CharField(blank=True, db_default="", default="", max_length=200),
        ),
    ]
