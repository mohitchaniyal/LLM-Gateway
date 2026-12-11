import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet

from llm_gateway.core.config import get_settings

settings = get_settings()

cipher = Fernet(settings.API_KEY_ENCRYPTION_KEY.encode())

VIRTUAL_KEY_PREFIX = "vk-"


def encrypt_api_key(api_key: str) -> str:
    return cipher.encrypt(api_key.encode()).decode()


def decrypt_api_key(encrypted_api_key: str) -> str:
    return cipher.decrypt(encrypted_api_key.encode()).decode()


def generate_virtual_key() -> str:
    return f"{VIRTUAL_KEY_PREFIX}{secrets.token_urlsafe(32)}"


def hash_virtual_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def verify_admin_key(candidate: str) -> bool:
    return hmac.compare_digest(candidate, settings.ADMIN_API_KEY)
