"""Discord の Webhook。URL そのものが秘密なので、ログにも例外の文言にも出さない。"""

from __future__ import annotations

import logging
from typing import ClassVar

import httpx
from pydantic import SecretStr

from envmgr.constants import DISCORD_CONTENT_MAX, NOTIFY_TIMEOUT_S
from envmgr.domain.notify_rules import Channel
from envmgr.services.ports import SendError

__all__ = ["DiscordSender"]

# httpx は要求ごとに URL を INFO で出す。Webhook の URL が残らないよう、警告以上だけにする
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class DiscordSender:
    channel: ClassVar[Channel] = "discord"

    def __init__(self, url: SecretStr) -> None:
        self._url = url

    async def send(self, title: str, body: str) -> None:
        content = f"**{title}**\n{body}"
        if len(content) > DISCORD_CONTENT_MAX:
            content = content[: DISCORD_CONTENT_MAX - 1] + "…"
        # 機器から来た文字列で @everyone などの呼び出しが起きないようにする
        message = {"content": content, "allowed_mentions": {"parse": []}}
        try:
            async with httpx.AsyncClient(timeout=NOTIFY_TIMEOUT_S) as client:
                response = await client.post(self._url.get_secret_value(), json=message)
        except httpx.HTTPError as exc:
            raise SendError(f"Discord につながらない（{type(exc).__name__}）") from None
        if not response.is_success:
            raise SendError(f"Discord が HTTP {response.status_code} を返した")
