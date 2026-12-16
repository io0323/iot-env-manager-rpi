"""シナリオを今の時刻から流す（envmgr.sim.live、OQ-9 の差し替え）。"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from envmgr.sim.live import live_scenario, main
from tests.helpers import T0

DEMO = Path(__file__).resolve().parents[2] / "sim" / "scenarios" / "app04_demo.yaml"


def test_start_site_and_duration_are_replaced() -> None:
    scenario = live_scenario(DEMO, now=T0, site="demo", duration_s=60)
    assert (scenario.start, scenario.site, scenario.duration_s) == (T0, "demo", 60)
    kept = live_scenario(DEMO, now=T0)
    assert kept.start == T0 and kept.duration_s == 3600 and kept.site != ""


def test_unreadable_scenario(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "none.yaml")]) == 2
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\n")
    assert main([str(bad)]) == 2
    assert "シナリオを読めない" in capsys.readouterr().err


def test_broker_that_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.socket() as s:  # 閉じたポート
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("IOTSPEC_MQTT_URL", f"mqtt://127.0.0.1:{port}")
    assert main([str(DEMO), "--site", "demo", "--duration-s", "1"]) == 1
    out = capsys.readouterr()
    assert "今から 1 秒、site demo" in out.out
    assert "MQTT ブローカーに接続できない" in out.err
