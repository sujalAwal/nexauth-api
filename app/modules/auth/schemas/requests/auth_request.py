from pydantic import BaseModel, EmailStr, Field
from typing import Literal

class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1)
    type: Literal["tenants", "others"]