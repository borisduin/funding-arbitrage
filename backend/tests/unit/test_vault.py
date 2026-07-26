"""Tests for the Fernet-backed credential vault."""

from __future__ import annotations

import pytest

from app.security.vault import Vault


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Vault:
    # Stable, well-formed key for tests; not a real production secret.
    monkeypatch.setenv("FERNET_MASTER_KEY", "pP5hi9CsLu5HKWThMm8D2cYHnjHYb2_xh5svTAQeyl4=")
    return Vault.from_settings()


def test_vault_roundtrip_preserves_plaintext(vault: Vault) -> None:
    plaintext = "binance_api_key_xyz"
    ciphertext = vault.encrypt(plaintext)
    assert ciphertext != plaintext
    assert vault.decrypt(ciphertext) == plaintext


def test_vault_decrypt_with_wrong_key_raises(vault: Vault) -> None:
    ciphertext = vault.encrypt("top secret")
    other = Vault.from_env_value("PibN3sINZ0Y13lV5zdBWTAgrGjuzzH16YHe8JZB4xWk=")
    with pytest.raises(Exception):
        other.decrypt(ciphertext)


def test_vault_rejects_empty_master_key() -> None:
    with pytest.raises(ValueError):
        Vault.from_env_value("")


def test_vault_rejects_malformed_master_key() -> None:
    with pytest.raises(ValueError):
        Vault.from_env_value("not-a-real-fernet-key")
