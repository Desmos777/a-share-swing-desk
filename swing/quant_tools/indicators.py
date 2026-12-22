"""技术指标工具：纯函数、固定窗口、单标的输入。

输入统一为 :class:`SeriesInput` (T,C)，输出按文档为一条序列 ``[T]`` 或
多条曲线 ``[K,T]``。公式与现有 ``swing/indicators.py`` 保持一致，但不再依赖
SQLite 行对象，可直接接收数据层转换出的 NumPy 序列。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

import numpy as np

from .contracts import SeriesInput, SeriesOutput, ToolSpec


def _require(series: SeriesInput, *channels: str, minimum: int = 1) -> None:
    if series.length < minimum:
        raise ValueError(f"序列长度 {series.length} 小于最小要求 {minimum}")
    series.require_channels(*channels)


def ema_array(values: np.ndarray, period: int) -> np.ndarray:
    if not isinstance(period, int) or period < 1:
        raise ValueError("period 必须是正整数")
    values = np.asarray(values, dtype=np.float64)
    if values.ndim != 1 or len(values) == 0:
        raise ValueError("ema 需要非空一维序列")
    alpha = 2.0 / (period + 1.0)
    output = np.empty(len(values), dtype=np.float64)
    output[0] = values[0]
    for index in range(1, len(values)):
        if np.isfinite(output[index - 1]):
            output[index] = alpha * values[index] + (1.0 - alpha) * output[index - 1]
        else:
            output[index] = values[index]
    return output


def sma_array(values: np.ndarray, period: int) -> np.ndarray:
    if not isinstance(period, int) or period < 1:
        raise ValueError("period 必须是正整数")
    values = np.asarray(values, dtype=np.float64)
    output = np.full(values.shape, np.nan, dtype=np.float64)
    if len(values) < period:
        return output
    sums = np.convolve(values, np.ones(period, dtype=np.float64), mode="valid")
    output[period - 1 :] = sums / period
    return output


def macd_arrays(
    closes: np.ndarray,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    closes = np.asarray(closes, dtype=np.float64)
    dif = ema_array(closes, fast) - ema_array(closes, slow)
    dea = ema_array(dif, signal)
    hist = 2.0 * (dif - dea)
    return dif, dea, hist


def cci_array(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 14,
) -> np.ndarray:
    highs = np.asarray(highs, dtype=np.float64)
    lows = np.asarray(lows, dtype=np.float64)
    closes = np.asarray(closes, dtype=np.float64)
    typical = (highs + lows + closes) / 3.0
    output = np.full(len(typical), np.nan, dtype=np.float64)
    for index in range(period - 1, len(typical)):
        window = typical[index - period + 1 : index + 1]
        average = float(window.mean())
        deviation = float(np.abs(window - average).mean())
        output[index] = (
            (typical[index] - average) / (0.015 * deviation) if deviation else 0.0
        )
    return output


def rsi_array(closes: np.ndarray, period: int = 14) -> np.ndarray:
    closes = np.asarray(closes, dtype=np.float64)
    output = np.full(len(closes), np.nan, dtype=np.float64)
    gain = 0.0
    loss = 0.0
    valid = 0
    for index in range(1, len(closes)):
        delta = closes[index] - closes[index - 1]
        if not np.isfinite(delta):
            valid = 0
            gain = loss = 0.0
            continue
        valid += 1
        if valid <= period:
            gain += max(delta, 0.0) / period
            loss += max(-delta, 0.0) / period
        else:
            gain = ((period - 1) * gain + max(delta, 0.0)) / period
            loss = ((period - 1) * loss + max(-delta, 0.0)) / period
        if valid >= period:
            output[index] = 100.0 * gain / (gain + loss) if gain + loss else 50.0
    return output


def kdj_arrays(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 9,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    highs = np.asarray(highs, dtype=np.float64)
    lows = np.asarray(lows, dtype=np.float64)
    closes = np.asarray(closes, dtype=np.float64)
    k_out = np.full(len(closes), np.nan, dtype=np.float64)
    d_out = np.full(len(closes), np.nan, dtype=np.float64)
    j_out = np.full(len(closes), np.nan, dtype=np.float64)
    fast = 50.0
    slow = 50.0
    for index in range(period - 1, len(closes)):
        high = float(highs[index - period + 1 : index + 1].max())
        low = float(lows[index - period + 1 : index + 1].min())
        if not np.isfinite(high) or not np.isfinite(low) or not np.isfinite(closes[index]):
            fast = slow = 50.0
            continue
        rsv = 100.0 * (closes[index] - low) / (high - low) if high > low else 50.0
        fast = (2.0 * fast + rsv) / 3.0
        slow = (2.0 * slow + fast) / 3.0
        k_out[index] = fast
        d_out[index] = slow
        j_out[index] = 3.0 * fast - 2.0 * slow
    return k_out, d_out, j_out


def atr_array(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 14,
) -> np.ndarray:
    highs = np.asarray(highs, dtype=np.float64)
    lows = np.asarray(lows, dtype=np.float64)
    closes = np.asarray(closes, dtype=np.float64)
    output = np.full(len(closes), np.nan, dtype=np.float64)
    if len(closes) == 0:
        return output
    ranges = np.empty(len(closes), dtype=np.float64)
    ranges[0] = highs[0] - lows[0]
    for index in range(1, len(closes)):
        ranges[index] = max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1]),
        )
    if len(closes) < period:
        return output
    output[period - 1] = float(ranges[:period].mean())
    for index in range(period, len(closes)):
        output[index] = (output[index - 1] * (period - 1) + ranges[index]) / period
    return output


class IndicatorTool:
    """函数型指标工具包装器。"""

    def __init__(
        self,
        spec: ToolSpec,
        function: Callable[..., SeriesOutput],
    ):
        self.spec = spec
        self._function = function

    def run(self, series: SeriesInput, **params: object) -> SeriesOutput:
        if not isinstance(series, SeriesInput):
            raise TypeError(f"{self.spec.name} 需要 SeriesInput")
        result = self._function(series, **params)
        if not isinstance(result, SeriesOutput):
            raise TypeError(f"{self.spec.name} 必须返回 SeriesOutput")
        if result.timestamps is None:
            result = replace(result, timestamps=series.timestamps)
        expected = series.length
        actual = result.values.shape[0] if result.channels is None else result.values.shape[1]
        if actual != expected:
            raise ValueError(f"{self.spec.name} 输出长度 {actual} 与输入长度 {expected} 不一致")
        return result

    __call__ = run


def ma_indicator(
    series: SeriesInput,
    *,
    period: int = 20,
    channel: str = "close",
) -> SeriesOutput:
    _require(series, channel, minimum=period)
    values = sma_array(series.channel(channel), period)
    return SeriesOutput(
        values=values,
        timestamps=series.timestamps,
        name=f"ma{period}_{channel}",
        diagnostics={"period": period, "channel": channel, "kind": "sma"},
    )


def macd_indicator(
    series: SeriesInput,
    *,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> SeriesOutput:
    _require(series, "close", minimum=slow + signal)
    dif, dea, hist = macd_arrays(series.channel("close"), fast, slow, signal)
    return SeriesOutput(
        values=np.vstack((dif, dea, hist)),
        timestamps=series.timestamps,
        channels=("dif", "dea", "hist"),
        name="macd",
        diagnostics={"fast": fast, "slow": slow, "signal": signal},
    )


def cci_indicator(series: SeriesInput, *, period: int = 14) -> SeriesOutput:
    _require(series, "high", "low", "close", minimum=period)
    values = cci_array(
        series.channel("high"), series.channel("low"), series.channel("close"), period
    )
    return SeriesOutput(
        values=values,
        timestamps=series.timestamps,
        name=f"cci{period}",
        diagnostics={"period": period},
    )


def rsi_indicator(series: SeriesInput, *, period: int = 14) -> SeriesOutput:
    _require(series, "close", minimum=period + 1)
    values = rsi_array(series.channel("close"), period)
    return SeriesOutput(
        values=values,
        timestamps=series.timestamps,
        name=f"rsi{period}",
        diagnostics={"period": period},
    )


def kdj_indicator(series: SeriesInput, *, period: int = 9) -> SeriesOutput:
    _require(series, "high", "low", "close", minimum=period)
    k_out, d_out, j_out = kdj_arrays(
        series.channel("high"), series.channel("low"), series.channel("close"), period
    )
    return SeriesOutput(
        values=np.vstack((k_out, d_out, j_out)),
        timestamps=series.timestamps,
        channels=("k", "d", "j"),
        name="kdj",
        diagnostics={"period": period},
    )


def atr_indicator(series: SeriesInput, *, period: int = 14) -> SeriesOutput:
    _require(series, "high", "low", "close", minimum=period)
    values = atr_array(
        series.channel("high"), series.channel("low"), series.channel("close"), period
    )
    return SeriesOutput(
        values=values,
        timestamps=series.timestamps,
        name=f"atr{period}",
        diagnostics={"period": period},
    )


def builtin_indicator_tools() -> tuple[IndicatorTool, ...]:
    return (
        IndicatorTool(
            ToolSpec(
                "indicator.ma",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(T,)",
                min_seq_len=20,
                channels=("close",),
                description="简单移动平均，固定窗口，无状态纯函数",
            ),
            ma_indicator,
        ),
        IndicatorTool(
            ToolSpec(
                "indicator.macd",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(3,T)",
                min_seq_len=35,
                channels=("close",),
                description="MACD：DIF/DEA/HIST 三条等长曲线",
            ),
            macd_indicator,
        ),
        IndicatorTool(
            ToolSpec(
                "indicator.cci",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(T,)",
                min_seq_len=14,
                channels=("high", "low", "close"),
                description="顺势指标 CCI，默认 14 日",
            ),
            cci_indicator,
        ),
        IndicatorTool(
            ToolSpec(
                "indicator.rsi",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(T,)",
                min_seq_len=15,
                channels=("close",),
                description="相对强弱指标 RSI，默认 14 日",
            ),
            rsi_indicator,
        ),
        IndicatorTool(
            ToolSpec(
                "indicator.kdj",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(3,T)",
                min_seq_len=9,
                channels=("high", "low", "close"),
                description="KDJ：K/D/J 三条等长曲线",
            ),
            kdj_indicator,
        ),
        IndicatorTool(
            ToolSpec(
                "indicator.atr",
                "technical_indicator",
                "function",
                "series",
                "series",
                "(T,C)",
                "(T,)",
                min_seq_len=14,
                channels=("high", "low", "close"),
                description="真实波幅均值 ATR",
            ),
            atr_indicator,
        ),
    )


__all__ = [
    "IndicatorTool",
    "atr_array",
    "atr_indicator",
    "builtin_indicator_tools",
    "cci_array",
    "cci_indicator",
    "ema_array",
    "kdj_arrays",
    "kdj_indicator",
    "macd_arrays",
    "macd_indicator",
    "ma_indicator",
    "rsi_array",
    "rsi_indicator",
    "sma_array",
]
