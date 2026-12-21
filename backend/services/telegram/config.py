from __future__ import annotations

from dataclasses import dataclass, field

from ...database.updates import load_setting
from ...schemas.telegram import CONTROL_MODES, USER_ID
from ..access.crypto import Vault, VaultError
from ..updates import TELEGRAM_KEY, telegram_levels


@dataclass
class TelegramConfig:
    token: str | None
    token_error: str | None
    chat_id: str
    levels: list[str]
    enabled: bool
    control: str = "off"
    control_users: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.enabled and self.token and self.chat_id)

    @property
    def listening(self) -> bool:
        return bool(self.control != "off" and self.token and self.chat_id)

    def allowed(self, user_id: str) -> bool:
        if user_id in self.control_users:
            return True
        return self.chat_id == user_id and not self.chat_id.startswith("-")


def control_users(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if USER_ID.fullmatch(str(item))]


async def load_config(db, vault: Vault) -> TelegramConfig:
    data = await load_setting(db, TELEGRAM_KEY)
    token, token_error = None, None
    if data.get("bot_token"):
        try:
            token = vault.decrypt(data["bot_token"]).get("token")
        except VaultError as exc:
            token_error = str(exc)
    control = data.get("control")
    return TelegramConfig(
        token=token,
        token_error=token_error,
        chat_id=str(data.get("chat_id") or ""),
        levels=telegram_levels(data),
        enabled=bool(data.get("enabled")),
        control=control if control in CONTROL_MODES else "off",
        control_users=control_users(data.get("control_users")),
    )
