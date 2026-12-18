from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from accounts.models import ChatIdentity, User
from controlbot.auth import verify_contact
from core.phone import normalize_phone


class PhoneTests(SimpleTestCase):
    def test_forms(self):
        for raw in ("09121234567", "+98 912 123 4567", "989121234567", "9121234567",
                    "۰۹۱۲۱۲۳۴۵۶۷", "0098 912 123 4567"):
            self.assertEqual(normalize_phone(raw), "+989121234567", raw)

    def test_invalid(self):
        for raw in ("", None, "abc", "123"):
            self.assertIsNone(normalize_phone(raw))


class VerifyContactTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ali", password="x", is_staff=True, phone="09121234567")

    def contact(self, uid, phone="989121234567"):
        return {"phone_number": phone, "user_id": uid}

    def test_own_contact_logs_in(self):
        user, _ = verify_contact("bale", {"id": 5, "username": "Ali"}, "5", self.contact(5))
        self.assertEqual(user, self.user)
        self.assertTrue(ChatIdentity.objects.get(user=self.user, platform="bale").verified)

    def test_forwarded_contact_is_rejected(self):
        user, _ = verify_contact("bale", {"id": 5}, "5", self.contact(99))
        self.assertIsNone(user)

    def test_contact_without_user_id_is_rejected(self):
        user, _ = verify_contact("bale", {"id": 5}, "5", {"phone_number": "989121234567"})
        self.assertIsNone(user)

    def test_unknown_phone(self):
        user, _ = verify_contact("bale", {"id": 5}, "5", self.contact(5, "989350000000"))
        self.assertIsNone(user)

    def test_preregistered_chat_id_must_match(self):
        ChatIdentity.objects.create(user=self.user, platform="bale", chat_id="777")
        user, _ = verify_contact("bale", {"id": 5}, "5", self.contact(5))
        self.assertIsNone(user)
