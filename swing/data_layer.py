"""统一、惰性、按需加载的数据访问层。

对外只暴露一个数据结构 :class:`DataBlock`：带命名轴、标签和掩码的惰性数组。
:class:`MarketData` 是唯一入口，构造时不打开数据库、不装载全量行情；真正读取
某个代码、某个日期区间或某个字段时，才查询相应 SQLite 范围。

设计约束：
  * 只读：数据库以 ``mode=ro`` 打开，不修改生产库、账户库或研究库。
  * 时点安全：所有日期不超过 ``as_of``；股票池按生效日查询；财务按可见日查询。
  * 因果复权：默认使用与 ``indicators.causal_adjusted`` 一致的前向复权，
    只使用当前及之前的数据；原始价不覆盖。
  * 缺行不补造：停牌或缺失行情用 ``NaN`` 值和 ``mask=False`` 表示。

常用入口：

    data = MarketData(as_of='2026-12-16')
    series = data.series('000001', seq_len=60)          # (time, channel)
    panel = data.panel(None, seq_len=60)                # (asset, time, channel)
    latest = panel.select(time=panel.labels['time'][-1:]).squeeze('time')
    mean_close = panel.compute(
        'mean_close',
        lambda x: x[:, :, 3].mean(axis=1),
        axes=('asset',),
        labels={'asset': panel.labels['asset']},
    )

``panel.values`` 第一次访问时才加载；``select/reorder/compute`` 都保持惰性。
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

try:
    from pool import asof, universes
except ImportError:  # pragma: no cover - package-style import
    from .pool import asof, universes


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE = ROOT / "data" / "market.sqlite3"

BAR_CHANNELS = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "dividend",
    "bonus",
    "factor",
)
DEFAULT_BAR_CHANNELS = ("open", "high", "low", "close", "volume")
PRICE_CHANNELS = frozenset(("open", "high", "low", "close"))
_BAR_ALIASES = {
    "op": "open",
    "hi": "high",
    "lo": "low",
    "cl": "close",
    "vol": "volume",
}

FUNDAMENTAL_CHANNELS = (
    ("eps", "BASIC_EPS"),
    ("roe", "WEIGHTAVG_ROE"),
    ("bps", "BPS"),
    ("revenue_yoy", "YSTZ"),
    ("profit_yoy", "SJLTZ"),
    ("gross_margin", "XSMLL"),
)
_FUNDAMENTAL_NAMES = tuple(name for name, _ in FUNDAMENTAL_CHANNELS)
_FUNDAMENTAL_SOURCES = dict(FUNDAMENTAL_CHANNELS)
QUOTE_CHANNELS = ("price", "prev", "upper", "lower", "volume")


def _readonly(array: np.ndarray) -> np.ndarray:
    result = np.asarray(array)
    if not result.flags.writeable:
        return result
    result = result.copy()
    result.setflags(write=False)
    return result


@dataclass(frozen=True)
class _Loaded:
    """一次加载同时返回值、掩码和可选元信息。"""

    values: np.ndarray
    mask: np.ndarray | None = None
    meta: Mapping[str, Any] | None = None


class DataBlock:
    """统一数据块：带命名轴和标签的只读 N 维数组，按需加载。

    轴名约定：
      * 单标的序列：``('time', 'channel')``
      * 多标的时序：``('asset', 'time', 'channel')``
      * 截面因子/财务：``('asset', 'channel')``

    任何会改变数值的操作（``reorder`` / ``select`` / ``compute``）只描述计划，
    直到访问 ``values`` 或 ``mask`` 时才执行。
    """

    __slots__ = (
        "name",
        "axes",
        "labels",
        "_loader",
        "_meta",
        "_mask_axes",
        "_cache",
        "_mask_cache",
        "_lock",
    )

    def __init__(
        self,
        name: str,
        axes: Sequence[str],
        labels: Mapping[str, Sequence[Any]],
        loader: Callable[[], np.ndarray | _Loaded],
        *,
        meta: Mapping[str, Any] | None = None,
        mask_axes: Sequence[str] | None = None,
    ):
        self.name = str(name)
        self.axes = tuple(axes)
        if len(self.axes) != len(set(self.axes)):
            raise ValueError(f"{self.name}: 轴名不能重复")
        self.labels = {}
        for axis in self.axes:
            if axis not in labels:
                raise ValueError(f"{self.name}: 缺少轴 {axis} 的标签")
            self.labels[axis] = tuple(labels[axis])
        if any(not axis for axis in self.axes):
            raise ValueError(f"{self.name}: 轴名不能为空")
        self._loader = loader
        self._meta = dict(meta or {})
        self._mask_axes = tuple(mask_axes or ())
        if any(axis not in self.axes for axis in self._mask_axes):
            raise ValueError(f"{self.name}: 掩码轴必须是数据轴")
        if len(self._mask_axes) != len(set(self._mask_axes)):
            raise ValueError(f"{self.name}: 掩码轴不能重复")
        self._cache: np.ndarray | None = None
        self._mask_cache: np.ndarray | None = None
        self._lock = threading.RLock()

    @classmethod
    def from_array(
        cls,
        name: str,
        values: Any,
        axes: Sequence[str],
        labels: Mapping[str, Sequence[Any]],
        *,
        meta: Mapping[str, Any] | None = None,
        mask: Any | None = None,
        mask_axes: Sequence[str] | None = None,
    ) -> "DataBlock":
        array = _readonly(np.asarray(values))
        mask_array = None if mask is None else _readonly(np.asarray(mask, dtype=bool))

        def loader() -> _Loaded:
            return _Loaded(array, mask_array)

        return cls(name, axes, labels, loader, meta=meta, mask_axes=mask_axes)

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(len(self.labels[axis]) for axis in self.axes)

    @property
    def loaded(self) -> bool:
        return self._cache is not None

    @property
    def meta(self) -> dict[str, Any]:
        return dict(self._meta)

    @property
    def mask_axes(self) -> tuple[str, ...]:
        return self._mask_axes

    def _materialize(self) -> None:
        if self._cache is not None:
            return
        with self._lock:
            if self._cache is not None:
                return
            result = self._loader()
            if isinstance(result, _Loaded):
                values = _readonly(np.asarray(result.values))
                mask = None if result.mask is None else _readonly(np.asarray(result.mask, dtype=bool))
                if result.meta:
                    self._meta.update(result.meta)
            else:
                values = _readonly(np.asarray(result))
                mask = None
            expected = self.shape
            if tuple(values.shape) != expected:
                raise ValueError(
                    f"{self.name}: 返回值形状 {tuple(values.shape)} 与轴标签 {expected} 不一致"
                )
            if mask is not None:
                mask_shape = tuple(len(self.labels[axis]) for axis in self._mask_axes)
                if mask.shape != mask_shape:
                    raise ValueError(
                        f"{self.name}: 掩码形状 {mask.shape} 与掩码轴 {mask_shape} 不一致"
                    )
            self._cache = values
            self._mask_cache = mask

    @property
    def values(self) -> np.ndarray:
        self._materialize()
        assert self._cache is not None
        return self._cache

    @property
    def mask(self) -> np.ndarray | None:
        self._materialize()
        return self._mask_cache

    def load(self) -> "DataBlock":
        self._materialize()
        return self

    def axis_labels(self, axis: str) -> tuple[Any, ...]:
        if axis not in self.labels:
            raise KeyError(f"{self.name}: 没有轴 {axis}")
        return self.labels[axis]

    def reorder(self, *axes: str) -> "DataBlock":
        """返回按新轴序排列的惰性视图。"""
        if len(axes) == 1 and isinstance(axes[0], (list, tuple)):
            axes = tuple(axes[0])
        if set(axes) != set(self.axes) or len(axes) != len(self.axes):
            raise ValueError(f"{self.name}: 重排轴 {axes} 与原轴 {self.axes} 不一致")
        if tuple(axes) == self.axes:
            return self
        permutation = tuple(self.axes.index(axis) for axis in axes)
        mask_axes = tuple(axis for axis in axes if axis in self._mask_axes)
        labels = {axis: self.labels[axis] for axis in axes}

        def loader() -> _Loaded:
            values = np.transpose(self.values, permutation)
            mask = self.mask
            if mask is not None:
                mask_permutation = tuple(self._mask_axes.index(axis) for axis in mask_axes)
                mask = np.transpose(mask, mask_permutation)
            return _Loaded(_readonly(values), None if mask is None else _readonly(mask))

        return DataBlock(
            self.name,
            axes,
            labels,
            loader,
            meta=self._meta,
            mask_axes=mask_axes,
        )

    def select(self, **selectors: Any) -> "DataBlock":
        """按轴选取子集，保持轴数量不变。"""
        unknown = set(selectors) - set(self.axes)
        if unknown:
            raise ValueError(f"{self.name}: 选择器包含不存在的轴 {sorted(unknown)}")
        indices: dict[str, np.ndarray] = {}
        axes = list(self.axes)
        labels = dict(self.labels)
        normalize = {}
        for axis, selector in selectors.items():
            current = self.labels[axis]
            if isinstance(selector, slice):
                chosen = np.arange(len(current))[selector]
            elif isinstance(selector, (str, bytes)) or np.isscalar(selector):
                matches = [index for index, item in enumerate(current) if item == selector]
                if not matches:
                    raise KeyError(f"{self.name}: 轴 {axis} 没有标签 {selector!r}")
                chosen = np.asarray(matches[:1], dtype=int)
            else:
                raw = np.asarray(selector)
                if raw.dtype == bool:
                    if raw.ndim != 1 or len(raw) != len(current):
                        raise ValueError(f"{self.name}: 轴 {axis} 布尔选择器长度不符")
                    chosen = np.flatnonzero(raw)
                else:
                    values = list(selector)
                    lookup = {item: index for index, item in enumerate(current)}
                    try:
                        chosen = np.asarray([lookup[item] for item in values], dtype=int)
                    except KeyError as error:
                        raise KeyError(f"{self.name}: 轴 {axis} 没有标签 {error.args[0]!r}") from None
            if len(chosen) == 0:
                raise ValueError(f"{self.name}: 轴 {axis} 选择结果为空")
            indices[axis] = chosen
            normalize[axis] = list(chosen)
        for axis, chosen in normalize.items():
            labels[axis] = tuple(self.labels[axis][index] for index in chosen)

        def apply(array: np.ndarray, array_axes: tuple[str, ...]) -> np.ndarray:
            output = array
            for axis_index, axis in enumerate(array_axes):
                if axis in indices:
                    output = np.take(output, indices[axis], axis=axis_index)
            return _readonly(output)

        def loader() -> _Loaded:
            values = apply(self.values, self.axes)
            mask = self.mask
            if mask is not None:
                mask = apply(mask, self._mask_axes)
            return _Loaded(values, mask)

        return DataBlock(
            self.name,
            axes,
            labels,
            loader,
            meta=self._meta,
            mask_axes=self._mask_axes,
        )

    def squeeze(self, *axes: str) -> "DataBlock":
        """移除长度为 1 的指定轴。"""
        targets = set(axes)
        unknown = targets - set(self.axes)
        if unknown:
            raise ValueError(f"{self.name}: 移除轴不存在 {sorted(unknown)}")
        kept = tuple(axis for axis in self.axes if axis not in targets)
        mask_axes = tuple(axis for axis in self._mask_axes if axis not in targets)
        for axis in targets:
            if len(self.labels[axis]) != 1:
                raise ValueError(f"{self.name}: 轴 {axis} 长度不是 1，不能 squeeze")
        if len(kept) == len(self.axes):
            return self
        labels = {axis: self.labels[axis] for axis in kept}

        def squeeze_array(array: np.ndarray, array_axes: tuple[str, ...]) -> np.ndarray:
            positions = tuple(index for index, axis in enumerate(array_axes) if axis in targets)
            return _readonly(np.squeeze(array, axis=positions))

        def loader() -> _Loaded:
            values = squeeze_array(self.values, self.axes)
            mask = self.mask
            if mask is not None:
                mask = squeeze_array(mask, self._mask_axes)
            return _Loaded(values, mask)

        return DataBlock(
            self.name,
            kept,
            labels,
            loader,
            meta=self._meta,
            mask_axes=mask_axes,
        )

    def compute(
        self,
        name: str,
        function: Callable[[np.ndarray], Any],
        *,
        axes: Sequence[str] | None = None,
        labels: Mapping[str, Sequence[Any]] | None = None,
        meta: Mapping[str, Any] | None = None,
        mask_axes: Sequence[str] | None = None,
    ) -> "DataBlock":
        """惰性派生一个新数据块，直到访问结果时才执行 ``function``。"""
        output_axes = tuple(axes) if axes is not None else self.axes
        output_labels = dict(self.labels if labels is None else labels)
        if set(output_axes) != set(output_labels) or len(output_axes) != len(output_labels):
            raise ValueError(f"{name}: 输出轴与输出标签不一致")
        expected_shape = tuple(len(output_labels[axis]) for axis in output_axes)
        output_meta = dict(self._meta)
        if meta:
            output_meta.update(meta)
        output_meta["derived_from"] = self.name
        output_mask_axes = tuple(mask_axes or ())

        def loader() -> _Loaded:
            result = function(self.values)
            if isinstance(result, _Loaded):
                values = np.asarray(result.values)
            else:
                values = np.asarray(result)
                result = _Loaded(values)
            if tuple(values.shape) != expected_shape:
                raise ValueError(
                    f"{name}: 计算结果形状 {tuple(values.shape)} 与标签 {expected_shape} 不一致"
                )
            return _Loaded(
                _readonly(values),
                None if result.mask is None else _readonly(np.asarray(result.mask, dtype=bool)),
            )

        return DataBlock(
            name,
            output_axes,
            output_labels,
            loader,
            meta=output_meta,
            mask_axes=output_mask_axes,
        )

    def to_numpy(self, order: Sequence[str] | None = None) -> np.ndarray:
        block = self if order is None else self.reorder(*order)
        return block.values

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "axes": self.axes,
            "labels": {axis: list(values) for axis, values in self.labels.items()},
            "shape": self.shape,
            "values": self.values,
            "mask": self.mask,
            "meta": self.meta,
        }

    def __array__(self, dtype: Any | None = None, copy: bool | None = None) -> np.ndarray:
        values = self.values
        if dtype is not None:
            values = values.astype(dtype, copy=False)
        if copy:
            return np.array(values, copy=True)
        return values

    def __repr__(self) -> str:
        return (
            f"<DataBlock {self.name!r} shape={self.shape} axes={self.axes} "
            f"loaded={self.loaded}>"
        )


@dataclass(frozen=True)
class DataRequest:
    """描述一次惰性数据请求，便于批量提交。"""

    kind: str
    codes: tuple[str, ...] | str | None = None
    start: str | None = None
    end: str | None = None
    seq_len: int | None = None
    fields: tuple[str, ...] | None = None
    adjust: str = "causal"
    unit: str = "yuan"
    name: str | None = None

    @classmethod
    def bars(
        cls,
        codes: Iterable[str] | str | None = None,
        *,
        start: str | None = None,
        end: str | None = None,
        seq_len: int | None = None,
        fields: Sequence[str] | None = None,
        adjust: str = "causal",
        unit: str = "yuan",
        name: str | None = None,
    ) -> "DataRequest":
        normalized = codes if codes is None or isinstance(codes, str) else tuple(codes)
        normalized_fields = None if fields is None else tuple(fields)
        return cls(
            "bars",
            normalized,
            start,
            end,
            seq_len,
            normalized_fields,
            adjust,
            unit,
            name,
        )

    @classmethod
    def fundamentals(
        cls,
        codes: Iterable[str] | None = None,
        *,
        end: str | None = None,
        name: str | None = None,
    ) -> "DataRequest":
        normalized = None if codes is None else tuple(codes)
        return cls("fundamentals", normalized, None, end, None, None, "none", "yuan", name)

    @classmethod
    def quotes(
        cls,
        codes: Iterable[str] | None = None,
        *,
        end: str | None = None,
        name: str | None = None,
    ) -> "DataRequest":
        normalized = None if codes is None else tuple(codes)
        return cls("quotes", normalized, None, end, None, None, "none", "yuan", name)

    @classmethod
    def calendar(cls, *, start: str | None = None, end: str | None = None) -> "DataRequest":
        return cls("calendar", None, start, end, None, None, "none", "yuan", "calendar")

    @classmethod
    def universe(cls, *, end: str | None = None) -> "DataRequest":
        return cls("universe", None, None, end, None, None, "none", "yuan", "universe")


def _normalize_day(day: str, label: str) -> str:
    try:
        return date.fromisoformat(str(day)).isoformat()
    except (TypeError, ValueError):
        raise ValueError(f"{label} 必须是 YYYY-MM-DD：{day!r}") from None


def _to_float(value: Any) -> float:
    if value is None or value == "":
        return math.nan
    try:
        number = float(value)
    except (TypeError, ValueError):
        return math.nan
    return number if math.isfinite(number) else math.nan


def _normalize_bar_fields(fields: Sequence[str] | None, adjust: str) -> tuple[str, ...]:
    raw = DEFAULT_BAR_CHANNELS if fields is None else tuple(fields)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw:
        name = _BAR_ALIASES.get(str(item), str(item))
        if name not in BAR_CHANNELS:
            raise ValueError(f"不支持的日线通道：{item!r}")
        if name == "factor" and adjust != "causal":
            raise ValueError("factor 通道只在 adjust='causal' 时可用")
        if name not in seen:
            normalized.append(name)
            seen.add(name)
    if not normalized:
        raise ValueError("fields 不能为空")
    return tuple(normalized)


class _PrefetchBarrier:
    """多个请求共享一次预取；只在第一个结果被读取时执行。"""

    def __init__(self, action: Callable[[], None]):
        self._action = action
        self._done = False
        self._lock = threading.Lock()

    def ensure(self) -> None:
        if self._done:
            return
        with self._lock:
            if not self._done:
                self._action()
                self._done = True


class MarketData:
    """A 股日线、财务和快照数据的统一只读入口。

    ``MarketData`` 自身不继承任何表结构；对外所有数据都以 :class:`DataBlock`
    返回。构造对象、创建请求和组合计算都不会读取行情，只有读取 ``values`` /
    ``mask`` 时才按所需代码与日期区间加载。
    """

    def __init__(
        self,
        database: str | Path | None = None,
        *,
        as_of: str | None = None,
        pool_file: str | Path | None = None,
        snapshot: sqlite3.Connection | None = None,
    ):
        self.database = Path(database or DEFAULT_DATABASE)
        if not self.database.is_absolute():
            self.database = (ROOT / self.database).resolve()
        if snapshot is not None:
            if (not snapshot.in_transaction or not snapshot.execute('PRAGMA query_only').fetchone()[0]
                    or Path(snapshot.execute('PRAGMA database_list').fetchone()[2]).resolve() != self.database.resolve()):
                raise ValueError('行情快照须为同一数据库已开始的只读事务')
        self._snapshot = snapshot
        self.pool_file = None if pool_file is None else Path(pool_file)
        if self.pool_file is not None and not self.pool_file.is_absolute():
            self.pool_file = (ROOT / self.pool_file).resolve()
        self._as_of = _normalize_day(as_of, "as_of") if as_of is not None else None
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._all_days: tuple[str, ...] | None = None
        self._day_index: dict[str, int] | None = None
        self._pools: dict[str, list[str]] | None = None
        self._raw_bars: dict[str, dict[str, tuple[Any, ...]]] = defaultdict(dict)
        self._covered: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._prior_loaded: set[tuple[str, str]] = set()
        self._stats: dict[str, int] = {
            "bar_queries": 0,
            "bars_loaded": 0,
            "fundamental_queries": 0,
            "quote_queries": 0,
        }

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def __enter__(self) -> "MarketData":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _db(self) -> sqlite3.Connection:
        if self._snapshot is not None:
            if not self._snapshot.in_transaction:
                raise ValueError('行情快照已过期，请重新核验')
            return self._snapshot
        if self._connection is None:
            if not self.database.is_file():
                raise FileNotFoundError(f"行情数据库不存在：{self.database}")
            connection = sqlite3.connect(
                self.database.as_uri() + "?mode=ro",
                uri=True,
                timeout=30,
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            self._connection = connection
        return self._connection

    def _resolve_as_of(self) -> str:
        if self._as_of is not None:
            return self._as_of
        with self._lock:
            if self._as_of is not None:
                return self._as_of
            db = self._db()
            row = None
            try:
                row = db.execute(
                    "SELECT day FROM sync WHERE finance='正常' "
                    "AND day IN (SELECT day FROM calendar) "
                    "ORDER BY day DESC LIMIT 1"
                ).fetchone()
            except sqlite3.OperationalError:
                row = None
            if row is None:
                row = db.execute("SELECT max(day) FROM calendar").fetchone()
            if row is None or not row[0]:
                raise ValueError("交易日历为空，无法确定 as_of")
            self._as_of = str(row[0])
            return self._as_of

    @property
    def as_of(self) -> str:
        return self._resolve_as_of()

    def _check_day(self, day: str | None, label: str = "day") -> str:
        value = self.as_of if day is None else _normalize_day(day, label)
        if value > self.as_of:
            raise ValueError(f"{label}={value} 超过统一时点 as_of={self.as_of}，禁止未来数据")
        return value

    def _days(self) -> tuple[str, ...]:
        if self._all_days is None:
            with self._lock:
                if self._all_days is None:
                    rows = self._db().execute(
                        "SELECT day FROM calendar WHERE day<=? ORDER BY day",
                        (self.as_of,),
                    ).fetchall()
                    self._all_days = tuple(str(row[0]) for row in rows)
                    self._day_index = {day: index for index, day in enumerate(self._all_days)}
        return self._all_days or ()

    def _pool_map(self) -> dict[str, list[str]]:
        if self._pools is None:
            with self._lock:
                if self._pools is None:
                    self._pools = universes(self._db(), self.pool_file)
        return self._pools

    def _universe_codes(self, day: str | None = None) -> tuple[str, ...]:
        target = self._check_day(day, "day")
        members = asof(self._pool_map(), target)
        return tuple(str(code) for code in members)

    def _codes(self, codes: Iterable[str] | str | None, day: str) -> tuple[str, ...]:
        if codes is None:
            return self._universe_codes(day)
        if isinstance(codes, str):
            return (codes,)
        output: list[str] = []
        seen: set[str] = set()
        for code in codes:
            text = str(code).strip()
            if not text:
                raise ValueError("股票代码不能为空")
            if text not in seen:
                output.append(text)
                seen.add(text)
        if not output:
            raise ValueError("codes 不能为空列表")
        return tuple(output)

    def _window(
        self,
        start: str | None,
        end: str | None,
        seq_len: int | None,
    ) -> tuple[int, int, tuple[str, ...]]:
        end_day = self._check_day(end, "end")
        start_day = None if start is None else _normalize_day(start, "start")
        if start_day is not None and start_day > end_day:
            raise ValueError(f"start={start_day} 晚于 end={end_day}")
        days = self._days()
        if not days:
            raise ValueError("交易日历为空")
        lo = 0 if start_day is None else bisect_left(days, start_day)
        hi = bisect_right(days, end_day) - 1
        if hi < lo or hi < 0:
            raise ValueError(f"区间 {start_day or ''}..{end_day} 没有交易日")
        if seq_len is not None:
            if not isinstance(seq_len, int) or isinstance(seq_len, bool) or seq_len <= 0:
                raise ValueError("seq_len 必须是正整数")
            lo = max(lo, hi - seq_len + 1)
        return lo, hi, days[lo : hi + 1]

    def _merge_ranges(self, ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if not ranges:
            return []
        ordered = sorted(ranges)
        merged = [ordered[0]]
        for lo, hi in ordered[1:]:
            last_lo, last_hi = merged[-1]
            if lo <= last_hi + 1:
                merged[-1] = (last_lo, max(last_hi, hi))
            else:
                merged.append((lo, hi))
        return merged

    def _subtract(self, loaded: list[tuple[int, int]], lo: int, hi: int) -> list[tuple[int, int]]:
        missing: list[tuple[int, int]] = []
        cursor = lo
        for left, right in self._merge_ranges(loaded):
            if right < cursor:
                continue
            if left > hi:
                break
            if left > cursor:
                missing.append((cursor, min(hi, left - 1)))
            cursor = max(cursor, right + 1)
            if cursor > hi:
                break
        if cursor <= hi:
            missing.append((cursor, hi))
        return missing

    def _ensure_bars(
        self,
        plans: Sequence[tuple[tuple[str, ...], int, int]],
    ) -> None:
        """只加载 plans 指定代码和交易日索引区间，并合并重叠请求。"""
        needed: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for codes, lo, hi in plans:
            if not 0 <= lo <= hi:
                continue
            for code in codes:
                needed[code].extend(self._subtract(self._covered.get(code, []), lo, hi))
        if not needed:
            return
        grouped: dict[tuple[int, int], list[str]] = defaultdict(list)
        for code, ranges in needed.items():
            for lo, hi in self._merge_ranges(ranges):
                grouped[(lo, hi)].append(code)
        days = self._days()
        with self._lock:
            db = self._db()
            for (lo, hi), codes in sorted(grouped.items()):
                start_day, end_day = days[lo], days[hi]
                rows = db.execute(
                    "SELECT code,day,op,hi,lo,cl,vol,dividend,bonus,amount "
                    "FROM bars WHERE code IN (SELECT value FROM json_each(?)) "
                    "AND day BETWEEN ? AND ?",
                    (json.dumps(sorted(codes)), start_day, end_day),
                ).fetchall()
                self._stats["bar_queries"] += 1
                for row in rows:
                    self._raw_bars[row["code"]][row["day"]] = (
                        row["op"],
                        row["hi"],
                        row["lo"],
                        row["cl"],
                        row["vol"],
                        row["dividend"],
                        row["bonus"],
                        row["amount"],
                    )
                    self._stats["bars_loaded"] += 1
                for code in codes:
                    self._covered[code].append((lo, hi))
                    self._covered[code] = self._merge_ranges(self._covered[code])

    def _ensure_prior(self, codes: Sequence[str], before_day: str) -> None:
        """补查区间起点之前最近的一根日线，只用于首日除权复权。"""
        missing: list[str] = []
        for code in codes:
            key = (code, before_day)
            if key in self._prior_loaded:
                continue
            if any(day < before_day for day in self._raw_bars.get(code, {})):
                self._prior_loaded.add(key)
                continue
            missing.append(code)
        if not missing:
            return
        with self._lock:
            db = self._db()
            rows = db.execute(
                "SELECT b.code,b.day,b.op,b.hi,b.lo,b.cl,b.vol,b.dividend,b.bonus,b.amount "
                "FROM bars b JOIN ("
                "  SELECT code,max(day) AS day FROM bars "
                "  WHERE code IN (SELECT value FROM json_each(?)) AND day<? GROUP BY code"
                ") m ON b.code=m.code AND b.day=m.day",
                (json.dumps(sorted(missing)), before_day),
            ).fetchall()
            self._stats["bar_queries"] += 1
            for row in rows:
                day = row["day"]
                if day not in self._raw_bars[row["code"]]:
                    self._raw_bars[row["code"]][day] = (
                        row["op"],
                        row["hi"],
                        row["lo"],
                        row["cl"],
                        row["vol"],
                        row["dividend"],
                        row["bonus"],
                        row["amount"],
                    )
                    self._stats["bars_loaded"] += 1
            for code in codes:
                self._prior_loaded.add((code, before_day))

    def _bar_values(
        self,
        codes: tuple[str, ...],
        lo: int,
        hi: int,
        fields: tuple[str, ...],
        adjust: str,
        unit: str,
    ) -> _Loaded:
        self._ensure_bars(((codes, lo, hi),))
        days = self._days()[lo : hi + 1]
        if adjust == "causal" and lo > 0:
            self._ensure_prior(codes, days[0])
        asset_count = len(codes)
        time_count = len(days)
        channel_count = len(fields)
        values = np.full((asset_count, time_count, channel_count), np.nan, dtype=np.float64)
        mask = np.zeros((asset_count, time_count), dtype=bool)
        price_divisor = 100.0 if unit == "yuan" else 1.0

        for asset_index, code in enumerate(codes):
            raw = self._raw_bars.get(code, {})
            factor = 1.0
            previous_raw = None
            if adjust == "causal" and lo > 0:
                prior_days = sorted(day for day in raw if day < days[0])
                if prior_days:
                    previous_raw = float(raw[prior_days[-1]][3])
            for time_index, day in enumerate(days):
                row = raw.get(day)
                if row is None:
                    continue
                opening, high, low, close, volume, dividend, bonus, amount = row
                if adjust == "causal":
                    if previous_raw is not None:
                        raw_dividend = float(dividend or 0)
                        raw_bonus = float(bonus or 0)
                        if raw_dividend or raw_bonus:
                            factor *= max(
                                0.01,
                                (1.0 - raw_dividend / previous_raw) / (1.0 + raw_bonus),
                            )
                    previous_raw = float(close)
                scale = factor if adjust == "causal" else 1.0
                for channel_index, field_name in enumerate(fields):
                    if field_name == "open":
                        value = float(opening) / scale / price_divisor
                    elif field_name == "high":
                        value = float(high) / scale / price_divisor
                    elif field_name == "low":
                        value = float(low) / scale / price_divisor
                    elif field_name == "close":
                        value = float(close) / scale / price_divisor
                    elif field_name == "volume":
                        value = float(volume or 0)
                    elif field_name == "amount":
                        value = math.nan if amount is None else float(amount)
                    elif field_name == "dividend":
                        value = float(dividend or 0) / price_divisor
                    elif field_name == "bonus":
                        value = float(bonus or 0)
                    elif field_name == "factor":
                        value = scale
                    else:  # pragma: no cover - guarded by _normalize_bar_fields
                        raise AssertionError(field_name)
                    values[asset_index, time_index, channel_index] = value
                mask[asset_index, time_index] = True
        return _Loaded(values, mask)

    def _bar_plan(
        self,
        codes: Iterable[str] | str | None,
        start: str | None,
        end: str | None,
        seq_len: int | None,
        fields: Sequence[str] | None,
        adjust: str,
        unit: str,
    ) -> tuple[tuple[str, ...], int, int, tuple[str, ...], tuple[str, ...]]:
        if adjust not in ("causal", "none"):
            raise ValueError("adjust 只能是 causal 或 none")
        if unit not in ("yuan", "fen"):
            raise ValueError("unit 只能是 yuan 或 fen")
        lo, hi, days = self._window(start, end, seq_len)
        normalized_codes = self._codes(codes, days[-1])
        normalized_fields = _normalize_bar_fields(fields, adjust)
        return normalized_codes, lo, hi, days, normalized_fields

    def _make_bar_block(
        self,
        codes: tuple[str, ...],
        lo: int,
        hi: int,
        days: tuple[str, ...],
        fields: tuple[str, ...],
        adjust: str,
        unit: str,
        *,
        single: bool,
        name: str | None,
        barrier: _PrefetchBarrier | None,
    ) -> DataBlock:
        if single and len(codes) != 1:
            raise ValueError("单标的序列必须恰好一个代码")

        def loader() -> _Loaded:
            if barrier is not None:
                barrier.ensure()
                loaded = self._bar_values(codes, lo, hi, fields, adjust, unit)
            else:
                loaded = self._bar_values(codes, lo, hi, fields, adjust, unit)
            values = loaded.values[:, :, :]
            mask = loaded.mask
            if single:
                return _Loaded(values[0], mask[0] if mask is not None else None)
            return loaded

        meta = {
            "source": "bars",
            "database": str(self.database),
            "as_of": days[-1],
            "start": days[0],
            "adjust": adjust,
            "price_unit": unit,
            "volume_unit": "lot",
            "amount_unit": "yuan",
            "fields": fields,
            "asset": codes[0] if single else None,
            "assets": codes if not single else (codes[0],),
        }
        if single:
            return DataBlock(
                name or f"bars:{codes[0]}",
                ("time", "channel"),
                {"time": days, "channel": fields},
                loader,
                meta=meta,
                mask_axes=("time",),
            )
        return DataBlock(
            name or "bars",
            ("asset", "time", "channel"),
            {"asset": codes, "time": days, "channel": fields},
            loader,
            meta=meta,
            mask_axes=("asset", "time"),
        )

    def series(
        self,
        code: str,
        *,
        start: str | None = None,
        end: str | None = None,
        seq_len: int | None = None,
        fields: Sequence[str] | None = None,
        adjust: str = "causal",
        unit: str = "yuan",
        name: str | None = None,
    ) -> DataBlock:
        """单标的、多通道序列，轴为 ``('time', 'channel')``。"""
        codes, lo, hi, days, normalized_fields = self._bar_plan(
            code, start, end, seq_len, fields, adjust, unit
        )
        return self._make_bar_block(
            codes,
            lo,
            hi,
            days,
            normalized_fields,
            adjust,
            unit,
            single=True,
            name=name or f"series:{codes[0]}",
            barrier=None,
        )

    def panel(
        self,
        codes: Iterable[str] | str | None = None,
        *,
        start: str | None = None,
        end: str | None = None,
        seq_len: int | None = None,
        fields: Sequence[str] | None = None,
        adjust: str = "causal",
        unit: str = "yuan",
        name: str | None = None,
    ) -> DataBlock:
        """多标的、多通道面板，轴为 ``('asset', 'time', 'channel')``。"""
        selected, lo, hi, days, normalized_fields = self._bar_plan(
            codes, start, end, seq_len, fields, adjust, unit
        )
        return self._make_bar_block(
            selected,
            lo,
            hi,
            days,
            normalized_fields,
            adjust,
            unit,
            single=False,
            name=name or "panel",
            barrier=None,
        )

    def bars(
        self,
        codes: Iterable[str] | str | None = None,
        **kwargs: Any,
    ) -> DataBlock:
        """便捷接口：传入字符串代码返回二维序列，否则返回三维面板。"""
        return self.series(codes, **kwargs) if isinstance(codes, str) else self.panel(codes, **kwargs)

    def cross_section(
        self,
        day: str | None = None,
        codes: Iterable[str] | str | None = None,
        *,
        fields: Sequence[str] | None = None,
        adjust: str = "none",
        unit: str = "yuan",
        name: str | None = None,
    ) -> DataBlock:
        """某个交易日的截面，轴为 ``('asset', 'channel')``。"""
        block = self.panel(
            codes,
            end=day,
            seq_len=1,
            fields=fields or ("close",),
            adjust=adjust,
            unit=unit,
            name=name or "cross_section",
        )
        return block.squeeze("time")

    def calendar_block(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> DataBlock:
        end_day = self._check_day(end, "end")
        start_day = None if start is None else _normalize_day(start, "start")
        days = tuple(
            day
            for day in self._days()
            if day <= end_day and (start_day is None or day >= start_day)
        )
        return DataBlock.from_array(
            "calendar",
            np.asarray(days, dtype=str),
            ("time",),
            {"time": days},
            meta={"source": "calendar", "as_of": self.as_of},
        )

    def universe(self, day: str | None = None) -> DataBlock:
        """返回指定交易日生效的股票池，轴为 ``('asset',)``。"""
        target = self._check_day(day, "day")
        codes = self._universe_codes(target)
        return DataBlock.from_array(
            "universe",
            np.asarray(codes, dtype=str),
            ("asset",),
            {"asset": codes},
            meta={"source": "pools", "day": target, "as_of": self.as_of},
        )

    def universe_block(self, day: str | None = None) -> DataBlock:
        return self.universe(day)

    def fundamentals(
        self,
        codes: Iterable[str] | str | None = None,
        *,
        day: str | None = None,
        name: str | None = None,
    ) -> DataBlock:
        """截至 ``day`` 可见的最新财务快照，按公告后可见日过滤。"""
        target = self._check_day(day, "day")
        selected = self._codes(codes, target)
        channels = _FUNDAMENTAL_NAMES

        def loader() -> _Loaded:
            values = np.full((len(selected), len(channels)), np.nan, dtype=np.float64)
            mask = np.zeros(len(selected), dtype=bool)
            records: dict[str, dict[str, Any]] = {}
            with self._lock:
                if not self._db().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reports'").fetchone():
                    return _Loaded(values, mask, {"records": records, "missing_source": "reports"})
                rows = self._db().execute(
                    "SELECT code,notice,period,usable,industry,payload FROM reports "
                    "WHERE code IN (SELECT value FROM json_each(?)) "
                    "AND usable<=? AND date(notice,'+1 day')<=? AND period<=notice "
                    "ORDER BY code,period,notice,usable",
                    (json.dumps(sorted(selected)), target, target),
                ).fetchall()
                self._stats["fundamental_queries"] += 1
            latest: dict[str, sqlite3.Row] = {}
            for row in rows:
                code = row["code"]
                candidate = (row["period"], row["notice"], row["usable"])
                previous = latest.get(code)
                if previous is None or candidate > (
                    previous["period"],
                    previous["notice"],
                    previous["usable"],
                ):
                    latest[code] = row
            for asset_index, code in enumerate(selected):
                row = latest.get(code)
                if row is None:
                    continue
                try:
                    payload = json.loads(row["payload"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    payload = {}
                for channel_index, channel in enumerate(channels):
                    values[asset_index, channel_index] = _to_float(
                        payload.get(_FUNDAMENTAL_SOURCES[channel])
                    )
                mask[asset_index] = True
                records[code] = {
                    "notice": row["notice"],
                    "period": row["period"],
                    "usable": max(row["usable"], (date.fromisoformat(row["notice"]) + timedelta(days=1)).isoformat()),
                    "industry": row["industry"] or payload.get("PUBLISHNAME") or "",
                    "name": payload.get("SECURITY_NAME_ABBR") or code,
                }
            return _Loaded(values, mask, {"records": records})

        return DataBlock(
            name or "fundamentals",
            ("asset", "channel"),
            {"asset": selected, "channel": channels},
            loader,
            meta={
                "source": "reports",
                "as_of": target,
                "visible_rule": "max(usable, notice+1day)<=day",
            },
            mask_axes=("asset",),
        )

    def quotes(
        self,
        codes: Iterable[str] | str | None = None,
        *,
        day: str | None = None,
        name: str | None = None,
    ) -> DataBlock:
        """指定交易日的收盘报价快照。"""
        target = self._check_day(day, "day")
        selected = self._codes(codes, target)
        channels = QUOTE_CHANNELS

        def loader() -> _Loaded:
            values = np.full((len(selected), len(channels)), np.nan, dtype=np.float64)
            mask = np.zeros(len(selected), dtype=bool)
            records: dict[str, dict[str, Any]] = {}
            with self._lock:
                rows = self._db().execute(
                    "SELECT code,stamp,name,price,prev,upper,lower,volume,state FROM quotes "
                    "WHERE day=? AND code IN (SELECT value FROM json_each(?))",
                    (target, json.dumps(sorted(selected))),
                ).fetchall()
                self._stats["quote_queries"] += 1
            by_code = {row["code"]: row for row in rows}
            for asset_index, code in enumerate(selected):
                row = by_code.get(code)
                if row is None:
                    continue
                values[asset_index] = (
                    row["price"] / 100.0,
                    row["prev"] / 100.0,
                    row["upper"] / 100.0,
                    row["lower"] / 100.0,
                    float(row["volume"] or 0),
                )
                mask[asset_index] = True
                records[code] = {
                    "stamp": row["stamp"],
                    "name": row["name"],
                    "state": row["state"] or "",
                }
            return _Loaded(values, mask, {"records": records})

        return DataBlock(
            name or "quotes",
            ("asset", "channel"),
            {"asset": selected, "channel": channels},
            loader,
            meta={"source": "quotes", "day": target, "as_of": self.as_of},
            mask_axes=("asset",),
        )

    def valuations(self, codes: Iterable[str] | str, *, day: str | None = None) -> DataBlock:
        target = self._check_day(day, "day")
        selected = self._codes(codes, target)
        channels = ("pe", "pb", "turnover", "amount", "market_cap", "profit_ttm", "pe_ttm")

        def loader() -> _Loaded:
            values = np.full((len(selected), len(channels)), np.nan, dtype=np.float64)
            mask = np.zeros(len(selected), dtype=bool)
            records = {}
            with self._lock:
                rows = self._db().execute('''SELECT s.code,s.tick,s.received,s.pe,s.pb,s.turnover,s.amount,s.market_cap
                    FROM sina_snapshots s JOIN quotes q USING(day,code) JOIN bars b USING(day,code)
                    LEFT JOIN feed_issues issue USING(day,code) LEFT JOIN price_checks checks USING(day,code)
                    JOIN sync completed USING(day) WHERE s.day=? AND s.code IN (SELECT value FROM json_each(?))
                    AND s.tick>='15:00:00' AND substr(s.received,1,10)=s.day AND s.price=q.price AND s.price=b.cl
                    AND substr(q.stamp,1,10)=s.day AND substr(q.stamp,12)>='15:00:00' AND q.volume>0
                    AND q.state NOT IN ('S','D') AND s.price>0 AND b.vol>0 AND abs(q.volume-b.vol)<=1
                    AND NOT EXISTS (SELECT 1 FROM raw_bars raw WHERE raw.code=s.code AND raw.day<=s.day)
                    AND issue.code IS NULL
                    AND coalesce(checks.detail,'')='' ''',
                    (target, json.dumps(selected))).fetchall()
                profits = self._db().execute('''SELECT code,period,notice,usable,
                    json_extract(payload,'$.PARENT_NETPROFIT') AS profit FROM reports
                    WHERE code IN (SELECT value FROM json_each(?)) AND usable<=? AND notice<? AND period<=notice
                    ORDER BY code,period,notice,usable''', (json.dumps(selected), target, target)).fetchall()
                self._stats["quote_queries"] += 1
                self._stats["fundamental_queries"] += 1
            by_code = {row["code"]: row for row in rows}
            periods = defaultdict(dict)
            for report in profits:
                periods[report["code"]][report["period"]] = report
            for index, code in enumerate(selected):
                row = by_code.get(code)
                if row is None:
                    continue
                values[index, :5] = [_to_float(row[field]) for field in channels[:5]]
                values[index, 3] /= 100
                values[index, 4] *= 10000
                mask[index] = True
                records[code] = {"tick": row["tick"], "received": row["received"]}
                reports = periods.get(code)
                if not reports:
                    continue
                latest = max(reports)
                previous_year = int(latest[:4]) - 1
                required = [latest] if latest.endswith("-12-31") else [
                    latest, f"{previous_year}-12-31", f"{previous_year}{latest[4:]}"]
                if not all(period in reports for period in required):
                    continue
                records[code]["ttm_periods"] = required
                components = [_to_float(reports[period]["profit"]) for period in required]
                profit = components[0] if len(components) == 1 else components[0] + components[1] - components[2]
                values[index, 5] = profit
                if profit > 0 and values[index, 4] > 0:
                    values[index, 6] = values[index, 4] / profit
            return _Loaded(values, mask, {"records": records})

        return DataBlock("valuations", ("asset", "channel"), {"asset": selected, "channel": channels},
                         loader, meta={"day": target, "source": "sina_snapshots", "amount_unit": "yuan"},
                         mask_axes=("asset",))

    def market_activity(self, *, day: str | None = None) -> DataBlock:
        target = self._check_day(day, "day")
        channels = ("valid", "up", "flat", "down", "limit_up", "limit_down", "amount", "amount_count")

        def loader() -> _Loaded:
            with self._lock:
                groups = self._db().execute('''SELECT CASE
                    WHEN substr(q.code,1,2)='60' THEN '沪市主板'
                    WHEN substr(q.code,1,2)='00' THEN '深市主板'
                    WHEN substr(q.code,1,2)='30' THEN '创业板'
                    WHEN substr(q.code,1,2)='68' THEN '科创板'
                    WHEN substr(q.code,1,2)='92' THEN '北交所'
                    ELSE '其他' END AS board,
                    count(*),sum(q.price>q.prev),sum(q.price=q.prev),
                    sum(q.price<q.prev),sum(q.upper>0 AND q.price>=q.upper),sum(q.lower>0 AND q.price<=q.lower),
                    sum(s.amount),count(s.amount),avg(1.0*q.price/q.prev-1)
                    FROM quotes q JOIN listings l USING(day,code) JOIN sync USING(day)
                    JOIN bars b ON b.code=q.code AND b.day=q.day AND b.cl=q.price AND b.vol>0 AND abs(q.volume-b.vol)<=1
                    LEFT JOIN sina_snapshots s ON s.day=q.day AND s.code=q.code AND s.price=q.price
                        AND s.tick>='15:00:00' AND substr(s.received,1,10)=s.day AND s.amount>0
                    LEFT JOIN feed_issues issue ON issue.code=q.code AND issue.day=q.day
                    LEFT JOIN price_checks checks ON checks.code=q.code AND checks.day=q.day
                    WHERE q.day=? AND q.volume>0 AND q.prev>0 AND q.price>0 AND q.state NOT IN ('S','D')
                    AND substr(q.stamp,1,10)=q.day AND q.stamp>=q.day||' 15:00:00'
                    AND NOT EXISTS (SELECT 1 FROM raw_bars raw WHERE raw.code=q.code AND raw.day<=q.day)
                    AND issue.code IS NULL AND coalesce(checks.detail,'')='' GROUP BY board''',
                    (target,)).fetchall()
                self._stats["quote_queries"] += 1
            totals = [sum(group[index] or 0 for group in groups) for index in range(1, 9)]
            if not groups:
                totals[1:6] = [None] * 5
            totals[6] = totals[6] / 100 if totals[7] else None
            boards = {group[0]: dict(valid=group[1], up=group[2], change=group[9],
                                      amount=group[7] / 100 if group[8] == group[1] else None)
                      for group in groups}
            return _Loaded(np.array([_to_float(value) for value in totals]), meta={"boards": boards})

        return DataBlock("market_activity", ("channel",), {"channel": channels}, loader,
                         meta={"day": target, "source": "quotes+sina_snapshots", "amount_unit": "yuan"})

    def request(self, spec: DataRequest) -> DataBlock:
        if not isinstance(spec, DataRequest):
            raise TypeError("request 只接受 DataRequest")
        if spec.kind == "bars":
            return self.bars(
                spec.codes,
                start=spec.start,
                end=spec.end,
                seq_len=spec.seq_len,
                fields=spec.fields,
                adjust=spec.adjust,
                unit=spec.unit,
                name=spec.name,
            )
        if spec.kind == "fundamentals":
            if spec.codes is not None and not isinstance(spec.codes, str) and len(spec.codes) == 1:
                # 财务和快照统一保留 asset 轴，便于批量消费。
                return self.fundamentals(spec.codes, day=spec.end, name=spec.name)
            return self.fundamentals(spec.codes, day=spec.end, name=spec.name)
        if spec.kind == "quotes":
            return self.quotes(spec.codes, day=spec.end, name=spec.name)
        if spec.kind == "calendar":
            return self.calendar_block(start=spec.start, end=spec.end)
        if spec.kind == "universe":
            return self.universe_block(day=spec.end)
        raise ValueError(f"不支持的数据请求类型：{spec.kind}")

    def batch(self, requests: Iterable[DataRequest]) -> tuple[DataBlock, ...]:
        """批量提交请求；共享一次按需预取，但保持惰性。"""
        specs = list(requests)
        if not specs:
            return ()
        bar_plans: dict[int, tuple[tuple[str, ...], int, int, tuple[str, ...], tuple[str, ...]]] = {}
        prefetch: list[tuple[tuple[str, ...], int, int]] = []
        for index, spec in enumerate(specs):
            if not isinstance(spec, DataRequest):
                raise TypeError("batch 只接受 DataRequest")
            if spec.kind != "bars":
                continue
            codes, lo, hi, days, fields = self._bar_plan(
                spec.codes,
                spec.start,
                spec.end,
                spec.seq_len,
                spec.fields,
                spec.adjust,
                spec.unit,
            )
            bar_plans[index] = (codes, lo, hi, days, fields)
            load_lo = lo - 1 if spec.adjust == "causal" and lo > 0 else lo
            prefetch.append((codes, load_lo, hi))

        barrier = None
        if prefetch:
            def run_prefetch() -> None:
                self._ensure_bars(prefetch)
                for index in bar_plans:
                    spec = specs[index]
                    if spec.adjust == "causal":
                        codes, lo, _, days, _ = bar_plans[index]
                        if lo > 0:
                            self._ensure_prior(codes, days[0])

            barrier = _PrefetchBarrier(run_prefetch)

        blocks: list[DataBlock] = []
        for index, spec in enumerate(specs):
            if spec.kind != "bars":
                blocks.append(self.request(spec))
                continue
            codes, lo, hi, days, fields = bar_plans[index]
            single = isinstance(spec.codes, str)
            blocks.append(
                self._make_bar_block(
                    codes,
                    lo,
                    hi,
                    days,
                    fields,
                    spec.adjust,
                    spec.unit,
                    single=single,
                    name=spec.name,
                    barrier=barrier,
                )
            )
        return tuple(blocks)

    def stats(self) -> dict[str, Any]:
        """返回已发生的读取统计，用于验证按需加载。"""
        with self._lock:
            loaded_codes = sorted(code for code, rows in self._raw_bars.items() if rows)
            return {
                **self._stats,
                "loaded_codes": tuple(loaded_codes),
                "loaded_code_count": len(loaded_codes),
                "loaded_bar_rows": sum(len(rows) for rows in self._raw_bars.values()),
            }


__all__ = [
    "BAR_CHANNELS",
    "DEFAULT_BAR_CHANNELS",
    "DEFAULT_DATABASE",
    "DataBlock",
    "DataRequest",
    "FUNDAMENTAL_CHANNELS",
    "MarketData",
    "QUOTE_CHANNELS",
]
