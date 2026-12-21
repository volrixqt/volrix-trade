import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class VaultError(Exception):
    pass


class Vault:
    def __init__(self, key: str | None):
        if not key:
            raise VaultError(
                "VOLRIX_ENCRYPTION_KEY is not set and there is no key file. Start the backend with docker "
                "compose (its keys service creates the key), or set it in the env file (see example.env)."
            )
        try:
            self._fernet = Fernet(key.encode())
        except ValueError:
            raise VaultError(
                "VOLRIX_ENCRYPTION_KEY is not a valid key. Generate one with: "
                "openssl rand -base64 32 | tr '+/' '-_'"
            ) from None

    def encrypt(self, data: dict[str, Any]) -> str:
        return self._fernet.encrypt(json.dumps(data, separators=(",", ":")).encode()).decode()

    def decrypt(self, token: str) -> dict[str, Any]:
        try:
            return json.loads(self._fernet.decrypt(token.encode()))
        except InvalidToken:
            raise VaultError(
                "Saved credentials can't be decrypted with the current encryption key. "
                "Re-enter them, or restore the original VOLRIX_ENCRYPTION_KEY."
            ) from None
