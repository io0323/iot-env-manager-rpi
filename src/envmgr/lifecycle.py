"""起動と停止の順序（詳細設計 第3章）。

起動：
1. 設定を読み、検証する（cli）
2. 状態ディレクトリのロック（取れなければ LockHeldError → 終了コード 1）
3. DB の移行の版を確かめる（未適用なら MigrationError → 終了コード 2）。BootRecord より先に行い、
   ここで止まったときは正常停止の印を消さない（OQ-10）
4. BootRecord を読み、reset_reason を決める（印は読んだら消す）
5. boot_id を作り、EnvelopeBuilder と SeqCounter を用意する
6. 保存済みの状態を読み戻して DbWriter を動かし、前回の起動で残った保持を ended、要求を failed
   （どちらも restarted）に、続いていた window を続きからにして、止まっていた間の集約を
   集計し直す（OQ-7）
   集計し直せたら、作り損ねたレポートを裏で作る
7. 定期処理・RequestTracker・HoldManager を始めてから MqttLink を起動する
   （LWT → state(online) → BOOT → 購読）。受け取った電文をすぐ保存できるよう、書き手を先に動かす
8. 最初の接続と購読のあとに ScheduleLoop を動かす。先に動かすと、停止中に過ぎて60秒以内に拾った
   予定が、つながる前に failed（mqtt_disconnected）になってしまう

停止：新しい要求の受付を止める → ScheduleLoop → HoldManager → RequestTracker → 定期処理を止める →
作りかけのレポートを終える → 通知を止める → DbWriter の待ち行列を書き切る →
未通知の DATA_DROPPED があれば出す →
state(offline、retain) を発行して切断（切断までに受けた電文も書き切る）→ 正常停止の印を書く →
ロックを外す
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from iotspec.clock import Clock, SystemClock
from iotspec.constants import LEASE_RENEW_DIVISOR
from iotspec.envelope import EnvelopeBuilder, SeqCounter
from iotspec.ids import new_boot_id
from iotspec.profile import Profile
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.adapters.db.engine import reader_engine, writer_engine
from envmgr.adapters.db.migrate import check_migrated
from envmgr.adapters.db.operations import SqliteOperations
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.adapters.mqtt.link import LinkStatus, MqttLink
from envmgr.adapters.notify import make_senders
from envmgr.adapters.profiles import ProfileStore
from envmgr.adapters.reports import render_report
from envmgr.adapters.system.boot_record import BootRecord, OsBootIdReader, read_os_boot_id
from envmgr.adapters.system.process_lock import ProcessLock
from envmgr.adapters.thresholds import load_thresholds
from envmgr.config import Settings
from envmgr.constants import (
    DEVICE_ID,
    HOLD_LEASE_S,
    PACKAGE_NAME,
    SHUTDOWN_PUBLISH_TIMEOUT_S,
    STATE_MODE,
)
from envmgr.domain.boot import BootDecision, decide_reset_reason
from envmgr.domain.thresholds import Thresholds
from envmgr.services.accounts import Accounts
from envmgr.services.holds import HoldManager
from envmgr.services.ingestor import Ingestor
from envmgr.services.maintenance import Maintenance
from envmgr.services.notifier import Notifier
from envmgr.services.ports import Repository
from envmgr.services.registry import DeviceRegistry
from envmgr.services.reports import ReportService
from envmgr.services.requests import RequestTracker
from envmgr.services.schedules import ScheduleLoop
from envmgr.services.writer import DbWriter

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
    repository: Repository
    writer: DbWriter
    maintenance: Maintenance
    tracker: RequestTracker
    holds: HoldManager
    schedules: ScheduleLoop
    notifier: Notifier
    accounts: Accounts
    analytics: AnalyticsReader
    reports: ReportService
    started_at: datetime
    thresholds: Thresholds = field(default_factory=dict)
    """表示用のしきい値（分析とレポート）。"""
    engines: tuple[AsyncEngine, ...] = ()
    lock: ProcessLock | None = None
    boot_record: BootRecord | None = None
    _running: bool = field(default=False, init=False)
    _schedules_starting: asyncio.Task[None] | None = field(default=None, init=False)
    _reports_starting: asyncio.Task[None] | None = field(default=None, init=False)

    async def start(self) -> None:
        try:
            await self._restore()
        except BaseException:
            await self._dispose()
            raise
        self.writer.start()
        try:
            now = self.clock.now()
            await self.notifier.restore(now)
            await self.holds.restore(now)
            await self.tracker.restore(now)
            await self.schedules.restore(now)
        except BaseException:
            await self.writer.stop()
            await self._dispose()
            raise
        try:
            await self.maintenance.catch_up(self.clock.now())
        except Exception:
            # 集約は欠けたままになるが、取り込みを始めることを優先する（DbWriter が再試行した後）
            logger.exception("起動時の集約の集計し直しに失敗した")
        else:
            self._reports_starting = asyncio.create_task(self._create_missing_reports())
        self.maintenance.start()
        self.notifier.start()
        self.tracker.start()
        self.holds.start()
        if isinstance(self.link, MqttLink):
            self.link.start()
            self._schedules_starting = asyncio.create_task(self._start_schedules(self.link))
        else:
            self.schedules.start()
        self._running = True

    async def _start_schedules(self, link: MqttLink) -> None:
        await link.wait_ready()
        self.schedules.start()

    async def _create_missing_reports(self) -> None:
        """止まっていた間に作り損ねたレポート。取り込みを待たせないよう、裏で作る。"""
        try:
            await self.reports.create_missing(self.clock.now())
        except Exception:
            logger.exception("起動時のレポートの作り直しに失敗した")

    async def _restore(self) -> None:
        """前回までに保存した機器の状態・最新値と、時刻ずれの記録の時刻を読み戻す。"""
        self.registry.restore(
            await self.repository.devices(),
            await self.repository.latest_readings(),
            await self.repository.latest_actuators(),
            self.clock.now(),
        )
        self.ingestor.restore_findings(await self.repository.last_clock_skews())

    async def _dispose(self) -> None:
        for engine in self.engines:
            await engine.dispose()
        self.analytics.close()

    async def stop(self) -> None:
        """受付・保持・要求・定期処理 → 書き切る → DATA_DROPPED → 切断 → 正常停止の印 → ロック。"""
        if not self._running:
            return
        self._running = False
        self.tracker.close()
        if self._schedules_starting is not None:
            self._schedules_starting.cancel()
            await asyncio.gather(self._schedules_starting, return_exceptions=True)
        await self.schedules.stop()
        await self.holds.stop()
        await self.tracker.stop()
        self.maintenance.stop()
        await self.reports.stop()
        if self._reports_starting is not None:
            await self._reports_starting
        await self.notifier.stop()
        await self.writer.stop()
        await self._report_remaining_drops()
        if isinstance(self.link, MqttLink):
            await self.link.stop()
        await self.writer.drain()  # 切断するまでに受けた電文
        await self._dispose()
        if self.boot_record is not None:
            self.boot_record.mark_clean_shutdown()
        if self.lock is not None:
            self.lock.release()
        logger.info("停止しました")

    async def _report_remaining_drops(self) -> None:
        """まだ知らせていない捨てた件数を、state(offline) の前に知らせる（第3章「停止の順序」5）。

        出せなくても停止は続ける。
        """
        try:
            await asyncio.wait_for(
                self.maintenance.report_dropped(self.clock.now()), SHUTDOWN_PUBLISH_TIMEOUT_S
            )
        except Exception as exc:
            logger.warning("停止時の DATA_DROPPED を発行できない: %r", exc)


def build_container(
    settings: Settings,
    *,
    clock: Clock | None = None,
    os_boot_id: OsBootIdReader = read_os_boot_id,
    hold_lease_s: int = HOLD_LEASE_S,
) -> Container:
    """ロックを取り、起動要因を決め、部品を組み立てる。ロックが取れなければ LockHeldError、
    DB に未適用の移行があれば MigrationError、しきい値のファイルに誤りがあれば ConfigError。

    hold_lease_s は保持の lease_s。更新はその3分の1ごと（契約シナリオだけ短くする）。
    """
    clock = clock if clock is not None else SystemClock()
    thresholds = load_thresholds(settings.thresholds_file)
    lock = ProcessLock(settings.state_dir)
    lock.acquire()
    try:
        check_migrated(settings.db_path)  # 止まるなら、正常停止の印を読んで消す前に止まる

        boot_record = BootRecord(settings.state_dir, os_boot_id)
        boot = decide_reset_reason(boot_record.consume())
        logger.info(
            "起動: reset_reason=%s platform_reason=%s", boot.reset_reason, boot.platform_reason
        )

        fw_version = package_version()
        profiles = ProfileStore(settings.profiles_dir)
        own_profile = profiles.require(DEVICE_ID)
        registry = DeviceRegistry(profiles)
        write_engine, read_engine = writer_engine(settings.db_path), reader_engine(settings.db_path)
        writer = DbWriter(SqliteStore(write_engine), clock)
        ingestor = Ingestor(settings.site, registry, records=writer)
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
        repository = SqliteRepository(read_engine)
        operations = SqliteOperations(writer)
        tracker = RequestTracker(operations, link, registry, clock)
        ingestor.ack_sink = tracker
        notifier = Notifier(
            operations, repository, registry, clock, settings.tzinfo, make_senders(settings)
        )
        ingestor.on_event = notifier.on_event
        writer.on_failure = notifier.on_write_failed
        holds = HoldManager(
            operations,
            tracker,
            clock,
            lease_s=hold_lease_s,
            interval_s=hold_lease_s / LEASE_RENEW_DIVISOR,
            on_abnormal_end=notifier.on_hold_ended,
        )
        # HoldManager より後に足す：保持の更新の失敗は「保持が途中で終わった」と知らせる
        tracker.add_listener(notifier.on_request_finished)
        analytics = AnalyticsReader(settings.db_path, settings.tzinfo)
        reports = ReportService(
            operations,
            repository,
            analytics,
            registry,
            thresholds,
            clock,
            settings.tzinfo,
            settings.data_dir,
            render_report,
            on_created=notifier.on_report,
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
            repository=repository,
            writer=writer,
            maintenance=Maintenance(writer, registry, clock, settings.tzinfo, link, reports),
            tracker=tracker,
            holds=holds,
            notifier=notifier,
            schedules=ScheduleLoop(
                operations, repository, tracker, registry, clock, settings.tzinfo
            ),
            accounts=Accounts(repository, operations, clock),
            analytics=analytics,
            reports=reports,
            thresholds=thresholds,
            engines=(write_engine, read_engine),
            started_at=clock.now(),
            lock=lock,
            boot_record=boot_record,
        )
    except BaseException:
        lock.release()
        raise
