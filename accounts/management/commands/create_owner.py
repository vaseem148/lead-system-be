from getpass import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Role, User


class Command(BaseCommand):
    help = "Create the first owner. Asks for the password twice."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True, help="Email or mobile number used to sign in")
        parser.add_argument("--name", required=True)

    def handle(self, username, name, **options):
        username = username.strip().lower()
        if User.objects.filter(username=username).exists():
            raise CommandError(f"{username} already exists.")
        password = getpass("Password: ")
        if password != getpass("Password again: "):
            raise CommandError("The two passwords are not the same.")
        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages))
        User.objects.create_user(username=username, password=password, name=name, role=Role.objects.get(is_owner=True))
        self.stdout.write(self.style.SUCCESS(f"Owner {name} can now sign in as {username}."))
