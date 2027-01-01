from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from schemas.signup_interests import SignupInterest, normalize_signup_interests
from utils.phone import normalize_phone
from typing import Optional, Literal
import uuid


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    phone: Optional[str] = Field(default=None, max_length=50)
    signup_interests: list[SignupInterest] = Field(default_factory=list, max_length=8)

    _interests = field_validator("signup_interests", mode="before")(normalize_signup_interests)
    _phone = field_validator("phone")(normalize_phone)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RegisterResponse(BaseModel):
    email: str
    message: str = "Verification code sent"


class VerifyRequest(BaseModel):
    email: EmailStr
    code: str
    locale: Literal["en", "es"] = "en"


class ResendCodeRequest(BaseModel):
    email: EmailStr


class TokenResponse(BaseModel):
    expires_in: int = 3600


class CreateAdminUserBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: str = 'buyer'


class GoogleAuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: str
    locale: Literal["en", "es"] = "en"
    signup_interests: list[SignupInterest] = Field(default_factory=list, max_length=8)

    _interests = field_validator("signup_interests", mode="before")(normalize_signup_interests)


class UpdateProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=100)
    phone: Optional[str] = Field(default=None, max_length=50)
    calendly_url: Optional[str] = Field(default=None, max_length=500)
    paypal_email: Optional[str] = Field(default=None, max_length=255)

    _phone = field_validator("phone")(normalize_phone)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class SetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
