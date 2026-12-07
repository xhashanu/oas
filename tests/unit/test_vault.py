"""Unit tests for MultiFernet credential vault encryption and key rotation."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from oas.domain.errors import WorkspaceAuthError
from oas.infra.vault import VaultCrypto


def test_vault_roundtrip_and_multifernet_rotation() -> None:
    k1 = Fernet.generate_key()
    k2 = Fernet.generate_key()

    v1 = VaultCrypto([k1])
    blob = v1.encrypt_json({"refresh_token": "1//abc", "access_token": "ya29.xyz"})

    # New vault with k2 primary and k1 secondary still decrypts blobs encrypted with k1
    v_rotated = VaultCrypto([k2, k1])
    decrypted = v_rotated.decrypt_json(blob)
    assert decrypted["refresh_token"] == "1//abc"

    # Re-encrypting uses k2; k1-only vault can no longer decrypt it
    re_encrypted = v_rotated.encrypt_json(decrypted)
    with pytest.raises(WorkspaceAuthError):
        v1.decrypt_json(re_encrypted)
