from datetime import datetime

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, field_validator

MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 256


class SetupRequest(BaseModel):
    email: str
    password: str
    setup_code: str | None = None

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        try:
            result = validate_email(value.strip(), check_deliverability=False)
        except EmailNotValidError as exc:
            raise ValueError(str(exc)) from None
        return result.normalized.lower()

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return _checked_password(value)


def _checked_password(value: str) -> str:
    if not value.strip():
        raise ValueError("Enter a password.")
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    if len(value) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Use at most {MAX_PASSWORD_LENGTH} characters.")
    return value


class PasswordChange(BaseModel):
    current_password: str
    new_password: str
    revoke_tokens: bool = True

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, value: str) -> str:
        return _checked_password(value)


class LoginRequest(BaseModel):
    email: str
    password: str


class SetupStatus(BaseModel):
    initialized: bool
    code_required: bool = False


class UserOut(BaseModel):
    email: str
    created_at: datetime


class LoginOut(UserOut):
    two_factor_required: bool = False
    challenge: str | None = None
