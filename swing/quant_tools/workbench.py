"""工具组合工作台服务：目录、单票组合运行与历史查询。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping

from .compositions import (
    DEFAULT_BARS,
    MAX_BARS,
    MIN_BARS,
    catalog_payload,
    combo_index,
    evaluate_combo,
    normalize_stock_code,
    parse_combo,
    visible_names,
)
from .history import RunHistory

try:
    from data_layer import MarketData
except ImportError:  # pragma: no cover
    from ..data_layer import MarketData


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MARKET_DB = ROOT / "data" / "market.sqlite3"
DEFAULT_HISTORY_DB = ROOT / "data" / "tool_lab.sqlite3"


def _stocks(data: MarketData) -> list[dict[str, str]]:
    universe = data.universe()
    codes = [str(item) for item in universe.labels.get("asset", ())]
    if not codes:
        return []
    names = visible_names(data, codes)
    return [
        {"code": code, "name": names.get(code) or code}
        for code in codes
    ]


def catalog(data: MarketData, history: RunHistory) -> dict[str, Any]:
    stocks = _stocks(data)
    codes = [item["code"] for item in stocks]
    default_code = "000001" if "000001" in codes else (codes[0] if codes else "")
    payload = catalog_payload()
    payload.update(
        {
            "as_of": data.as_of,
            "stocks": stocks,
            "default_code": default_code,
            "history": history.list_runs(limit=30),
            "history_total": history.count(),
        }
    )
    return payload


def bar_count(args: Mapping[str, Any]) -> int:
    value = args.get("bars", DEFAULT_BARS)
    if isinstance(value, str) and value.strip():
        try:
            value = int(value)
        except ValueError:
            raise ValueError("bars 必须是整数") from None
    if type(value) is not int or not MIN_BARS <= value <= MAX_BARS:
        raise ValueError(f"bars 必须是 {MIN_BARS}..{MAX_BARS} 的整数")
    return value


def run_combo(
    data: MarketData,
    history: RunHistory,
    args: Mapping[str, Any],
) -> dict[str, Any]:
    code = normalize_stock_code(args.get("code"))
    combo_id = str(args.get("combo_id") or "").strip()
    if combo_id:
        lookup = combo_index()
        if combo_id not in lookup:
            raise ValueError(f"未知组合：{combo_id}")
        combo = lookup[combo_id]
    elif isinstance(args.get("combo"), Mapping):
        combo = parse_combo(args["combo"])
    else:
        raise ValueError("请选择一个内置组合，或提交自定义组合定义")

    result = evaluate_combo(data, code, combo, bars=bar_count(args))
    run_id, created = history.save(result)
    result["id"] = run_id
    result["created"] = created
    result["source"] = "live"
    result["history_recent"] = history.list_runs(limit=30)
    result["history_total"] = history.count()
    return result


def handle(
    action: str,
    args: Mapping[str, Any] | None,
    *,
    database: str | Path = DEFAULT_MARKET_DB,
    history_db: str | Path = DEFAULT_HISTORY_DB,
    snapshot: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if not isinstance(args, Mapping):
        raise ValueError("请求参数必须是对象")
    history = RunHistory(history_db)
    if action == "tools-history":
        code = args.get("code")
        normalized = normalize_stock_code(code) if code else None
        return {
            "runs": history.list_runs(
                code=normalized,
                limit=args.get("limit", 30),
            ),
            "total": history.count(),
        }
    if action == "tools-history-get":
        return history.get(args.get("id"))
    if action not in ("tools-catalog", "tools-run"):
        raise ValueError(f"不支持的工具组合操作：{action}")
    as_of = args.get("as_of")
    with MarketData(database, as_of=str(as_of) if as_of else None, snapshot=snapshot) as data:
        if action == "tools-catalog":
            return catalog(data, history)
        if action == "tools-run":
            return run_combo(data, history, args)
    raise ValueError(f"不支持的工具组合操作：{action}")


__all__ = [
    "DEFAULT_HISTORY_DB",
    "DEFAULT_MARKET_DB",
    "catalog",
    "handle",
    "run_combo",
]
