from datetime import datetime

from pydantic import BaseModel


class SessionOut(BaseModel):
    id: str
    current: bool
    device: str
    user_agent: str
    ip: str
    two_factor: bool
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


class RevokedOut(BaseModel):
    revoked: int
