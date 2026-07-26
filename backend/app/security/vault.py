"""Fernet-backed credential vault.

API keys for live trading must never be stored in plaintext. The :class:`Vault`
wraps a :class:`cryptography.fernet.Fernet` instance and provides a tiny
``encrypt`` / ``decrypt`` API. The master key is sourced from the
``FERNET_MASTER_KEY`` env var (auto-derived by Pydantic Settings) and
generated once with ``python -c "from cryptography.fernet import Fernet;
print(Fernet.generate_key().decode())"``.

Failures are loud: an empty or malformed key raises :class:`ValueError`
upfront so misconfiguration never silently falls back to plaintext. Decrypt
errors (wrong key, tampered ciphertext) propagate as :class:`InvalidToken`.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


class Vault:
    """Thin wrapper around a single Fernet instance."""

    def __init__(self, master_key: str) -> None:
        if not master_key:
            raise ValueError("FERNET_MASTER_KEY is empty")
        try:
            self._fernet = Fernet(master_key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"FERNET_MASTER_KEY is not a valid Fernet key: {exc}") from exc

    @classmethod
    def from_settings(cls) -> Vault:
        return cls(settings.FERNET_MASTER_KEY)

    @classmethod
    def from_env_value(cls, value: str) -> Vault:
        return cls(value)

    def encrypt(self, plaintext: str) -> str:
        if not isinstance(plaintext, str):
            raise TypeError("plaintext must be a string")
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise InvalidToken("ciphertext could not be decrypted with the configured master key") from exc


__all__ = ["Vault"]
