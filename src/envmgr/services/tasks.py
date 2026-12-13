"""裏で動かすタスクの後始末。"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from typing import Any

__all__ = ["wait_all"]


async def wait_all(*groups: Collection[asyncio.Task[Any]]) -> None:
    """どの集合も空になるまで待つ。待つ間に足されたタスクも待つ。

    タスクは、終わったときのコールバックで集合から外れるものとする。すべて終わっているタスクの
    gather は一度も譲らずに戻るので、コールバックが動けるように sleep(0) で譲る（譲らないと、
    ここで回り続けて停止できなくなる）。
    """
    while pending := [task for group in groups for task in group]:
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)
