"""因子与策略的可选择、可组合评估层。

组合只依赖统一数据层 ``MarketData / DataBlock`` 和工具契约：

  * 因子通过注册表中的 ``FactorTool.history`` 计算，不直接读数据库；
  * 每个因子在自身历史上做因果分位归一，不使用未来数据；
  * 综合分作为 ``composite_score`` 通道进入 ``CompositeWaveStrategy``；
  * 结果全部返回普通 JSON 可序列化字典，并附带可复现参数快照。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import FactorOutput, PanelInput, SeriesInput, StrategyOutput
from .factors import FactorInfo, factor_index
from .registry import ToolRegistry, default_registry
from .strategies import (
    CompositeWaveConfig,
    CompositeWaveStrategy,
    SwingConfig,
    SwingWaveStrategy,
)

try:
    from data_layer import MarketData
except ImportError:  # pragma: no cover
    from ..data_layer import MarketData


BUY_FEE_RATE = 0.00026
SELL_FEE_RATE = 0.00076
DEFAULT_BARS = 260
MIN_BARS = 80
MAX_BARS = 500
DEFAULT_NORMALIZATION_WINDOW = 120
DEFAULT_MIN_PERIODS = 20

MODE_LABELS = {
    "all": "与：基础策略 + 因子确认",
    "any": "或：基础策略 / 因子任一触发",
    "score": "纯因子阈值",
}
DIRECTION_LABELS = {
    "higher": "数值越高越好",
    "lower": "数值越低越好",
}


def normalize_stock_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text[:2] in ("SH", "SZ", "BJ"):
        text = text[2:]
    if not re.fullmatch(r"\d{6}", text):
        raise ValueError("股票代码必须是 6 位数字，可带 sh/sz/bj 前缀")
    return text


@dataclass(frozen=True)
class FactorComponent:
    """组合里的一个可选择因子。"""

    name: str
    weight: float = 1.0
    direction: str = "higher"

    def __post_init__(self) -> None:
        name = str(self.name).strip()
        if not name:
            raise ValueError("因子名称不能为空")
        try:
            weight = float(self.weight)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: 权重必须是有限正数") from None
        if not math.isfinite(weight) or weight <= 0:
            raise ValueError(f"{name}: 权重必须是有限正数")
        direction = str(self.direction).strip().lower()
        if direction not in ("higher", "lower"):
            raise ValueError(f"{name}: direction 只能是 higher 或 lower")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "weight", weight)
        object.__setattr__(self, "direction", direction)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "weight": self.weight,
            "direction": self.direction,
        }


@dataclass(frozen=True)
class ComboSpec:
    """一个可执行、可记录的因子/策略组合定义。"""

    id: str
    name: str
    description: str
    factors: tuple[FactorComponent, ...]
    mode: str = "all"
    base_strategy: str | None = "strategy.swing_wave"
    confirm_threshold: float = 0.55
    exit_threshold: float = 0.35
    stop_loss: float = 0.08

    def __post_init__(self) -> None:
        combo_id = str(self.id).strip()
        name = str(self.name).strip()
        if not combo_id or not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", combo_id):
            raise ValueError("组合 id 只能包含字母、数字、下划线和短横线")
        if not name or len(name) > 40:
            raise ValueError("组合名称不能为空且不超过 40 个字符")
        mode = str(self.mode).strip().lower()
        base = None if self.base_strategy in (None, "") else str(self.base_strategy).strip()
        if base is not None and base != "strategy.swing_wave":
            raise ValueError("当前仅支持 strategy.swing_wave 作为基础策略")
        if base is None and mode != "score":
            raise ValueError("不指定基础策略时 mode 必须为 score")
        if base is not None and mode not in ("all", "any"):
            raise ValueError("使用基础策略时 mode 只能为 all 或 any")
        if mode not in ("all", "any", "score"):
            raise ValueError("mode 只能是 all、any 或 score")
        confirm = float(self.confirm_threshold)
        exit_value = float(self.exit_threshold)
        stop = float(self.stop_loss)
        if not 0.0 <= exit_value < confirm <= 1.0:
            raise ValueError("阈值必须满足 0 <= exit_threshold < confirm_threshold <= 1")
        if not 0.0 <= stop < 0.5:
            raise ValueError("stop_loss 必须在 [0, 0.5) 内")

        raw_factors = tuple(self.factors)
        if not raw_factors:
            raise ValueError("组合至少选择一个因子")
        if len(raw_factors) > 12:
            raise ValueError("组合最多选择 12 个因子")
        catalog = factor_index()
        seen: set[str] = set()
        for component in raw_factors:
            if not isinstance(component, FactorComponent):
                raise TypeError("factors 必须全部是 FactorComponent")
            if component.name not in catalog:
                raise ValueError(f"未注册因子：{component.name}")
            if component.name in seen:
                raise ValueError(f"因子重复：{component.name}")
            seen.add(component.name)
        total = sum(component.weight for component in raw_factors)
        normalized = tuple(
            FactorComponent(
                component.name,
                component.weight / total,
                component.direction,
            )
            for component in raw_factors
        )
        object.__setattr__(self, "id", combo_id)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "description", str(self.description).strip())
        object.__setattr__(self, "factors", normalized)
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "base_strategy", base)
        object.__setattr__(self, "confirm_threshold", confirm)
        object.__setattr__(self, "exit_threshold", exit_value)
        object.__setattr__(self, "stop_loss", stop)

    def to_dict(self, *, resolved: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "mode": self.mode,
            "mode_label": MODE_LABELS[self.mode],
            "base_strategy": self.base_strategy,
            "confirm_threshold": self.confirm_threshold,
            "exit_threshold": self.exit_threshold,
            "stop_loss": self.stop_loss,
            "factors": [],
        }
        catalog = factor_index()
        for component in self.factors:
            item = component.to_dict()
            if resolved:
                info = catalog[component.name]
                item.update(
                    {
                        "label": info.label,
                        "description": info.description,
                        "value_type": info.value_type,
                        "direction_label": DIRECTION_LABELS[component.direction],
                    }
                )
            payload["factors"].append(item)
        return payload


def parse_combo(payload: Mapping[str, Any]) -> ComboSpec:
    """从请求字典解析自定义组合，并返回规范化定义。"""
    if not isinstance(payload, Mapping):
        raise TypeError("combo 必须是对象")
    raw_factors = payload.get("factors")
    if not isinstance(raw_factors, Sequence) or isinstance(raw_factors, (str, bytes)):
        raise ValueError("combo.factors 必须是因子列表")
    catalog = factor_index()
    components: list[FactorComponent] = []
    for item in raw_factors:
        if not isinstance(item, Mapping):
            raise ValueError("每个因子项必须是对象")
        name = str(item.get("name") or "").strip()
        if name not in catalog:
            raise ValueError(f"未注册因子：{name or '空'}")
        direction = item.get("direction") or catalog[name].default_direction
        components.append(
            FactorComponent(
                name=name,
                weight=item.get("weight", 1.0),
                direction=str(direction),
            )
        )
    name = str(payload.get("name") or "自定义组合").strip() or "自定义组合"
    mode = str(payload.get("mode") or ("all" if payload.get("base_strategy") else "score"))
    base = payload.get("base_strategy")
    if base in ("", "none", "null"):
        base = None
    description = str(
        payload.get("description") or "用户自定义因子组合，参数随本次运行快照保存"
    ).strip()
    return ComboSpec(
        id="custom",
        name=name,
        description=description,
        factors=tuple(components),
        mode=mode,
        base_strategy=base,
        confirm_threshold=payload.get("confirm_threshold", 0.55),
        exit_threshold=payload.get("exit_threshold", 0.35),
        stop_loss=payload.get("stop_loss", 0.08),
    )


def builtin_combinations() -> tuple[ComboSpec, ...]:
    """内置组合：原则性规则，不按历史收益挑选参数。"""
    return (
        ComboSpec(
            id="wave_core",
            name="回踩波段确认",
            description=(
                "以现有上升回踩波段策略为主信号，叠加趋势、低波、量能、"
                "CCI 与 RSI 的因果分位确认，适合先看趋势再等回踩。"
            ),
            factors=(
                FactorComponent("factor.trend_strength", 0.30, "higher"),
                FactorComponent("factor.volatility_20", 0.20, "lower"),
                FactorComponent("factor.volume_ratio_5_20", 0.20, "higher"),
                FactorComponent("factor.cci_14", 0.15, "lower"),
                FactorComponent("factor.rsi_14", 0.15, "lower"),
            ),
            mode="all",
            base_strategy="strategy.swing_wave",
            confirm_threshold=0.55,
            exit_threshold=0.35,
            stop_loss=0.08,
        ),
        ComboSpec(
            id="macd_cci",
            name="MACD/CCI 转折",
            description=(
                "基础波段或综合分任一触发。综合分由 MACD 柱、CCI、RSI、"
                "KDJ 的自身历史分位组成，用于捕捉回踩后的转折确认。"
            ),
            factors=(
                FactorComponent("factor.macd_hist_pct", 0.30, "higher"),
                FactorComponent("factor.cci_14", 0.25, "lower"),
                FactorComponent("factor.rsi_14", 0.25, "lower"),
                FactorComponent("factor.kdj_j", 0.20, "lower"),
            ),
            mode="any",
            base_strategy="strategy.swing_wave",
            confirm_threshold=0.60,
            exit_threshold=0.40,
            stop_loss=0.08,
        ),
        ComboSpec(
            id="trend_volume",
            name="趋势量能确认",
            description=(
                "基础上升波段必须同时获得趋势强度、20 日动量、量比和"
                "成交额比的综合确认，过滤缺少量能的弱势反弹。"
            ),
            factors=(
                FactorComponent("factor.trend_strength", 0.35, "higher"),
                FactorComponent("factor.momentum_20", 0.25, "higher"),
                FactorComponent("factor.volume_ratio_5_20", 0.20, "higher"),
                FactorComponent("factor.amount_ratio_5_20", 0.20, "higher"),
            ),
            mode="all",
            base_strategy="strategy.swing_wave",
            confirm_threshold=0.55,
            exit_threshold=0.35,
            stop_loss=0.08,
        ),
        ComboSpec(
            id="pullback_quality",
            name="回踩质量确认",
            description=(
                "在上升回踩基础上观察回撤深度、MA20 距离、低波、量能和"
                "RSI，偏向回踩到均线附近且不过热的形态。"
            ),
            factors=(
                FactorComponent("factor.pullback_depth_20", 0.30, "higher"),
                FactorComponent("factor.ma20_gap", 0.20, "lower"),
                FactorComponent("factor.volatility_20", 0.20, "lower"),
                FactorComponent("factor.volume_ratio_5_20", 0.15, "higher"),
                FactorComponent("factor.rsi_14", 0.15, "lower"),
            ),
            mode="all",
            base_strategy="strategy.swing_wave",
            confirm_threshold=0.55,
            exit_threshold=0.35,
            stop_loss=0.08,
        ),
        ComboSpec(
            id="momentum_score",
            name="动量强度评分",
            description=(
                "不使用基础策略，以 5/20 日动量、趋势强度、量能和低波"
                "构成纯因子评分；综合分上穿确认阈值时关注，跌破退出阈值离场。"
            ),
            factors=(
                FactorComponent("factor.momentum_5", 0.25, "higher"),
                FactorComponent("factor.momentum_20", 0.30, "higher"),
                FactorComponent("factor.trend_strength", 0.15, "higher"),
                FactorComponent("factor.volume_ratio_5_20", 0.15, "higher"),
                FactorComponent("factor.volatility_20", 0.15, "lower"),
            ),
            mode="score",
            base_strategy=None,
            confirm_threshold=0.70,
            exit_threshold=0.40,
            stop_loss=0.08,
        ),
        ComboSpec(
            id="oversold_reversal",
            name="超跌回升评分",
            description=(
                "综合 CCI、RSI、KDJ-J 和 MA20 偏离的低位分位。因子分处于"
                "自身历史低位时得分较高，上穿确认阈值关注，回落后退出。"
            ),
            factors=(
                FactorComponent("factor.cci_14", 0.30, "lower"),
                FactorComponent("factor.rsi_14", 0.30, "lower"),
                FactorComponent("factor.kdj_j", 0.20, "lower"),
                FactorComponent("factor.ma20_gap", 0.20, "lower"),
            ),
            mode="score",
            base_strategy=None,
            confirm_threshold=0.70,
            exit_threshold=0.40,
            stop_loss=0.08,
        ),
    )


def combo_index() -> dict[str, ComboSpec]:
    return {combo.id: combo for combo in builtin_combinations()}


def causal_percentile(
    values: Sequence[float] | np.ndarray,
    *,
    window: int = DEFAULT_NORMALIZATION_WINDOW,
    min_periods: int = DEFAULT_MIN_PERIODS,
    direction: str = "higher",
) -> np.ndarray:
    """在自身过去 window 个有效值内计算因果分位（含当前值）。

    第 t 个结果只使用 [t-window+1, t] 的输入；缺失值不补造。
    """
    if not isinstance(window, int) or window < 1:
        raise ValueError("window 必须是正整数")
    if not isinstance(min_periods, int) or min_periods < 1:
        raise ValueError("min_periods 必须是正整数")
    if direction not in ("higher", "lower"):
        raise ValueError("direction 只能是 higher 或 lower")
    array = np.asarray(values, dtype=np.float64)
    if array.ndim != 1:
        raise ValueError("causal_percentile 只接收一维序列")
    output = np.full(array.shape, np.nan, dtype=np.float64)
    if len(array) == 0:
        return output
    padded = np.concatenate((np.full(window - 1, np.nan), array))
    windows = np.lib.stride_tricks.sliding_window_view(padded, window)
    current = array[:, None]
    finite = np.isfinite(windows)
    count = finite.sum(axis=1)
    less = ((windows < current) & finite).sum(axis=1)
    equal = ((windows == current) & finite).sum(axis=1)
    percentile = np.zeros(len(array), dtype=np.float64)
    np.divide(
        less + 0.5 * equal,
        count,
        out=percentile,
        where=count > 0,
    )
    valid = np.isfinite(array) & (count >= min_periods)
    output[valid] = percentile[valid]
    if direction == "lower":
        output[valid] = 1.0 - output[valid]
    return output


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, np.ndarray):
        return [_json_value(item) for item in value.tolist()]
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer, int)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value) if math.isfinite(float(value)) else None
    return value


def _next_open_index(opens: np.ndarray, start: int, *, after: int = -1) -> int | None:
    begin = max(start, after + 1)
    for index in range(begin, len(opens)):
        value = opens[index]
        if np.isfinite(value) and value > 0:
            return index
    return None


def _raw_price(values: np.ndarray, factors: np.ndarray | None, index: int) -> float | None:
    value = _finite(values[index])
    if value is None:
        return None
    if factors is not None and np.isfinite(factors[index]):
        return value * float(factors[index])
    return value


def _round_trip_stats(
    strategy_output: StrategyOutput,
    series: SeriesInput,
    timestamps: tuple[str, ...],
) -> dict[str, Any]:
    opens = series.channel("open")
    closes = series.channel("close")
    factors = series.channel("factor") if series.has("factor") else None
    orders = sorted(
        (
            order
            for order in strategy_output.orders
            if isinstance(order.meta.get("index"), (int, np.integer))
        ),
        key=lambda order: int(order.meta["index"]),
    )
    trades: list[dict[str, Any]] = []
    open_trade: dict[str, Any] | None = None

    for order in orders:
        signal_index = int(order.meta["index"])
        if order.side == "buy" and open_trade is None:
            execution = _next_open_index(opens, signal_index + 1)
            if execution is None:
                continue
            buy_adjusted = float(opens[execution])
            open_trade = {
                "buy_signal_day": timestamps[signal_index],
                "buy_day": timestamps[execution],
                "buy_index": execution,
                "buy_price": _raw_price(opens, factors, execution),
                "buy_price_adj": buy_adjusted,
                "buy_score": _finite(order.meta.get("composite_score")),
                "buy_reason": order.reason,
            }
        elif order.side == "sell" and open_trade is not None:
            execution = _next_open_index(
                opens,
                signal_index + 1,
                after=int(open_trade["buy_index"]),
            )
            if execution is None:
                continue
            buy_adj = float(open_trade["buy_price_adj"])
            sell_adj = float(opens[execution])
            if buy_adj <= 0 or sell_adj <= 0:
                continue
            net_return = (
                sell_adj * (1.0 - SELL_FEE_RATE)
                / (buy_adj * (1.0 + BUY_FEE_RATE))
                - 1.0
            )
            trades.append(
                {
                    "buy_signal_day": open_trade["buy_signal_day"],
                    "buy_day": open_trade["buy_day"],
                    "buy_price": open_trade["buy_price"],
                    "sell_signal_day": timestamps[signal_index],
                    "sell_day": timestamps[execution],
                    "sell_price": _raw_price(opens, factors, execution),
                    "days": int(execution - int(open_trade["buy_index"])),
                    "net_return": float(net_return),
                    "buy_score": open_trade["buy_score"],
                    "sell_score": _finite(order.meta.get("composite_score")),
                    "buy_reason": open_trade["buy_reason"],
                    "sell_reason": order.reason,
                }
            )
            open_trade = None

    open_result: dict[str, Any] | None = None
    if open_trade is not None:
        last_close = _finite(closes[-1])
        if last_close is not None and last_close > 0:
            buy_adj = float(open_trade["buy_price_adj"])
            open_result = {
                "buy_day": open_trade["buy_day"],
                "buy_price": open_trade["buy_price"],
                "mark_day": timestamps[-1],
                "mark_price": _raw_price(closes, factors, len(closes) - 1),
                "days": int(len(closes) - 1 - int(open_trade["buy_index"])),
                "unrealized_return": float(
                    last_close * (1.0 - SELL_FEE_RATE)
                    / (buy_adj * (1.0 + BUY_FEE_RATE))
                    - 1.0
                ),
                "buy_reason": open_trade["buy_reason"],
            }

    returns = [row["net_return"] for row in trades]
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    for value in returns:
        equity *= 1.0 + value
        peak = max(peak, equity)
        max_drawdown = min(max_drawdown, equity / peak - 1.0)
    total_return = equity - 1.0 if trades else None
    win_rate = (
        sum(value > 0 for value in returns) / len(returns) if returns else None
    )
    average = float(np.mean(returns)) if returns else None
    return {
        "trades": trades,
        "open_trade": open_result,
        "metrics": {
            "closed_trades": len(trades),
            "win_rate": win_rate,
            "avg_net_return": average,
            "total_net_return": total_return,
            "max_drawdown": max_drawdown if trades else None,
            "open_position": open_result is not None,
            "open_return": (
                None if open_result is None else open_result["unrealized_return"]
            ),
        },
        "assumptions": {
            "execution": "信号日收盘形成，下一可交易开盘价成交",
            "t_plus_one": True,
            "buy_fee_rate": BUY_FEE_RATE,
            "sell_fee_rate": SELL_FEE_RATE,
            "fees_note": (
                "按成交额比例估算：买入佣金0.025%+过户费0.001%，"
                "卖出另加印花税0.05%；不含最低5元佣金、滑点和涨跌停无法成交"
            ),
        },
    }


def visible_names(data: MarketData, codes: Sequence[str]) -> dict[str, str]:
    names = {}
    remaining = tuple(codes)
    for reader in (data.quotes, data.fundamentals):
        if not remaining:
            break
        snapshot = reader(remaining, day=data.as_of)
        snapshot.mask
        for code, row in snapshot.meta.get('records', {}).items():
            if row.get('name') and row['name'] != code:
                names[code] = str(row['name'])
        remaining = tuple(code for code in remaining if code not in names)
    return names


def evaluate_combo(
    data: MarketData,
    code: str,
    combo: ComboSpec,
    *,
    bars: int = DEFAULT_BARS,
    registry: ToolRegistry | None = None,
    normalization_window: int = DEFAULT_NORMALIZATION_WINDOW,
    min_periods: int = DEFAULT_MIN_PERIODS,
) -> dict[str, Any]:
    """对指定股票执行一个因子/策略组合，返回可 JSON 序列化结果。"""
    if not isinstance(data, MarketData):
        raise TypeError("evaluate_combo 需要 MarketData")
    if not isinstance(combo, ComboSpec):
        raise TypeError("evaluate_combo 需要 ComboSpec")
    if isinstance(bars, bool) or not isinstance(bars, int) or not MIN_BARS <= bars <= MAX_BARS:
        raise ValueError(f"bars 必须是 {MIN_BARS}..{MAX_BARS} 的整数")
    normalized_code = normalize_stock_code(code)
    registry = registry or default_registry()
    as_of = data.as_of

    block = data.series(
        normalized_code,
        end=as_of,
        seq_len=bars,
        fields=("open", "high", "low", "close", "volume", "amount", "factor"),
        adjust="causal",
    )
    series = SeriesInput.from_block(block, asset=normalized_code)
    closes = series.channel("close")
    if int(np.isfinite(closes).sum()) < MIN_BARS:
        raise ValueError(
            f"{normalized_code} 在本地库中有效日线不足 {MIN_BARS} 根，无法评估该组合"
        )
    timestamps = series.timestamps or tuple(str(index) for index in range(series.length))
    series = SeriesInput(
        values=series.values,
        channels=series.channels,
        timestamps=timestamps,
        mask=series.mask,
        asset=normalized_code,
        meta=series.meta,
    )

    name = visible_names(data, [normalized_code]).get(normalized_code, normalized_code)

    panel = PanelInput.from_series(series)
    catalog = factor_index()
    factor_curves: dict[str, dict[str, Any]] = {}
    composite_numerator = np.zeros(series.length, dtype=np.float64)
    composite_weight = np.zeros(series.length, dtype=np.float64)

    for component in combo.factors:
        try:
            tool = registry.get(component.name)
        except KeyError as error:
            raise ValueError(f"因子工具未注册：{component.name}") from error
        spec = getattr(tool, "spec", None)
        if spec is None or spec.category != "factor":
            raise ValueError(f"{component.name} 不是因子工具")
        output = tool.history(panel)
        if not isinstance(output, FactorOutput) or output.shape != (series.length, 1):
            raise ValueError(f"{component.name} 输出形状异常")
        raw = output.values[:, 0].astype(np.float64, copy=True)
        normalized = causal_percentile(
            raw,
            window=normalization_window,
            min_periods=min_periods,
            direction=component.direction,
        )
        factor_curves[component.name] = {
            "raw": raw,
            "normalized": normalized,
            "output": output,
        }
        valid = np.isfinite(normalized)
        composite_numerator += np.where(valid, normalized * component.weight, 0.0)
        composite_weight += np.where(valid, component.weight, 0.0)

    composite = np.full(series.length, np.nan, dtype=np.float64)
    np.divide(
        composite_numerator,
        composite_weight,
        out=composite,
        where=composite_weight > 0,
    )
    composite_output = FactorOutput(
        values=composite[:, None],
        name=combo.id,
        assets=(normalized_code,),
        timestamps=timestamps,
        diagnostics={
            "combo": combo.id,
            "normalization_window": normalization_window,
            "min_periods": min_periods,
            "causal": True,
        },
        meta={"combo": combo.to_dict(resolved=True)},
    )

    extended_values = np.column_stack((series.values, composite))
    extended_mask = np.column_stack((series.mask, np.isfinite(composite)))
    extended = SeriesInput(
        values=extended_values,
        channels=series.channels + ("composite_score",),
        timestamps=timestamps,
        mask=extended_mask,
        asset=normalized_code,
        meta=series.meta,
    )
    base_strategy = (
        SwingWaveStrategy(SwingConfig())
        if combo.base_strategy == "strategy.swing_wave"
        else None
    )
    composite_strategy = CompositeWaveStrategy(
        CompositeWaveConfig(
            mode=combo.mode,
            confirm_threshold=combo.confirm_threshold,
            exit_threshold=combo.exit_threshold,
            stop_loss=combo.stop_loss,
        ),
        base_strategy=base_strategy,
    )
    strategy_output = registry.invoke(composite_strategy, extended)
    stats = _round_trip_stats(strategy_output, series, timestamps)

    factors: list[dict[str, Any]] = []
    available_weight = 0.0
    for component in combo.factors:
        info: FactorInfo = catalog[component.name]
        curve = factor_curves[component.name]
        raw_latest = _finite(curve["raw"][-1])
        score_latest = _finite(curve["normalized"][-1])
        contribution = (
            None
            if score_latest is None
            else float(score_latest * component.weight)
        )
        if score_latest is not None:
            available_weight += component.weight
        factors.append(
            {
                "name": component.name,
                "label": info.label,
                "description": info.description,
                "direction": component.direction,
                "direction_label": DIRECTION_LABELS[component.direction],
                "value_type": info.value_type,
                "weight": component.weight,
                "raw": raw_latest,
                "score": score_latest,
                "contribution": contribution,
                "available": score_latest is not None,
            }
        )

    raw_closes = closes.copy()
    factors_channel = series.channel("factor") if series.has("factor") else None
    if factors_channel is not None:
        raw_closes = raw_closes * factors_channel
    latest_close = _finite(raw_closes[-1])
    previous_close = _finite(raw_closes[-2]) if len(raw_closes) > 1 else None
    daily_change = (
        latest_close / previous_close - 1.0
        if latest_close is not None and previous_close not in (None, 0)
        else None
    )
    latest_score = _finite(composite[-1])
    latest_signal = int(strategy_output.signals[-1])
    indexed_orders = [
        order
        for order in strategy_output.orders
        if isinstance(order.meta.get("index"), (int, np.integer))
    ]
    last_order = indexed_orders[-1] if indexed_orders else None
    last_buy = next(
        (
            order
            for order in reversed(indexed_orders)
            if order.side == "buy"
        ),
        None,
    )

    if latest_score is None:
        action = {
            "side": "wait",
            "label": "因子预热中",
            "reason": (
                f"需要至少 {min_periods} 个有效因子观测形成因果分位，"
                "当前历史不足，未生成信号。"
            ),
            "score": None,
            "manual_only": True,
            "research_only": True,
        }
    elif last_order is not None and last_order.day == timestamps[-1]:
        action = {
            "side": last_order.side,
            "label": "组合买入信号" if last_order.side == "buy" else "组合卖出信号",
            "reason": last_order.reason,
            "score": latest_score,
            "manual_only": True,
            "research_only": True,
        }
    elif latest_signal == 1:
        last_buy_text = (
            f"；最后买入 {last_buy.day}（{last_buy.reason}）"
            if last_buy is not None and last_buy.day
            else ""
        )
        action = {
            "side": "hold",
            "label": "组合持有观察",
            "reason": (
                f"当前处于组合持有状态，综合分 {latest_score:.2f}"
                f"{last_buy_text}。卖出阈值 {combo.exit_threshold:.2f}，"
                "遇基础策略退出、综合分跌破或固定止损时离场。"
            ),
            "score": latest_score,
            "manual_only": True,
            "research_only": True,
        }
    elif last_order is not None and last_order.side == "sell":
        action = {
            "side": "wait",
            "label": "已退出，等待下一次",
            "reason": (
                f"最后卖出 {last_order.day}：{last_order.reason}。"
                f"当前综合分 {latest_score:.2f}。"
            ),
            "score": latest_score,
            "manual_only": True,
            "research_only": True,
        }
    else:
        base_last = strategy_output.diagnostics.get("base_last_signal")
        if combo.mode == "score":
            detail = (
                f"综合分 {latest_score:.2f}，等待上穿确认阈值 "
                f"{combo.confirm_threshold:.2f}"
            )
        elif base_last == 0:
            detail = (
                f"基础上升回踩策略尚未触发，综合分 {latest_score:.2f}；"
                f"确认阈值 {combo.confirm_threshold:.2f}"
            )
        else:
            detail = (
                f"基础策略处于上升段，综合分 {latest_score:.2f} 尚未上穿 "
                f"{combo.confirm_threshold:.2f}"
            )
        action = {
            "side": "wait",
            "label": "暂未触发",
            "reason": detail + "。",
            "score": latest_score,
            "manual_only": True,
            "research_only": True,
        }

    action.update(
        {
            "confirm_threshold": combo.confirm_threshold,
            "exit_threshold": combo.exit_threshold,
            "stop_loss": combo.stop_loss,
            "last_signal": latest_signal,
            "base_last_signal": strategy_output.diagnostics.get("base_last_signal"),
            "available_weight": available_weight,
        }
    )

    window_start = max(0, len(timestamps) - 100)
    chart_points = []
    for index in range(window_start, len(timestamps)):
        chart_points.append(
            {
                "day": timestamps[index],
                "close": _finite(raw_closes[index]),
                "close_adj": _finite(closes[index]),
                "score": _finite(composite[index]),
                "signal": int(strategy_output.signals[index]),
            }
        )
    recent_orders = []
    for order in indexed_orders[-12:]:
        index = int(order.meta["index"])
        recent_orders.append(
            {
                "day": order.day,
                "side": order.side,
                "price": _finite(order.price),
                "score": _finite(composite[index]),
                "reason": order.reason,
                "trigger": dict(order.meta.get("trigger", {})),
            }
        )

    combo_public = combo.to_dict(resolved=True)
    result = {
        "as_of": timestamps[-1],
        "code": normalized_code,
        "name": name,
        "bars": series.length,
        "start": timestamps[0],
        "market": {
            "close": latest_close,
            "previous_close": previous_close,
            "change": daily_change,
            "price_unit": "yuan",
        },
        "combo": combo_public,
        "action": action,
        "factors": factors,
        "metrics": stats["metrics"],
        "trades": stats["trades"],
        "open_trade": stats["open_trade"],
        "assumptions": stats["assumptions"],
        "orders": recent_orders,
        "series": chart_points,
        "diagnostics": {
            "name": "strategy.composite_wave",
            "mode": combo.mode,
            "base_orders": strategy_output.diagnostics.get("base_orders"),
            "combined_orders": len(strategy_output.orders),
            "buys": strategy_output.diagnostics.get("buys"),
            "sells": strategy_output.diagnostics.get("sells"),
            "normalization_window": normalization_window,
            "min_periods": min_periods,
            "causal": True,
            "execution": "manual_only",
            "factor_output_name": composite_output.name,
        },
        "notes": [
            "因子分位只使用当前及之前窗口；先有信号，次日才按可交易开盘价模拟。",
            "组合回测按比例估算费用，不含最低 5 元佣金、滑点和涨跌停无法成交。",
            "胜率、累计收益和最大回撤按已平仓交易复利计算；未平仓盈亏单独列示。",
            "组合结果只写入研究历史，不修改全局策略和跟踪计划。",
        ],
    }
    return _json_value(result)


def catalog_payload() -> dict[str, Any]:
    """静态目录部分：因子、组合和模式说明。"""
    return {
        "factors": [info.to_dict() for info in factor_index().values()],
        "combos": [combo.to_dict(resolved=True) for combo in builtin_combinations()],
        "modes": [
            {"id": key, "label": label} for key, label in MODE_LABELS.items()
        ],
        "directions": [
            {"id": key, "label": label} for key, label in DIRECTION_LABELS.items()
        ],
        "base_strategies": [
            {
                "id": "strategy.swing_wave",
                "label": "上升回踩波段",
                "description": "现有 SwingWaveStrategy：上升趋势回踩确认买入，破位/超买退出",
            },
            {
                "id": "",
                "label": "不使用基础策略",
                "description": "仅按综合因子分的阈值穿越和固定止损产生信号",
            },
        ],
        "limits": {
            "default_bars": DEFAULT_BARS,
            "min_bars": MIN_BARS,
            "max_bars": MAX_BARS,
            "normalization_window": DEFAULT_NORMALIZATION_WINDOW,
            "min_periods": DEFAULT_MIN_PERIODS,
        },
    }


__all__ = [
    "BUY_FEE_RATE",
    "ComboSpec",
    "DEFAULT_BARS",
    "DIRECTION_LABELS",
    "FactorComponent",
    "MAX_BARS",
    "MIN_BARS",
    "MODE_LABELS",
    "SELL_FEE_RATE",
    "builtin_combinations",
    "catalog_payload",
    "causal_percentile",
    "combo_index",
    "evaluate_combo",
    "normalize_stock_code",
    "parse_combo",
]
