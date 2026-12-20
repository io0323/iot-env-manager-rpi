"""DATA_DROPPED の発行（共通仕様 第6章、OQ-6）。

DbWriter の待ち行列があふれて捨てた件数を、60秒ごとに（Maintenance が呼ぶ）まとめて1件の event で
知らせる。捨てていない間は出さない。
detail は {source, count}。count は source ごとの、前回知らせてからの増分（v0.2.9 #66・#69）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final, Protocol

import aiomqtt
from iotspec.constants import KIND_EVENT

from envmgr.adapters.mqtt.link import NotConnectedError
from envmgr.constants import DATA_DROPPED
from envmgr.services.writer import DbWriter

__all__ = ["DataDropReporter", "EventLink"]

logger = logging.getLogger(__name__)

SOURCE: Final = "db_writer"


class EventLink(Protocol):
    """発行に使う MqttLink の口。"""

    @property
    def boot_sent(self) -> bool: ...

    async def publish(self, kind: str, payload: Mapping[str, Any]) -> object: ...


class DataDropReporter:
    def __init__(self, writer: DbWriter, link: EventLink) -> None:
        self._writer = writer
        self._link = link
        self._reported = 0
        """DATA_DROPPED で知らせ終わった件数の累計。"""

    async def report(self) -> None:
        """前回知らせてから捨てた件数があれば、1件の event にまとめて出す。

        つながっていない・発行できないときは知らせ終わった件数を進めず、次の回にまとめて出す。
        起動時の BOOT より先には出さない。
        """
        count = self._writer.queue_dropped - self._reported
        if count <= 0 or not self._link.boot_sent:
            return
        payload = {
            "code": DATA_DROPPED,
            "severity": "warning",
            "detail": {"source": SOURCE, "count": count},
        }
        try:
            await self._link.publish(KIND_EVENT, payload)
        except (NotConnectedError, aiomqtt.MqttError) as exc:
            logger.warning("DATA_DROPPED を発行できない（次の回にまとめる）: %s", exc)
            return
        self._reported += count
        logger.warning("DATA_DROPPED を発行: 書き込み待ちがあふれて %d 件を捨てた", count)
