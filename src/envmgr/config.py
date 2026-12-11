"""設定（詳細設計 第10章）。pydantic-settings で読み、誤りがあれば起動しない（NFR-08）。

秘密は環境変数か systemd の LoadCredential で渡す。環境変数 CREDENTIALS_DIRECTORY があれば、
そのディレクトリのファイル（例：APP04_MQTT_PASSWORD）から読む。リポジトリには入れない。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from iotspec.profile import PROFILE_DIR
from iotspec.sim.mqtt import BrokerAddress
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from envmgr.constants import (
    CREDENTIALS_DIRECTORY_ENV,
    DEFAULT_MQTT_URL,
    DEFAULT_STATE_DIR,
    SETTINGS_ENV_PREFIX,
)

__all__ = ["ConfigError", "Settings", "load_settings"]

SITE_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
"""site は英小文字・数字・ハイフン（共通仕様 第2章「命名規則」）。"""


class ConfigError(ValueError):
    """設定の誤り。messages に「項目: 理由」を持つ。"""

    def __init__(self, messages: list[str]) -> None:
        super().__init__("設定に誤りがある:\n" + "\n".join(f"  - {m}" for m in messages))
        self.messages = messages


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=SETTINGS_ENV_PREFIX, extra="ignore", frozen=True, validate_default=True
    )

    site: str = Field(default="home", pattern=SITE_PATTERN)
    """トピックの site。"""
    mqtt_url: str = DEFAULT_MQTT_URL
    """MQTT ブローカー（mqtt://host:port）。ユーザー名は app-01 固定。"""
    mqtt_password: SecretStr
    """MQTT のパスワード（必須、秘密）。"""
    state_dir: Path = Path(DEFAULT_STATE_DIR)
    """ロック、正常停止の印、OS の boot_id を置くディレクトリ。"""
    profiles_dir: Path = PROFILE_DIR
    """機器のプロファイル（周期の既定値、app-01 の state）。既定は iotspec に同梱のもの。"""

    @field_validator("mqtt_url")
    @classmethod
    def _check_mqtt_url(cls, value: str) -> str:
        BrokerAddress.parse(value)  # 形式が違えば ValueError
        return value

    @field_validator("mqtt_password")
    @classmethod
    def _check_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("空にできない")
        return value

    @field_validator("profiles_dir")
    @classmethod
    def _check_profiles_dir(cls, value: Path) -> Path:
        if not value.is_dir():
            raise ValueError(f"ディレクトリがない: {value}")
        return value

    @field_validator("state_dir")
    @classmethod
    def _check_state_dir(cls, value: Path) -> Path:
        if value.exists() and not value.is_dir():
            raise ValueError(f"ディレクトリではない: {value}")
        return value

    @property
    def broker(self) -> BrokerAddress:
        address = BrokerAddress.parse(self.mqtt_url)
        return BrokerAddress(address.host, address.port)


def _env_name(loc: tuple[int | str, ...]) -> str:
    field = str(loc[0]) if loc else "?"
    return f"{SETTINGS_ENV_PREFIX}{field.upper()}"


def load_settings(**overrides: Any) -> Settings:
    """環境変数（と CREDENTIALS_DIRECTORY の秘密のファイル）から読む。

    overrides は環境変数より優先する（契約シナリオの一時ディレクトリなど）。
    誤りは ConfigError（項目の環境変数名と分かりやすい理由付き）。
    """
    secrets_dir = os.environ.get(CREDENTIALS_DIRECTORY_ENV)
    if secrets_dir is not None and not Path(secrets_dir).is_dir():
        raise ConfigError([f"{CREDENTIALS_DIRECTORY_ENV}: ディレクトリがない: {secrets_dir}"])
    try:
        return Settings(_secrets_dir=secrets_dir, **overrides)
    except ValidationError as exc:
        messages = []
        for error in exc.errors():
            reason = "必須（未設定）" if error["type"] == "missing" else error["msg"]
            messages.append(f"{_env_name(error['loc'])}: {reason}")
        raise ConfigError(messages) from exc
