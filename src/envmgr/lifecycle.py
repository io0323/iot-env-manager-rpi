"""起動と停止の順序（詳細設計 第3章）。

起動：
1. 設定を読み、検証する（cli）
2. 状態ディレクトリのロック（取れなければ LockHeldError → 終了コード 1）
3. BootRecord を読み、reset_reason を決める（印は読んだら消す）
4〜5. DB と保持（P2・P3）
6. boot_id を作り、EnvelopeBuilder と SeqCounter を用意する
7. MqttLink を起動する（LWT → state(online) → BOOT → 購読）
8. Ingestor など（P1 は Ingestor と DeviceRegistry だけ）

停止：state(offline、retain) を発行して切断 → 正常停止の印を書く → ロックを外す
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from iotspec.clock import Clock, SystemClock
from iotspec.envelope import EnvelopeBuilder, SeqCounter
from iotspec.ids import new_boot_id
from iotspec.profile import Profile

from envmgr.adapters.mqtt.link import LinkStatus, MqttLink
from envmgr.adapters.profiles import ProfileStore
from envmgr.adapters.system.boot_record import BootRecord, OsBootIdReader, read_os_boot_id
from envmgr.adapters.system.process_lock import ProcessLock
from envmgr.config import Settings
from envmgr.constants import DEVICE_ID, PACKAGE_NAME, STATE_MODE
from envmgr.domain.boot import BootDecision, decide_reset_reason
from envmgr.services.ingestor import Ingestor
from envmgr.services.registry import DeviceRegistry

__all__ = ["Container", "build_container", "package_version", "state_payload_factory"]

logger = logging.getLogger(__name__)


def package_version() -> str:
    try:
        return version(PACKAGE_NAME)
    except PackageNotFoundError:  # pragma: no cover - インストールせずに動かしたとき
        return "0+unknown"


def state_payload_factory(profile: Profile, fw_version: str) -> Callable[[str], dict[str, Any]]:
    """profiles/app-01.yaml から state の payload を作る関数を返す（status を引数に取る）。"""

    def make(status: str) -> dict[str, Any]:
        return {
            "status": status,
            "mode": STATE_MODE,
            "channels": [
                {"channel": c.channel, "unit": c.unit, "period_ms": c.period_ms}
                for c in profile.channels
            ],
            "actuators": [
                {"id": a.id, "min": a.min, "max": a.max, "max_on_s": a.max_on_s}
                for a in profile.actuators
            ],
            "fw_version": fw_version,
        }

    return make


@dataclass
class Container:
    """常駐する部品をまとめたもの。web の lifespan が start・stop を呼ぶ。"""

    settings: Settings
    clock: Clock
    version: str
    boot: BootDecision
    boot_id: str
    registry: DeviceRegistry
    ingestor: Ingestor
    link: LinkStatus
    started_at: datetime
    lock: ProcessLock | None = None
    boot_record: BootRecord | None = None
    _running: bool = field(default=False, init=False)

    async def start(self) -> None:
        if isinstance(self.link, MqttLink):
            self.link.start()
        self._running = True

    async def stop(self) -> None:
        """state(offline) を発行して切断 → 正常停止の印 → ロックを外す。"""
        if not self._running:
            return
        self._running = False
        if isinstance(self.link, MqttLink):
            await self.link.stop()
        if self.boot_record is not None:
            self.boot_record.mark_clean_shutdown()
        if self.lock is not None:
            self.lock.release()
        logger.info("停止しました")


def build_container(
    settings: Settings,
    *,
    clock: Clock | None = None,
    os_boot_id: OsBootIdReader = read_os_boot_id,
) -> Container:
    """ロックを取り、起動要因を決め、部品を組み立てる。ロックが取れなければ LockHeldError。"""
    clock = clock if clock is not None else SystemClock()
    lock = ProcessLock(settings.state_dir)
    lock.acquire()
    try:
        boot_record = BootRecord(settings.state_dir, os_boot_id)
        boot = decide_reset_reason(boot_record.consume())
        logger.info(
            "起動: reset_reason=%s platform_reason=%s", boot.reset_reason, boot.platform_reason
        )

        fw_version = package_version()
        profiles = ProfileStore(settings.profiles_dir)
        own_profile = profiles.require(DEVICE_ID)
        registry = DeviceRegistry(profiles)
        ingestor = Ingestor(settings.site, registry)
        boot_id = new_boot_id()
        builder = EnvelopeBuilder(DEVICE_ID, clock, SeqCounter(boot_id))
        link = MqttLink(
            broker=settings.broker,
            password=settings.mqtt_password.get_secret_value(),
            site=settings.site,
            builder=builder,
            clock=clock,
            state_payload=state_payload_factory(own_profile, fw_version),
            boot_detail={
                "reset_reason": boot.reset_reason,
                "platform_reason": boot.platform_reason,
            },
            on_message=ingestor.handle,
        )
        return Container(
            settings=settings,
            clock=clock,
            version=fw_version,
            boot=boot,
            boot_id=boot_id,
            registry=registry,
            ingestor=ingestor,
            link=link,
            started_at=clock.now(),
            lock=lock,
            boot_record=boot_record,
        )
    except BaseException:
        lock.release()
        raise
