"""表示用しきい値の YAML と、超過時間を数える粒度（詳細設計 第9章・第10章）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from envmgr.adapters.thresholds import load_thresholds
from envmgr.config import ConfigError
from envmgr.domain.thresholds import Threshold, exceed_resolution
from tests.helpers import T0

GOOD = """
mcu-cpp-01:
  temp_air: {high: 30, low: 10.5}
  soil: {low: 30}
gw-01:
  cpu_temp:
    high: 80
"""


def test_load(tmp_path: Path) -> None:
    path = tmp_path / "thresholds.yaml"
    path.write_text(GOOD)
    assert load_thresholds(path) == {
        ("mcu-cpp-01", "temp_air"): Threshold(30.0, 10.5),
        ("mcu-cpp-01", "soil"): Threshold(None, 30.0),
        ("gw-01", "cpu_temp"): Threshold(80.0),
    }
    assert load_thresholds(None) == {}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "機器ごとの表"),
        ("- a", "機器ごとの表"),
        ("a: [", "YAML として読めない"),
        ("mcu-cpp-01:", "mcu-cpp-01: チャネルごとの表"),
        ("mcu-cpp-01: {temp_air: 30}", "mcu-cpp-01.temp_air: high・low"),
        ("mcu-cpp-01: {temp_air: {}}", "mcu-cpp-01.temp_air: high・low"),
        ("mcu-cpp-01: {temp_air: {max: 30}}", "mcu-cpp-01.temp_air: high・low"),
        ("mcu-cpp-01: {temp_air: {high: warm}}", "high は数値"),
        ("mcu-cpp-01: {temp_air: {high: true}}", "high は数値"),
        ("mcu-cpp-01: {temp_air: {high: .inf}}", "high は数値"),
        ("mcu-cpp-01: {temp_air: {low: .nan}}", "low は数値"),
        ("mcu-cpp-01: {temp_air: {high: 10, low: 10}}", "low は high より小さく"),
        ("mcu-cpp-01: {1: {high: 10}}", "チャネルの名前"),
    ],
)
def test_bad_files(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "thresholds.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError) as caught:
        load_thresholds(path)
    assert message in str(caught.value) and "APP04_THRESHOLDS_FILE" in str(caught.value)


def test_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="読めない"):
        load_thresholds(tmp_path / "none.yaml")


def test_resolution_of_exceeded_minutes() -> None:
    """90日ちょうどまでは1分平均、超えたら1時間平均。1分平均がもう無い期間も1時間平均。"""
    day = timedelta(days=1)
    assert exceed_resolution(T0 - 90 * day, T0, T0) == "1m"
    assert exceed_resolution(T0 - 90 * day - timedelta(minutes=1), T0, T0) == "1h"
    assert exceed_resolution(T0 - 100 * day, T0 - 99 * day, T0) == "1h"
