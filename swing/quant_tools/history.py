"""组合工具运行历史的独立 SQLite 存储。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .compositions import DEFAULT_BARS


CHINA = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    as_of TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    combo_id TEXT NOT NULL,
    combo_name TEXT NOT NULL,
    mode TEXT NOT NULL,
    base_strategy TEXT,
    action TEXT NOT NULL,
    action_label TEXT NOT NULL,
    score REAL,
    price REAL,
    summary TEXT NOT NULL,
    bars INTEGER NOT NULL,
    combo_json TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_code_id ON runs(code, id DESC);
CREATE INDEX IF NOT EXISTS runs_id ON runs(id DESC);
"""


def china_now() -> str:
    return datetime.now(CHINA).isoformat(timespec="seconds")


class RunHistory:
    """只保存工具研究运行，不接触真实账户与委托。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def save(
        self,
        result: Mapping[str, Any],
        *,
        created: str | None = None,
    ) -> tuple[int, str]:
        if not isinstance(result, Mapping):
            raise TypeError("历史记录需要结果字典")
        code = str(result["code"])
        name = str(result.get("name") or code)
        combo = dict(result["combo"])
        action = dict(result["action"])
        as_of = str(result["as_of"])
        action_side = str(action.get("side") or "wait")
        action_label = str(action.get("label") or action_side)
        score = action.get("score")
        score_value = None if score is None else float(score)
        price = (result.get("market") or {}).get("close")
        price_value = None if price is None else float(price)
        summary = f"{action_label}：{action.get('reason') or ''}".strip()
        if len(summary) > 180:
            summary = summary[:177] + "..."
        stamp = created or china_now()
        stored_result = dict(result)
        stored_result.pop("id", None)
        stored_result.pop("created", None)
        stored_result.pop("history_recent", None)
        combo_json = json.dumps(combo, ensure_ascii=False, allow_nan=False)
        result_json = json.dumps(stored_result, ensure_ascii=False, allow_nan=False)
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    "INSERT INTO runs("
                    "created,as_of,code,name,combo_id,combo_name,mode,base_strategy,"
                    "action,action_label,score,price,summary,bars,combo_json,result_json"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        stamp,
                        as_of,
                        code,
                        name,
                        str(combo.get("id") or "custom"),
                        str(combo.get("name") or "组合"),
                        str(combo.get("mode") or "score"),
                        combo.get("base_strategy"),
                        action_side,
                        action_label,
                        score_value,
                        price_value,
                        summary,
                        int(result.get("bars") or DEFAULT_BARS),
                        combo_json,
                        result_json,
                    ),
                )
                run_id = int(cursor.lastrowid)
        return run_id, stamp

    def list_runs(
        self,
        *,
        code: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        try:
            size = int(limit)
        except (TypeError, ValueError):
            raise ValueError("limit 必须是整数") from None
        size = max(1, min(100, size))
        query = (
            "SELECT id,created,as_of,code,name,combo_id,combo_name,mode,"
            "base_strategy,action,action_label,score,price,summary,bars "
            "FROM runs"
        )
        params: list[Any] = []
        if code:
            query += " WHERE code=?"
            params.append(str(code))
        query += " ORDER BY id DESC LIMIT ?"
        params.append(size)
        with closing(self._connect()) as connection:
            rows = connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def get(self, run_id: int) -> dict[str, Any]:
        try:
            identifier = int(run_id)
        except (TypeError, ValueError):
            raise ValueError("历史编号必须是整数") from None
        if identifier <= 0:
            raise ValueError("历史编号必须是正整数")
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            raise KeyError(f"历史记录不存在：{identifier}")
        try:
            result = json.loads(row["result_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError(f"历史记录 {identifier} 结果损坏，无法读取") from error
        if not isinstance(result, dict):
            raise ValueError(f"历史记录 {identifier} 结果格式错误")
        result["id"] = int(row["id"])
        result["created"] = str(row["created"])
        result["source"] = "history"
        return result

    def count(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT count(*) FROM runs").fetchone()
        return int(row[0])


__all__ = ["RunHistory", "china_now"]
