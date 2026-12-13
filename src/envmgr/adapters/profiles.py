"""機器のプロファイル（`{profiles_dir}/{device_id}.yaml`）の読み込み。

周期（period_ms）の既定値と、app-01 自身の state の payload に使う。
読み込みと検証は iotspec.profile に任せる。
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml
from iotspec.profile import ChannelSpec, Profile, ProfileError, load_profile

__all__ = ["ProfileStore"]

logger = logging.getLogger(__name__)


class ProfileStore:
    """device_id → Profile。無い・不正なプロファイルは None（一度読んだ結果を覚える）。"""

    def __init__(self, profiles_dir: Path) -> None:
        self.profiles_dir = profiles_dir
        self._cache: dict[str, Profile | None] = {}

    def get(self, device_id: str) -> Profile | None:
        if device_id in self._cache:
            return self._cache[device_id]
        path = self.profiles_dir / f"{device_id}.yaml"
        profile: Profile | None = None
        if path.is_file():
            try:
                profile = load_profile(path)
            except (ProfileError, OSError, ValueError, yaml.YAMLError) as exc:
                logger.warning("プロファイルを読めない: %s: %s", path, exc)
        self._cache[device_id] = profile
        return profile

    def require(self, device_id: str) -> Profile:
        """無ければ FileNotFoundError（app-01 自身のプロファイルなど、無いと動けないもの）。"""
        profile = self.get(device_id)
        if profile is None:
            raise FileNotFoundError(
                f"プロファイルがない・読めない: {device_id}（{self.profiles_dir}）"
            )
        return profile

    def period_ms(self, device_id: str, channel: str) -> int | None:
        spec = self._channel(device_id, channel)
        return None if spec is None else spec.period_ms

    def unit(self, device_id: str, channel: str) -> str | None:
        spec = self._channel(device_id, channel)
        return None if spec is None else spec.unit

    def _channel(self, device_id: str, channel: str) -> ChannelSpec | None:
        profile = self.get(device_id)
        specs = () if profile is None else profile.channels
        return next((s for s in specs if s.channel == channel), None)
