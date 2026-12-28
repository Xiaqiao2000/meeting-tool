from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0027_project_sprint")]

    operations = [
        migrations.AddField(
            model_name="project",
            name="sprint_scope",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
    ]
