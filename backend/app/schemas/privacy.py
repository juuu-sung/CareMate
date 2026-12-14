from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, SecretStr, field_validator

POLICY_VERSION = "2026-12-14"
SharingScope = Literal["location", "conversation_sharing", "voice_health"]
OPTIONAL_SCOPES: tuple[SharingScope, ...] = ("location", "conversation_sharing", "voice_health")


class VersionedConsent(BaseModel):
    policy_version: str

    @field_validator("policy_version")
    @classmethod
    def current_version(cls, value: str) -> str:
        if value != POLICY_VERSION:
            raise ValueError("최신 개인정보 처리 안내를 확인해 주세요.")
        return value


class SignupConsent(VersionedConsent):
    account_consent: StrictBool

    @field_validator("account_consent")
    @classmethod
    def require_acceptance(cls, value: bool) -> bool:
        if not value:
            raise ValueError("필수 정보 수집 및 이용 동의가 필요합니다.")
        return value


class ConsentChange(VersionedConsent):
    model_config = ConfigDict(extra="forbid")
    scope: SharingScope
    granted: StrictBool


class AccountDeletion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: SecretStr = Field(min_length=8, max_length=128)
    confirm: Literal["DELETE"]
