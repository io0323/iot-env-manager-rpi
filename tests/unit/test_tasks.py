"""裏で動かすタスクの後始末（services/tasks.py）。"""

from __future__ import annotations

import asyncio

from envmgr.services.tasks import wait_all


async def test_finished_tasks_whose_callback_has_not_run_yet() -> None:
    """終わった直後（集合から外すコールバックの前）に呼ばれても、回り続けない。"""
    tasks: set[asyncio.Task[None]] = set()

    async def work() -> None:
        return None

    task = asyncio.create_task(work())
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    await asyncio.sleep(0)
    assert task.done() and tasks  # 終わったが、まだ外れていない
    await wait_all(tasks)
    assert not tasks


async def test_tasks_added_while_waiting() -> None:
    tasks: set[asyncio.Task[None]] = set()
    done: list[int] = []

    def start(left: int) -> None:
        task = asyncio.create_task(work(left))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def work(left: int) -> None:
        await asyncio.sleep(0)
        done.append(left)
        if left:
            start(left - 1)
            raise RuntimeError("失敗しても残りを待つ")

    start(2)
    other: set[asyncio.Task[None]] = set()
    await wait_all(other, tasks)
    assert done == [2, 1, 0]
