from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = Field(..., min_length=10)
    allowed_telegram_user_ids: Annotated[frozenset[str], NoDecode] = Field(
        default_factory=frozenset
    )

    gmail_client_secret_path: Path = Path("credentials/client_secret.json")
    gmail_token_path: Path = Path("credentials/token.json")

    email_max_age_minutes: int = Field(default=15, ge=1, le=120)
    browser_timeout_seconds: int = Field(default=30, ge=5, le=120)

    netflix_email: str | None = None
    netflix_password: SecretStr | None = None
    netflix_state_path: Path = Path("credentials/netflix_state.json")
    netflix_login_otp_wait_seconds: int = Field(default=60, ge=10, le=300)

    admin_telegram_username: str | None = None

    log_level: str = "INFO"

    @field_validator("allowed_telegram_user_ids", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(
                part.strip().lstrip("@").lower()
                for part in value.split(",")
                if part.strip()
            )
        return value

    @field_validator("admin_telegram_username", mode="before")
    @classmethod
    def _normalise_admin(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip().lstrip("@").lower()
            return stripped or None
        return value

    def is_allowed(self, username: str | None) -> bool:
        return username is not None and username.lower() in self.allowed_telegram_user_ids

    def is_admin(self, username: str | None) -> bool:
        return (
            username is not None
            and self.admin_telegram_username is not None
            and username.lower() == self.admin_telegram_username
        )


def load_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


class GmailSmokeSettings(BaseSettings):
    """Env subset for Gmail-only tools (no Telegram credentials required)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gmail_token_path: Path = Path("credentials/token.json")
    email_max_age_minutes: int = Field(default=15, ge=1, le=120)


def load_gmail_smoke_settings() -> GmailSmokeSettings:
    return GmailSmokeSettings()  # type: ignore[call-arg]
