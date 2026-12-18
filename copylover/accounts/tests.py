from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse


class FirstAdminTests(TestCase):
    def test_bootstrap_prompts_for_password_and_leaves_existing_account_alone(self):
        password = "test-zebra-accordion-76!"
        with patch("accounts.management.commands.bootstrap_admin.getpass", side_effect=[password, password]):
            call_command("bootstrap_admin", phone="09121234567", stdout=StringIO())
        user = get_user_model().objects.get(username="admin")
        self.assertTrue(user.is_superuser and user.is_staff)
        self.assertTrue(user.check_password(password))
        self.assertEqual(user.phone, "+989121234567")
        with patch("accounts.management.commands.bootstrap_admin.getpass") as prompt:
            with self.assertRaises(CommandError):
                call_command("bootstrap_admin", stdout=StringIO())
        prompt.assert_not_called()
        user.refresh_from_db()
        self.assertTrue(user.check_password(password))

    def test_admin_dashboard_is_persian_and_shortcuts_respect_permissions(self):
        users = get_user_model()
        admin = users.objects.create_superuser("root", password="unused")
        self.client.force_login(admin)
        dashboard = self.client.get(reverse("admin:index"), headers={"accept-language": "en"})
        self.assertContains(dashboard, 'dir="rtl"')
        self.assertContains(dashboard, "دسترسی سریع")
        self.assertContains(dashboard, reverse("admin:bots_channel_changelist"))
        staff = users.objects.create_user("staff", is_staff=True)
        self.client.force_login(staff)
        dashboard = self.client.get(reverse("admin:index"))
        self.assertNotContains(dashboard, reverse("admin:bots_channel_changelist"))
