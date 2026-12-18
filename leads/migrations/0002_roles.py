from django.db import migrations, models


class Migration(migrations.Migration):
    """'Managers can call' is now a right of each role. The Excel link remembers if its maker could see numbers."""

    dependencies = [("leads", "0001_initial"), ("accounts", "0003_fill_roles")]

    operations = [
        migrations.RemoveField(model_name="preferences", name="manager_can_call"),
        migrations.AddField(model_name="exportlink", name="full", field=models.BooleanField(default=True, help_text="False = numbers hidden, as its maker sees them")),
    ]
