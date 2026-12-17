"""Encrypt each company's secrets before they are stored (stage 5).

Fernet (from the cryptography library) is authenticated encryption: without the master key
the stored value cannot be read, and a value that was changed is rejected instead of
decrypted into garbage. The master key (KOTI_MASTER_KEY) lives only in .env: a copy of the
database alone gives no usable API key.
"""

from cryptography.fernet import Fernet, InvalidToken

from app.config import PROJECT_ROOT, env_settings


class SecretError(RuntimeError):
    pass


def ensure_master_key() -> bool:
    """Create KOTI_MASTER_KEY in .env if missing (never printed). True if it was created."""
    if env_settings().koti_master_key:
        return False
    env_file = PROJECT_ROOT / ".env"
    text = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    block = ("\n# --- Etapa 5: llave maestra que cifra las claves de cada empresa en la base ---\n"
             "# Si se pierde, hay que volver a dar de alta las claves de cada empresa.\n"
             f"KOTI_MASTER_KEY={Fernet.generate_key().decode()}\n")
    env_file.write_text(text.rstrip("\n") + "\n" + block, encoding="utf-8")
    env_settings.cache_clear()
    return True


def _fernet() -> Fernet:
    key = env_settings().koti_master_key
    if not key:
        raise SecretError("Falta KOTI_MASTER_KEY en .env")
    return Fernet(key.encode())


def encrypt(value: str | None) -> str | None:
    return _fernet().encrypt(value.encode()).decode() if value else None


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise SecretError("No se pudo descifrar una clave: la llave maestra no es la que la cifró") from exc
