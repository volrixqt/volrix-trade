import asyncio
import getpass
import sys

from ..shared.base import BrokerError
from .client import FivePaisa


def _ask(label: str, *, secret: bool) -> str:
    value = (getpass.getpass if secret else input)(f"{label}: ").strip()
    if not value:
        raise SystemExit(f"{label} is required.")
    return value


def main() -> int:
    print("5paisa login check. Values are used once and not stored.\n")
    credentials = {
        "user_key": _ask("API key (User Key)", secret=False),
        "encryption_key": _ask("Encryption key", secret=True),
        "user_id": _ask("User ID", secret=False),
        "client_code": _ask("Client code", secret=False),
        "pin": _ask("MPIN", secret=True),
        "totp_secret": _ask("TOTP key", secret=True),
    }
    try:
        session = asyncio.run(FivePaisa().auto_login(credentials))
    except BrokerError as exc:
        print(f"\nLogin failed: {exc.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    name = f" ({session.user_name})" if session.user_name else ""
    print(f"\nLogin succeeded for {session.client_id}{name}.")
    print(f"The access token is valid until {session.expires_at:%d %b %Y, %H:%M} IST.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
