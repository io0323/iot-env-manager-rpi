"""Settings の検証（詳細設計 第10章、NFR-08）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from iotspec.profile import PROFILE_DIR

from envmgr.config import ConfigError, load_settings
from tests.helpers import SESSION_SECRET


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    settings = load_settings()
    assert settings.site == "home"
    assert settings.mqtt_url == "mqtt://localhost:1883"
    assert settings.state_dir == Path("./var/state")
    assert settings.profiles_dir == PROFILE_DIR
    assert settings.broker.host == "localhost" and settings.broker.port == 1883
    assert settings.cookie_secure is False
    assert SESSION_SECRET not in repr(settings)
    # 秘密はログ・表示に出さない
    assert "secret" not in repr(settings).replace("session_secret", "")


def test_values_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    monkeypatch.setenv("APP04_SITE", "greenhouse-1")
    monkeypatch.setenv("APP04_MQTT_URL", "mqtt://broker.local:11883")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP04_PROFILES_DIR", str(tmp_path))
    settings = load_settings()
    assert settings.site == "greenhouse-1"
    assert (settings.broker.host, settings.broker.port) == ("broker.local", 11883)
    assert settings.state_dir == tmp_path / "state"
    assert settings.profiles_dir == tmp_path


def test_password_is_required() -> None:
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.messages == ["APP04_MQTT_PASSWORD: 必須（未設定）"]


@pytest.mark.parametrize(
    ("name", "value", "field"),
    [
        ("APP04_SITE", "Home", "APP04_SITE"),
        ("APP04_SITE", "a_b", "APP04_SITE"),
        ("APP04_MQTT_URL", "http://example.com", "APP04_MQTT_URL"),
        ("APP04_MQTT_URL", "mqtt://", "APP04_MQTT_URL"),
        ("APP04_MQTT_PASSWORD", "", "APP04_MQTT_PASSWORD"),
        ("APP04_SESSION_SECRET", "x" * 31, "APP04_SESSION_SECRET"),
        ("APP04_COOKIE_SECURE", "たぶん", "APP04_COOKIE_SECURE"),
        ("APP04_PROFILES_DIR", "/no/such/dir", "APP04_PROFILES_DIR"),
    ],
)
def test_invalid_values(monkeypatch: pytest.MonkeyPatch, name: str, value: str, field: str) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert [m.split(":")[0] for m in info.value.messages] == [field]
    assert "設定に誤りがある" in str(info.value)


def test_state_dir_must_be_a_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    file = tmp_path / "file"
    file.write_text("")
    monkeypatch.setenv("APP04_STATE_DIR", str(file))
    with pytest.raises(ConfigError, match="APP04_STATE_DIR"):
        load_settings()


def test_password_from_credentials_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """systemd の LoadCredential：$CREDENTIALS_DIRECTORY のファイルから秘密を読む。"""
    (tmp_path / "APP04_MQTT_PASSWORD").write_text("from-credential")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    settings = load_settings()
    assert settings.mqtt_password.get_secret_value() == "from-credential"


def test_missing_credentials_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path / "missing"))
    with pytest.raises(ConfigError, match="CREDENTIALS_DIRECTORY"):
        load_settings()


def test_overrides_win(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    monkeypatch.setenv("APP04_STATE_DIR", "/elsewhere")
    assert load_settings(state_dir=tmp_path).state_dir == tmp_path


def test_session_secret_is_required_and_counted_in_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    monkeypatch.setenv("APP04_SESSION_SECRET", "あ" * 11)  # 33バイト
    monkeypatch.setenv("APP04_COOKIE_SECURE", "true")
    assert load_settings().cookie_secure is True
    monkeypatch.delenv("APP04_SESSION_SECRET")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.messages == ["APP04_SESSION_SECRET: 必須（未設定）"]


def test_notification_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    settings = load_settings()
    assert settings.notify_discord_url is None and settings.notify_smtp_host is None
    for name, value in {
        "DISCORD_URL": "https://discord.example/api/webhooks/1/hidden",
        "SMTP_HOST": "smtp.example",
        "SMTP_USER": "io",
        "SMTP_PASSWORD": "hidden",
        "SMTP_FROM": "app04@example.com",
        "SMTP_TO": "a@example.com, b@example.com",
    }.items():
        monkeypatch.setenv(f"APP04_NOTIFY_{name}", value)
    settings = load_settings()
    assert settings.notify_smtp_port == 587
    assert "hidden" not in repr(settings)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"DISCORD_URL": "http://discord.example/hidden"}, "APP04_NOTIFY_DISCORD_URL"),
        ({"DISCORD_URL": "hidden"}, "APP04_NOTIFY_DISCORD_URL"),
        ({"SMTP_HOST": "smtp.example"}, "APP04_NOTIFY_SMTP_FROM・APP04_NOTIFY_SMTP_TO も要る"),
        ({"SMTP_PASSWORD": "hidden"}, "APP04_NOTIFY_SMTP_HOST"),
        (
            {"SMTP_HOST": "s", "SMTP_FROM": "a@b", "SMTP_TO": "a@b", "SMTP_PASSWORD": "hidden"},
            "APP04_NOTIFY_SMTP_USER",
        ),
        ({"SMTP_PORT": "0"}, "APP04_NOTIFY_SMTP_PORT"),
    ],
)
def test_bad_notification_settings(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str], message: str
) -> None:
    """設定が足りなければ起動しない。秘密の値は誤りの文に出さない。"""
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    for name, value in values.items():
        monkeypatch.setenv(f"APP04_NOTIFY_{name}", value)
    with pytest.raises(ConfigError) as caught:
        load_settings()
    assert message in str(caught.value)
    assert "hidden" not in str(caught.value)


def test_empty_optional_settings_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "secret")
    for name in ("APP04_NOTIFY_DISCORD_URL", "APP04_NOTIFY_SMTP_HOST", "APP04_THRESHOLDS_FILE"):
        monkeypatch.setenv(name, "")
    settings = load_settings()
    assert settings.notify_discord_url is None
    assert settings.notify_smtp_host is None
    assert settings.thresholds_file is None
