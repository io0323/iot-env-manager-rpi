"""通知の送り先：Discord（respx）とメール（手元の SMTP サーバー）。秘密を出さない（FR-08）。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import ssl
from collections.abc import Iterator
from datetime import timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import SecretStr

from envmgr.adapters.notify import DiscordSender, EmailSender, make_senders
from envmgr.config import load_settings
from envmgr.constants import DISCORD_CONTENT_MAX
from envmgr.services.ports import SendError
from tests.helpers import SESSION_SECRET, T0

URL = "https://discord.com/api/webhooks/1/webhook-secret"
PASSWORD = "smtp-secret"


# ---------------------------------------------------------------- Discord


@pytest.fixture
def discord() -> DiscordSender:
    return DiscordSender(SecretStr(URL))


@respx.mock
async def test_discord_message(discord: DiscordSender, caplog: pytest.LogCaptureFixture) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(204))
    with caplog.at_level(logging.INFO):
        await discord.send("題名", "本文\n2行目 @everyone")
        await discord.send("題名", "あ" * 5000)
    first, second = (json.loads(call.request.content) for call in route.calls)
    assert first["content"] == "**題名**\n本文\n2行目 @everyone"
    assert first["allowed_mentions"] == {"parse": []}  # 呼び出しは起きない
    assert len(second["content"]) == DISCORD_CONTENT_MAX and second["content"][-1] == "…"
    assert "webhook" not in caplog.text  # httpx の INFO のログにも URL を出さない


@respx.mock
@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"return_value": httpx.Response(429)}, "Discord が HTTP 429 を返した"),
        ({"return_value": httpx.Response(302)}, "Discord が HTTP 302 を返した"),
        ({"side_effect": httpx.ConnectTimeout(URL)}, "Discord につながらない（ConnectTimeout）"),
    ],
)
async def test_discord_failure_hides_the_url(
    discord: DiscordSender, answer: dict[str, Any], message: str
) -> None:
    respx.post(URL).mock(**answer)
    with pytest.raises(SendError) as error:
        await discord.send("題名", "本文")
    assert str(error.value) == message
    assert error.value.__suppress_context__ or error.value.__context__ is None


# ---------------------------------------------------------------- メール


class Inbox:
    """受けたメールを貯める aiosmtpd の handler。"""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.logins: list[tuple[bytes, bytes]] = []
        self.answer = "250 OK"

    async def handle_DATA(self, server: Any, session: Any, envelope: Any) -> str:
        assert session.ssl is not None  # 暗号化したあとにだけ届く
        message = message_from_bytes(envelope.content, policy=policy.default)
        assert isinstance(message, EmailMessage)
        self.messages.append(message)
        return self.answer

    def authenticate(
        self, server: Any, session: Any, envelope: Any, mechanism: str, data: Any
    ) -> AuthResult:
        assert isinstance(data, LoginPassword)
        self.logins.append((data.login, data.password))
        return AuthResult(success=data.password == PASSWORD.encode(), handled=False)


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """127.0.0.1 の自己署名の証明書（鍵も同じファイル）。"""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    address = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(T0 - timedelta(days=3650))
        .not_valid_after(T0 + timedelta(days=36500))
        .add_extension(address, critical=False)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("tls") / "server.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    return path


@pytest.fixture
def inbox() -> Inbox:
    return Inbox()


@pytest.fixture
def smtp(inbox: Inbox, certificate: Path) -> Iterator[int]:
    """STARTTLS とログインが要る SMTP サーバー。空いているポートを返す。"""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate)
    controller = _Controller(
        inbox,
        hostname="127.0.0.1",
        port=0,
        tls_context=context,
        require_starttls=True,
        authenticator=inbox.authenticate,
        auth_required=True,
    )
    controller.start()
    yield controller.port
    controller.stop()


@pytest.fixture(autouse=True)
def fixed_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    """自分のホスト名を引かない。macOS の CI では遅く、SMTP サーバーの起動が間に合わない。"""
    monkeypatch.setattr("socket.getfqdn", lambda name="": "localhost")


class _Controller(Controller):
    """port=0 で空いているポートを使う。"""

    def _trigger_server(self) -> None:
        assert isinstance(self.server, asyncio.Server)
        self.port = self.server.sockets[0].getsockname()[1]
        super()._trigger_server()  # type: ignore[no-untyped-call]


def email(port: int, certificate: Path | None, password: str = PASSWORD) -> EmailSender:
    return EmailSender(
        host="127.0.0.1",
        port=port,
        user="io",
        password=SecretStr(password),
        sender="app04@example.com",
        to="io@example.com",
        tls=None if certificate is None else ssl.create_default_context(cafile=str(certificate)),
    )


async def test_email_message(inbox: Inbox, smtp: int, certificate: Path) -> None:
    await email(smtp, certificate).send("題名\nBcc: x@example.com", "本文\n2行目")
    (message,) = inbox.messages
    assert message["Subject"] == "題名 Bcc: x@example.com" and message["Bcc"] is None
    assert (message["From"], message["To"]) == ("app04@example.com", "io@example.com")
    assert message.get_content().replace("\r\n", "\n") == "本文\n2行目\n"
    assert inbox.logins == [(b"io", PASSWORD.encode())]


async def test_email_failures(
    inbox: Inbox, smtp: int, certificate: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(SendError, match="SMTP サーバーが 535 を返した"):
        await email(smtp, certificate, "wrong-secret").send("題名", "本文")
    with pytest.raises(SendError, match="メールを送れない"):  # 知らない認証局の証明書
        await email(smtp, None).send("題名", "本文")
    inbox.answer = "554 no"
    with pytest.raises(SendError, match="SMTP サーバーが 554 を返した"):
        await email(smtp, certificate).send("題名", "本文")
    assert "secret" not in caplog.text


async def test_email_is_not_sent_without_encryption(inbox: Inbox) -> None:
    controller = _Controller(inbox, hostname="127.0.0.1", port=0)  # STARTTLS のないサーバー
    controller.start()
    try:
        with pytest.raises(SendError):
            await email(controller.port, None).send("題名", "本文")
    finally:
        controller.stop()
    assert inbox.messages == [] and inbox.logins == []


# ---------------------------------------------------------------- 設定


def test_only_configured_channels_are_made(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)
    assert make_senders(load_settings()) == []
    monkeypatch.setenv("APP04_NOTIFY_DISCORD_URL", URL)
    assert [s.channel for s in make_senders(load_settings())] == ["discord"]
    monkeypatch.setenv("APP04_NOTIFY_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("APP04_NOTIFY_SMTP_FROM", "a@example.com")
    monkeypatch.setenv("APP04_NOTIFY_SMTP_TO", "b@example.com")
    assert [s.channel for s in make_senders(load_settings())] == ["discord", "email"]
