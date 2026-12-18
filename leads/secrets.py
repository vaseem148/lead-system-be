"""Encrypts access tokens and webhook addresses before they go into the database."""
import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _box():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"leads:{settings.ENCRYPTION_KEY}".encode()).digest()))


def seal(value):
    return _box().encrypt(json.dumps(value).encode()).decode()


def unseal(text, default=None):
    if not text:
        return default
    try:
        return json.loads(_box().decrypt(text.encode()))
    except InvalidToken:  # the encryption key changed: the secret has to be entered again
        return default


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hint(value):
    """Enough to recognise a saved secret, never enough to use it."""
    return f"••••{value[-4:]}" if len(value or "") >= 12 else ("••••" if value else "")
