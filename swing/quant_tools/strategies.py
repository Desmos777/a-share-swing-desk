"""策略工具：算法形式，按时间步维护状态并输出信号 + 交易意图。

策略工具不接触券商、不读写账本，也不自动下单。输入是单标的或因子输出，
输出只描述目标信号和供人工执行的意图。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from .contracts import (
    FactorOutput,
    OrderIntent,
    PortfolioOutput,
    SeriesInput,
    StrategyOutput,
    ToolSpec,
)
from .indicators import atr_array, cci_array, ema_array, kdj_arrays, rsi_array, sma_array


@dataclass(frozen=True)
class SwingConfig:
    """A 股上升趋势回踩波段规则参数。"""

    min_history: int = 60
    lot_size: int = 100
    initial_position: int = 0
    pullback_min: float = 0.03
    pullback_max: float = 0.10
    cci_buy_max: float = 0.0
    cci_sell_min: float = 100.0
    cci_extreme: float = 200.0
    rsi_overheated: float = 75.0
    stop_atr: float = 1.5
    stop_factor: float = 0.985

    def __post_init__(self) -> None:
        if self.min_history < 40:
            raise ValueError("min_history 至少为 40，才能计算 MA40 与 20 日波段")
        if self.initial_position not in (0, 1):
            raise ValueError("initial_position 只能是 0 或 1（A 股不做空）")
        if not isinstance(self.lot_size, int) or self.lot_size <= 0:
            raise ValueError("lot_size 必须是正整数")
        if not 0 <= self.pullback_min < self.pullback_max <= 1:
            raise ValueError("回撤区间必须满足 0 <= pullback_min < pullback_max <= 1")


class SwingWaveStrategy:
    """上升波段回踩买入、MACD 上扬 / CCI 超买或破位时退出。

    信号序列取目标仓位方向（0/1），orders 只记录仓位变化的那一天。
    所有指标只使用当根 K 线及之前的数据。
    """

    spec = ToolSpec(
        "strategy.swing_wave",
        "strategy",
        "algorithm",
        "series",
        "signals_orders",
        "(T,C)",
        "signals[T]+orders[]",
        version="1.0",
        min_seq_len=60,
        channels=("high", "low", "close"),
        description=(
            "上升趋势回踩确认买入；MACD柱下扬 + CCI低位确认，"
            "MACD柱上扬 + CCI超买或跌破止损/支撑时退出"
        ),
    )

    def __init__(self, config: SwingConfig | None = None):
        self.config = config or SwingConfig()

    def run(self, series: SeriesInput) -> StrategyOutput:
        if not isinstance(series, SeriesInput):
            raise TypeError("strategy.swing_wave 需要 SeriesInput")
        series.require_channels("high", "low", "close")
        config = self.config
        if series.length < config.min_history:
            raise ValueError(
                f"策略至少需要 {config.min_history} 根 K 线，当前 {series.length}"
            )

        closes = series.channel("close")
        highs = series.channel("high")
        lows = series.channel("low")
        factor = series.channel("factor") if series.has("factor") else None
        ma10 = sma_array(closes, 10)
        ma20 = sma_array(closes, 20)
        ma40 = sma_array(closes, 40)
        cci = cci_array(highs, lows, closes, 14)
        dif = ema_array(closes, 12) - ema_array(closes, 26)
        dea = ema_array(dif, 9)
        hist = 2.0 * (dif - dea)
        atr = atr_array(highs, lows, closes, 14)
        rsi = rsi_array(closes, 14)
        _, _, kdj_j = kdj_arrays(highs, lows, closes, 9)

        ma20_prior = np.full(series.length, np.nan, dtype=np.float64)
        if series.length > 5:
            ma20_prior[5:] = ma20[:-5]

        signals = np.full(series.length, config.initial_position, dtype=np.int8)
        state = config.initial_position
        orders: list[OrderIntent] = []
        reasons: dict[int, str] = {}
        asset = series.asset or "series"
        start = config.min_history - 1
        if start >= series.length:
            raise ValueError("策略没有足够的有效 bar 用于计算")

        for index in range(start, series.length):
            close = float(closes[index])
            previous_close = float(closes[index - 1])
            order_price = (
                close * float(factor[index])
                if factor is not None and np.isfinite(factor[index])
                else close
            )
            if not np.isfinite(close) or not np.isfinite(previous_close):
                signals[index] = state
                continue
            values = (
                close,
                ma10[index],
                ma20[index],
                ma40[index],
                ma20_prior[index],
                cci[index],
                hist[index],
                hist[index - 1],
                atr[index],
            )
            if not np.isfinite(values).all():
                signals[index] = state
                continue

            uptrend = bool(
                ma10[index] > ma20[index] > ma40[index]
                and ma20[index] > ma20_prior[index]
                and close > ma20[index]
            )

            peak_window = highs[index - 20 : index]
            peak = float(np.max(peak_window)) if np.isfinite(peak_window).all() else np.nan
            depth = np.nan
            pullback_zone = False
            touched = False
            fading = False
            if np.isfinite(peak) and peak > 0:
                peak_candidates = np.flatnonzero(peak_window == peak)
                peak_position = int(peak_candidates[-1])
                peak_offset = index - 20 + peak_position
                after_peak = lows[peak_offset + 1 : index + 1]
                if len(after_peak) and np.isfinite(after_peak).all():
                    depth = 1.0 - float(after_peak.min()) / peak
                touch_start = max(index - 2, peak_offset + 1)
                for probe in range(touch_start, index + 1):
                    if probe < 9:
                        continue
                    mean10 = float(closes[probe - 9 : probe + 1].mean())
                    if np.isfinite(lows[probe]) and lows[probe] <= mean10:
                        touched = True
                        break
                recent_high = float(np.max(highs[index - 2 : index + 1]))
                fading = bool(
                    recent_high >= peak * 0.99
                    and close <= recent_high * 0.98
                    and close < previous_close
                )
                pullback_zone = bool(
                    config.pullback_min <= depth <= config.pullback_max and touched
                )

            macd_up = bool(hist[index] > hist[index - 1])
            macd_down = bool(hist[index] < hist[index - 1])
            cci_low = bool(cci[index] <= config.cci_buy_max)
            cci_overbought = bool(cci[index] >= config.cci_sell_min)
            cci_extreme = bool(cci[index] >= config.cci_extreme)

            ma20_index_prior = (
                float(closes[index - 20 : index].mean()) if index >= 20 else np.nan
            )
            low10_prior = (
                float(lows[index - 10 : index].min()) if index >= 10 else np.nan
            )
            atr_prior = atr[index - 1]
            trailing_stop = (
                min(low10_prior, ma20_index_prior - config.stop_atr * atr_prior)
                * config.stop_factor
            )
            low10 = float(lows[index - 9 : index + 1].min())
            next_stop = min(low10, ma20[index] - config.stop_atr * atr[index])
            next_stop = min(next_stop * config.stop_factor, close * 0.995)
            stop_hit = bool(np.isfinite(trailing_stop) and close < trailing_stop)
            breakdown = bool(close < ma20[index] or ma10[index] <= ma20[index] or fading)
            broken = stop_hit or breakdown

            confirm = close > previous_close
            pullback_confirm = bool(
                uptrend
                and pullback_zone
                and ma10[index] <= close <= ma10[index] * 1.02
                and close <= peak * 0.98
                and confirm
            )
            rsi_ok = not (np.isfinite(rsi[index]) and rsi[index] >= config.rsi_overheated)
            buy_signal = bool(
                pullback_confirm and macd_down and cci_low and rsi_ok and not broken
            )
            sell_signal = bool(
                broken
                or (
                    macd_up
                    and ((uptrend and cci_overbought) or cci_extreme)
                )
            )

            if state == 0 and buy_signal:
                state = 1
                reason = (
                    f"上升趋势回踩确认；MACD柱下扬；CCI={cci[index]:.1f}"
                )
                reasons[index] = reason
                orders.append(
                    OrderIntent(
                        id=f"{asset}-{index:04d}-buy",
                        asset=asset,
                        side="buy",
                        qty=config.lot_size,
                        price=order_price,
                        day=series.timestamps[index] if series.timestamps else None,
                        reason=reason,
                        meta={
                            "index": index,
                            "cci": float(cci[index]),
                            "macd_hist": float(hist[index]),
                            "pullback_depth": float(depth),
                            "stop": float(
                                next_stop * factor[index]
                                if factor is not None and np.isfinite(factor[index])
                                else next_stop
                            ),
                        },
                    )
                )
            elif state == 1 and sell_signal:
                state = 0
                if stop_hit:
                    reason = f"跌破止损位 {trailing_stop:.3f}"
                elif breakdown:
                    reason = "跌破 MA20 或均线多头破坏"
                elif macd_up and cci_overbought:
                    reason = (
                        f"MACD柱上扬；CCI超买={cci[index]:.1f}"
                    )
                else:
                    reason = f"MACD柱上扬；CCI过热={cci[index]:.1f}"
                reasons[index] = reason
                orders.append(
                    OrderIntent(
                        id=f"{asset}-{index:04d}-sell",
                        asset=asset,
                        side="sell",
                        qty=config.lot_size,
                        price=order_price,
                        day=series.timestamps[index] if series.timestamps else None,
                        reason=reason,
                        meta={
                            "index": index,
                            "cci": float(cci[index]),
                            "macd_hist": float(hist[index]),
                            "stop_hit": stop_hit,
                            "breakdown": breakdown,
                        },
                    )
                )
            signals[index] = state

        return StrategyOutput(
            signals=signals,
            orders=tuple(orders),
            timestamps=series.timestamps,
            positions=signals.copy(),
            diagnostics={
                "name": self.spec.name,
                "orders": len(orders),
                "buys": sum(order.side == "buy" for order in orders),
                "sells": sum(order.side == "sell" for order in orders),
                "reasons": reasons,
                "last_cci": float(cci[-1]) if np.isfinite(cci[-1]) else None,
                "last_rsi": float(rsi[-1]) if np.isfinite(rsi[-1]) else None,
                "last_kdj_j": float(kdj_j[-1]) if np.isfinite(kdj_j[-1]) else None,
                "price_space": "raw" if factor is not None else "provided",
                "input_adjust": series.meta.get("adjust", "provided"),
                "order_price_unit": series.meta.get("price_unit", "input"),
                "execution": "manual_only",
            },
        )

    __call__ = run


@dataclass(frozen=True)
class CompositeWaveConfig:
    """组合策略配置：基础策略与综合因子分的确认关系。"""

    mode: str = "all"
    confirm_threshold: float = 0.55
    exit_threshold: float = 0.35
    stop_loss: float = 0.08
    min_history: int = 40
    lot_size: int = 100
    initial_position: int = 0

    def __post_init__(self) -> None:
        if self.mode not in ("all", "any", "score"):
            raise ValueError("mode 只能是 all、any 或 score")
        if not 0.0 <= self.exit_threshold < self.confirm_threshold <= 1.0:
            raise ValueError("阈值必须满足 0 <= exit_threshold < confirm_threshold <= 1")
        if not 0.0 <= self.stop_loss < 0.5:
            raise ValueError("stop_loss 必须在 [0, 0.5) 内")
        if not isinstance(self.min_history, int) or self.min_history < 2:
            raise ValueError("min_history 必须是至少为 2 的整数")
        if not isinstance(self.lot_size, int) or self.lot_size <= 0:
            raise ValueError("lot_size 必须是正整数")
        if self.initial_position not in (0, 1):
            raise ValueError("initial_position 只能是 0 或 1（A 股不做空）")


class CompositeWaveStrategy:
    """把基础波段策略与综合因子分组合成可解释信号。

    ``all``：基础策略处于上升段且综合分确认，或综合分在基础上升段内上穿确认阈值；
    ``any``：基础策略新买入或综合分上穿确认阈值，任一触发即可；
    ``score``：不使用基础策略，仅按综合分阈值穿越和固定止损。
    所有卖出条件均允许独立触发，避免确认失败时无法退出。
    """

    spec = ToolSpec(
        "strategy.composite_wave",
        "strategy",
        "algorithm",
        "series",
        "signals_orders",
        "(T,C)",
        "signals[T]+orders[]",
        version="1.0",
        min_seq_len=40,
        channels=("high", "low", "close", "composite_score"),
        description=(
            "基础上升回踩策略与综合因子分按 AND/OR 或纯因子阈值组合，"
            "统一止损退出，只输出人工研究信号"
        ),
    )

    def __init__(
        self,
        config: CompositeWaveConfig | None = None,
        base_strategy: SwingWaveStrategy | None = None,
    ):
        self.config = config or CompositeWaveConfig()
        if base_strategy is not None and not isinstance(base_strategy, SwingWaveStrategy):
            raise TypeError("base_strategy 必须是 SwingWaveStrategy")
        if self.config.mode == "score":
            if base_strategy is not None:
                raise ValueError("score 模式不能同时指定基础策略")
            self.base_strategy = None
        else:
            self.base_strategy = base_strategy or SwingWaveStrategy()

    def run(self, series: SeriesInput) -> StrategyOutput:
        if not isinstance(series, SeriesInput):
            raise TypeError("strategy.composite_wave 需要 SeriesInput")
        series.require_channels("high", "low", "close", "composite_score")
        config = self.config
        length = series.length
        factor = series.channel("factor") if series.has("factor") else None
        closes = series.channel("close")
        scores = series.channel("composite_score")
        asset = series.asset or "series"

        base_output: StrategyOutput | None = None
        base_signals = np.zeros(length, dtype=np.int8)
        base_orders: dict[int, OrderIntent] = {}
        if config.mode != "score":
            assert self.base_strategy is not None
            base_output = self.base_strategy.run(series)
            base_signals = base_output.signals
            for order in base_output.orders:
                index = order.meta.get("index")
                if isinstance(index, (int, np.integer)):
                    base_orders[int(index)] = order
            minimum = max(config.min_history, self.base_strategy.config.min_history)
        else:
            minimum = config.min_history
        if length < minimum:
            raise ValueError(f"组合策略至少需要 {minimum} 根 K 线，当前 {length}")

        signals = np.full(length, config.initial_position, dtype=np.int8)
        state = config.initial_position
        entry_price: float | None = None
        entry_blocked = config.initial_position == 1
        orders: list[OrderIntent] = []
        reasons: dict[int, str] = {}
        start = minimum - 1

        def raw_price(adjusted: float, index: int) -> float:
            if factor is None or not np.isfinite(factor[index]):
                return float(adjusted)
            return float(adjusted * factor[index])

        for index in range(start, length):
            close = float(closes[index])
            if not np.isfinite(close):
                signals[index] = state
                continue

            score_value = float(scores[index])
            score_finite = bool(np.isfinite(score_value))
            score_ok = bool(score_finite and score_value >= config.confirm_threshold)
            score_exit = bool(score_finite and score_value <= config.exit_threshold)
            previous_score = float(scores[index - 1]) if index > 0 else np.nan
            previous_ok = bool(
                np.isfinite(previous_score)
                and previous_score >= config.confirm_threshold
            )
            score_cross = bool(
                score_finite
                and np.isfinite(previous_score)
                and score_ok
                and not previous_ok
            )

            base_up = False
            base_buy = False
            base_sell = False
            if base_output is not None and index > 0:
                current_base = int(base_signals[index])
                previous_base = int(base_signals[index - 1])
                base_up = current_base == 1
                base_buy = current_base == 1 and previous_base == 0
                base_sell = current_base == 0 and previous_base == 1

            stop_hit = bool(
                state == 1
                and entry_price is not None
                and config.stop_loss > 0.0
                and close <= entry_price * (1.0 - config.stop_loss)
            )

            if state == 0:
                if score_finite and score_value < config.confirm_threshold:
                    entry_blocked = False
                if base_output is not None and not base_up:
                    entry_blocked = False

            if config.mode == "score":
                buy_signal = bool(state == 0 and score_cross)
                sell_signal = bool(
                    state == 1 and (score_exit or stop_hit)
                )
            elif config.mode == "all":
                buy_signal = bool(
                    state == 0
                    and base_up
                    and score_ok
                    and not entry_blocked
                )
                sell_signal = bool(
                    state == 1 and (base_sell or score_exit or stop_hit)
                )
            else:
                buy_signal = bool(state == 0 and (base_buy or score_cross))
                sell_signal = bool(
                    state == 1 and (base_sell or score_exit or stop_hit)
                )

            if buy_signal:
                if config.mode == "score":
                    reason = (
                        f"综合分 {score_value:.2f} 上穿确认阈值 "
                        f"{config.confirm_threshold:.2f}"
                    )
                elif config.mode == "all":
                    reason = (
                        f"基础波段处于上升结构，综合分 {score_value:.2f} "
                        f"≥ {config.confirm_threshold:.2f}"
                    )
                else:
                    parts: list[str] = []
                    if base_buy:
                        parts.append("基础波段触发买入")
                    if score_cross:
                        parts.append(
                            f"综合分 {score_value:.2f} 上穿 "
                            f"{config.confirm_threshold:.2f}"
                        )
                    reason = "；".join(parts) or "组合买入条件成立"
                state = 1
                entry_blocked = False
                entry_price = close
                stop_adjusted = close * (1.0 - config.stop_loss)
                stop_raw = raw_price(stop_adjusted, index)
                price = raw_price(close, index)
                reasons[index] = reason
                orders.append(
                    OrderIntent(
                        id=f"{asset}-{index:04d}-combo-buy",
                        asset=asset,
                        side="buy",
                        qty=config.lot_size,
                        price=price,
                        day=series.timestamps[index] if series.timestamps else None,
                        reason=reason,
                        meta={
                            "index": index,
                            "composite_score": score_value if score_finite else None,
                            "score_ok": score_ok,
                            "trigger": {
                                "base_buy": base_buy,
                                "score_cross": score_cross,
                            },
                            "stop": stop_raw,
                            "stop_loss_pct": config.stop_loss,
                        },
                    )
                )
            elif sell_signal:
                state = 0
                if stop_hit:
                    assert entry_price is not None
                    reason = (
                        f"跌破组合止损位 "
                        f"{raw_price(entry_price * (1.0 - config.stop_loss), index):.3f}"
                    )
                elif base_sell and score_exit:
                    reason = (
                        f"基础波段退出且综合分 {score_value:.2f} "
                        f"≤ {config.exit_threshold:.2f}"
                    )
                elif base_sell:
                    base_order = base_orders.get(index)
                    reason = (
                        f"基础波段退出：{base_order.reason}"
                        if base_order is not None
                        else "基础波段转为空仓"
                    )
                else:
                    reason = (
                        f"综合分 {score_value:.2f} ≤ 退出阈值 "
                        f"{config.exit_threshold:.2f}"
                    )
                entry_price = None
                entry_blocked = True
                price = raw_price(close, index)
                reasons[index] = reason
                orders.append(
                    OrderIntent(
                        id=f"{asset}-{index:04d}-combo-sell",
                        asset=asset,
                        side="sell",
                        qty=config.lot_size,
                        price=price,
                        day=series.timestamps[index] if series.timestamps else None,
                        reason=reason,
                        meta={
                            "index": index,
                            "composite_score": score_value if score_finite else None,
                            "trigger": {
                                "base_sell": base_sell,
                                "score_exit": score_exit,
                                "stop_hit": stop_hit,
                            },
                        },
                    )
                )
            signals[index] = state

        last_score = float(scores[-1]) if np.isfinite(scores[-1]) else None
        return StrategyOutput(
            signals=signals,
            orders=tuple(orders),
            timestamps=series.timestamps,
            positions=signals.copy(),
            diagnostics={
                "name": self.spec.name,
                "mode": config.mode,
                "confirm_threshold": config.confirm_threshold,
                "exit_threshold": config.exit_threshold,
                "stop_loss_pct": config.stop_loss,
                "orders": len(orders),
                "buys": sum(order.side == "buy" for order in orders),
                "sells": sum(order.side == "sell" for order in orders),
                "base_orders": len(base_output.orders) if base_output is not None else 0,
                "base_last_signal": int(base_signals[-1]) if base_output is not None else None,
                "last_score": last_score,
                "last_score_ok": bool(
                    last_score is not None and last_score >= config.confirm_threshold
                ),
                "reasons": reasons,
                "price_space": "raw" if factor is not None else "provided",
                "input_adjust": series.meta.get("adjust", "provided"),
                "order_price_unit": series.meta.get("price_unit", "input"),
                "execution": "manual_only",
            },
        )

    __call__ = run


class TopKEqualWeightStrategy:
    """由因子截面/因子历史生成前 K 等权组合权重。"""

    spec = ToolSpec(
        "strategy.topk_equal_weight",
        "portfolio",
        "algorithm",
        "factor_output",
        "weights",
        "(A,) | (T,A)",
        "(A,) | (T,A)",
        version="1.0",
        description="按因子分数取前 K 名等权；每期总权重=1，不做空",
    )

    def run(
        self,
        factor: FactorOutput,
        *,
        k: int = 5,
        eligible: np.ndarray | None = None,
        min_score: float | None = None,
    ) -> PortfolioOutput:
        if not isinstance(factor, FactorOutput):
            raise TypeError("strategy.topk_equal_weight 需要 FactorOutput")
        if not isinstance(k, int) or k < 1:
            raise ValueError("k 必须是正整数")
        if factor.history:
            matrix = factor.values
        else:
            matrix = factor.values[None, :]
        allow = np.isfinite(matrix)
        if eligible is not None:
            mask = np.asarray(eligible, dtype=bool)
            if mask.shape == (len(factor.assets),):
                mask = np.broadcast_to(mask[None, :], matrix.shape)
            elif mask.shape != matrix.shape:
                raise ValueError(f"eligible 形状应为 {(matrix.shape)} 或 {(matrix.shape[1],)}")
            allow &= mask
        if min_score is not None:
            allow &= matrix >= float(min_score)
        chosen_rows: list[np.ndarray] = []
        chosen_indices: list[int] = []
        skipped = 0
        for row_index in range(matrix.shape[0]):
            candidates = np.flatnonzero(allow[row_index])
            if len(candidates) == 0:
                if factor.history:
                    skipped += 1
                    continue
                day = (
                    factor.timestamps[row_index]
                    if factor.timestamps is not None and len(factor.timestamps) > row_index
                    else row_index
                )
                raise ValueError(f"第 {day} 期没有可分配权重的标的")
            ordered = sorted(
                candidates.tolist(),
                key=lambda index: (-matrix[row_index, index], index),
            )
            chosen = ordered[:k]
            row_weights = np.zeros(matrix.shape[1], dtype=np.float64)
            row_weights[chosen] = 1.0 / len(chosen)
            chosen_rows.append(row_weights)
            chosen_indices.append(row_index)
        if not chosen_rows:
            window = "历史区间" if factor.history else "当前截面"
            raise ValueError(f"{window}内没有任何可分配权重的标的")
        if factor.history:
            output_weights = np.vstack(chosen_rows)
            output_timestamps = (
                None
                if factor.timestamps is None
                else tuple(factor.timestamps[index] for index in chosen_indices)
            )
        else:
            output_weights = chosen_rows[0]
            output_timestamps = factor.timestamps
        return PortfolioOutput(
            weights=output_weights,
            assets=factor.assets,
            timestamps=output_timestamps,
            diagnostics={
                "factor": factor.name,
                "k": k,
                "equal_weight": True,
                "periods": len(chosen_rows),
                "skipped_periods": skipped,
            },
        )

    __call__ = run


def builtin_strategy_tools() -> tuple[Any, ...]:
    return (SwingWaveStrategy(), TopKEqualWeightStrategy())


__all__ = [
    "CompositeWaveConfig",
    "CompositeWaveStrategy",
    "SwingConfig",
    "SwingWaveStrategy",
    "TopKEqualWeightStrategy",
    "builtin_strategy_tools",
]
