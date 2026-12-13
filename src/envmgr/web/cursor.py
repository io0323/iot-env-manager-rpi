"""一覧のカーソル（不透明な文字列）：前のページの最後の行の (時刻, ID)。"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Annotated

from fastapi import Path

from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.web.problems import ProblemError

__all__ = ["RowId", "decode_cursor", "encode_cursor"]

RowId = Annotated[int, Path(ge=1, le=2**63 - 1)]
"""パスの、行の番号。"""


def encode_cursor(ts: datetime, key: str | int) -> str:
    raw = json.dumps([to_ms(ts), key]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor[K: (str, int)](cursor: str, key_type: type[K]) -> tuple[datetime, K]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        ts, key = json.loads(raw)
        if type(ts) is not int or type(key) is not key_type:
            raise ValueError(cursor)
        return from_ms(ts), key
    except (binascii.Error, ValueError, TypeError, OverflowError) as exc:
        raise ProblemError(
            422,
            "入力に誤りがある",
            errors=[{"in": "query", "name": "cursor", "reason": "カーソルが正しくない"}],
        ) from exc
