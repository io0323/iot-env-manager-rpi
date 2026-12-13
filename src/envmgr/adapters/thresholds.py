"""表示用しきい値の YAML（APP04_THRESHOLDS_FILE、詳細設計 第9章・第10章）。起動時に一度だけ読む。

mcu-cpp-01:
  temp_air: {high: 30, low: 10}
  soil: {low: 30}
"""

from __future__ import annotations

import math
from pathlib import Path

import yaml

from envmgr.config import ConfigError
from envmgr.domain.thresholds import Threshold, Thresholds

__all__ = ["load_thresholds"]

_NAME = "APP04_THRESHOLDS_FILE"
_KEYS = frozenset({"high", "low"})


def load_thresholds(path: Path | None) -> Thresholds:
    """設定がなければ空。読めない・形が違うときは ConfigError（起動しない）。"""
    if path is None:
        return {}
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError([f"{_NAME}: 読めない: {path}（{type(exc).__name__}）"]) from exc
    except yaml.YAMLError as exc:
        raise ConfigError([f"{_NAME}: YAML として読めない: {path}: {exc}"]) from exc
    errors: list[str] = []
    found: dict[tuple[str, str], Threshold] = {}
    if not isinstance(content, dict):
        raise ConfigError([f"{_NAME}: 機器ごとの表にする: {path}"])
    for device, channels in content.items():
        if not isinstance(device, str) or not isinstance(channels, dict) or not channels:
            errors.append(f"{_NAME}: {device}: チャネルごとの表にする")
            continue
        for channel, limits in channels.items():
            where = f"{_NAME}: {device}.{channel}"
            error = _error(channel, limits)
            if error is not None:
                errors.append(f"{where}: {error}")
                continue
            high, low = limits.get("high"), limits.get("low")
            found[device, channel] = Threshold(
                None if high is None else float(high), None if low is None else float(low)
            )
    if errors:
        raise ConfigError(errors)
    return found


def _error(channel: object, limits: object) -> str | None:
    if not isinstance(channel, str):
        return "チャネルの名前は文字列にする"
    if not isinstance(limits, dict) or not limits or not set(limits) <= _KEYS:
        return "high・low のどちらか、または両方だけを書く"
    for key, value in limits.items():
        # bool は int の一種なので除く
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not number or not math.isfinite(value):
            return f"{key} は数値にする"
    if len(limits) == len(_KEYS) and limits["low"] >= limits["high"]:
        return "low は high より小さくする"
    return None
