"""コマンド `app04`（詳細設計 第10章）。

    app04 serve [--host H] [--port P]           アプリを起動（uvicorn、1ワーカー）
    app04 --contract-scenario                   契約テスト用の動き（第11章）
    app04 db upgrade                            DB を作り、Alembic の移行を適用
    app04 db check                              移行が最新まで適用済みか確かめる（systemd 用）
    app04 token create --role R --name N        API トークンを発行（平文は一度だけ表示）
    app04 user create --role R --name N         画面のユーザーを作る（パスワードは標準入力から）
    app04 report --kind K --date YYYY-MM-DD     レポートを作る（同じ期間のものは置き換える）
    app04 seed-history --days N [--seed S]      過去データの一括生成

終了コード：0 正常、1 別の app04 が動いている（ロック）、2 設定の誤り・未適用の移行。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import secrets
import sys
import tempfile
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path

from iotspec.clock import SystemClock
from sqlalchemy.exc import IntegrityError

from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.adapters.db.engine import reader_engine, writer_engine
from envmgr.adapters.db.migrate import MigrationError, check_migrated, upgrade
from envmgr.adapters.db.operations import SqliteOperations, insert_user
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore, insert_token
from envmgr.adapters.profiles import ProfileStore
from envmgr.adapters.reports import render_report
from envmgr.adapters.system.process_lock import LockHeldError
from envmgr.adapters.thresholds import load_thresholds
from envmgr.config import (
    ConfigError,
    Settings,
    StorageSettings,
    load_settings,
    load_storage_settings,
)
from envmgr.constants import (
    CONTRACT_LEASE_S,
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    EXIT_CONFIG_ERROR,
    EXIT_LOCKED,
    EXIT_OK,
    HOLD_LEASE_S,
    SEED_HISTORY_DEFAULT_SEED,
    SEED_HISTORY_MAX_DAYS,
    SESSION_SECRET_MIN_BYTES,
    USER_NAME_MAX,
)
from envmgr.domain.access import ROLES, as_role, hash_token
from envmgr.domain.reports import REPORT_KINDS, ReportKind, period_of
from envmgr.lifecycle import Container, build_container
from envmgr.services.accounts import hash_password, new_token
from envmgr.services.registry import DeviceRegistry
from envmgr.services.reports import NotFinishedError, ReportService
from envmgr.services.writer import DbWriter

__all__ = ["main"]

logger = logging.getLogger("envmgr")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app04", description="作品04（app-01）")
    parser.add_argument(
        "--contract-scenario",
        action="store_true",
        help="契約テスト（iotspec-contract --role app-01）用の動きをする",
    )
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="アプリを起動する（uvicorn、1ワーカー）")
    serve.add_argument("--host", default=DEFAULT_HTTP_HOST)
    serve.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT)

    db = sub.add_parser("db", help="DB の操作").add_subparsers(dest="db_command", required=True)
    db.add_parser("upgrade", help="DB を作り、Alembic の移行を適用する")
    db.add_parser("check", help="移行が最新まで適用済みか確かめる（違えば終了コード 2）")

    token = sub.add_parser("token", help="API トークン").add_subparsers(
        dest="token_command", required=True
    )
    create = token.add_parser("create", help="発行する（平文は一度だけ表示）")
    create.add_argument("--role", required=True, choices=ROLES)
    create.add_argument("--name", required=True, type=_name)

    user = sub.add_parser("user", help="画面のユーザー").add_subparsers(
        dest="user_command", required=True
    )
    create_user = user.add_parser("create", help="作る（パスワードは標準入力の1行目）")
    create_user.add_argument("--role", required=True, choices=ROLES)
    create_user.add_argument("--name", required=True, type=_user_name)

    report = sub.add_parser("report", help="レポートを作る（同じ期間のものは置き換える）")
    report.add_argument("--kind", required=True, choices=REPORT_KINDS)
    report.add_argument(
        "--date",
        required=True,
        type=date.fromisoformat,
        help="YYYY-MM-DD。weekly ではこの日を含む週（月〜日）",
    )

    seed = sub.add_parser("seed-history", help="過去データを DB に直接作る（開発・デモ用）")
    seed.add_argument("--days", required=True, type=_days, help=f"1〜{SEED_HISTORY_MAX_DAYS}")
    seed.add_argument("--seed", type=int, default=SEED_HISTORY_DEFAULT_SEED)
    return parser


def _name(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError("空にできない")
    return text.strip()


def _user_name(text: str) -> str:
    name = _name(text)
    if len(name) > USER_NAME_MAX:
        raise argparse.ArgumentTypeError(f"{USER_NAME_MAX} 文字以内にする")
    return name


def _days(text: str) -> int:
    days = int(text)
    if not 1 <= days <= SEED_HISTORY_MAX_DAYS:
        raise argparse.ArgumentTypeError(f"1〜{SEED_HISTORY_MAX_DAYS} にする")
    return days


def _load[S](loader: Callable[..., S], **overrides: object) -> S | int:
    try:
        return loader(**overrides)
    except ConfigError as exc:
        print(f"app04: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR


def _build(settings: Settings, *, hold_lease_s: int = HOLD_LEASE_S) -> Container | int:
    try:
        return build_container(settings, hold_lease_s=hold_lease_s)
    except LockHeldError as exc:
        logger.error("%s", exc)
        return EXIT_LOCKED
    except (MigrationError, ConfigError) as exc:
        logger.error("%s", exc)
        return EXIT_CONFIG_ERROR


def _serve(host: str, port: int) -> int:
    import uvicorn

    from envmgr.web.app import create_app

    settings = _load(load_settings)
    if isinstance(settings, int):
        return settings
    container = _build(settings)
    if isinstance(container, int):
        return container
    uvicorn.run(create_app(settings, container), host=host, port=port, workers=1)
    return EXIT_OK


def _contract_scenario() -> int:
    from envmgr.contract_scenario import run_contract_scenario

    with tempfile.TemporaryDirectory(prefix="app04-contract-") as directory:
        settings = _load(
            load_settings,
            state_dir=Path(directory, "state"),
            db_path=Path(directory, "app04.db"),
            data_dir=Path(directory, "data"),
            session_secret=secrets.token_urlsafe(SESSION_SECRET_MIN_BYTES),  # 画面は動かさない
        )
        if isinstance(settings, int):
            return settings
        # 契約テストの要求は失敗することがある。本物の送り先には知らせない
        settings = settings.model_copy(
            update={"notify_discord_url": None, "notify_smtp_host": None}
        )
        upgrade(settings.db_path)
        container = _build(settings, hold_lease_s=CONTRACT_LEASE_S)
        if isinstance(container, int):
            return container
        asyncio.run(run_contract_scenario(container))
    return EXIT_OK


def _db_upgrade() -> int:
    settings = _load(load_storage_settings)
    if isinstance(settings, int):
        return settings
    try:
        revision = upgrade(settings.db_path)
    except MigrationError as exc:
        print(f"app04: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    print(f"{settings.db_path}: 移行 {revision} まで適用済み")
    return EXIT_OK


def _db_check() -> int:
    """systemd の ExecStartPre 用。DB を作らず、変えない。"""
    settings = _load(load_storage_settings)
    if isinstance(settings, int):
        return settings
    try:
        revision = check_migrated(settings.db_path)
    except MigrationError as exc:
        print(f"app04: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    print(f"{settings.db_path}: 移行 {revision} まで適用済み")
    return EXIT_OK


def _with_store(action: Callable[[SqliteStore, StorageSettings], Awaitable[int | None]]) -> int:
    """移行済みの DB を開いて action を行う。action が返した終了コード（None は正常）を返す。"""
    settings = _load(load_storage_settings)
    if isinstance(settings, int):
        return settings
    try:
        check_migrated(settings.db_path)
    except MigrationError as exc:
        print(f"app04: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    async def run() -> int | None:
        engine = writer_engine(settings.db_path)
        try:
            return await action(SqliteStore(engine), settings)
        finally:
            await engine.dispose()

    return asyncio.run(run()) or EXIT_OK


def _token_create(role: str, name: str) -> int:
    token = new_token()

    async def action(store: SqliteStore, _: StorageSettings) -> None:
        await store.transaction(
            lambda conn: insert_token(
                conn, name, as_role(role), hash_token(token), SystemClock().now()
            )
        )
        print("API トークンを発行した。再表示はできないので、ここで控える", file=sys.stderr)
        print(token)

    return _with_store(action)


def _read_password() -> str:
    """端末からなら表示せずに読み、そうでなければ標準入力の1行目を読む。"""
    if sys.stdin.isatty():
        return getpass.getpass("パスワード: ")
    return sys.stdin.readline().rstrip("\r\n")


def _user_create(role: str, name: str) -> int:
    password = _read_password()
    if not password:
        print("app04: パスワードを空にできない", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    async def action(store: SqliteStore, _: StorageSettings) -> int | None:
        try:
            await store.transaction(
                lambda conn: insert_user(
                    conn, name, as_role(role), hash_password(password), SystemClock().now()
                )
            )
        except IntegrityError:
            print(f"app04: ユーザー {name} はもういる", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        print(f"ユーザー {name}（{role}）を作った")
        return None

    return _with_store(action)


def _report(kind: ReportKind, day: date) -> int:
    async def action(store: SqliteStore, settings: StorageSettings) -> int | None:
        try:
            thresholds = load_thresholds(settings.thresholds_file)
        except ConfigError as exc:
            print(f"app04: {exc}", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        clock, period = SystemClock(), period_of(kind, day, settings.tzinfo)
        engine = reader_engine(settings.db_path)
        repository = SqliteRepository(engine)
        reader = AnalyticsReader(settings.db_path, settings.tzinfo)
        registry = DeviceRegistry(ProfileStore(settings.profiles_dir))
        writer = DbWriter(store, clock)
        writer.start()
        service = ReportService(
            SqliteOperations(writer),
            repository,
            reader,
            registry,
            thresholds,
            clock,
            settings.tzinfo,
            settings.data_dir,
            render_report,
        )
        try:
            latest = await repository.latest_readings()
            registry.restore(await repository.devices(), latest, [], clock.now())
            print(service.file_of(await service.create(period)))
        except NotFinishedError:
            due = period.due_at.astimezone(settings.tzinfo)
            print(f"app04: この期間のレポートは {due:%Y-%m-%d %H:%M} から作れる", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        finally:
            await writer.stop()
            reader.close()
            await engine.dispose()
        return None

    return _with_store(action)


def _seed_history(days: int, seed: int) -> int:
    from envmgr.sim.history import seed_history

    async def action(store: SqliteStore, settings: StorageSettings) -> None:
        rows = await seed_history(
            store, now=SystemClock().now(), days=days, seed=seed, timezone=settings.tzinfo
        )
        for table, count in rows.items():
            print(f"{table}: {count} 行")

    return _with_store(action)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # 定期処理の開始・終了を毎回 INFO で出す（stale の判定は5秒ごと）ので、警告以上だけにする
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    args = _parser().parse_args(argv)
    if args.contract_scenario:
        return _contract_scenario()
    if args.command == "serve":
        return _serve(args.host, args.port)
    if args.command == "db":
        return _db_check() if args.db_command == "check" else _db_upgrade()
    if args.command == "token":
        return _token_create(args.role, args.name)
    if args.command == "user":
        return _user_create(args.role, args.name)
    if args.command == "report":
        return _report(args.kind, args.date)
    if args.command == "seed-history":
        return _seed_history(args.days, args.seed)
    _parser().print_help()
    return EXIT_CONFIG_ERROR


if __name__ == "__main__":
    sys.exit(main())
