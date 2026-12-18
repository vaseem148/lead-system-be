import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_fill_roles")]

    operations = [
        migrations.RemoveField(model_name="user", name="role"),
        migrations.RenameField(model_name="user", old_name="new_role", new_name="role"),
        migrations.AlterField(
            model_name="user",
            name="role",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="people", to="accounts.role"),
        ),
    ]
