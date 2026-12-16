"""NFR-02 の負荷の送り手：mcu-cpp-01 の名義で telemetry を一定の速さで送る（試験用のスクリプト）。

    python -m tests.perf.load_telemetry --site S --rate 200 --duration-s 300

電文は iotspec の EnvelopeBuilder で作る（seq・boot_id・ts は共通仕様どおり）。1通に1チャネルの値を
入れ、7チャネルを順に回す（同じチャネルの ts が重ならないように）。QoS は共通仕様の telemetry の値。
終わったら、送った件数などを JSON で標準出力に1行書く。ブローカーの URL とパスワードは
IOTSPEC_MQTT_URL・IOTSPEC_MQTT_PASSWORD（MQTT 結合テストと同じ）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from typing import Any, Final

from iotspec.clock import SystemClock
from iotspec.constants import DEVICE_MCU_CPP_01, KIND_TELEMETRY, QOS_BY_KIND
from iotspec.envelope import EnvelopeBuilder
from iotspec.profile import load_profile
from iotspec.sim.mqtt import BrokerAddress, client_for

CHANNELS: Final = tuple(load_profile(DEVICE_MCU_CPP_01).channels)


def _payload(index: int, rng: random.Random) -> dict[str, Any]:
    spec = CHANNELS[index % len(CHANNELS)]
    value = round(rng.uniform(10.0, 60.0), 2)
    reading = {"channel": spec.channel, "value": value, "unit": spec.unit, "quality": "good"}
    return {"readings": [reading]}


async def run(site: str, rate: float, duration_s: float, broker: BrokerAddress) -> dict[str, Any]:
    builder = EnvelopeBuilder(DEVICE_MCU_CPP_01, SystemClock())
    topic = f"iot/v1/{site}/{DEVICE_MCU_CPP_01}/{KIND_TELEMETRY}"
    total = round(rate * duration_s)
    rng = random.Random(0)
    sent, max_lag = 0, 0.0
    async with client_for(broker, DEVICE_MCU_CPP_01, unique=True) as client:
        started = time.monotonic()
        while sent < total:
            # 予定の時刻に追いつくまでまとめて送り、次の予定まで待つ（遅れても件数は減らさない）
            due = started + sent / rate
            lag = time.monotonic() - due
            if lag < 0:
                await asyncio.sleep(-lag)
                continue
            max_lag = max(max_lag, lag)
            message = builder.build(KIND_TELEMETRY, _payload(sent, rng)).to_dict()
            await client.publish(topic, json.dumps(message), qos=QOS_BY_KIND[KIND_TELEMETRY])
            sent += 1
        elapsed = time.monotonic() - started
    return {
        "device_id": DEVICE_MCU_CPP_01,
        "boot_id": builder.boot_id,
        "sent": sent,
        "elapsed_s": round(elapsed, 3),
        "rate": round(sent / elapsed, 1),
        "max_lag_s": round(max_lag, 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--rate", type=float, default=200.0, help="1秒あたりの通数")
    parser.add_argument("--duration-s", type=float, default=300.0)
    args = parser.parse_args()
    url = os.environ.get("IOTSPEC_MQTT_URL", "mqtt://localhost:1883")
    address = BrokerAddress.parse(url)
    broker = BrokerAddress(
        address.host, address.port, password=os.environ.get("IOTSPEC_MQTT_PASSWORD", "iotspec-dev")
    )
    print(json.dumps(asyncio.run(run(args.site, args.rate, args.duration_s, broker))), flush=True)


if __name__ == "__main__":
    main()
