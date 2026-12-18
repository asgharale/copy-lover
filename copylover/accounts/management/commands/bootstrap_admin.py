from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create the first admin using an interactively entered password."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="admin")
        parser.add_argument("--phone", default="")

    def handle(self, *args, **options):
        users = get_user_model()
        username = users.normalize_username(options["username"].strip())
        if users.objects.filter(username=username).exists():
            raise CommandError("That username already exists. Its password and permissions were kept.")
        admin = users(username=username, phone=options["phone"] or None, is_staff=True, is_superuser=True)
        try:
            admin.full_clean(exclude=["password"])
            password = getpass("Admin password: ")
            if password != getpass("Confirm admin password: "):
                raise CommandError("Passwords do not match.")
            if not password.strip():
                raise CommandError("Enter a non-empty password.")
            validate_password(password, admin)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from None
        admin.set_password(password)
        admin.save()
        self.stdout.write(self.style.SUCCESS(f"Admin account created: {username}"))
