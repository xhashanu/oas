"""Fernet encryption vault for Google Workspace credentials."""

from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from oas.domain.errors import WorkspaceAuthError


class VaultCrypto:
    """Encrypt and decrypt sensitive credential payloads using MultiFernet."""

    def __init__(self, keys: list[bytes]) -> None:
        if not keys:
            raise ValueError("VaultCrypto requires at least one Fernet key")
        self._fernet = MultiFernet([Fernet(k) for k in keys])

    def encrypt_json(self, payload: dict[str, Any]) -> bytes:
        """Serialize JSON payload and encrypt with primary Fernet key."""
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(raw)

    def decrypt_json(self, ciphertext: bytes) -> dict[str, Any]:
        """Decrypt Fernet blob and parse JSON payload."""
        try:
            plaintext = self._fernet.decrypt(ciphertext)
            data = json.loads(plaintext.decode("utf-8"))
        except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
            raise WorkspaceAuthError("Failed to decrypt stored Workspace credentials") from exc
        if not isinstance(data, dict):
            raise WorkspaceAuthError("Decrypted Workspace credential payload must be a JSON object")
        return data
