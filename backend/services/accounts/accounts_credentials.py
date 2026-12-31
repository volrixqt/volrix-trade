import re
import time
from uuid import uuid4

from fastapi import HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from brokers.kotak import api as kotak_api
from brokers.shared.base import BrokerSpec, LoginMethod, is_valid_totp_secret

from ...database import accounts as queries
from ...database.session import Db
from ...exceptions.errors import FieldErrors
from ...schemas.accounts import RevealedCredentials
from ..access.crypto import VaultError
from .accounts_clients import AppSource, vault
from .accounts_sessions import get_account


def _merge_credentials(
    spec: BrokerSpec,
    saved: dict[str, str],
    submitted: dict[str, str],
    auto_login: bool,
    method: LoginMethod | None = None,
) -> tuple[dict[str, str], bool]:
    fields = {field.key: field for field in spec.fields}
    errors: dict[str, str] = {}
    for key in submitted:
        if key not in fields:
            errors[f"credentials.{key}"] = f"{spec.name} doesn't use this field."

    merged = dict(saved)
    for key, value in submitted.items():
        value = value.strip()
        if key in fields and value:
            merged[key] = value
    always = set(method.fields) if method else {field.key for field in spec.fields if field.group == "app"}
    for field in spec.fields:
        if field.key not in always and (field.group == "app" or not auto_login):
            merged.pop(field.key, None)
    for other in spec.login_methods:
        if other.device_field and other != method:
            merged.pop(other.device_field, None)
    if method:
        merged.update(method.fixed)
        if method.device_field:
            merged.setdefault(method.device_field, str(uuid4()))

    for field in spec.fields:
        wanted = field.key in always or (field.group == "auto_login" and auto_login)
        if wanted and not merged.get(field.key):
            errors.setdefault(f"credentials.{field.key}", f"Enter the {field.label.lower()}.")
    if merged.get("totp_secret") and not is_valid_totp_secret(merged["totp_secret"]):
        errors.setdefault(
            "credentials.totp_secret",
            "This doesn't look like a TOTP key. Use the long setup key, not a 6-digit code.",
        )
    if (
        spec.id == "kite"
        and merged.get("user_id")
        and not re.fullmatch(r"[A-Za-z0-9]{4,12}", merged["user_id"])
    ):
        errors.setdefault("credentials.user_id", "Use your Kite user ID, like AB1234.")
    if spec.id == "kite" and merged.get("user_id"):
        merged["user_id"] = merged["user_id"].upper()
    if spec.id == "fivepaisa" and merged.get("pin") and not re.fullmatch(r"\d{4,8}", merged["pin"]):
        errors.setdefault("credentials.pin", "The MPIN is 4 to 8 digits.")
    if spec.id == "fyers":
        if merged.get("app_id"):
            merged["app_id"] = merged["app_id"].upper()
            if not re.fullmatch(r"[A-Z0-9]{4,20}-\d{2,4}", merged["app_id"]):
                errors.setdefault("credentials.app_id", "Use the full App ID, like XB12345-100.")
        if merged.get("fy_id"):
            merged["fy_id"] = merged["fy_id"].upper()
            if not re.fullmatch(r"[A-Z0-9]{4,12}", merged["fy_id"]):
                errors.setdefault("credentials.fy_id", "Use your FYERS client ID, like XA01234.")
        if merged.get("pin") and not re.fullmatch(r"\d{4}", merged["pin"]):
            errors.setdefault("credentials.pin", "The FYERS PIN is 4 digits.")
    if spec.id == "angelone":
        if merged.get("api_key") and not re.fullmatch(r"[A-Za-z0-9]{4,64}", merged["api_key"]):
            errors.setdefault("credentials.api_key", "Use the API key shown for your SmartAPI app.")
        if merged.get("client_code"):
            merged["client_code"] = merged["client_code"].upper()
            if not re.fullmatch(r"[A-Z0-9]{4,12}", merged["client_code"]):
                errors.setdefault("credentials.client_code", "Use your Angel One client ID, like A123456.")
        if merged.get("pin") and not re.fullmatch(r"\d{4}", merged["pin"]):
            errors.setdefault("credentials.pin", "The Angel One PIN is 4 digits.")
    if (
        spec.id == "pocketful"
        and merged.get("client_id")
        and not re.fullmatch(r"[A-Za-z0-9]{3,16}", merged["client_id"])
    ):
        errors.setdefault("credentials.client_id", "Use your Pocketful client ID, the one you log in with.")
    if spec.id == "upstox" and merged.get("pin") and not re.fullmatch(r"\d{6}", merged["pin"]):
        errors.setdefault("credentials.pin", "The Upstox PIN is 6 digits.")
    if spec.id == "nubra":
        if merged.get("phone"):
            merged["phone"] = "".join(merged["phone"].split())
            if not re.fullmatch(r"\d{10}", merged["phone"]):
                errors.setdefault("credentials.phone", "Enter the 10-digit mobile number, without +91.")
        if merged.get("mpin") and not re.fullmatch(r"\d{4,6}", merged["mpin"]):
            errors.setdefault("credentials.mpin", "The MPIN is 4 to 6 digits.")
    if spec.id == "kotak":
        if merged.get("phone"):
            merged["phone"] = kotak_api.phone_number(merged["phone"])
            if not re.fullmatch(r"\d{10}", merged["phone"]):
                errors.setdefault("credentials.phone", "Enter the 10-digit mobile number, without +91.")
        if merged.get("ucc"):
            merged["ucc"] = merged["ucc"].strip()
            if not re.fullmatch(r"[A-Za-z0-9]{3,16}", merged["ucc"]):
                errors.setdefault(
                    "credentials.ucc", "Use your Kotak Neo client code (UCC), letters and digits."
                )
        if merged.get("mpin") and not re.fullmatch(r"\d{6}", merged["mpin"]):
            errors.setdefault("credentials.mpin", "The Kotak Neo MPIN is 6 digits.")
        if merged.get("access_token"):
            merged["access_token"] = merged["access_token"].strip()
            if re.search(r"\s", merged["access_token"]):
                errors.setdefault("credentials.access_token", "Paste the access token without spaces.")
    if errors:
        raise FieldErrors(errors)

    app_keys = {field.key for field in spec.fields if field.group == "app"} | always
    app_changed = any(merged.get(key) != saved.get(key) for key in app_keys)
    return merged, app_changed


