"""DATA_DROPPED（共通仕様 第6章、OQ-6）：捨てた件数をまとめて1件、捨てていなければ出さない。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiomqtt
import pytest
from iotspec.schema import validate

from envmgr.services.data_dropped import DataDropReporter
from envmgr.services.writer import DbWriter
from tests.helpers import FakeLink, build, builder, virtual_clock
from tests.memory import MemoryRepository
from tests.records import at, make_event, make_reading


@pytest.fixture
def writer() -> DbWriter:
    return DbWriter(MemoryRepository(), virtual_clock(), capacity=10)


def overflow(writer: DbWriter, count: int) -> None:
    """ちょうど count 件を捨てさせる。"""
    room = 10 - writer.pending
    writer.put([make_reading(at(i)) for i in range(room + count)])


def event(count: int) -> tuple[str, dict[str, Any]]:
    detail = {"source": "db_writer", "count": count}
    return "event", {"code": "DATA_DROPPED", "severity": "warning", "detail": detail}


async def test_drops_are_reported_once_in_one_event(writer: DbWriter) -> None:
    link = FakeLink()
    reporter = DataDropReporter(writer, link)
    await reporter.report()
    writer.put([make_event()])
    await reporter.report()
    assert link.published == []  # 捨てていない間は出さない

    overflow(writer, 3)
    overflow(writer, 4)
    await reporter.report()
    assert link.published == [event(7)]
    await reporter.report()
    assert len(link.published) == 1
    overflow(writer, 2)
    await reporter.report()
    assert link.published == [event(7), event(2)]  # 累計でなく、前回から捨てた件数
    assert writer.queue_dropped == 9  # /health の件数は起動からの累積のまま


async def test_event_is_schema_valid(writer: DbWriter) -> None:
    link = FakeLink()
    overflow(writer, 1)
    await DataDropReporter(writer, link).report()
    ((kind, payload),) = link.published
    assert validate(build(builder("app-01", virtual_clock()), kind, payload)) == []


async def test_unsent_drops_are_carried_over(
    writer: DbWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切断中・発行の失敗・BOOT の前は出さずに持ち越し、次に出すときにまとめる。"""
    link = FakeLink(boot_sent=False)
    reporter = DataDropReporter(writer, link)
    overflow(writer, 1)
    await reporter.report()
    link.boot_sent, link.connected = True, False
    overflow(writer, 2)
    await reporter.report()
    link.connected = True
    with monkeypatch.context() as patch:

        async def fail(kind: str, payload: Mapping[str, Any]) -> None:
            raise aiomqtt.MqttError("切れた")

        patch.setattr(link, "publish", fail)
        overflow(writer, 4)
        await reporter.report()
    assert link.published == []
    await reporter.report()
    assert link.published == [event(7)]
