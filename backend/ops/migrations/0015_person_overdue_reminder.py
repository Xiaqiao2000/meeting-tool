from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ops", "0014_project_note_attachments")]
    operations = [
        migrations.AddField(
            model_name="person",
            name="last_overdue_reminder_on",
            field=models.DateField(null=True, editable=False),
        ),
    ]
