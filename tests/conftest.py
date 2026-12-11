"""全テスト共通の設定。

プロセスの環境変数の APP04_* を消し、手元の設定がテストに混ざらないようにする。
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from envmgr.constants import CREDENTIALS_DIRECTORY_ENV, SETTINGS_ENV_PREFIX


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in list(os.environ):
        if name.startswith(SETTINGS_ENV_PREFIX) or name == CREDENTIALS_DIRECTORY_ENV:
            monkeypatch.delenv(name)
    yield
