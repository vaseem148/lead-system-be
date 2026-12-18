"""Owner and Manager become rows. Everybody keeps exactly the rights they had."""
from django.db import migrations


def fill(apps, schema_editor):
    Role, User = apps.get_model("accounts", "Role"), apps.get_model("accounts", "User")
    prefs = apps.get_model("leads", "Preferences").objects.first()
    can = ["work", "assign", "share"] + (["call"] if prefs is None or prefs.manager_can_call else [])
    owner = Role.objects.create(name="Owner", is_owner=True)
    manager = Role.objects.create(name="Manager", can=can)
    User.objects.filter(role="owner").update(new_role=owner)
    User.objects.exclude(role="owner").update(new_role=manager)


def back(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    User.objects.filter(new_role__is_owner=True).update(role="owner")
    User.objects.filter(new_role__is_owner=False).update(role="manager")
    User.objects.update(new_role=None)
    apps.get_model("accounts", "Role").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_role"), ("leads", "0001_initial")]
    operations = [migrations.RunPython(fill, back)]
