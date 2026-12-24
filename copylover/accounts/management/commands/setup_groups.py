from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create the 'customers' group."

    def handle(self, *args, **options):
        group, _ = Group.objects.get_or_create(name="customers")
        perms = Permission.objects.filter(content_type__app_label__in=["bots", "routing", "intelligence"])
        for suffix in ("messagefingerprint", "mlweights", "channelprofile"):
            perms = perms.exclude(codename__endswith=suffix)
        perms = perms.exclude(codename__in=[
            "add_messagelog", "change_messagelog", "delete_messagelog",
            "add_adapproval", "change_adapproval",
            "add_linestat", "add_pendingshare", "delete_pendingshare"])
        acct = Permission.objects.filter(content_type__app_label="accounts",
                                         codename__in=["change_account", "view_account", "add_chatidentity",
                                                       "change_chatidentity", "view_chatidentity",
                                                       "delete_chatidentity"])
        group.permissions.set(list(perms) + list(acct))
        self.stdout.write(f"customers group ready ({perms.count() + acct.count()} permissions)")
