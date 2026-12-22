"""工具注册表：统一发现、创建、输入校验与执行。"""

from __future__ import annotations

from typing import Any, Callable

from .contracts import (
    FactorOutput,
    FeatureMatrix,
    PanelInput,
    PortfolioOutput,
    PredictionOutput,
    SequenceBatch,
    SeriesInput,
    SeriesOutput,
    StrategyOutput,
    ToolSpec,
)
from .factors import builtin_factor_tools
from .indicators import builtin_indicator_tools
from .models import RidgeModelTool, SequenceModelTool, XGBoostModelTool
from .strategies import CompositeWaveStrategy, builtin_strategy_tools


_INPUT_TYPES = {
    "series": SeriesInput,
    "panel": PanelInput,
    "feature_matrix": FeatureMatrix,
    "sequence_batch": SequenceBatch,
    "factor_output": FactorOutput,
    "factor_cross_section": FactorOutput,
}

_OUTPUT_TYPES = {
    "series": SeriesOutput,
    "cross_section": FactorOutput,
    "signals_orders": StrategyOutput,
    "weights": PortfolioOutput,
    "prediction": PredictionOutput,
}


def validate_io(tool: Any, data: Any, result: Any) -> Any:
    spec = getattr(tool, "spec", None)
    if not isinstance(spec, ToolSpec):
        raise TypeError("工具必须提供 ToolSpec 类型的 spec")
    expected_input = _INPUT_TYPES.get(spec.input_kind)
    if expected_input is not None and not isinstance(data, expected_input):
        raise TypeError(
            f"{spec.name} 需要 {expected_input.__name__}，收到 {type(data).__name__}"
        )
    expected_output = _OUTPUT_TYPES.get(spec.output_kind)
    if expected_output is not None and not isinstance(result, expected_output):
        raise TypeError(
            f"{spec.name} 应返回 {expected_output.__name__}，实际 {type(result).__name__}"
        )
    return result


class ToolRegistry:
    """保存工具实例与工厂，供策略、因子、模型统一调用。"""

    def __init__(self) -> None:
        self._instances: dict[str, Any] = {}
        self._factories: dict[str, tuple[ToolSpec, Callable[..., Any]]] = {}

    def register(self, tool: Any, *, replace: bool = False) -> Any:
        spec = getattr(tool, "spec", None)
        if not isinstance(spec, ToolSpec):
            raise TypeError("register 需要带 ToolSpec 的实例")
        if spec.name in self._instances and not replace:
            raise ValueError(f"工具已注册：{spec.name}")
        self._instances[spec.name] = tool
        self._factories.pop(spec.name, None)
        return tool

    def register_factory(
        self,
        spec: ToolSpec,
        factory: Callable[..., Any],
        *,
        replace: bool = False,
    ) -> None:
        if not isinstance(spec, ToolSpec):
            raise TypeError("register_factory 需要 ToolSpec")
        if spec.name in self._factories and not replace:
            raise ValueError(f"工具工厂已注册：{spec.name}")
        self._factories[spec.name] = (spec, factory)
        if replace:
            self._instances.pop(spec.name, None)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(set(self._instances) | set(self._factories)))

    def spec(self, name: str) -> ToolSpec:
        if name in self._instances:
            return self._instances[name].spec
        if name in self._factories:
            return self._factories[name][0]
        raise KeyError(f"未注册工具：{name}")

    def get(self, name: str) -> Any:
        if name not in self._instances:
            if name in self._factories:
                raise KeyError(f"{name} 是模型工厂，请先用 create() 创建并 fit")
            raise KeyError(f"未注册工具：{name}")
        return self._instances[name]

    def create(self, name: str, **kwargs: Any) -> Any:
        if name in self._instances and not kwargs:
            return self._instances[name]
        if name not in self._factories:
            raise KeyError(f"{name} 不是可创建的工具工厂")
        spec, factory = self._factories[name]
        tool = factory(**kwargs)
        if getattr(tool, "spec", None) != spec:
            raise ValueError(f"工厂 {name} 返回的工具 spec 与注册信息不一致")
        return tool

    def run(self, name: str, data: Any, **kwargs: Any) -> Any:
        tool = self.get(name)
        function = getattr(tool, "run", None)
        if function is None:
            if not callable(tool):
                raise TypeError(f"工具 {name} 不可调用")
            function = tool
        result = function(data, **kwargs)
        return validate_io(tool, data, result)

    def invoke(self, tool: Any, data: Any, **kwargs: Any) -> Any:
        function = getattr(tool, "run", None)
        if function is None:
            if not callable(tool):
                raise TypeError("工具不可调用")
            function = tool
        result = function(data, **kwargs)
        return validate_io(tool, data, result)

    def describe(self) -> list[dict[str, Any]]:
        descriptions: list[dict[str, Any]] = []
        for name in self.names():
            if name in self._instances:
                spec = self._instances[name].spec
                status = "ready"
            else:
                spec = self._factories[name][0]
                status = "factory"
            item = spec.to_dict()
            item["status"] = status
            descriptions.append(item)
        return descriptions


def default_registry() -> ToolRegistry:
    """构建内置指标、因子、策略和模型工厂的默认注册表。"""
    registry = ToolRegistry()
    for tool in builtin_indicator_tools():
        registry.register(tool)
    for tool in builtin_factor_tools():
        registry.register(tool)
    for tool in builtin_strategy_tools():
        registry.register(tool)
    registry.register_factory(RidgeModelTool.spec, RidgeModelTool)
    registry.register_factory(XGBoostModelTool.spec, XGBoostModelTool)
    registry.register_factory(SequenceModelTool.spec, SequenceModelTool)
    registry.register_factory(CompositeWaveStrategy.spec, CompositeWaveStrategy)
    return registry


__all__ = ["ToolRegistry", "default_registry", "validate_io"]
