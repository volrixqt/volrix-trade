from pydantic import BaseModel


class PublicIp(BaseModel):
    ip: str
