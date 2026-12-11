"""コマンド `app04`（詳細設計 第10章）。

    app04 serve [--host H] [--port P]   アプリを起動（uvicorn、1ワーカー）
    app04 --contract-scenario           契約テスト用の動き（第11章）

終了コード：0 正常、1 別の app04 が動いている（ロック）、2 設定の誤り。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
from pathlib import Path

from envmgr.adapters.system.process_lock import LockHeldError
from envmgr.config import ConfigError, Settings, load_settings
from envmgr.constants import (
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    EXIT_CONFIG_ERROR,
    EXIT_LOCKED,
    EXIT_OK,
)
from envmgr.lifecycle import Container, build_container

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
    return parser


def _load(**overrides: object) -> Settings | int:
    try:
        return load_settings(**overrides)
    except ConfigError as exc:
        print(f"app04: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR


def _build(settings: Settings) -> Container | int:
    try:
        return build_container(settings)
    except LockHeldError as exc:
        logger.error("%s", exc)
        return EXIT_LOCKED


def _serve(host: str, port: int) -> int:
    import uvicorn

    from envmgr.web.app import create_app

    settings = _load()
    if isinstance(settings, int):
        return settings
    container = _build(settings)
    if isinstance(container, int):
        return container
    uvicorn.run(create_app(settings, container), host=host, port=port, workers=1)
    return EXIT_OK


def _contract_scenario() -> int:
    from envmgr.contract_scenario import run_contract_scenario

    with tempfile.TemporaryDirectory(prefix="app04-contract-") as state_dir:
        settings = _load(state_dir=Path(state_dir))
        if isinstance(settings, int):
            return settings
        container = _build(settings)
        if isinstance(container, int):
            return container
        asyncio.run(run_contract_scenario(container))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = _parser().parse_args(argv)
    if args.contract_scenario:
        return _contract_scenario()
    if args.command == "serve":
        return _serve(args.host, args.port)
    _parser().print_help()
    return EXIT_CONFIG_ERROR


if __name__ == "__main__":
    sys.exit(main())
