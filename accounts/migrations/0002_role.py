import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Role",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=40, unique=True)),
                ("is_owner", models.BooleanField(default=False)),
                ("can", models.JSONField(blank=True, default=list)),
                (
                    "sees",
                    models.CharField(
                        choices=[
                            ("all", "All leads"),
                            ("hiring", "Hiring leads"),
                            ("service", "Service leads"),
                            ("own", "Only their own leads"),
                        ],
                        default="all",
                        max_length=8,
                    ),
                ),
                ("changed_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["-is_owner", "name"]},
        ),
        migrations.AddField(
            model_name="user",
            name="new_role",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="people", to="accounts.role"),
        ),
    ]
