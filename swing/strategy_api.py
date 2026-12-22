"""Contracts for local trading strategies. Prices at the boundary are integer fen."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Callable, Mapping, Protocol


TRIAL_KEY = '@trial'


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def signature(data):
    return hashlib.sha256(encode(data).encode('utf8')).hexdigest()


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    default: float | int | bool
    hint: str
    minimum: float = 0
    maximum: float = 1
    step: float = 1

    def validate(self, value):
        if type(self.default) is bool:
            if type(value) is bool:
                return value
        elif type(value) in (int, float) and self.minimum <= value <= self.maximum:
            distance = Decimal(str(value)) - Decimal(str(self.minimum))
            if self.step > 0 and not distance % Decimal(str(self.step)):
                return int(value) if type(self.default) is int and float(value).is_integer() else float(value)
        raise ValueError(f'{self.label} 超出可选范围或步长不正确')


@dataclass(frozen=True)
class Spec:
    key: str
    name: str
    version: str
    description: str
    rules: tuple[str, ...]
    options: tuple[Option, ...]
    holding: str = ''

    def resolve(self, supplied):
        if not isinstance(supplied, dict) or set(supplied).difference(item.key for item in self.options):
            raise ValueError('策略参数不匹配，请刷新参数列表')
        return {item.key: item.validate(supplied.get(item.key, item.default)) for item in self.options}


@dataclass(frozen=True, slots=True)
class Regime:
    label: str
    route: str
    raw: str
    score: float | None
    allow: bool
    emergency: bool
    reason: str


@dataclass(frozen=True, slots=True)
class Direction:
    industry: str
    score: float
    phase: str
    strong: bool
    rank: int
    move: int | None


@dataclass(frozen=True, slots=True)
class Stock:
    """Price, averages, MACD and ATR are in fen; turnover is in yuan; returns are fractions."""

    day: str
    code: str
    name: str
    industry: str
    price: int
    values: Mapping[str, float]
    topics: tuple[str, ...]
    risks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Frame:
    day: str
    environment: Regime
    market: Mapping
    sectors: Mapping[str, Mapping]
    directions: Mapping[str, Direction]
    themes: Mapping[str, Mapping] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Signal:
    score: float
    qualified: bool
    entry: str
    reason: str
    unmet: tuple[str, ...]
    confirmations: tuple[str, ...]
    components: tuple[tuple[str, float], ...]
    buy_low: int
    buy_high: int
    stop: int
    target: int
    sell_low: int
    sell_high: int
    exit_reason: str = ''
    trim_reason: str = ''
    hold_reason: str = ''
    trim_fraction: float = 0.
    attribution: tuple[tuple[str, float], ...] = ()

    def __post_init__(self):
        if not math.isfinite(self.score) or not 0 <= self.score <= 100:
            raise ValueError('策略评分必须介于0与100之间')
        if any(type(price) is not int or price <= 0 for price in (
                self.buy_low, self.buy_high, self.stop, self.target, self.sell_low, self.sell_high)):
            raise ValueError('策略价格须为正整数分')
        if self.entry and (not self.qualified or self.unmet or self.exit_reason or self.trim_reason
                           or not self.stop < self.buy_low <= self.buy_high < self.target):
            raise ValueError('策略给出了矛盾的买入条件')
        if self.sell_low > self.sell_high:
            raise ValueError('减仓区间无效')
        if not 0 <= self.trim_fraction < 1:
            raise ValueError('预估分仓比例无效')
        if self.attribution and not math.isclose(sum(value for _,value in self.attribution), self.score, abs_tol=.0051):
            raise ValueError('分项贡献与策略得分不一致')


@dataclass(frozen=True, slots=True)
class Exposure:
    quantity: int
    stop: int
    released: int
    release_price: int
    since: str
    release_fee: int = 0
    entry_price: int = 0
    unit_risk: int = 0
    bought: int = 0
    invested: int = 0
    adds: int = 0
    takes: int = 0

    @property
    def can_add(self):
        return (self.unit_risk > 0 and self.entry_price > 0 and self.invested > 0
                and self.bought == self.quantity and not (self.released or self.adds or self.takes))

    def outcome(self):
        result = dict(invested=self.invested)
        if self.adds or self.takes:
            result.update(adds=self.adds, takes=self.takes)
        return result


@dataclass(frozen=True, slots=True)
class Intent:
    kind: str
    reason: str
    portion: float = 1.

    def __post_init__(self):
        if self.kind not in ('hold', 'trim', 'restore', 'add', 'take', 'exit') or not 0 < self.portion <= 1 or not self.reason:
            raise ValueError('策略返回的跟踪动作无效')


@dataclass(frozen=True, slots=True)
class EntryCheck:
    path: str
    label: str
    observed: str
    required: str
    passed: bool


@dataclass(frozen=True, slots=True)
class Sizing:
    can_split: bool
    risk: int
    upside: int | None


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    defensive: bool = False
    reserve_atr: bool = False
    queue_exit: bool = False


def validated_checks(checks):
    checks = tuple(checks)
    if any(not isinstance(check, EntryCheck) or type(check.passed) is not bool
           or not check.label or not check.required for check in checks):
        raise ValueError('策略首次开仓条件或买点说明不完整')
    return checks


def opening_checks(strategy, frame):
    evaluate = getattr(strategy, 'opening_checks', None)
    return validated_checks(evaluate(frame)) if callable(evaluate) else ()


def setup_checks(strategy, frame, stock, signal):
    evaluate = getattr(strategy, 'setup_checks', None)
    if not signal.entry or not callable(evaluate):
        return ()
    return validated_checks(evaluate(frame, stock, signal))


def entry_checks(strategy, item):
    explain = getattr(strategy, 'explain_entry', None)
    if not callable(explain) or not {'values', 'price', 'direction'} <= item.keys():
        return []
    checks = explain(item['values'], item['price'], item['direction'], item['signal']['confirmations'])
    return [asdict(check) for check in validated_checks(checks)]


def priority_for(strategy, signal, sizing):
    rank = getattr(strategy, 'sized_priority', None)
    if callable(rank):
        return rank(signal, sizing)
    return strategy.priority(signal, sizing.can_split)


class Strategy(Protocol):
    def regime(self, metrics: Mapping, recent: tuple[Regime, ...]) -> Regime: ...

    def rank(self, groups: tuple[Mapping, ...], prior: Mapping[str, int]) -> tuple[Direction, ...]: ...

    def scope(self, frame: Frame) -> frozenset[str] | None: ...

    def signal(self, frame: Frame, stock: Stock) -> Signal: ...

    def priority(self, signal: Signal, can_split: bool) -> tuple: ...

    def manage(self, frame: Frame, stock: Stock, signal: Signal, position: Exposure) -> Intent: ...


@dataclass(frozen=True)
class Selection:
    spec: Spec
    params: Mapping
    strategy: Strategy

    @property
    def holding(self):
        return getattr(self.strategy, 'holding', self.spec.holding)

    def info(self):
        return dict(key=self.spec.key, name=self.spec.name, version=self.spec.version, params=dict(self.params))


def trial_descriptor(original: Selection, alternative: Selection):
    if original.spec != alternative.spec or original.params.keys() != alternative.params.keys():
        raise ValueError('组合对照要求同一策略、版本及参数项')
    changes = [dict(key=option.key, label=option.label, original=original.params[option.key],
                    changed=alternative.params[option.key]) for option in original.spec.options
               if original.params[option.key] != alternative.params[option.key]]
    if not changes:
        raise ValueError('请先在试验参数中改动至少一项，再与日常设置对照')
    return dict(key=TRIAL_KEY, label=f'日常与试验组合（{len(changes)} 项差异）', changes=changes)


class Registry:
    def __init__(self):
        self._items: dict[str, tuple[Spec, Callable[[Mapping], Strategy]]] = {}
        self._archived = set()
        self._frozen = {}

    def register(self, spec: Spec, factory: Callable[[Mapping], Strategy], *, archived=False):
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', spec.key) or not spec.version or spec.key in self._items:
            raise ValueError('策略标识重复、缺失版本或命名无效')
        if len(spec.options) != len({option.key for option in spec.options}):
            raise ValueError('策略参数名称重复')
        if any(not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', option.key) for option in spec.options):
            raise ValueError('策略参数名称不符合接口要求')
        spec.resolve({})
        self._items[spec.key] = spec, factory
        if archived:
            self._archived.add(spec.key)

    def freeze(self, spec, factory):
        if (not self.available(spec.key) or not spec.version or self.available(spec.key, spec.version)
                or (spec.key, spec.version) in self._frozen):
            raise ValueError('原策略版本未注册或重复')
        spec.resolve({})
        self._frozen[spec.key, spec.version] = spec, factory

    def available(self, key, version=None):
        return (isinstance(key, str) and key in self._items and key not in self._archived
                and (version is None or version == self._items[key][0].version))

    def catalog(self):
        return [asdict(spec) for spec, _ in self._items.values() if self.available(spec.key)]

    def toggle(self, selection, key):
        if not isinstance(key, str) or type(selection.params.get(key)) is not bool:
            raise ValueError('对照项必须是当前策略注册的开关')
        params = dict(selection.params)
        params[key] = not params[key]
        return self.select(selection.spec.key, params)

    def variations(self, selection):
        alternatives, skipped = [], []
        for option in selection.spec.options:
            if type(option.default) is not bool:
                continue
            try:
                alternatives.append(self.toggle(selection,option.key))
            except ValueError as error:
                skipped.append(dict(key=option.key,label=option.label,reason=str(error)))
        if not alternatives:
            raise ValueError('当前策略没有可独立反转的开关，请核对参数约束')
        return alternatives, skipped

    def select(self, key=None, params=None, *, version=None):
        if key is None:
            key = next((name for name in self._items if self.available(name)), None)
        if not isinstance(key, str) or key not in self._items:
            raise ValueError('未注册的策略，不能自动替换为其他策略')
        spec, factory = self._items[key]
        if version is not None and version != spec.version:
            if not isinstance(version,str) or (key,version) not in self._frozen:
                raise ValueError('已存策略版本与当前插件不同，请在资金与规则中确认新版本')
            spec, factory = self._frozen[key,version]
        values = MappingProxyType(spec.resolve({} if params is None else params))
        strategy = factory(values)
        if not all(callable(getattr(strategy, method, None)) for method in ('regime', 'rank', 'scope', 'signal', 'priority', 'manage')):
            raise TypeError('策略没有实现完整决策接口')
        return Selection(spec, values, strategy)
