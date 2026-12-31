from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0028_project_sprint_scope")]

    operations = [
        migrations.AddField(
            model_name="eventremediation",
            name="archived_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]
