from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0026_incident_system")]

    operations = [
        migrations.AddField(
            model_name="project",
            name="sprint_active",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="project",
            name="sprint_target_date",
            field=models.DateField(blank=True, null=True),
        ),
    ]
