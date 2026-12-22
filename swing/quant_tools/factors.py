"""因子工具：函数形式、可复现、按历史窗口计算。

因子输入为 :class:`PanelInput` (A,T,C)，默认使用已做因果复权的 OHLCV 面板。
输出按文档为截面向量 ``(A,)`` 或逐时点矩阵 ``(T,A)``；每个时点只使用该时点
及以前的数据，缺失值保留为 ``NaN``，不跨缺失补造。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

import numpy as np

from .contracts import FactorOutput, PanelInput, ToolSpec
from .indicators import cci_array, ema_array, kdj_arrays, rsi_array


def _windows(values: np.ndarray, size: int) -> np.ndarray:
    """返回 (A, T-size+1, size) 滑窗视图。"""
    if size < 1:
        raise ValueError("窗口长度必须为正")
    if values.shape[1] < size:
        return np.empty((values.shape[0], 0, size), dtype=np.float64)
    return np.lib.stride_tricks.sliding_window_view(values, size, axis=1)


def rolling_mean(values: np.ndarray, window: int) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    output = np.full(values.shape, np.nan, dtype=np.float64)
    if values.shape[1] < window:
        return output
    output[:, window - 1 :] = _windows(values, window).mean(axis=-1)
    return output


def rolling_std(values: np.ndarray, window: int, ddof: int = 1) -> np.ndarray:
    values = np.asarray(values, dtype=np.float64)
    output = np.full(values.shape, np.nan, dtype=np.float64)
    if values.shape[1] < window or window <= ddof:
        return output
    output[:, window - 1 :] = _windows(values, window).std(axis=-1, ddof=ddof)
    return output


def _returns(closes: np.ndarray) -> np.ndarray:
    closes = np.asarray(closes, dtype=np.float64)
    output = np.full(closes.shape, np.nan, dtype=np.float64)
    if closes.shape[1] > 1:
        output[:, 1:] = closes[:, 1:] / closes[:, :-1] - 1.0
    return output


def momentum(panel: PanelInput, *, window: int = 20, channel: str = "close") -> np.ndarray:
    if window < 1:
        raise ValueError("window 必须为正")
    values = panel.channel(channel)
    output = np.full((panel.time_count, panel.asset_count), np.nan, dtype=np.float64)
    if values.shape[1] > window:
        windows = _windows(values, window + 1)
        valid = np.isfinite(windows).all(axis=-1)
        with np.errstate(divide="ignore", invalid="ignore"):
            result = np.where(
                windows[:, :, 0] != 0,
                windows[:, :, -1] / windows[:, :, 0] - 1.0,
                np.nan,
            )
        result[~valid] = np.nan
        output[window:, :] = result.T
    return output


def volatility(panel: PanelInput, *, window: int = 20, channel: str = "close") -> np.ndarray:
    if window < 2:
        raise ValueError("波动率窗口至少为 2")
    returns = _returns(panel.channel(channel))
    values = rolling_std(returns, window, ddof=1)
    return values.T


def ratio(
    panel: PanelInput,
    *,
    short: int = 5,
    long: int = 20,
    channel: str = "volume",
) -> np.ndarray:
    if short < 1 or long < short:
        raise ValueError("需要 1 <= short <= long")
    values = panel.channel(channel)
    short_mean = rolling_mean(values, short)
    long_mean = rolling_mean(values, long)
    with np.errstate(divide="ignore", invalid="ignore"):
        result = np.where(long_mean != 0, short_mean / long_mean, np.nan)
    return result.T


def _divide(numerator: np.ndarray, denominator: np.ndarray) -> np.ndarray:
    valid = np.isfinite(numerator) & np.isfinite(denominator) & (denominator > 0)
    return np.divide(numerator, denominator, out=np.full_like(numerator, np.nan), where=valid)


def reversal(panel: PanelInput, *, window: int = 10) -> np.ndarray:
    return -momentum(panel, window=window)


def volume_floor(panel: PanelInput) -> np.ndarray:
    volume = panel.channel('volume')
    minimum = np.full_like(volume, np.nan)
    if panel.time_count >= 5:
        minimum[:, 4:] = _windows(volume, 5).min(axis=-1)
    return _divide(minimum, rolling_mean(volume, 20)).T


def obv_slope(panel: PanelInput) -> np.ndarray:
    volume = panel.channel('volume')
    signed = np.sign(_returns(panel.channel('close'))) * volume
    return _divide(rolling_mean(signed, 20), rolling_mean(volume, 20)).T


def price_volume_corr(panel: PanelInput) -> np.ndarray:
    returns = _returns(panel.channel('close'))
    volume = panel.channel('volume')
    changes = np.full_like(volume, np.nan)
    changes[:, 1:] = _divide(volume[:, 1:], volume[:, :-1]) - 1
    covariance = rolling_mean(returns * changes, 20) - rolling_mean(returns, 20) * rolling_mean(changes, 20)
    deviation = rolling_std(returns, 20, 0) * rolling_std(changes, 20, 0)
    return np.clip(_divide(covariance, np.where(deviation > 1e-15, deviation, np.nan)), -1, 1).T


def money_flow(panel: PanelInput) -> np.ndarray:
    typical = (panel.channel('high') + panel.channel('low') + panel.channel('close')) / 3
    movement = np.diff(typical, axis=1, prepend=np.nan)
    signed = typical * panel.channel('volume') * np.sign(movement)
    positive = rolling_mean(np.maximum(signed, 0), 14)
    total = rolling_mean(np.abs(signed), 14)
    return (100 * _divide(positive, total)).T


def boll_lower_distance(panel: PanelInput) -> np.ndarray:
    prices = panel.channel('close')
    lower = rolling_mean(prices, 20) - 2 * rolling_std(prices, 20, 0)
    return (_divide(prices, lower) - 1).T


def macd_hist_pct(
    panel: PanelInput,
    *,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> np.ndarray:
    closes = panel.channel("close")
    output = np.full((panel.time_count, panel.asset_count), np.nan, dtype=np.float64)
    warmup = slow + signal
    if panel.time_count < warmup:
        return output
    valid = np.isfinite(_windows(closes, warmup)).all(axis=-1)
    for asset_index in range(panel.asset_count):
        row = closes[asset_index]
        dif = ema_array(row, fast) - ema_array(row, slow)
        dea = ema_array(dif, signal)
        hist = 2.0 * (dif - dea)
        with np.errstate(divide="ignore", invalid="ignore"):
            scaled = np.where(row != 0, hist / row, np.nan)
            output[warmup - 1 :, asset_index] = np.where(valid[asset_index], scaled[warmup - 1 :], np.nan)
    return output


def cci(panel: PanelInput, *, period: int = 14) -> np.ndarray:
    highs = panel.channel("high")
    lows = panel.channel("low")
    closes = panel.channel("close")
    output = np.full((panel.time_count, panel.asset_count), np.nan, dtype=np.float64)
    for asset_index in range(panel.asset_count):
        output[:, asset_index] = cci_array(
            highs[asset_index], lows[asset_index], closes[asset_index], period
        )
    return output


def rsi(panel: PanelInput, *, period: int = 14) -> np.ndarray:
    closes = panel.channel("close")
    output = np.full((panel.time_count, panel.asset_count), np.nan, dtype=np.float64)
    for asset_index in range(panel.asset_count):
        output[:, asset_index] = rsi_array(closes[asset_index], period)
    return output


def kdj_j(panel: PanelInput, *, period: int = 9) -> np.ndarray:
    highs = panel.channel("high")
    lows = panel.channel("low")
    closes = panel.channel("close")
    output = np.full((panel.time_count, panel.asset_count), np.nan, dtype=np.float64)
    for asset_index in range(panel.asset_count):
        _, _, j_value = kdj_arrays(
            highs[asset_index], lows[asset_index], closes[asset_index], period
        )
        output[:, asset_index] = j_value
    return output


def trend_strength(panel: PanelInput) -> np.ndarray:
    closes = panel.channel("close")
    ma10 = rolling_mean(closes, 10)
    ma20 = rolling_mean(closes, 20)
    ma40 = rolling_mean(closes, 40)
    ma20_prior = np.full(closes.shape, np.nan, dtype=np.float64)
    if closes.shape[1] >= 25:
        ma20_prior[:, 5:] = ma20[:, :-5]
    first = np.where(ma40 != 0, ma10 / ma40 - 1.0, np.nan)
    second = np.where(ma20_prior != 0, ma20 / ma20_prior - 1.0, np.nan)
    return (first + second).T


def ma20_gap(panel: PanelInput) -> np.ndarray:
    closes = panel.channel("close")
    ma20 = rolling_mean(closes, 20)
    with np.errstate(divide="ignore", invalid="ignore"):
        result = np.where(ma20 != 0, closes / ma20 - 1.0, np.nan)
    return result.T


def pullback_depth_20(panel: PanelInput) -> np.ndarray:
    highs = panel.channel("high")
    lows = panel.channel("low")
    output = np.full(highs.shape, np.nan, dtype=np.float64)
    for asset_index in range(highs.shape[0]):
        for current in range(20, highs.shape[1]):
            start = current - 20
            peak_window = highs[asset_index, start:current]
            if not np.isfinite(peak_window).all():
                continue
            peak_position = len(peak_window) - 1 - int(np.argmax(peak_window[::-1]))
            peak = float(peak_window[peak_position])
            if peak <= 0:
                continue
            after = lows[asset_index, start + peak_position + 1 : current + 1]
            if len(after) == 0 or not np.isfinite(after).all():
                continue
            output[asset_index, current] = 1.0 - float(after.min()) / peak
    return output.T


@dataclass(frozen=True)
class FactorInfo:
    """可被目录、选择器与 API 共用的因子元信息。"""

    name: str
    label: str
    description: str
    default_direction: str
    value_type: str
    min_seq_len: int
    channels: tuple[str, ...]
    params: Mapping[str, object]

    def __post_init__(self) -> None:
        if self.default_direction not in ("higher", "lower"):
            raise ValueError(f"{self.name}: 默认方向只能是 higher/lower")
        if self.value_type not in ("percent", "ratio", "index"):
            raise ValueError(f"{self.name}: 数值类型只能是 percent/ratio/index")

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "default_direction": self.default_direction,
            "value_type": self.value_type,
            "min_seq_len": self.min_seq_len,
            "channels": list(self.channels),
            "params": dict(self.params),
        }


@dataclass(frozen=True)
class _FactorDefinition:
    info: FactorInfo
    function: Callable[..., np.ndarray]
    params: Mapping[str, object]


def _definition(
    name: str,
    label: str,
    description: str,
    function: Callable[..., np.ndarray],
    params: Mapping[str, object],
    *,
    min_seq_len: int,
    channels: tuple[str, ...],
    direction: str = "higher",
    value_type: str = "percent",
) -> tuple[str, _FactorDefinition]:
    info = FactorInfo(
        name=name,
        label=label,
        description=description,
        default_direction=direction,
        value_type=value_type,
        min_seq_len=min_seq_len,
        channels=channels,
        params=params,
    )
    return name, _FactorDefinition(info=info, function=function, params=dict(params))


_FACTOR_DEFS: dict[str, _FactorDefinition] = dict(
    [
        _definition(
            "factor.momentum_5",
            "5日动量",
            "当前收盘价 ÷ 5 个交易日前收盘价 − 1",
            momentum,
            {"window": 5},
            min_seq_len=6,
            channels=("close",),
        ),
        _definition(
            "factor.momentum_20",
            "20日动量",
            "当前收盘价 ÷ 20 个交易日前收盘价 − 1",
            momentum,
            {"window": 20},
            min_seq_len=21,
            channels=("close",),
        ),
        _definition(
            "factor.volatility_20",
            "20日波动率",
            "最近 20 次日收益率的样本标准差，未年化",
            volatility,
            {"window": 20},
            min_seq_len=21,
            channels=("close",),
            direction="lower",
        ),
        _definition(
            "factor.volume_ratio_5_20",
            "5/20日量比",
            "5日均量 / 20日均量",
            ratio,
            {"short": 5, "long": 20, "channel": "volume"},
            min_seq_len=20,
            channels=("volume",),
            value_type="ratio",
        ),
        _definition(
            "factor.amount_ratio_5_20",
            "5/20日成交额比",
            "5日均成交额 / 20日均成交额",
            ratio,
            {"short": 5, "long": 20, "channel": "amount"},
            min_seq_len=20,
            channels=("amount",),
            value_type="ratio",
        ),
        _definition(
            "factor.macd_hist_pct",
            "MACD柱/价格",
            "2 × (DIF − DEA) ÷ 收盘价，便于比较不同股价",
            macd_hist_pct,
            {},
            min_seq_len=35,
            channels=("close",),
        ),
        _definition(
            "factor.cci_14",
            "CCI(14)",
            "典型价偏离 14 日均值的程度，按平均绝对偏差标准化",
            cci,
            {"period": 14},
            min_seq_len=14,
            channels=("high", "low", "close"),
            value_type="index",
        ),
        _definition(
            "factor.rsi_14",
            "RSI(14)",
            "14 日平滑平均涨幅在平均涨跌幅绝对值合计中的占比，0–100",
            rsi,
            {"period": 14},
            min_seq_len=15,
            channels=("close",),
            value_type="index",
        ),
        _definition(
            "factor.kdj_j",
            "KDJ-J(9)",
            "9 日区间相对位置平滑后，J = 3 × K − 2 × D",
            kdj_j,
            {"period": 9},
            min_seq_len=9,
            channels=("high", "low", "close"),
            value_type="index",
        ),
        _definition(
            "factor.trend_strength",
            "趋势强度",
            "(MA10 ÷ MA40 − 1) + (MA20 ÷ 5 日前 MA20 − 1)",
            trend_strength,
            {},
            min_seq_len=40,
            channels=("close",),
        ),
        _definition(
            "factor.ma20_gap",
            "MA20偏离",
            "收盘价相对 MA20 的偏离比例",
            ma20_gap,
            {},
            min_seq_len=20,
            channels=("close",),
        ),
        _definition(
            "factor.pullback_depth_20",
            "20日回撤深度",
            "1 − 前 20 日最近一次最高点之后的最低价 ÷ 该高点",
            pullback_depth_20,
            {},
            min_seq_len=21,
            channels=("high", "low"),
        ),
        _definition('factor.rev_10', '10日反转', '1 − 当前收盘 ÷ 10 日前收盘',
                    reversal, {'window': 10}, min_seq_len=11, channels=('close',)),
        _definition('factor.ret_60', '60日动量', '当前收盘 ÷ 60 日前收盘 − 1',
                    momentum, {'window': 60}, min_seq_len=61, channels=('close',)),
        _definition('factor.vol_ratio_1_20', '当日量比', '当日量 ÷ 含当日的 20 日均量',
                    ratio, {'short': 1, 'long': 20, 'channel': 'volume'}, min_seq_len=20,
                    channels=('volume',), direction='lower', value_type='ratio'),
        _definition('factor.vol_floor_5', '5日量底', '近 5 日最低成交量 ÷ 20 日均量',
                    volume_floor, {}, min_seq_len=20, channels=('volume',), value_type='ratio'),
        _definition('factor.obv_slope_20', '20日量能净方向', '近 20 日按收盘涨跌赋正负的成交量之和 ÷ 总成交量；平盘计零',
                    obv_slope, {}, min_seq_len=21, channels=('close', 'volume')),
        _definition('factor.pv_corr_20', '20日量价相关', '20 次日收益率与成交量变化率的相关系数，常量时无值',
                    price_volume_corr, {}, min_seq_len=21, channels=('close', 'volume'), value_type='index'),
        _definition('factor.mfi_14', '资金流量 MFI(14)', '典型价上涨日的量价额 ÷ 涨跌日量价额 × 100；不代表主力实际资金流向',
                    money_flow, {}, min_seq_len=15, channels=('high', 'low', 'close', 'volume'),
                    direction='lower', value_type='index'),
        _definition('factor.boll_lower_dist', '布林下轨距离', '收盘 ÷ (20 日均线 − 2 倍总体标准差) − 1，非正下轨不计算',
                    boll_lower_distance, {}, min_seq_len=20, channels=('close',), direction='lower'),
        _definition('factor.amount_ratio_1_20', '当日成交额比', '当日成交额 ÷ 20 日均额；无精确额的历史记录采用典型价 × 股数估算',
                    ratio, {'short': 1, 'long': 20, 'channel': 'amount'}, min_seq_len=20,
                    channels=('amount',), value_type='ratio'),
    ]
)


def factor_catalog() -> tuple[FactorInfo, ...]:
    """返回按注册顺序排列的因子元信息。"""
    return tuple(definition.info for definition in _FACTOR_DEFS.values())


def factor_index() -> dict[str, FactorInfo]:
    """按注册名索引因子元信息。"""
    return {definition.info.name: definition.info for definition in _FACTOR_DEFS.values()}


class FactorTool:
    """函数型因子工具包装器。"""

    def __init__(
        self,
        spec: ToolSpec,
        function: Callable[..., np.ndarray],
        params: Mapping[str, object] | None = None,
    ):
        self.spec = spec
        self._function = function
        self._params = dict(params or {})

    def history(self, panel: PanelInput, **params: object) -> FactorOutput:
        if not isinstance(panel, PanelInput):
            raise TypeError(f"{self.spec.name} 需要 PanelInput")
        options = {**self._params, **params}
        values = np.asarray(self._function(panel, **options), dtype=np.float64)
        expected = (panel.time_count, panel.asset_count)
        if values.shape != expected:
            raise ValueError(f"{self.spec.name} 输出形状 {values.shape} 与 {expected} 不一致")
        return FactorOutput(
            values=values,
            name=self.spec.name,
            assets=panel.assets,
            timestamps=panel.timestamps,
            diagnostics={
                "params": options,
                "input_shape": panel.shape,
                "output_shape": expected,
                "causal": True,
            },
            meta={"tool": self.spec.name, "version": self.spec.version},
        )

    def run(
        self,
        panel: PanelInput,
        *,
        day: str | int | None = None,
        **params: object,
    ) -> FactorOutput:
        history = self.history(panel, **params)
        if day is None:
            position = -1
        elif isinstance(day, (int, np.integer)):
            position = int(day)
            if position < -len(panel.timestamps) or position >= len(panel.timestamps):
                raise IndexError(f"因子日期位置 {day} 越界")
        else:
            text = str(day)
            if text not in panel.timestamps:
                raise KeyError(f"面板中不存在日期 {text}")
            position = panel.timestamps.index(text)
        selected_day = panel.timestamps[position]
        values = history.values[position].copy()
        return FactorOutput(
            values=values,
            name=self.spec.name,
            assets=panel.assets,
            timestamps=(selected_day,),
            diagnostics={
                **history.diagnostics,
                "day": selected_day,
                "cross_section": True,
            },
            meta=history.meta,
        )

    __call__ = run


def builtin_factor_tools() -> tuple[FactorTool, ...]:
    tools: list[FactorTool] = []
    for name, definition in _FACTOR_DEFS.items():
        info = definition.info
        tools.append(
            FactorTool(
                ToolSpec(
                    name,
                    "factor",
                    "function",
                    "panel",
                    "cross_section",
                    "(A,T,C)",
                    "(A,) | (T,A)",
                    min_seq_len=info.min_seq_len,
                    channels=info.channels,
                    description=info.description,
                ),
                definition.function,
                definition.params,
            )
        )
    return tuple(tools)


def combine_factors(
    factors: Mapping[str, FactorOutput] | Iterable[tuple[float, FactorOutput]],
    *,
    rank: bool = True,
    name: str = "composite",
) -> FactorOutput:
    """按权重合成多个因子，支持截面或历史矩阵，输入形状必须一致。"""
    if isinstance(factors, Mapping):
        items = [(1.0, factor) for factor in factors.values()]
    else:
        items = list(factors)
    if not items:
        raise ValueError("至少需要一个因子")
    first = items[0][1]
    if not isinstance(first, FactorOutput):
        raise TypeError("combine_factors 只接受 FactorOutput")
    pieces = []
    weights = []
    for weight, factor in items:
        if factor.assets != first.assets or factor.values.shape != first.values.shape:
            raise ValueError("待合成因子的标的与形状必须一致")
        if factor.timestamps != first.timestamps:
            raise ValueError("待合成因子的时间标签必须一致")
        pieces.append(factor.ranked().values if rank else factor.values)
        weights.append(float(weight))
    stack = np.stack(pieces, axis=0)
    weight_array = np.asarray(weights, dtype=np.float64)
    if first.history:
        weight_array = weight_array[:, None, None]
        weighted = stack * weight_array
        valid = np.isfinite(stack)
        total_weight = np.where(valid, weight_array, 0.0).sum(axis=0)
        values = np.where(total_weight != 0, weighted / total_weight, np.nan).sum(axis=0)
        values = np.where(valid.any(axis=0), values, np.nan)
    else:
        weight_array = weight_array[:, None]
        weighted = stack * weight_array
        valid = np.isfinite(stack)
        total_weight = np.where(valid, weight_array, 0.0).sum(axis=0)
        values = np.where(total_weight != 0, weighted / total_weight, np.nan).sum(axis=0)
        values = np.where(valid.any(axis=0), values, np.nan)
    return FactorOutput(
        values=values,
        name=name,
        assets=first.assets,
        timestamps=first.timestamps,
        diagnostics={
            "weights": weights,
            "ranked": rank,
            "components": [factor.name for _, factor in items],
        },
        meta={"components": [factor.name for _, factor in items]},
    )


__all__ = [
    "FactorInfo",
    "FactorTool",
    "builtin_factor_tools",
    "cci",
    "combine_factors",
    "factor_catalog",
    "factor_index",
    "kdj_j",
    "ma20_gap",
    "macd_hist_pct",
    "momentum",
    "pullback_depth_20",
    "ratio",
    "rolling_mean",
    "rolling_std",
    "rsi",
    "trend_strength",
    "volatility",
]
