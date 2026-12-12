"""設定（詳細設計 第10章）。pydantic-settings で読み、誤りがあれば起動しない（NFR-08）。

秘密は環境変数か systemd の LoadCredential で渡す。環境変数 CREDENTIALS_DIRECTORY があれば、
そのディレクトリのファイル（例：APP04_MQTT_PASSWORD）から読む。リポジトリには入れない。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from iotspec.profile import PROFILE_DIR
from iotspec.sim.mqtt import BrokerAddress
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from envmgr.constants import (
    CREDENTIALS_DIRECTORY_ENV,
    DEFAULT_DB_PATH,
    DEFAULT_MQTT_URL,
    DEFAULT_STATE_DIR,
    DEFAULT_TIMEZONE,
    SESSION_SECRET_MIN_BYTES,
    SETTINGS_ENV_PREFIX,
)

__all__ = ["ConfigError", "Settings", "StorageSettings", "load_settings", "load_storage_settings"]

SITE_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
"""site は英小文字・数字・ハイフン（共通仕様 第2章「命名規則」）。"""


class ConfigError(ValueError):
    """設定の誤り。messages に「項目: 理由」を持つ。"""

    def __init__(self, messages: list[str]) -> None:
        super().__init__("設定に誤りがある:\n" + "\n".join(f"  - {m}" for m in messages))
        self.messages = messages


class StorageSettings(BaseSettings):
    """DB だけを使うコマンド（db upgrade・token create・seed-history）の設定。秘密は要らない。"""

    model_config = SettingsConfigDict(
        env_prefix=SETTINGS_ENV_PREFIX, extra="ignore", frozen=True, validate_default=True
    )

    db_path: Path = Path(DEFAULT_DB_PATH)
    """SQLite のファイル。"""
    timezone: str = DEFAULT_TIMEZONE
    """表示と日付の区切り、定期処理の時刻。"""

    @field_validator("db_path")
    @classmethod
    def _check_db_path(cls, value: Path) -> Path:
        if value.is_dir():
            raise ValueError(f"ファイルではない: {value}")
        return value

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"知らないタイムゾーン: {value}") from exc
        return value

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class Settings(StorageSettings):
    site: str = Field(default="home", pattern=SITE_PATTERN)
    """トピックの site。"""
    mqtt_url: str = DEFAULT_MQTT_URL
    """MQTT ブローカー（mqtt://host:port）。ユーザー名は app-01 固定。"""
    mqtt_password: SecretStr
    """MQTT のパスワード（必須、秘密）。"""
    session_secret: SecretStr
    """画面のセッションの Cookie に署名する鍵（必須、秘密、32バイト以上）。"""
    cookie_secure: bool = False
    """セッションの Cookie に Secure を付ける（HTTPS で配信するとき true にする）。"""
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

    @field_validator("session_secret")
    @classmethod
    def _check_session_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode()) < SESSION_SECRET_MIN_BYTES:
            raise ValueError(f"{SESSION_SECRET_MIN_BYTES} バイト以上にする")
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
    """`app04 serve` の設定を環境変数（と CREDENTIALS_DIRECTORY の秘密のファイル）から読む。

    overrides は環境変数より優先する（契約シナリオの一時ディレクトリなど）。
    誤りは ConfigError（項目の環境変数名と分かりやすい理由付き）。
    """
    return _load(Settings, overrides)


def load_storage_settings(**overrides: Any) -> StorageSettings:
    """DB だけを使うコマンドの設定。MQTT のパスワードは要らない。"""
    return _load(StorageSettings, overrides)


def _load[S: BaseSettings](cls: type[S], overrides: dict[str, Any]) -> S:
    secrets_dir = os.environ.get(CREDENTIALS_DIRECTORY_ENV)
    if secrets_dir is not None and not Path(secrets_dir).is_dir():
        raise ConfigError([f"{CREDENTIALS_DIRECTORY_ENV}: ディレクトリがない: {secrets_dir}"])
    try:
        return cls(_secrets_dir=secrets_dir, **overrides)
    except ValidationError as exc:
        messages = []
        for error in exc.errors():
            reason = "必須（未設定）" if error["type"] == "missing" else error["msg"]
            messages.append(f"{_env_name(error['loc'])}: {reason}")
        raise ConfigError(messages) from exc
