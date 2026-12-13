"""メール（SMTP、STARTTLS）。暗号化できないサーバーには送らない。"""

from __future__ import annotations

import ssl
from email.message import EmailMessage
from typing import ClassVar

import aiosmtplib
from pydantic import SecretStr

from envmgr.constants import NOTIFY_TIMEOUT_S
from envmgr.domain.notify_rules import Channel
from envmgr.services.ports import SendError

__all__ = ["EmailSender"]


class EmailSender:
    channel: ClassVar[Channel] = "email"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str | None,
        password: SecretStr | None,
        sender: str,
        to: str,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        """tls は証明書の検査のしかた。既定は OS の認証局（テストだけ自己署名にする）。"""
        self._host, self._port = host, port
        self._user, self._password = user, password
        self._sender, self._to = sender, to
        self._tls = tls

    async def send(self, title: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = self._to
        message["Subject"] = " ".join(title.split())  # 改行があるとヘッダーにできない
        message.set_content(body)
        try:
            await aiosmtplib.send(
                message,
                hostname=self._host,
                port=self._port,
                username=self._user,
                password=None if self._password is None else self._password.get_secret_value(),
                start_tls=True,
                tls_context=self._tls,
                timeout=NOTIFY_TIMEOUT_S,
            )
        except aiosmtplib.SMTPResponseException as exc:
            raise SendError(f"SMTP サーバーが {exc.code} を返した") from None
        except (aiosmtplib.SMTPException, OSError) as exc:
            raise SendError(f"メールを送れない（{type(exc).__name__}）") from None
