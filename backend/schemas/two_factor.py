from datetime import datetime

from pydantic import BaseModel


class TwoFactorStatus(BaseModel):
    enabled: bool
    enabled_at: datetime | None
    recovery_codes_left: int


class PasswordIn(BaseModel):
    password: str


class SetupOut(BaseModel):
    secret: str
    otpauth_url: str
    expires_in: int


class CodeIn(BaseModel):
    code: str


class PasswordCodeIn(BaseModel):
    password: str
    code: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class VerifyIn(BaseModel):
    challenge: str
    code: str
