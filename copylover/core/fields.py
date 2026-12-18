from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models


def _fernet() -> Fernet:
    if not settings.FERNET_KEY:
        raise ImproperlyConfigured("FERNET_KEY is not set")
    return Fernet(settings.FERNET_KEY.encode())


class EncryptedTextField(models.TextField):
    def get_prep_value(self, value):
        if value in (None, ""):
            return value
        return _fernet().encrypt(value.encode()).decode()

    def from_db_value(self, value, expression, connection):
        if value in (None, ""):
            return value
        return _fernet().decrypt(value.encode()).decode()