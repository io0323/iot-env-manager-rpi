"""通知の送り先（詳細設計 第9章「通知」）。設定がある送り先だけを作る。"""

from __future__ import annotations

from envmgr.adapters.notify.discord import DiscordSender
from envmgr.adapters.notify.email import EmailSender
from envmgr.config import Settings
from envmgr.services.ports import Sender

__all__ = ["DiscordSender", "EmailSender", "make_senders"]


def make_senders(settings: Settings) -> list[Sender]:
    senders: list[Sender] = []
    if settings.notify_discord_url is not None:
        senders.append(DiscordSender(settings.notify_discord_url))
    if settings.notify_smtp_host is not None:
        assert settings.notify_smtp_from is not None and settings.notify_smtp_to is not None
        senders.append(
            EmailSender(
                host=settings.notify_smtp_host,
                port=settings.notify_smtp_port,
                user=settings.notify_smtp_user,
                password=settings.notify_smtp_password,
                sender=settings.notify_smtp_from,
                to=settings.notify_smtp_to,
            )
        )
    return senders
