# security.py


from cryptography.fernet import Fernet

from llm_gateway.core.config import get_settings

settings = get_settings()

cipher = Fernet(settings.API_KEY_ENCRYPTION_KEY.encode())


def encrypt_api_key(api_key: str) -> str:
    return cipher.encrypt(api_key.encode()).decode()


def decrypt_api_key(encrypted_api_key: str) -> str:
    return cipher.decrypt(encrypted_api_key.encode()).decode()
