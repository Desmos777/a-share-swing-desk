"""工具层的输入输出契约。

形状约定与用户提供的《量化工具对数据输入要求》一致，并用显式轴名避免歧义：

  * 单标的、多通道：``SeriesInput.values`` 为 ``(T, C)``；
    技术指标输出 ``SeriesOutput`` 为 ``(T,)`` 或 ``(K, T)``。
  * 多标的、多通道：``PanelInput.values`` 为 ``(A, T, C)``；
    因子输出为截面 ``(A,)`` 或历史 ``(T, A)``。
  * 规则策略输入 ``SeriesInput``，输出信号 ``(T,)`` + 交易指令列表。
  * 组合策略输出权重 ``(A,)`` 或 ``(T, A)``，每期合计为 1。
  * 树模型输入平面特征矩阵 ``(N, F)``，输出分数 ``(N,)``。
  * 深度序列模型输入 ``(B, T, C)``，输出 ``(B,)``、``(B, H)``、``(B, C)``。

所有数组在构造时转为只读，避免下游工具在无提示的情况下修改共享输入。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

try:
    from data_layer import DataBlock
except ImportError:  # pragma: no cover
    from ..data_layer import DataBlock


CHANNEL_ALIASES = {
    "op": "open",
    "hi": "high",
    "lo": "low",
    "cl": "close",
    "vol": "volume",
}


def _array(value: Any, dtype: Any, name: str) -> np.ndarray:
    array = np.asarray(value, dtype=dtype)
    if array.flags.writeable:
        array = array.copy()
    array.setflags(write=False)
    return array


def _strings(value: Sequence[Any] | None, count: int, name: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    result = tuple(str(item) for item in value)
    if len(result) != count:
        raise ValueError(f"{name} 长度 {len(result)} 与数组轴长度 {count} 不一致")
    return result


def _channels(value: Sequence[Any], count: int) -> tuple[str, ...]:
    result = tuple(str(item) for item in value)
    if len(result) != count:
        raise ValueError(f"channels 长度 {len(result)} 与通道维 {count} 不一致")
    if not result or any(not item for item in result):
        raise ValueError("channels 不能为空")
    if len(set(result)) != len(result):
        raise ValueError("channels 不能重复")
    return result


def _mask_2d(mask: Any | None, rows: int, columns: int, name: str) -> np.ndarray:
    if mask is None:
        return _array(np.ones((rows, columns), dtype=bool), bool, name)
    array = np.asarray(mask, dtype=bool)
    if array.shape == (rows,):
        array = np.broadcast_to(array[:, None], (rows, columns)).copy()
    elif array.shape == (columns,):
        array = np.broadcast_to(array[None, :], (rows, columns)).copy()
    elif array.shape != (rows, columns):
        raise ValueError(f"{name} 形状应为 ({rows},{columns}) 或一维可广播形状")
    return _array(array, bool, name)


def _broadcast_block_mask(block: DataBlock, target_axes: tuple[str, ...]) -> np.ndarray | None:
    """把 DataBlock 的掩码映射到目标轴序的完整布尔数组。"""
    mask = block.mask
    if mask is None:
        return None
    mask_axes = block.mask_axes
    target_shape = tuple(len(block.labels[axis]) for axis in target_axes)
    if mask_axes:
        source_axes = tuple(axis for axis in target_axes if axis in mask_axes)
        if set(source_axes) != set(mask_axes):
            raise ValueError(f"{block.name}: 掩码轴 {mask_axes} 与数据轴不匹配")
        if tuple(mask_axes) != source_axes:
            permutation = tuple(mask_axes.index(axis) for axis in source_axes)
            mask = np.transpose(mask, permutation)
        reshape = tuple(
            mask.shape[source_axes.index(axis)] if axis in source_axes else 1
            for axis in target_axes
        )
        placed = mask.reshape(reshape)
    else:
        placed = np.asarray(mask, dtype=bool).reshape((1,) * len(target_axes))
    return np.broadcast_to(placed, target_shape).copy()


@dataclass(frozen=True)
class SeriesInput:
    """单标的、多通道序列：``values`` 形状 ``(T, C)``。"""

    values: np.ndarray
    channels: tuple[str, ...]
    timestamps: tuple[str, ...] | None = None
    mask: np.ndarray | None = None
    asset: str | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "SeriesInput.values")
        if values.ndim != 2:
            raise ValueError(f"SeriesInput.values 必须是 (T,C)，当前 {values.shape}")
        if values.shape[0] == 0:
            raise ValueError("SeriesInput 序列长度 T 不能为 0")
        channels = _channels(self.channels, values.shape[1])
        timestamps = _strings(self.timestamps, values.shape[0], "timestamps")
        mask = np.asarray(
            _mask_2d(self.mask, values.shape[0], values.shape[1], "SeriesInput.mask"),
            dtype=bool,
        ).copy()
        mask &= np.isfinite(values)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "channels", channels)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "mask", mask)
        object.__setattr__(self, "asset", None if self.asset is None else str(self.asset))
        object.__setattr__(self, "meta", dict(self.meta))

    @classmethod
    def from_block(cls, block: DataBlock, *, asset: str | None = None) -> "SeriesInput":
        if not isinstance(block, DataBlock):
            raise TypeError("SeriesInput.from_block 需要 DataBlock")
        if "asset" in block.axes:
            if len(block.labels["asset"]) != 1:
                raise ValueError("多标的 DataBlock 不能直接转为单标的 SeriesInput")
            if asset is None:
                asset = str(block.labels["asset"][0])
            block = block.select(asset=block.labels["asset"][:1]).squeeze("asset")
        if "time" not in block.axes or "channel" not in block.axes:
            raise ValueError("单标的输入块必须包含 time 和 channel 轴")
        ordered = block.reorder("time", "channel")
        if asset is None:
            asset = ordered.meta.get("asset")
        values = ordered.values
        mask = _broadcast_block_mask(ordered, ("time", "channel"))
        if mask is None:
            mask = np.isfinite(values)
        return cls(
            values=values,
            channels=ordered.labels["channel"],
            timestamps=tuple(str(item) for item in ordered.labels["time"]),
            mask=mask,
            asset=asset,
            meta=ordered.meta,
        )

    @property
    def length(self) -> int:
        return int(self.values.shape[0])

    @property
    def shape(self) -> tuple[int, int]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    def has(self, name: str) -> bool:
        return CHANNEL_ALIASES.get(name, name) in self.channels

    def channel(self, name: str) -> np.ndarray:
        canonical = CHANNEL_ALIASES.get(name, name)
        if canonical not in self.channels:
            raise ValueError(f"缺少通道 {canonical!r}，当前通道：{self.channels}")
        return self.values[:, self.channels.index(canonical)]

    def require_channels(self, *names: str) -> None:
        missing = [
            CHANNEL_ALIASES.get(name, name)
            for name in names
            if CHANNEL_ALIASES.get(name, name) not in self.channels
        ]
        if missing:
            raise ValueError(f"缺少必要通道 {tuple(missing)}，当前通道：{self.channels}")

    def valid(self, channel: str | None = None) -> np.ndarray:
        if channel is None:
            return np.isfinite(self.values).all(axis=1)
        canonical = CHANNEL_ALIASES.get(channel, channel)
        if canonical not in self.channels:
            raise ValueError(f"缺少通道 {canonical!r}")
        return np.isfinite(self.values[:, self.channels.index(canonical)])

    def to_order(self, *axes: str) -> np.ndarray:
        order = ("time", "channel") if not axes else tuple(axes)
        if set(order) != {"time", "channel"} or len(order) != 2:
            raise ValueError("SeriesInput 只有 time/channel 两个轴")
        return self.values if order == ("time", "channel") else self.values.T


@dataclass(frozen=True)
class PanelInput:
    """多标的、多通道面板：``values`` 形状 ``(A, T, C)``。"""

    values: np.ndarray
    assets: tuple[str, ...]
    timestamps: tuple[str, ...]
    channels: tuple[str, ...]
    mask: np.ndarray | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "PanelInput.values")
        if values.ndim != 3:
            raise ValueError(f"PanelInput.values 必须是 (A,T,C)，当前 {values.shape}")
        if values.shape[0] == 0 or values.shape[1] == 0:
            raise ValueError("PanelInput 的标的数 A 和时间长度 T 不能为 0")
        assets = _strings(self.assets, values.shape[0], "assets")
        timestamps = _strings(self.timestamps, values.shape[1], "timestamps")
        assert assets is not None and timestamps is not None
        channels = _channels(self.channels, values.shape[2])
        if self.mask is None:
            mask = np.isfinite(values).any(axis=2)
        else:
            mask = np.asarray(self.mask, dtype=bool)
            if mask.shape == (values.shape[0],):
                mask = np.broadcast_to(mask[:, None], (values.shape[0], values.shape[1])).copy()
            elif mask.shape == (values.shape[1],):
                mask = np.broadcast_to(mask[None, :], (values.shape[0], values.shape[1])).copy()
            elif mask.shape != (values.shape[0], values.shape[1]):
                raise ValueError(
                    f"PanelInput.mask 形状应为 {(values.shape[0], values.shape[1])}，当前 {mask.shape}"
                )
            mask = _array(mask, bool, "PanelInput.mask")
        mask = mask & np.isfinite(values).any(axis=2)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "assets", assets)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "channels", channels)
        object.__setattr__(self, "mask", _array(mask, bool, "PanelInput.mask"))
        object.__setattr__(self, "meta", dict(self.meta))

    @classmethod
    def from_block(cls, block: DataBlock) -> "PanelInput":
        if not isinstance(block, DataBlock):
            raise TypeError("PanelInput.from_block 需要 DataBlock")
        if "asset" not in block.axes:
            if not {"time", "channel"} <= set(block.axes):
                raise ValueError("面板数据块必须包含 asset/time/channel 轴")
            ordered = block.reorder("time", "channel")
            asset = str(ordered.meta.get("asset") or ordered.meta.get("code") or "series")
            values = ordered.values[None, :, :]
            timestamps = tuple(str(item) for item in ordered.labels["time"])
            channels = tuple(str(item) for item in ordered.labels["channel"])
            source_mask = _broadcast_block_mask(ordered, ("time", "channel"))
            if source_mask is None:
                source_mask = np.isfinite(ordered.values)
            mask = source_mask[None, :, :].any(axis=2)
            return cls(
                values=values,
                assets=(asset,),
                timestamps=timestamps,
                channels=channels,
                mask=mask,
                meta=ordered.meta,
            )
        if not {"asset", "time", "channel"} <= set(block.axes):
            raise ValueError("面板数据块必须包含 asset/time/channel 轴")
        ordered = block.reorder("asset", "time", "channel")
        source_mask = _broadcast_block_mask(ordered, ("asset", "time", "channel"))
        if source_mask is None:
            source_mask = np.isfinite(ordered.values).any(axis=2)
        else:
            source_mask = source_mask.any(axis=2) if source_mask.ndim == 3 else source_mask
        return cls(
            values=ordered.values,
            assets=tuple(str(item) for item in ordered.labels["asset"]),
            timestamps=tuple(str(item) for item in ordered.labels["time"]),
            channels=tuple(str(item) for item in ordered.labels["channel"]),
            mask=source_mask,
            meta=ordered.meta,
        )

    @classmethod
    def from_series(cls, series: SeriesInput) -> "PanelInput":
        asset = series.asset or "series"
        timestamps = series.timestamps or tuple(str(index) for index in range(series.length))
        mask = np.isfinite(series.values).any(axis=1)[None, :]
        return cls(
            values=series.values[None, :, :],
            assets=(asset,),
            timestamps=timestamps,
            channels=series.channels,
            mask=mask,
            meta=series.meta,
        )

    @property
    def shape(self) -> tuple[int, int, int]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    @property
    def asset_count(self) -> int:
        return int(self.values.shape[0])

    @property
    def time_count(self) -> int:
        return int(self.values.shape[1])

    def asset_index(self, asset: int | str) -> int:
        if isinstance(asset, int):
            if not 0 <= asset < self.asset_count:
                raise IndexError(asset)
            return asset
        try:
            return self.assets.index(str(asset))
        except ValueError:
            raise KeyError(f"面板中没有标的 {asset!r}") from None

    def asset(self, asset: int | str) -> SeriesInput:
        index = self.asset_index(asset)
        mask = np.broadcast_to(self.mask[index, :, None], self.values[index].shape).copy()
        return SeriesInput(
            values=self.values[index],
            channels=self.channels,
            timestamps=self.timestamps,
            mask=mask,
            asset=self.assets[index],
            meta=self.meta,
        )

    def channel(self, name: str) -> np.ndarray:
        canonical = CHANNEL_ALIASES.get(name, name)
        if canonical not in self.channels:
            raise ValueError(f"缺少通道 {canonical!r}，当前通道：{self.channels}")
        return self.values[:, :, self.channels.index(canonical)]

    def require_channels(self, *names: str) -> None:
        missing = [
            CHANNEL_ALIASES.get(name, name)
            for name in names
            if CHANNEL_ALIASES.get(name, name) not in self.channels
        ]
        if missing:
            raise ValueError(f"缺少必要通道 {tuple(missing)}，当前通道：{self.channels}")

    def to_order(self, *axes: str) -> np.ndarray:
        canonical = ("asset", "time", "channel")
        order = canonical if not axes else tuple(axes)
        if set(order) != set(canonical) or len(order) != 3:
            raise ValueError(f"PanelInput 轴应为 {canonical} 的排列")
        return np.transpose(self.values, tuple(canonical.index(axis) for axis in order))

    def with_mask(self, mask: np.ndarray) -> "PanelInput":
        return PanelInput(
            values=self.values,
            assets=self.assets,
            timestamps=self.timestamps,
            channels=self.channels,
            mask=mask,
            meta=self.meta,
        )


@dataclass(frozen=True)
class FeatureMatrix:
    """树模型/线性模型输入：平面矩阵 ``(N, F)``，无序列维。"""

    values: np.ndarray
    features: tuple[str, ...]
    sample_ids: tuple[str, ...] | None = None
    target: np.ndarray | None = None
    sample_weight: np.ndarray | None = None
    mask: np.ndarray | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "FeatureMatrix.values")
        if values.ndim != 2:
            raise ValueError(f"FeatureMatrix.values 必须是 (N,F)，当前 {values.shape}")
        if values.shape[0] == 0 or values.shape[1] == 0:
            raise ValueError("FeatureMatrix 的样本数 N 和特征数 F 不能为 0")
        features = tuple(str(item) for item in self.features)
        if len(features) != values.shape[1]:
            raise ValueError("features 数量必须等于特征矩阵列数")
        if len(set(features)) != len(features):
            raise ValueError("features 不能重复")
        sample_ids = _strings(self.sample_ids, values.shape[0], "sample_ids")
        target = None
        if self.target is not None:
            target = _array(self.target, np.float64, "FeatureMatrix.target")
            if target.shape != (values.shape[0],):
                raise ValueError("target 形状必须是 (N,)")
        weight = None
        if self.sample_weight is not None:
            weight = _array(self.sample_weight, np.float64, "FeatureMatrix.sample_weight")
            if weight.shape != (values.shape[0],):
                raise ValueError("sample_weight 形状必须是 (N,)")
            if np.any(weight < 0) or not np.any(weight > 0):
                raise ValueError("sample_weight 必须非负且至少有一个正权重")
        mask = None
        if self.mask is not None:
            raw = np.asarray(self.mask, dtype=bool)
            if raw.shape == (values.shape[0],):
                raw = np.broadcast_to(raw[:, None], values.shape).copy()
            elif raw.shape != values.shape:
                raise ValueError(f"mask 形状应为 {(values.shape[0], values.shape[1])} 或 (N,)")
            mask = _array(raw, bool, "FeatureMatrix.mask")
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "features", features)
        object.__setattr__(self, "sample_ids", sample_ids)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "sample_weight", weight)
        object.__setattr__(self, "mask", mask)
        object.__setattr__(self, "meta", dict(self.meta))

    @classmethod
    def from_panel(
        cls,
        panel: PanelInput,
        *,
        window: int = 1,
        target: np.ndarray | None = None,
    ) -> "FeatureMatrix":
        """把面板按时间窗口摊平成 ``(N, C×window)`` 的平面特征。"""
        if not isinstance(window, int) or window < 1:
            raise ValueError("window 必须是正整数")
        if window > panel.time_count:
            raise ValueError(f"window={window} 超过面板时间长度 {panel.time_count}")
        start = window - 1
        time_slots = panel.time_count - start
        rows: list[np.ndarray] = []
        ids: list[str] = []
        names: list[str] = []
        for lag in range(window):
            offset = start - lag
            for channel_index, channel in enumerate(panel.channels):
                names.append(f"{channel}_lag{lag}")
                rows.append(panel.values[:, offset : offset + time_slots, channel_index])
        flat = np.stack(rows, axis=-1).reshape(
            panel.asset_count * time_slots, len(names)
        )
        valid = np.stack(
            [panel.mask[:, begin : begin + time_slots] for begin in range(window)],
            axis=-1,
        ).reshape(panel.asset_count * time_slots, window)
        row_mask = valid.any(axis=1)
        for asset_index, asset in enumerate(panel.assets):
            for time_index in range(start, panel.time_count):
                ids.append(f"{asset}@{panel.timestamps[time_index]}")
        target_flat = None
        if target is not None:
            array = np.asarray(target, dtype=np.float64)
            if array.shape == (panel.asset_count, panel.time_count):
                target_flat = array[:, start:].reshape(-1)
            elif array.shape == (panel.time_count, panel.asset_count):
                target_flat = array[start:, :].T.reshape(-1)
            else:
                raise ValueError("target 形状必须为 (A,T) 或 (T,A)")
        keep = row_mask
        return cls(
            values=flat[keep],
            features=tuple(names),
            sample_ids=tuple(item for item, flag in zip(ids, keep) if flag),
            target=None if target_flat is None else target_flat[keep],
            mask=np.isfinite(flat[keep]),
            meta={
                "source": "panel",
                "assets": panel.assets,
                "timestamps": panel.timestamps[start:],
                "window": window,
                **panel.meta,
            },
        )

    def reorder_features(self, features: Sequence[str]) -> "FeatureMatrix":
        names = tuple(str(item) for item in features)
        if set(names) != set(self.features) or len(names) != len(self.features):
            raise ValueError("特征列表与模型要求不完全一致")
        positions = [self.features.index(name) for name in names]
        mask = None
        if self.mask is not None:
            mask = self.mask[:, positions]
        return FeatureMatrix(
            values=self.values[:, positions],
            features=names,
            sample_ids=self.sample_ids,
            target=self.target,
            sample_weight=self.sample_weight,
            mask=mask,
            meta=self.meta,
        )

    @property
    def sample_count(self) -> int:
        return int(self.values.shape[0])

    @property
    def shape(self) -> tuple[int, int]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    @property
    def feature_count(self) -> int:
        return int(self.values.shape[1])

    def valid_rows(self) -> np.ndarray:
        finite = np.isfinite(self.values)
        if self.mask is not None:
            finite &= self.mask
        valid = finite.all(axis=1)
        if self.target is not None:
            valid &= np.isfinite(self.target)
        if self.sample_weight is not None:
            valid &= np.isfinite(self.sample_weight) & (self.sample_weight > 0)
        return valid


@dataclass(frozen=True)
class SequenceBatch:
    """深度序列模型输入：``values`` 形状 ``(B, T, C)``。"""

    values: np.ndarray
    channels: tuple[str, ...]
    sample_ids: tuple[str, ...] | None = None
    timestamps: tuple[str, ...] | None = None
    mask: np.ndarray | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "SequenceBatch.values")
        if values.ndim != 3:
            raise ValueError(f"SequenceBatch.values 必须是 (B,T,C)，当前 {values.shape}")
        if values.shape[0] == 0 or values.shape[1] == 0:
            raise ValueError("SequenceBatch 的 B 和 T 不能为 0")
        channels = _channels(self.channels, values.shape[2])
        sample_ids = _strings(self.sample_ids, values.shape[0], "sample_ids")
        timestamps = _strings(self.timestamps, values.shape[1], "timestamps")
        if self.mask is None:
            mask = np.isfinite(values).any(axis=2)
        else:
            raw = np.asarray(self.mask, dtype=bool)
            if raw.shape == (values.shape[0],):
                raw = np.broadcast_to(raw[:, None], values.shape[:2]).copy()
            elif raw.shape == (values.shape[1],):
                raw = np.broadcast_to(raw[None, :], values.shape[:2]).copy()
            elif raw.shape != values.shape[:2]:
                raise ValueError(f"mask 形状应为 {(values.shape[0], values.shape[1])}")
            mask = raw
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "channels", channels)
        object.__setattr__(self, "sample_ids", sample_ids)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "mask", _array(mask, bool, "SequenceBatch.mask"))
        object.__setattr__(self, "meta", dict(self.meta))

    @classmethod
    def from_panel(
        cls,
        panel: PanelInput,
        *,
        window: int | None = None,
        stride: int = 1,
    ) -> "SequenceBatch":
        if window is None:
            return cls(
                values=panel.values,
                channels=panel.channels,
                sample_ids=panel.assets,
                timestamps=panel.timestamps,
                mask=panel.mask,
                meta=panel.meta,
            )
        if not isinstance(window, int) or window < 1:
            raise ValueError("window 必须是正整数")
        if not isinstance(stride, int) or stride < 1:
            raise ValueError("stride 必须是正整数")
        if window > panel.time_count:
            raise ValueError(f"window={window} 超过面板时间长度 {panel.time_count}")
        ends = list(range(window - 1, panel.time_count, stride))
        windows: list[np.ndarray] = []
        masks: list[np.ndarray] = []
        sample_ids: list[str] = []
        sample_days: list[str] = []
        for asset_index, asset in enumerate(panel.assets):
            for end in ends:
                begin = end - window + 1
                windows.append(panel.values[asset_index, begin : end + 1, :])
                masks.append(panel.mask[asset_index, begin : end + 1])
                day = panel.timestamps[end]
                sample_ids.append(f"{asset}@{day}")
                sample_days.append(day)
        return cls(
            values=np.stack(windows, axis=0),
            channels=panel.channels,
            sample_ids=tuple(sample_ids),
            timestamps=None,
            mask=np.stack(masks, axis=0),
            meta={
                "source": "panel",
                "window": window,
                "sample_days": tuple(sample_days),
                **panel.meta,
            },
        )

    @property
    def batch_size(self) -> int:
        return int(self.values.shape[0])

    @property
    def shape(self) -> tuple[int, int, int]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    @property
    def seq_len(self) -> int:
        return int(self.values.shape[1])

    @property
    def channel_count(self) -> int:
        return int(self.values.shape[2])


@dataclass(frozen=True)
class ToolSpec:
    """工具契约描述，供注册表和前端统一展示。"""

    name: str
    category: str
    operation: str
    input_kind: str
    output_kind: str
    input_shape: str
    output_shape: str
    version: str = "1.0"
    min_seq_len: int | None = None
    channels: tuple[str, ...] = ()
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "operation": self.operation,
            "input_kind": self.input_kind,
            "output_kind": self.output_kind,
            "input_shape": self.input_shape,
            "output_shape": self.output_shape,
            "version": self.version,
            "min_seq_len": self.min_seq_len,
            "channels": list(self.channels),
            "description": self.description,
        }


@dataclass(frozen=True)
class SeriesOutput:
    """指标/函数输出：单条 ``(T,)`` 或多条 ``(K,T)``。"""

    values: np.ndarray
    timestamps: tuple[str, ...] | None = None
    channels: tuple[str, ...] | None = None
    name: str = ""
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "SeriesOutput.values")
        channels = None if self.channels is None else tuple(str(item) for item in self.channels)
        if channels is None:
            if values.ndim != 1:
                raise ValueError(f"单序列输出必须是 (T,)，当前 {values.shape}")
            time_count = values.shape[0]
        else:
            if values.ndim != 2:
                raise ValueError(f"多序列输出必须是 (K,T)，当前 {values.shape}")
            if len(channels) != values.shape[0]:
                raise ValueError("channels 数量必须等于输出曲线数 K")
            time_count = values.shape[1]
        timestamps = _strings(self.timestamps, time_count, "timestamps")
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "channels", channels)
        object.__setattr__(self, "name", str(self.name))
        object.__setattr__(self, "diagnostics", dict(self.diagnostics))

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    def matrix(self) -> np.ndarray:
        return self.values if self.values.ndim == 2 else self.values[None, :]

    def channel(self, name: str) -> np.ndarray:
        if self.channels is None or name not in self.channels:
            raise ValueError(f"输出没有通道 {name!r}")
        return self.values[self.channels.index(name)]


def _rank_1d(values: np.ndarray) -> np.ndarray:
    """finite 值平均排名归一化到 [0,1]，NaN 保持 NaN。"""
    result = np.full(values.shape, np.nan, dtype=np.float64)
    finite = np.isfinite(values)
    count = int(finite.sum())
    if count == 0:
        return result
    chosen = values[finite]
    order = np.argsort(chosen, kind="stable")
    sorted_values = chosen[order]
    ranks = np.empty(count, dtype=np.float64)
    position = 0
    while position < count:
        stop = position + 1
        while stop < count and sorted_values[stop] == sorted_values[position]:
            stop += 1
        average = (position + stop - 1) / 2.0
        ranks[order[position:stop]] = average
        position = stop
    if count > 1:
        result[finite] = ranks / (count - 1)
    else:
        result[finite] = 0.5
    return result


@dataclass(frozen=True)
class FactorOutput:
    """因子输出：截面 ``(A,)`` 或逐时点 ``(T,A)``。"""

    values: np.ndarray
    name: str
    assets: tuple[str, ...]
    timestamps: tuple[str, ...] | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = _array(self.values, np.float64, "FactorOutput.values")
        assets = tuple(str(item) for item in self.assets)
        if values.ndim == 1:
            if values.shape[0] != len(assets):
                raise ValueError("截面因子长度必须等于标的数 A")
            timestamps = (
                None
                if self.timestamps is None
                else _strings(self.timestamps, 1, "timestamps")
            )
        elif values.ndim == 2:
            if values.shape[1] != len(assets):
                raise ValueError("历史因子形状必须为 (T,A)")
            timestamps = _strings(self.timestamps, values.shape[0], "timestamps")
        else:
            raise ValueError(f"FactorOutput.values 必须是 (A,) 或 (T,A)，当前 {values.shape}")
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "name", str(self.name))
        object.__setattr__(self, "assets", assets)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "diagnostics", dict(self.diagnostics))
        object.__setattr__(self, "meta", dict(self.meta))

    @property
    def history(self) -> bool:
        return self.values.ndim == 2

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    def coverage(self) -> float:
        return float(np.isfinite(self.values).mean()) if self.values.size else 0.0

    def ranked(self) -> "FactorOutput":
        if self.values.ndim == 1:
            values = _rank_1d(self.values)
        else:
            values = np.vstack([_rank_1d(row) for row in self.values])
        return FactorOutput(
            values=values,
            name=f"{self.name}_rank",
            assets=self.assets,
            timestamps=self.timestamps,
            diagnostics={**self.diagnostics, "ranked": True},
            meta=self.meta,
        )


@dataclass(frozen=True)
class OrderIntent:
    """策略输出的交易意图；不是自动下单指令。"""

    id: str
    asset: str
    side: str
    qty: int
    price: float
    day: str | None = None
    reason: str = ""
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        side = str(self.side).lower()
        if side not in ("buy", "sell"):
            raise ValueError(f"OrderIntent.side 只能是 buy/sell，当前 {self.side!r}")
        if not isinstance(self.qty, (int, np.integer)) or int(self.qty) <= 0:
            raise ValueError("OrderIntent.qty 必须是正整数")
        price = float(self.price)
        if not math.isfinite(price) or price < 0:
            raise ValueError("OrderIntent.price 必须是非负有限数")
        object.__setattr__(self, "id", str(self.id))
        object.__setattr__(self, "asset", str(self.asset))
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "qty", int(self.qty))
        object.__setattr__(self, "price", price)
        object.__setattr__(self, "day", None if self.day is None else str(self.day))
        object.__setattr__(self, "reason", str(self.reason))
        object.__setattr__(self, "meta", dict(self.meta))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "asset": self.asset,
            "side": self.side,
            "qty": self.qty,
            "price": self.price,
            "day": self.day,
            "reason": self.reason,
            "meta": dict(self.meta),
        }


@dataclass(frozen=True)
class StrategyOutput:
    """算法型策略输出：信号序列 ``(T,)`` + 指令列表。"""

    signals: np.ndarray
    orders: tuple[OrderIntent, ...] = ()
    timestamps: tuple[str, ...] | None = None
    positions: np.ndarray | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        signals = _array(self.signals, np.int8, "StrategyOutput.signals")
        if signals.ndim != 1:
            raise ValueError("StrategyOutput.signals 必须是 (T,)")
        if not np.isin(signals, (-1, 0, 1)).all():
            raise ValueError("signals 只能取 -1/0/1")
        timestamps = _strings(self.timestamps, signals.shape[0], "timestamps")
        orders = tuple(self.orders)
        if any(not isinstance(item, OrderIntent) for item in orders):
            raise TypeError("orders 必须全部是 OrderIntent")
        positions = None
        if self.positions is not None:
            positions = _array(self.positions, np.int8, "StrategyOutput.positions")
            if positions.shape != signals.shape or not np.isin(positions, (-1, 0, 1)).all():
                raise ValueError("positions 必须与 signals 同形状且只取 -1/0/1")
        object.__setattr__(self, "signals", signals)
        object.__setattr__(self, "orders", orders)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "positions", positions)
        object.__setattr__(self, "diagnostics", dict(self.diagnostics))


@dataclass(frozen=True)
class PortfolioOutput:
    """组合输出：权重向量 ``(A,)`` 或权重矩阵 ``(T,A)``，每期合计为 1。"""

    weights: np.ndarray
    assets: tuple[str, ...]
    timestamps: tuple[str, ...] | None = None
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        weights = _array(self.weights, np.float64, "PortfolioOutput.weights")
        assets = tuple(str(item) for item in self.assets)
        if weights.ndim == 1:
            if weights.shape[0] != len(assets):
                raise ValueError("组合权重长度必须等于标的数 A")
            matrix = weights[None, :]
            timestamps = (
                None
                if self.timestamps is None
                else _strings(self.timestamps, 1, "timestamps")
            )
        elif weights.ndim == 2:
            if weights.shape[1] != len(assets):
                raise ValueError("组合权重矩阵形状必须为 (T,A)")
            matrix = weights
            timestamps = _strings(self.timestamps, weights.shape[0], "timestamps")
        else:
            raise ValueError("PortfolioOutput.weights 必须是 (A,) 或 (T,A)")
        if len(assets) == 0:
            raise ValueError("组合至少包含一个标的")
        if not np.isfinite(matrix).all() or np.any(matrix < 0):
            raise ValueError("组合权重必须是非负有限数")
        totals = matrix.sum(axis=1)
        if np.any(np.abs(totals - 1.0) > 1e-6):
            raise ValueError("组合权重每期合计必须为 1")
        object.__setattr__(self, "weights", weights)
        object.__setattr__(self, "assets", assets)
        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "diagnostics", dict(self.diagnostics))


@dataclass(frozen=True)
class PredictionOutput:
    """学习型工具统一输出。

    ``task`` 说明结果语义：``regression`` / ``ranking`` / ``forecast`` /
    ``classification`` / ``action``。具体形状由 ``values`` 和 ``axes`` 决定，
    对应文档中的 ``[N]``、``[H]``、``[B]``、``[B,H]``、``[B,C]``、``[D_action]``。
    """

    values: np.ndarray
    task: str
    axes: tuple[str, ...]
    labels: Mapping[str, Sequence[Any]] = field(default_factory=dict)
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        task = str(self.task)
        if task not in ("regression", "ranking", "forecast", "classification", "action"):
            raise ValueError(f"不支持的预测任务类型：{task}")
        values = _array(self.values, np.float64, "PredictionOutput.values")
        axes = tuple(str(axis) for axis in self.axes)
        if len(axes) != values.ndim:
            raise ValueError(f"axes 数量 {len(axes)} 与数组维数 {values.ndim} 不一致")
        if len(set(axes)) != len(axes):
            raise ValueError("axes 不能重复")
        labels = {}
        for axis in axes:
            items = self.labels.get(axis)
            if items is not None:
                normalized = tuple(items)
                expected = values.shape[axes.index(axis)]
                if len(normalized) != expected:
                    raise ValueError(f"标签 {axis} 长度 {len(normalized)} 与形状 {expected} 不一致")
                labels[axis] = normalized
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "task", task)
        object.__setattr__(self, "axes", axes)
        object.__setattr__(self, "labels", labels)
        object.__setattr__(self, "diagnostics", dict(self.diagnostics))

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(self.values.shape)  # type: ignore[return-value]

    @property
    def scores(self) -> np.ndarray:
        if self.task not in ("regression", "ranking"):
            raise ValueError(f"任务 {self.task} 不是分数输出")
        return self.values

    @property
    def forecasts(self) -> np.ndarray:
        if self.task != "forecast":
            raise ValueError(f"任务 {self.task} 不是预测序列输出")
        return self.values

    @property
    def probabilities(self) -> np.ndarray:
        if self.task != "classification":
            raise ValueError(f"任务 {self.task} 不是概率输出")
        return self.values

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "axes": self.axes,
            "labels": {axis: list(values) for axis, values in self.labels.items()},
            "shape": self.shape,
            "values": self.values.tolist(),
            "diagnostics": dict(self.diagnostics),
        }


__all__ = [
    "CHANNEL_ALIASES",
    "FactorOutput",
    "FeatureMatrix",
    "OrderIntent",
    "PanelInput",
    "PortfolioOutput",
    "PredictionOutput",
    "SequenceBatch",
    "SeriesInput",
    "SeriesOutput",
    "StrategyOutput",
    "ToolSpec",
]