APP_KEY_FIELD = {
    "kite": "api_key",
    "fivepaisa": "user_key",
    "fyers": "app_id",
    "angelone": "api_key",
    "pocketful": "app_id",
    "upstox": "api_key",
    "arrow": "app_id",
    "kotak": "access_token",
    "delta": "api_key",
}
LOGIN_ID_FIELD = {
    "kite": "user_id",
    "fivepaisa": "client_code",
    "fyers": "fy_id",
    "angelone": "client_code",
    "pocketful": "client_id",
    "arrow": "user_id",
    "nubra": "phone",
    "kotak": "ucc",
}
MANY_APPS_PER_LOGIN = frozenset({"kite"})


async def _ensure_not_duplicate(
    request: AppSource,
    db: AsyncSession,
    broker: str,
    credentials: dict[str, str],
    account_id: int | None = None,
    login_id: str | None = None,
) -> None:
    name = BROKERS[broker].spec.name
    app_field, login_field = APP_KEY_FIELD.get(broker), LOGIN_ID_FIELD.get(broker)
    app_key = own_key = credentials.get(app_field or "", "")
    if any(app_key in method.fixed.values() for method in BROKERS[broker].spec.login_methods):
        app_key = ""
    login = (login_id or credentials.get(login_field or "", "") or "").upper()
    others = await queries.other_accounts_of(db, broker, account_id or 0)
    for other in others:
        try:
            saved = vault(request).decrypt(other.credentials)
        except VaultError:
            saved = {}
        if app_key and saved.get(app_field or "") == app_key:
            raise FieldErrors({f"credentials.{app_field}": f"“{other.label}” already uses this {name} app."})
        known = {(other.broker_client_id or "").upper(), (saved.get(login_field or "") or "").upper()} - {""}
        other_key = saved.get(app_field or "")
        if broker in MANY_APPS_PER_LOGIN and own_key and other_key and own_key != other_key:
            continue
        if login and login in known:
            raise FieldErrors(
                {f"credentials.{login_field}": f"“{other.label}” is already this {name} login."}
            )


REVEAL_LIMIT = 30
REVEAL_WINDOW = 600
_reveals: list[float] = []


async def reveal_credentials(
    account_id: int, request: Request, response: Response, db: Db
) -> RevealedCredentials:
    response.headers["Cache-Control"] = "no-store"
    now = time.monotonic()
    _reveals[:] = [at for at in _reveals if now - at < REVEAL_WINDOW]
    if len(_reveals) >= REVEAL_LIMIT:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Saved values were shown too often. Try again in a few minutes.",
        )
    account = await get_account(db, account_id)
    await db.commit()
    _reveals.append(now)
    try:
        saved = vault(request).decrypt(account.credentials)
    except VaultError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    fields = [field.key for field in BROKERS[account.broker].spec.fields]
    return RevealedCredentials(credentials={key: saved[key] for key in fields if saved.get(key)})
