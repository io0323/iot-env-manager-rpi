"""シナリオを今の時刻から流す（デモ・画面の E2E・性能試験用）。

    python -m envmgr.sim.live sim/scenarios/app04_demo.yaml --site home [--duration-s N]

iotspec-sim のシナリオの start は固定の日時で、上書きする指定がない。そのまま流すと作品04は全電文を
時刻ずれと判定するので、MQTT 結合テストと同じく start を現在時刻に替えて流す（docs/open-questions.md
OQ-9。共通仕様 v0.2.9 で `iotspec-sim run --start now` が入ったら、このモジュールは要らなくなる）。
site もシナリオの値を替えられる。ブローカーは IOTSPEC_MQTT_URL・IOTSPEC_MQTT_PASSWORD
（iotspec-sim と同じ）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import aiomqtt
from iotspec.sim.mqtt import broker_from_env, run_over_mqtt
from iotspec.sim.scenario import Scenario, ScenarioError, load_scenario
from iotspec.sim.simulation import Simulation

__all__ = ["live_scenario", "main"]


def live_scenario(
    path: Path, *, now: datetime, site: str | None = None, duration_s: float | None = None
) -> Scenario:
    """path のシナリオを、now から始まるように替える。"""
    scenario = replace(load_scenario(path), start=now)
    if site is not None:
        scenario = replace(scenario, site=site)
    if duration_s is not None:
        scenario = replace(scenario, duration_s=duration_s)
    return scenario


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m envmgr.sim.live", description="シナリオを今の時刻から流す"
    )
    parser.add_argument("scenario", type=Path, help="シナリオのファイル")
    parser.add_argument("--site", help="省略時はシナリオの値")
    parser.add_argument("--duration-s", type=float, help="省略時はシナリオの値（秒）")
    args = parser.parse_args(argv)
    try:
        scenario = live_scenario(
            args.scenario, now=datetime.now(UTC), site=args.site, duration_s=args.duration_s
        )
    except (ScenarioError, OSError) as exc:
        print(f"シナリオを読めない: {exc}", file=sys.stderr)
        return 2
    broker = broker_from_env()
    print(
        f"{scenario.name}: 今から {scenario.duration_s:,.0f} 秒、site {scenario.site}、"
        f"{broker.host}:{broker.port} へ",
        flush=True,
    )
    try:
        asyncio.run(run_over_mqtt(Simulation(scenario), broker))
    except (aiomqtt.MqttError, OSError) as exc:
        where = f"{broker.host}:{broker.port}"
        print(f"MQTT ブローカーに接続できない（{where}）: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
